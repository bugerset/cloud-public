# API 정상 1건과 오류 5종 (안내서 8.1 "정상과 오류 요청 시험")
# Claude와 저장은 가짜(conftest.py). 키도 AWS도 필요 없음
import json
import re

import extract
import store
from errors import ApiError
from conftest import GROUP_CODE
from schema import Item, Receipt

JPEG = b"\xff\xd8\xff\xe0" + b"0" * 100

# Claude가 돌려줄 영수증. 품목 합 = 총액이라 기본은 needs_review False
def receipt(**changes):
    fields = {"is_receipt": True,
              "store_name": "케이키친한성",
              "paid_at": "2026-11-06 13:16",
              "total": 10000,
              "items": [Item(name = "미역국세트", unit_price = 10000, quantity = 1, amount = 10000)]}
    fields.update(changes)

    return Receipt(**fields)

# 화면이 하는 1·2단계 (주소 받기 -> 사진 올리기)를 대신하고 3단계 요청 본문을 돌려줌
def upload(client, project_name = "대동제"):
    res = client.post("/uploads", json = {"project_name": project_name, "content_type": "image/jpeg"})
    body = res.json()
    client.put("/" + body["upload_url"]["url"], content = JPEG)

    return {"request_id": body["request_id"], "input_s3_uri": body["input_s3_uri"], "options": {"project_name": project_name, "masked": False}}

# 오류 응답 모양: {"request_id", "prediction": None, "error": {"error_type", "message"}}
def assert_failed(res, status, error_type):
    assert res.status_code == status
    assert res.json()["prediction"] is None
    assert res.json()["error"]["error_type"] == error_type

### 정상 ###
def test_ok(client, claude):
    claude(receipt())
    req = upload(client)

    res = client.post("/receipts", json = req)
    body = res.json()

    assert res.status_code == 200
    assert body["error"] is None
    assert body["prediction"]["total"] == 10000
    assert body["prediction"]["needs_review"] is False
    assert body["model_version"].startswith("claude-haiku-5-5+")

    # 저장된 것도 같음
    saved = client.get(f"/receipts/{req['request_id']}").json()
    assert saved["status"] == "SUCCEEDED"
    assert saved["prediction"] == body["prediction"]

# 같은 request_id가 다시 오면 Claude를 다시 부르지 않고 저장된 결과를 줌
def test_same_request_id_calls_claude_once(client, claude):
    calls = claude(receipt())
    req = upload(client)

    first = client.post("/receipts", json = req)
    second = client.post("/receipts", json = req)

    assert len(calls) == 1
    assert second.json()["prediction"] == first.json()["prediction"]

# masked는 저장되어 조회로 돌려줌
def test_masked_saved(client, claude):
    claude(receipt())
    masked = upload(client)
    masked["options"].update(masked = True)
    plain = upload(client)

    client.post("/receipts", json = masked)
    client.post("/receipts", json = plain)

    saved = client.get(f"/receipts/{masked['request_id']}").json()
    assert saved["masked"] is True

    saved = client.get(f"/receipts/{plain['request_id']}").json()
    assert saved["masked"] is False

# 같은 request_id가 처리 중이면 409. 끝나면 막지 않음
def test_in_progress(client, monkeypatch):
    req = upload(client)
    inner = []

    def fake(image, media_type):
        # 처리 도중에 같은 번호가 또 온 상황
        inner.append(client.post("/receipts", json = req))

        return receipt(), {"input_tokens": 100, "output_tokens": 50}

    monkeypatch.setattr(extract, "extract", fake)

    first = client.post("/receipts", json = req)

    assert first.status_code == 200
    assert inner[0].status_code == 409
    assert inner[0].json()["error"]["error_type"] == "in_progress"

### 오류 5종 ###
# 1. 요청 본문 모양이 틀림 -> 400
def test_invalid_input_body(client):
    res = client.post("/receipts", json = {"request_id": "abc"})

    assert res.status_code == 400
    assert res.json()["error"]["error_type"] == "invalid_input"

# 1. 사업명이 공백뿐 -> 400, 저장하지 않음 (AWS에서는 빈 키라 500 + PROCESSING에 남던 것)
def test_invalid_input_blank_project_name(client):
    req = upload(client)
    req["options"]["project_name"] = "   "
    res = client.post("/receipts", json = req)

    assert res.status_code == 400
    assert res.json()["error"]["error_type"] == "invalid_input"
    assert client.get(f"/receipts/{req['request_id']}").status_code == 404
    assert client.post("/categories", json = {"name": "   "}).status_code == 400

