# store 계약 시험. 같은 시험을 가짜 store(tests/fake_store.py)와 진짜 store(server/store.py, 임시 폴더 DB) 둘 다에 돌린다
# 가짜가 진짜와 같게 움직이는지 보는 것이고, AWS(DynamoDB) 버전이 통과해야 하는 기준이기도 하다 (docs/store_인터페이스.md)
import importlib.util
import os

import pytest

import fake_store
from errors import ApiError

SERVER = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "server")

A = "a" * 32
B = "b" * 32

# 진짜 store의 photo_path가 받는 사진 이름 모양
PHOTO = "c" * 32 + ".jpg"
OTHER_PHOTO = "d" * 32 + ".jpg"

# conftest가 sys.modules["store"]를 가짜로 바꿔 두므로, 진짜는 다른 이름으로 파일에서 직접 불러온다
# STORE_DATA_DIR를 임시 폴더로 정한 뒤에 불러와야 실제 data/ 에 아무것도 안 만든다
def load_real_store(data_dir, monkeypatch):
    monkeypatch.setenv("STORE_DATA_DIR", str(data_dir))
    spec = importlib.util.spec_from_file_location("real_store", os.path.join(SERVER, "store.py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    return module

@pytest.fixture(params = ["fake", "real"])
def store(request, tmp_path, monkeypatch):
    if request.param == "fake":
        fake_store.reset()

        return fake_store

    return load_real_store(tmp_path, monkeypatch)

# 시간을 정해 둔다. clock[0] += 61 하면 61초 지난 것
@pytest.fixture
def clock(store, monkeypatch):
    now = [1_000_000]
    monkeypatch.setattr(store, "epoch", lambda: now[0])

    return now

def failed(error_type):
    return {"prediction": None, "error": {"error_type": error_type, "message": "x"}}

def succeeded(total = 10000):
    return {"prediction": {"total": total}, "error": None}

# request_id 하나를 처리 시작 -> 실패로 끝냄
def start_and_fail(store, owner, request_id, error_type):
    result = store.start_request(owner, request_id, "대동제", PHOTO, True)
    store.finish_request(owner, request_id, "FAILED", None, failed(error_type))

    return result

### 다른 owner ###
@pytest.fixture
def mine(store, clock):
    store.add_category(A, "대동제")
    store.save_manual(A, "r1", "대동제", "2026-11-06 13:16", succeeded())
    store.start_request(A, "r2", "대동제", PHOTO, True)

def test_other_owner_get_receipt_is_none(store, mine):
    assert store.get_receipt(B, "r1") is None
    assert store.get_receipt(A, "r1")["status"] == "SUCCEEDED"

def test_other_owner_delete_receipt_deletes_nothing(store, mine):
    assert store.delete_receipt(B, "r1") is False
    assert store.get_receipt(A, "r1") is not None

def test_other_owner_save_manual_writes_nothing(store, mine):
    assert store.save_manual(B, "r1", "MT", "2026-12-01 10:00", succeeded(5)) is False

    assert store.get_receipt(A, "r1")["prediction"] == {"total": 10000}
    assert store.list_by_category(B, "MT") == []
    assert store.get_receipt(B, "r1") is None

def test_other_owner_start_request_is_404(store, mine):
    with pytest.raises(ApiError) as e:
        store.start_request(B, "r2", "대동제", PHOTO, True)

    assert e.value.status == 404
    assert store.get_receipt(A, "r2")["attempts"] == 1

def test_other_owner_lists_are_empty(store, mine):
    assert store.list_by_category(B, "대동제") == []
    assert store.list_categories(B) == []
    assert [r["request_id"] for r in store.list_by_category(A, "대동제")] == ["r1"]
    assert store.list_categories(A) == ["대동제"]

### 카테고리 ###
def test_categories_add_list_delete(store):
    store.add_category(A, "가")
    store.add_category(A, "가")
    store.add_category(A, "나")

    assert store.list_categories(A) == ["가", "나"]

    store.delete_category(A, "가")

    assert store.list_categories(A) == ["나"]

### start_request 상태 전이 ###
def test_start_new_is_started_with_attempts_1(store, clock):
    assert store.start_request(A, "r", "대동제", PHOTO, True) == "started"

    item = store.get_receipt(A, "r")

    assert item["status"] == "PROCESSING"
    assert item["attempts"] == 1

def test_start_after_success_is_done(store, clock):
    store.start_request(A, "r", "대동제", PHOTO, True)
    store.finish_request(A, "r", "SUCCEEDED", "2026-11-06 13:16", succeeded())

    assert store.start_request(A, "r", "대동제", PHOTO, True) == "done"
    assert store.get_receipt(A, "r")["attempts"] == 1

@pytest.mark.parametrize("error_type", ["upstream_error", "internal_error"])
def test_retryable_failure_restarts_with_attempts_plus_1(store, clock, error_type):
    start_and_fail(store, A, "r", error_type)

    assert store.start_request(A, "r", "대동제", PHOTO, True) == "started"

    item = store.get_receipt(A, "r")

    assert item["status"] == "PROCESSING"
    assert item["attempts"] == 2
    assert item["prediction"] is None
    assert item["error"] is None

@pytest.mark.parametrize("error_type", ["not_a_receipt", "low_confidence", "invalid_input"])
def test_other_failure_is_done(store, clock, error_type):
    start_and_fail(store, A, "r", error_type)

    assert store.start_request(A, "r", "대동제", PHOTO, True) == "done"

    item = store.get_receipt(A, "r")

    assert item["status"] == "FAILED"
    assert item["attempts"] == 1
    assert item["error"]["error_type"] == error_type

def test_failure_after_3_attempts_is_done(store, clock):
    for n in range(3):
        assert start_and_fail(store, A, "r", "upstream_error") == "started"

    assert store.start_request(A, "r", "대동제", PHOTO, True) == "done"

    item = store.get_receipt(A, "r")

    assert item["status"] == "FAILED"
    assert item["attempts"] == 3

def test_processing_within_60_seconds_is_busy(store, clock):
    store.start_request(A, "r", "대동제", PHOTO, True)
    clock[0] += 59

    assert store.start_request(A, "r", "대동제", PHOTO, True) == "busy"
    assert store.get_receipt(A, "r")["attempts"] == 1

def test_stale_processing_is_taken_over(store, clock):
    store.start_request(A, "r", "대동제", PHOTO, True)
    clock[0] += 61

    assert store.start_request(A, "r", "대동제", PHOTO, True) == "started"
    assert store.get_receipt(A, "r")["attempts"] == 2

    # 넘겨받은 쪽도 새로 60초가 시작된다
    clock[0] += 59

    assert store.start_request(A, "r", "대동제", PHOTO, True) == "busy"

def test_stale_processing_after_3_attempts_gives_up(store, clock):
    store.start_request(A, "r", "대동제", PHOTO, True)

    for n in range(2):
        clock[0] += 61
        assert store.start_request(A, "r", "대동제", PHOTO, True) == "started"

    assert store.get_receipt(A, "r")["attempts"] == 3

    clock[0] += 61

    assert store.start_request(A, "r", "대동제", PHOTO, True) == "done"

    item = store.get_receipt(A, "r")

    assert item["status"] == "FAILED"
    assert item["attempts"] == 3
    assert item["prediction"] is None
    assert item["error"]["error_type"] == "internal_error"

### restart 뒤에도 처음 값 ###
def test_restart_keeps_first_values(store, clock):
    store.start_request(A, "r", "대동제", PHOTO, True)
    store.finish_request(A, "r", "FAILED", None, failed("upstream_error"))

    assert store.start_request(A, "r", "MT", OTHER_PHOTO, False) == "started"

    item = store.get_receipt(A, "r")

    assert item["project_name"] == "대동제"
    assert item["photo"] == PHOTO
    assert item["masked"] is True

def test_masked_none_stays_none(store, clock):
    store.start_request(A, "r", "대동제", PHOTO, None)

    item = store.get_receipt(A, "r")

    assert item["masked"] is None

    store.finish_request(A, "r", "FAILED", None, failed("upstream_error"))
    store.start_request(A, "r", "대동제", PHOTO, None)

    assert store.get_receipt(A, "r")["masked"] is None

### finish_request ###
def test_finish_keeps_attempts_masked_and_photo(store, clock):
    start_and_fail(store, A, "r", "upstream_error")
    store.start_request(A, "r", "대동제", PHOTO, True)
    store.finish_request(A, "r", "SUCCEEDED", "2026-11-06 13:16", succeeded())

    item = store.get_receipt(A, "r")

    assert item["status"] == "SUCCEEDED"
    assert item["attempts"] == 2
    assert item["masked"] is True
    assert item["photo"] == PHOTO
    assert item["prediction"] == {"total": 10000}

def test_finish_after_manual_writes_nothing(store, clock):
    store.start_request(A, "r", "대동제", PHOTO, True)
    store.save_manual(A, "r", "대동제", "2026-11-06 13:16", succeeded(5))
    store.finish_request(A, "r", "FAILED", None, failed("upstream_error"))

    item = store.get_receipt(A, "r")

    assert item["status"] == "SUCCEEDED"
    assert item["prediction"] == {"total": 5}
    assert item["error"] is None

def test_finish_after_delete_creates_nothing(store, clock):
    store.start_request(A, "r", "대동제", PHOTO, True)
    store.delete_receipt(A, "r")
    store.finish_request(A, "r", "SUCCEEDED", "2026-11-06 13:16", succeeded())

    assert store.get_receipt(A, "r") is None
    assert store.list_by_category(A, "대동제") == []

### save_manual ###
def test_save_manual_new_has_no_attempts_or_masked(store, clock):
    assert store.save_manual(A, "r", "대동제", "2026-11-06 13:16", succeeded()) is True

    item = store.get_receipt(A, "r")

    assert item["status"] == "SUCCEEDED"
    assert item["attempts"] is None
    assert item["masked"] is None

def test_save_manual_overwrite_keeps_project_name_and_photo(store, clock):
    store.start_request(A, "r", "대동제", PHOTO, True)

    assert store.save_manual(A, "r", "MT", "2026-11-06 13:16", succeeded(5)) is True

    item = store.get_receipt(A, "r")

    assert item["project_name"] == "대동제"
    assert item["photo"] == PHOTO
    assert item["masked"] is True
    assert item["attempts"] == 1
    assert [r["request_id"] for r in store.list_by_category(A, "대동제")] == ["r"]
    assert store.list_by_category(A, "MT") == []

### 조회, 삭제 ###
def test_list_by_category_succeeded_only_in_paid_at_order(store, clock):
    store.save_manual(A, "late", "대동제", "2026-11-07 10:00", succeeded())
    store.save_manual(A, "early", "대동제", "2026-11-06 10:00", succeeded())
    store.start_request(A, "pending", "대동제", PHOTO, True)
    store.save_manual(A, "other", "MT", "2026-11-05 10:00", succeeded())

    assert [r["request_id"] for r in store.list_by_category(A, "대동제")] == ["early", "late"]

def test_get_receipt_shape(store, clock):
    store.start_request(A, "r", "대동제", PHOTO, False)

    item = store.get_receipt(A, "r")

    assert item["request_id"] == "r"
    assert item["project_name"] == "대동제"
    assert item["masked"] is False
    assert not {"owner", "started_at", "created_at", "project_key"} & set(item)

def test_delete_receipt(store, clock):
    store.save_manual(A, "r", "대동제", "2026-11-06 13:16", succeeded())

    assert store.delete_receipt(A, "r") is True
    assert store.delete_receipt(A, "r") is False
    assert store.get_receipt(A, "r") is None

### 사진 주소 ###
def test_photo_urls(store):
    assert store.PHOTO_PREFIX == "local://photos/"
    assert store.upload_url("x.jpg", "image/jpeg") == {"url": "files/x.jpg", "fields": {}}
    assert store.image_url("x.jpg") == "files/x.jpg"
