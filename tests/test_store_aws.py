# store 계약 시험을 AWS 버전(server/store_aws.py)에도 돌린다. 진짜 AWS 대신 moto(가짜 S3·DynamoDB)를 쓴다.
# test_store_contract.py의 시험을 그대로 가져오고, store만 AWS 버전으로 바꿔 끼운다.
# moto가 없으면 건너뛴다: pip install moto boto3
import importlib.util
import os

import pytest

pytest.importorskip("boto3")
moto = pytest.importorskip("moto")

# 계약 시험을 전부 가져온다 (store, clock 픽스처와 test_* 함수들). 아래에서 store만 다시 정의해 덮어쓴다
from test_store_contract import *  # noqa: E402,F401,F403
from test_store_contract import A, PHOTO, SERVER  # noqa: E402

REGION = "ap-northeast-2"
BUCKET = "chongmu-receipts-test"

# infra/template.yaml과 같은 모양의 버킷과 테이블을 가짜 AWS에 만든다
def create_resources():
    import boto3

    boto3.client("s3", region_name = REGION).create_bucket(
        Bucket = BUCKET, CreateBucketConfiguration = {"LocationConstraint": REGION})

    dynamodb = boto3.client("dynamodb", region_name = REGION)
    dynamodb.create_table(
        TableName = "Receipts",
        BillingMode = "PAY_PER_REQUEST",
        AttributeDefinitions = [{"AttributeName": "request_id", "AttributeType": "S"},
                                {"AttributeName": "project_key", "AttributeType": "S"},
                                {"AttributeName": "paid_at", "AttributeType": "S"}],
        KeySchema = [{"AttributeName": "request_id", "KeyType": "HASH"}],
        GlobalSecondaryIndexes = [{"IndexName": "by_project",
                                   "KeySchema": [{"AttributeName": "project_key", "KeyType": "HASH"},
                                                 {"AttributeName": "paid_at", "KeyType": "RANGE"}],
                                   "Projection": {"ProjectionType": "ALL"}}])
    dynamodb.create_table(
        TableName = "Categories",
        BillingMode = "PAY_PER_REQUEST",
        AttributeDefinitions = [{"AttributeName": "owner", "AttributeType": "S"},
                                {"AttributeName": "name", "AttributeType": "S"}],
        KeySchema = [{"AttributeName": "owner", "KeyType": "HASH"},
                     {"AttributeName": "name", "KeyType": "RANGE"}])

@pytest.fixture
def store(monkeypatch):
    for name, value in {"AWS_ACCESS_KEY_ID": "testing", "AWS_SECRET_ACCESS_KEY": "testing",
                        "AWS_DEFAULT_REGION": REGION, "AWS_REGION": REGION,
                        "BUCKET_NAME": BUCKET, "TABLE_NAME": "Receipts", "CATEGORY_TABLE_NAME": "Categories"}.items():
        monkeypatch.setenv(name, value)

    with moto.mock_aws():
        create_resources()

        # conftest가 sys.modules["store"]를 가짜로 바꿔 두므로, 파일에서 직접 불러온다
        spec = importlib.util.spec_from_file_location("aws_store", os.path.join(SERVER, "store_aws.py"))
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)

        yield module

### 계약 시험 중 로컬 전용 값을 보는 것을 AWS 값으로 바꿈 ###
def test_photo_urls(store):
    assert store.PHOTO_PREFIX == f"s3://{BUCKET}/receipts/"

    post = store.upload_url("x.jpg", "image/jpeg")

    assert post["url"].startswith(f"https://{BUCKET}.s3.{REGION}.amazonaws.com")
    assert post["fields"]["key"] == "receipts/x.jpg"
    assert post["fields"]["Content-Type"] == "image/jpeg"
    assert "receipts/x.jpg" in store.image_url("x.jpg")

### AWS 버전에만 있는 것 ###
def put_photo(store, name, data):
    store.s3.put_object(Bucket = BUCKET, Key = "receipts/" + name, Body = data)

def test_read_image_checks_format_and_size(store):
    put_photo(store, PHOTO, b"\xff\xd8\xff" + b"0" * 10)

    assert store.read_image(PHOTO)[1] == "image/jpeg"

    put_photo(store, PHOTO, b"not an image")

    with pytest.raises(ApiError) as e:
        store.read_image(PHOTO)

    assert e.value.error_type == "invalid_input"

    put_photo(store, PHOTO, b"\xff\xd8\xff" + b"0" * store.MAX_BYTES)

    with pytest.raises(ApiError):
        store.read_image(PHOTO)

def test_read_image_missing_is_400(store):
    with pytest.raises(ApiError) as e:
        store.read_image(PHOTO)

    assert e.value.status == 400

