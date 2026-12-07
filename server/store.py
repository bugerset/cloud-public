import json
import os
import re
import sqlite3
import time
from datetime import datetime, timezone

import transition
from errors import ApiError

# 사진은 파일로, 지출 내역은 SQLite로 저장한다. (AWS에서는 S3와 DynamoDB가 된다)
# 지금은 'data/' 경로에 photos/와 receipts_v3.db가 경로임 (밑에서 만든다)
# STORE_DATA_DIR 환경 변수가 있으면 data/ 대신 그 폴더를 쓴다 (시험이 임시 폴더로 바꿈)
DATA_DIR = os.environ.get("STORE_DATA_DIR") or os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data")
PHOTO_DIR = os.path.join(DATA_DIR, "photos")
# 표 모양이 바뀌어서 새 파일을 씀 (옛 receipts.db, receipts_v2.db는 그대로 둔다)
DB_PATH = os.path.join(DATA_DIR, "receipts_v3.db")
MAX_BYTES = 5 * 1024 * 1024
# input_s3_uri가 이 서비스의 업로드 주소인지 볼 때 쓰는 앞부분 (AWS에서는 "s3://{BUCKET}/receipts/")
PHOTO_PREFIX = "local://photos/"

# 여기서 만든다.
os.makedirs(PHOTO_DIR, exist_ok = True)

# 이 py에서 실행할 함수. sql(문법)을 작동시킨다.
def run(sql, args = ()):
    conn = sqlite3.connect(DB_PATH)
    # 1번["가격"] 이렇게 접근하겠습니다!
    conn.row_factory = sqlite3.Row

    try:
        # with(끝나면 알아서 commit, 오류나면 rollback)
        # sql에 args로 들어온거를 실행해라.
        with conn:
            return conn.execute(sql, args).fetchall()
    # 어떻게 종료되든 db를 일단 닫고 나오기.
    finally:
        conn.close()

# run과 같은데 바뀐 줄 수를 돌려줌. WHERE에 조건을 넣고 0이면 조건 실패 (DynamoDB의 ConditionExpression 자리)
def change(sql, args = ()):
    conn = sqlite3.connect(DB_PATH)

    try:
        with conn:
            return conn.execute(sql, args).rowcount
    finally:
        conn.close()

# 현재 시간 찍어주는거.
def now():
    return datetime.now(timezone.utc).isoformat(timespec = "seconds")

# 지금 시각 (epoch 초, int). PROCESSING이 멈췄는지 볼 때 씀. 시험이 이 함수를 바꿔서 시간을 흘림
def epoch():
    return int(time.time())

# 처음 동작하면 아래의 문법을 실행해서 Table을 생성함.
# owner = 단체 코드로 만든 32자리 16진수. 다른 owner의 것은 못 봄
run("""CREATE TABLE IF NOT EXISTS categories (
    owner TEXT,
    name TEXT,
    created_at TEXT,
    PRIMARY KEY (owner, name))""")
run("""CREATE TABLE IF NOT EXISTS receipts (
    request_id TEXT PRIMARY KEY,
    owner TEXT,
    project_name TEXT,
    project_key TEXT,
    status TEXT,
    paid_at TEXT,
    attempts INTEGER,
    started_at INTEGER,
    created_at TEXT,
    masked INTEGER,
    body TEXT)""")

# [카테고리] - 사업명(대동제, MT)
# 있으면 말고, 없으면 (owner, 이름, 추가한 시간)으로 카테고리에 추가하기
def add_category(owner, name):
    run("INSERT OR IGNORE INTO categories VALUES (?, ?, ?)", (owner, name, now()))

# 사업명을 먼저 만든 순서대로 가져오기
def list_categories(owner):
    return [row["name"] for row in run("SELECT name FROM categories WHERE owner = ? ORDER BY created_at, name", (owner,))]

# 카테고리 한 줄만 지우기 (안의 영수증은 main.py가 먼저 지움)
def delete_category(owner, name):
    run("DELETE FROM categories WHERE owner = ? AND name = ?", (owner, name))