# 1. 이 서비스의 업로드 주소가 아님 -> 400
def test_invalid_input_uri(client):
    res = client.post("/receipts", json = {"request_id": "abc", "input_s3_uri": "https://evil.example/a.jpg",
                                           "options": {"project_name": "대동제", "masked": False}})

    assert res.status_code == 400
    assert res.json()["error"]["error_type"] == "invalid_input"

# 1. masked가 없음 -> 400, Claude를 부르지 않음
def test_invalid_input_no_masked(client, claude):
    calls = claude(receipt())
    req = upload(client)
    del req["options"]["masked"]

    res = client.post("/receipts", json = req)

    assert res.status_code == 400
    assert res.json()["error"]["error_type"] == "invalid_input"
    assert calls == []

# 1. 다른 업로드의 주소를 내 request_id로 보냄 -> 400
def test_invalid_input_photo_not_mine(client, claude):
    calls = claude(receipt())
    mine, other = upload(client), upload(client)
    mine["input_s3_uri"] = other["input_s3_uri"]

    res = client.post("/receipts", json = mine)

    assert res.status_code == 400
    assert res.json()["error"]["error_type"] == "invalid_input"
    assert calls == []

# 2. 영수증이 아님 -> 422, DB에는 FAILED
def test_not_a_receipt(client, claude):
    claude(Receipt(is_receipt = False, store_name = None, paid_at = None, total = None, items = []))
    req = upload(client)

    assert_failed(client.post("/receipts", json = req), 422, "not_a_receipt")
    assert client.get(f"/receipts/{req['request_id']}").json()["status"] == "FAILED"

# 3. 총액을 못 읽음 -> 422
def test_low_confidence(client, claude):
    claude(receipt(total = None))

    assert_failed(client.post("/receipts", json = upload(client)), 422, "low_confidence")

# 4. 품목 합 != 총액 -> 200이지만 needs_review True
def test_needs_review(client, claude):
    claude(receipt(total = 9000))

    res = client.post("/receipts", json = upload(client))

    assert res.status_code == 200
    assert res.json()["prediction"]["needs_review"] is True

# 5. AI 서비스 장애 -> 502
def test_upstream_error(client, claude):
    claude(ApiError(502, "upstream_error", "AI 서비스가 응답하지 않습니다"))

    assert_failed(client.post("/receipts", json = upload(client)), 502, "upstream_error")

# upstream_error로 실패한 건을 같은 request_id로 다시 보내면 다시 처리됨
def test_retry_after_upstream_error(client, monkeypatch):
    answers = [ApiError(502, "upstream_error", "AI 서비스가 응답하지 않습니다"), receipt()]
    calls = []

    def fake(image, media_type):
        calls.append(media_type)
        answer = answers.pop(0)

        if isinstance(answer, Exception):
            raise answer

        # extract는 (읽은 결과, 토큰 수)를 돌려줌
        return answer, {"input_tokens": 100, "output_tokens": 50}

    monkeypatch.setattr(extract, "extract", fake)
    req = upload(client)

    assert_failed(client.post("/receipts", json = req), 502, "upstream_error")
    assert client.post("/receipts", json = req).status_code == 200

    saved = client.get(f"/receipts/{req['request_id']}").json()

    assert saved["status"] == "SUCCEEDED"
    assert saved["attempts"] == 2
    assert len(calls) == 2

# 영수증이 아니라서 실패한 건은 다시 보내도 Claude를 다시 부르지 않음
def test_not_a_receipt_not_retried(client, claude):
    calls = claude(Receipt(is_receipt = False, store_name = None, paid_at = None, total = None, items = []))
    req = upload(client)

    client.post("/receipts", json = req)
    client.post("/receipts", json = req)

    assert len(calls) == 1

### 단체 코드 ###
# 다른 단체의 코드 (conftest의 기본 코드와 다름)
OTHER = {"X-Group-Code": "B" * 22}

# 새 코드는 22자 base64url이고, 부를 때마다 다름. 헤더는 필요 없음
def test_new_group_code(client):
    client.headers.pop("X-Group-Code")
    first = client.post("/groups").json()["code"]
    second = client.post("/groups").json()["code"]

    assert re.fullmatch(r"[A-Za-z0-9_-]{22}", first)
    assert first != second