def test_delete_receipt_deletes_photo(store, clock):
    put_photo(store, PHOTO, b"\xff\xd8\xff")
    store.start_request(A, "r", "대동제", PHOTO, True)

    assert store.delete_receipt(A, "r") is True

    listed = store.s3.list_objects_v2(Bucket = BUCKET, Prefix = "receipts/")

    assert listed.get("KeyCount", 0) == 0

def test_numbers_are_int_not_decimal(store, clock):
    store.start_request(A, "r", "대동제", PHOTO, True)

    item = store.get_receipt(A, "r")

    assert type(item["attempts"]) is int

def test_failed_and_processing_have_no_paid_at(store, clock):
    store.start_request(A, "r", "대동제", PHOTO, True)
    store.finish_request(A, "r", "FAILED", None, {"prediction": None, "error": {"error_type": "not_a_receipt", "message": "x"}})

    raw = store.receipts.get_item(Key = {"request_id": "r"})["Item"]

    assert "paid_at" not in raw

### 조건부 쓰기가 막히는 경로 (경쟁) ###
# 읽은 뒤 다른 요청이 먼저 바꾼 상황을 만든다: read_item이 옛 값을 돌려주게 하고 쓰기를 시도.
# 조건에 걸려 busy / False / 아무 일 없음으로 끝나야 하고, 먼저 쓴 값이 남아야 한다
def stale_read(store, monkeypatch, old):
    monkeypatch.setattr(store, "read_item", lambda request_id: old)

def raw(store, request_id):
    return store.receipts.get_item(Key = {"request_id": request_id}, ConsistentRead = True).get("Item")

def test_race_insert_is_busy(store, clock, monkeypatch):
    stale_read(store, monkeypatch, None)  # 둘 다 "없음"을 읽고 새로 넣으려 함

    assert store.start_request(A, "r", "대동제", PHOTO, True) == "started"
    assert store.start_request(A, "r", "대동제", PHOTO, True) == "busy"
    assert raw(store, "r")["attempts"] == 1

def test_race_restart_is_busy(store, clock, monkeypatch):
    start_and_fail(store, A, "r", "upstream_error")
    old = raw(store, "r")

    assert store.start_request(A, "r", "대동제", PHOTO, True) == "started"  # 먼저 온 요청이 다시 시작

    stale_read(store, monkeypatch, old)  # 늦은 요청은 실패 상태(attempts 1)를 읽었음

    assert store.start_request(A, "r", "대동제", PHOTO, True) == "busy"
    assert raw(store, "r")["attempts"] == 2

def test_race_give_up_is_busy(store, clock, monkeypatch):
    for _ in range(2):
        start_and_fail(store, A, "r", "upstream_error")
    store.start_request(A, "r", "대동제", PHOTO, True)  # 3번째 시도가 PROCESSING에서 멈춘 것처럼
    clock[0] += 61
    old = raw(store, "r")

    store.finish_request(A, "r", "SUCCEEDED", "2026-11-06 13:16", succeeded())  # 그 사이 3번째 시도가 끝남

    stale_read(store, monkeypatch, old)  # 늦은 요청은 멈춘 PROCESSING을 읽고 FAILED로 끝내려 함

    assert store.start_request(A, "r", "대동제", PHOTO, True) == "busy"
    assert raw(store, "r")["status"] == "SUCCEEDED"

def test_race_finish_after_manual_does_nothing(store, clock, monkeypatch):
    store.start_request(A, "r", "대동제", PHOTO, True)
    old = raw(store, "r")

    store.save_manual(A, "r", "대동제", "2026-11-06 13:16", succeeded(5))  # 처리 중에 사람이 직접 입력

    stale_read(store, monkeypatch, old)
    store.finish_request(A, "r", "FAILED", None, failed("upstream_error"))  # 오류 없이 끝나야 함

    assert raw(store, "r")["status"] == "SUCCEEDED"

def test_race_manual_insert_is_false(store, clock, monkeypatch):
    store.save_manual(B, "r", "MT", "2026-12-01 10:00", succeeded())  # 다른 단체가 먼저 만듦

    stale_read(store, monkeypatch, None)

    assert store.save_manual(A, "r", "대동제", "2026-11-06 13:16", succeeded(5)) is False
    assert raw(store, "r")["owner"] == B

def test_race_manual_update_after_delete_is_false(store, clock, monkeypatch):
    store.save_manual(A, "r", "대동제", "2026-11-06 13:16", succeeded())
    old = raw(store, "r")
    store.delete_receipt(A, "r")

    stale_read(store, monkeypatch, old)

    assert store.save_manual(A, "r", "대동제", "2026-11-06 13:16", succeeded(5)) is False
    assert raw(store, "r") is None

def test_race_delete_twice_is_false(store, clock, monkeypatch):
    store.save_manual(A, "r", "대동제", "2026-11-06 13:16", succeeded())
    old = raw(store, "r")
    store.delete_receipt(A, "r")

    stale_read(store, monkeypatch, old)

    assert store.delete_receipt(A, "r") is False