# [사진]
# 정해진 모양의 파일 이름만 받는다. "../" 같은 경로가 들어오지 못하게 한다.
def photo_path(name):
    if not re.fullmatch(r"[0-9a-f]{32}\.(jpg|png)", name):
        # 안맞으면 raise로 오류요~ 하고 공지띄움
        raise ApiError(400, "invalid_input", "사진 주소가 올바르지 않습니다")

    return os.path.join(PHOTO_DIR, name)

# 사진 데이터 파일로 저장하기
def save_photo(name, data):
    if len(data) > MAX_BYTES:
        raise ApiError(400, "invalid_input", "사진이 5MB를 넘습니다")

    # 사진 경로를 wb로 열어서 data 작성하기
    with open(photo_path(name), "wb") as f:
        f.write(data)

# 이미지 읽어오기
def read_image(name):
    path = photo_path(name)

    if not os.path.exists(path):
        raise ApiError(400, "invalid_input", "올린 사진을 찾을 수 없습니다")

    with open(path, "rb") as f:
        image = f.read()

    # AWS에선 브라우저가 S3에 바로 올려서 save_photo를 안 거침. 그래서 여기서도 크기 검사
    if len(image) > MAX_BYTES:
        raise ApiError(400, "invalid_input", "사진이 5MB를 넘습니다")

    # 확장자가 아니라 앞부분 바이트로 형식을 확인한다
    if image.startswith(b"\xff\xd8\xff"):
        return image, "image/jpeg"

    if image.startswith(b"\x89PNG\r\n\x1a\n"):
        return image, "image/png"

    raise ApiError(400, "invalid_input", "JPEG 또는 PNG 사진만 올릴 수 있습니다")

# 사진을 올릴 곳. 로컬은 서버의 PUT /files/{name}, AWS는 S3에 바로 올리는 서명된 POST (url + 같이 보낼 fields)
# -> {"url": "files/3f2a....jpg", "fields": {}}
def upload_url(name, content_type):
    return {"url": "files/" + name, "fields": {}}

# 사진을 볼 주소 (AWS에서는 5분짜리 S3 GET 주소)
def image_url(name):
    return "files/" + name

# [지출 내역]
# 항목(행) -> transition.decide가 보는 모양
def to_item(row):
    error = json.loads(row["body"]).get("error")

    return {"status": row["status"],
            "attempts": row["attempts"],
            "started_at": row["started_at"],
            "error_type": error["error_type"] if error else None}

# 내 영수증 한 줄 (없거나 다른 owner 것이면 None)
def read_row(owner, request_id):
    rows = run("SELECT * FROM receipts WHERE request_id = ? AND owner = ?", (request_id, owner))

    return rows[0] if rows else None

# 영수증 처리를 시작해도 되는지 정한다. -> "started" 이제 처리해라 / "done" 이미 끝남(저장된 결과를 줘라) / "busy" 남이 처리 중
# 어떻게 할지는 transition.decide가 정하고, 여기서는 그대로 조건부로 씀 (조건이 깨지면 그 사이 남이 바꾼 것이니 "busy")
# 다른 owner가 쓰는 request_id면 404
def start_request(owner, request_id, project_name, photo, masked):
    t = epoch()
    rows = run("SELECT * FROM receipts WHERE request_id = ?", (request_id,))

    if rows and rows[0]["owner"] != owner:
        raise ApiError(404, "not_found", "해당 요청을 찾을 수 없습니다")

    row = rows[0] if rows else None
    action = transition.decide(to_item(row) if row else None, t)

    if action == "done" or action == "busy":
        return action

    if action == "insert":
        try:
            run("INSERT INTO receipts VALUES (?, ?, ?, ?, 'PROCESSING', NULL, 1, ?, ?, ?, ?)",
                (request_id, owner, project_name, owner + "#" + project_name, t, now(),
                 None if masked is None else int(masked), json.dumps({"photo": photo})))
        except sqlite3.IntegrityError:
            return "busy"

        return "started"

    if action == "restart":
        # project_name, photo, masked는 처음 값 그대로. 지난 결과(prediction, error)만 비운다
        body = {**json.loads(row["body"]), "prediction": None, "error": None}
        changed = change("UPDATE receipts SET status = 'PROCESSING', attempts = ?, started_at = ?, body = ? "
                         "WHERE request_id = ? AND owner = ? AND status = ? AND attempts = ?",
                         (row["attempts"] + 1, t, json.dumps(body, ensure_ascii = False),
                          request_id, owner, row["status"], row["attempts"]))

        return "started" if changed else "busy"

    # give_up: 3번째까지 멈췄으면 FAILED로 바꿔 끝낸다
    body = {**json.loads(row["body"]), "prediction": None,
            "error": {"error_type": "internal_error", "message": "처리 중 오류가 발생했습니다"}}
    changed = change("UPDATE receipts SET status = 'FAILED', body = ? "
                     "WHERE request_id = ? AND owner = ? AND status = 'PROCESSING' AND attempts = ?",
                     (json.dumps(body, ensure_ascii = False), request_id, owner, row["attempts"]))

    return "done" if changed else "busy"

