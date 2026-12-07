# 테스트용 가짜 store. 진짜 store.py(SQLite, 나중엔 S3·DynamoDB) 대신 dict에 담는다
# main.py가 부르는 함수 이름과 돌려주는 모양만 맞춘다 (store.py 속이 AWS로 바뀌어도 테스트는 그대로)
# 같은 계약인지는 tests/test_store_contract.py가 진짜 store.py와 같은 시험으로 확인한다
import time
from datetime import datetime, timezone

import transition
from errors import ApiError

# 진짜 store.py와 같은 값
PHOTO_PREFIX = "local://photos/"

categories, photos, receipts = {}, {}, {}

# 테스트마다 빈 상태로 시작
def reset():
    categories.clear()
    photos.clear()
    receipts.clear()

# 지금 시각 (epoch 초, int). 시험이 이 함수를 바꿔서 시간을 흘림
def epoch():
    return int(time.time())

# [카테고리] categories[owner] = {이름: 만든 시각}
def add_category(owner, name):
    categories.setdefault(owner, {}).setdefault(name, datetime.now(timezone.utc).isoformat(timespec = "seconds"))

# 만든 순서 (진짜 store.py처럼 (만든 시각, 이름) 순)
def list_categories(owner):
    mine = categories.get(owner, {})

    return sorted(mine, key = lambda name: (mine[name], name))

def delete_category(owner, name):
    categories.get(owner, {}).pop(name, None)

# [사진]
def photo_path(name):
    return name

def save_photo(name, data):
    photos[name] = data

# 사진 이름 -> (바이트, "image/jpeg")
def read_image(name):
    if name not in photos:
        raise ApiError(400, "invalid_input", "올린 사진을 찾을 수 없습니다")

    return photos[name], "image/jpeg"

def upload_url(name, content_type):
    return {"url": "files/" + name, "fields": {}}

def image_url(name):
    return "files/" + name

# [지출 내역] receipts[request_id] = {"owner", "project_name", "status", "paid_at", "attempts", "started_at", "masked", "body"}
# (진짜 store.py의 칸과 같은 이름)
def start_request(owner, request_id, project_name, photo, masked):
    t = epoch()
    row = receipts.get(request_id)

    if row and row["owner"] != owner:
        raise ApiError(404, "not_found", "해당 요청을 찾을 수 없습니다")

    error = row["body"].get("error") if row else None
    action = transition.decide({"status": row["status"], "attempts": row["attempts"], "started_at": row["started_at"],
                                "error_type": error["error_type"] if error else None} if row else None, t)

    if action == "done" or action == "busy":
        return action

    if action == "insert":
        receipts[request_id] = {"owner": owner, "project_name": project_name, "status": "PROCESSING", "paid_at": None,
                                "attempts": 1, "started_at": t, "masked": masked,
                                "body": {"photo": photo}}

        return "started"

    if action == "restart":
        row.update(status = "PROCESSING", attempts = row["attempts"] + 1, started_at = t,
                   body = {**row["body"], "prediction": None, "error": None})

        return "started"

    row.update(status = "FAILED", body = {**row["body"], "prediction": None,
                                          "error": {"error_type": "internal_error", "message": "처리 중 오류가 발생했습니다"}})

    return "done"

# 아직 PROCESSING인 내 영수증만 바꾼다
def finish_request(owner, request_id, status, paid_at, body):
    row = receipts.get(request_id)

    if row and row["owner"] == owner and row["status"] == "PROCESSING":
        row.update(status = status, paid_at = paid_at, body = {**row["body"], **body})

def save_manual(owner, request_id, project_name, paid_at, body):
    row = receipts.get(request_id)

    if row is None:
        receipts[request_id] = {"owner": owner, "project_name": project_name, "status": "SUCCEEDED", "paid_at": paid_at,
                                "attempts": None, "started_at": None, "masked": None, "body": body}

        return True

    if row["owner"] != owner:
        return False

    row.update(status = "SUCCEEDED", paid_at = paid_at, body = {**row["body"], **body})

    return True

def delete_receipt(owner, request_id):
    row = receipts.get(request_id)

    if row is None or row["owner"] != owner:
        return False

    del receipts[request_id]

    return True

def to_dict(request_id, row):
    return {"request_id": request_id, "project_name": row["project_name"], "status": row["status"],
            "attempts": row["attempts"], "masked": row["masked"], **row["body"]}

def get_receipt(owner, request_id):
    row = receipts.get(request_id)

    return to_dict(request_id, row) if row and row["owner"] == owner else None

# 성공한 것만 결제 일시 순으로
def list_by_category(owner, project_name):
    rows = [(r["paid_at"] or "", i, r) for i, r in receipts.items()
            if r["owner"] == owner and r["project_name"] == project_name and r["status"] == "SUCCEEDED"]

    return [to_dict(i, r) for _, i, r in sorted(rows, key = lambda x: x[:2])]