# 헤더가 없으면 401 unauthorized (본문 모양은 다른 오류와 같음)
def test_no_group_code(client):
    client.headers.pop("X-Group-Code")
    req = {"request_id": "r1", "input_s3_uri": "files/a.jpg", "options": {"project_name": "대동제"}}

    for res in [client.get("/categories"),
                client.post("/categories", json = {"name": "MT"}),
                client.delete("/categories/MT"),
                client.post("/uploads", json = {"project_name": "MT", "content_type": "image/jpeg"}),
                client.post("/receipts", json = req),
                client.get("/receipts?project_name=MT"),
                client.get("/receipts/r1"),
                client.get("/receipts/r1/image"),
                client.delete("/receipts/r1")]:
        assert res.status_code == 401
        assert res.json()["error"]["error_type"] == "unauthorized"

# 모양이 틀린 헤더도 401 (짧음, 22자인데 허용 안 된 글자)
def test_bad_group_code(client):
    for code in ["abc", "A" * 21, "A" * 23, "A" * 21 + "+", "A" * 21 + "\n"]:
        assert client.get("/categories", headers = {"X-Group-Code": code}).status_code == 401

# 화면과 사진은 헤더 없이 됨
def test_index_and_files_need_no_group_code(client):
    client.headers.pop("X-Group-Code")
    name = "a" * 32 + ".jpg"

    assert client.get("/").status_code == 200
    assert client.put(f"/files/{name}", content = JPEG).status_code == 200
    # (가짜 store는 사진을 파일로 두지 않아 GET은 404. 401만 아니면 됨)
    assert client.get(f"/files/{name}").status_code != 401

# 코드 A의 영수증은 코드 B에게 없는 것과 같음
def test_other_group_sees_nothing(client, claude):
    claude(receipt())
    req = upload(client)
    client.post("/receipts", json = req)
    id = req["request_id"]
    manual = {"request_id": id, "project_name": "MT", "store_name": "덮어쓰기", "paid_at": "2026-11-07 10:00", "total": 5}

    assert client.get(f"/receipts/{id}", headers = OTHER).status_code == 404
    assert client.get(f"/receipts/{id}/image", headers = OTHER).status_code == 404
    assert client.post("/receipts/manual", json = manual, headers = OTHER).status_code == 404
    assert client.delete(f"/receipts/{id}", headers = OTHER).status_code == 404
    assert client.get("/categories", headers = OTHER).json() == {"categories": []}
    assert client.get("/receipts?project_name=대동제", headers = OTHER).json()["receipts"] == []

    # A의 것은 그대로
    assert client.get(f"/receipts/{id}").json()["prediction"]["store_name"] == "케이키친한성"

# 로그에 단체 코드 원문이 없음
def test_log_has_no_group_code(client, claude, capsys):
    claude(receipt())
    client.post("/receipts", json = upload(client))

    out = capsys.readouterr().out

    assert out.strip() != ""
    assert GROUP_CODE not in out

# 로그는 시도 횟수, 가림 여부, 토큰 수를 남김 (실패 뒤 재시도면 attempts 2)
def test_log_has_attempts_masked_tokens(client, monkeypatch, capsys):
    answers = [ApiError(502, "upstream_error", "AI 서비스가 응답하지 않습니다"), receipt()]

    def fake(image, media_type):
        answer = answers.pop(0)

        if isinstance(answer, Exception):
            raise answer

        # extract는 (읽은 결과, 토큰 수)를 돌려줌
        return answer, {"input_tokens": 100, "output_tokens": 50}

    monkeypatch.setattr(extract, "extract", fake)
    req = upload(client)
    client.post("/receipts", json = req)
    client.post("/receipts", json = req)

    lines = capsys.readouterr().out.strip().splitlines()
    failed, succeeded = json.loads(lines[-2]), json.loads(lines[-1])

    assert failed["attempts"] == 1
    assert failed["input_tokens"] is None
    assert failed["output_tokens"] is None
    assert succeeded["attempts"] == 2
    assert succeeded["masked"] is False
    assert succeeded["input_tokens"] == 100
    assert succeeded["output_tokens"] == 50

# AWS의 서명된 POST는 fields가 있어야 올라감. 서버가 버리지 않고 그대로 넘기는지
def test_uploads_returns_url_and_fields(client, monkeypatch):
    post = {"url": "https://bucket.example/", "fields": {"key": "receipts/x.jpg", "policy": "p"}}
    monkeypatch.setattr(store, "upload_url", lambda name, content_type: post)
    res = client.post("/uploads", json = {"project_name": "MT", "content_type": "image/jpeg"})

    assert res.json()["upload_url"] == post