# body에는 화면에 돌려줄 내용(prediction, error 등)을 DB에 그대로 넣는다.
# 아직 PROCESSING인 내 영수증만 바꾼다. 그 사이 직접 입력됐거나 지워졌으면 아무것도 안 함 (오류도 없음)
def finish_request(owner, request_id, status, paid_at, body):
    row = read_row(owner, request_id)

    if row is None:
        return

    merged = {**json.loads(row["body"]), **body}

    change("UPDATE receipts SET status = ?, paid_at = ?, body = ? WHERE request_id = ? AND owner = ? AND status = 'PROCESSING'",
           (status, paid_at, json.dumps(merged, ensure_ascii = False), request_id, owner))

# 영수증 인식이 안되는걸 방지해서 직접 입력하기.
# 이미 있는 내역이면 덮어쓰고(사진, project_name은 그대로 남는다), 없으면 새로 만든다. 다른 owner의 request_id면 False
def save_manual(owner, request_id, project_name, paid_at, body):
    rows = run("SELECT * FROM receipts WHERE request_id = ?", (request_id,))

    if rows:
        if rows[0]["owner"] != owner:
            return False

        merged = {**json.loads(rows[0]["body"]), **body}
        change("UPDATE receipts SET status = 'SUCCEEDED', paid_at = ?, body = ? WHERE request_id = ? AND owner = ?",
               (paid_at, json.dumps(merged, ensure_ascii = False), request_id, owner))

        return True

    # attempts, started_at, masked는 NULL (직접 입력은 처리한 게 아니라서)
    try:
        run("INSERT INTO receipts VALUES (?, ?, ?, ?, 'SUCCEEDED', ?, NULL, NULL, ?, NULL, ?)",
            (request_id, owner, project_name, owner + "#" + project_name, paid_at, now(),
             json.dumps(body, ensure_ascii = False)))
    except sqlite3.IntegrityError:
        # 그 사이 다른 곳에서 먼저 만들었음
        return False

    return True

# 내역과 사진을 함께 지운다. 다른 owner의 것이면 False (아무것도 안 지움)
def delete_receipt(owner, request_id):
    item = get_receipt(owner, request_id)

    if item is None:
        return False

    run("DELETE FROM receipts WHERE request_id = ? AND owner = ?", (request_id, owner))

    if item.get("photo") and os.path.exists(photo_path(item["photo"])):
        os.remove(photo_path(item["photo"]))

    return True

# dictionary 형태로 반환해주는 함수. 칸이 없으면 None
def to_dict(row):
    return {"request_id": row["request_id"],
            "project_name": row["project_name"],
            "status": row["status"],
            "attempts": row["attempts"],
            "masked": None if row["masked"] is None else bool(row["masked"]),
            **json.loads(row["body"])}

# 영수증 정보 가져오는 함수. 없거나 다른 owner의 것이면 None
def get_receipt(owner, request_id):
    row = read_row(owner, request_id)

    return to_dict(row) if row else None

# 성공한 것만 결제 일시 순으로
def list_by_category(owner, project_name):
    rows = run("SELECT * FROM receipts WHERE project_key = ? AND status = 'SUCCEEDED' ORDER BY paid_at",
        (owner + "#" + project_name,))

    return [to_dict(row) for row in rows]
