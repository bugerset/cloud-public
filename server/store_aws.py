# store.py의 AWS 버전. 사진은 S3, 지출 내역과 카테고리는 DynamoDB에 저장한다.
# 함수 이름·입력·출력·오류는 store.py(로컬 SQLite)와 똑같다. 계약은 docs/store_인터페이스.md
# Lambda에서는 lambda_entry.py가 이 파일을 "store" 자리에 끼워 넣는다. 로컬 실행과 테스트는 store.py를 그대로 쓴다.
#
# 환경 변수 (infra/template.yaml이 넣어 줌): BUCKET_NAME, TABLE_NAME, CATEGORY_TABLE_NAME
import json
import os
import re
import time
from datetime import datetime, timezone

import boto3
from boto3.dynamodb.conditions import Attr, Key
from botocore.config import Config
from botocore.exceptions import ClientError

import transition
from errors import ApiError

BUCKET_NAME = os.environ["BUCKET_NAME"]
TABLE_NAME = os.environ["TABLE_NAME"]
CATEGORY_TABLE_NAME = os.environ["CATEGORY_TABLE_NAME"]
REGION = os.environ.get("AWS_REGION") or os.environ.get("AWS_DEFAULT_REGION") or "ap-northeast-2"

MAX_BYTES = 5 * 1024 * 1024
# 요청의 input_s3_uri가 이 서비스의 업로드 주소인지 main.py가 볼 때 쓰는 앞부분
PHOTO_PREFIX = f"s3://{BUCKET_NAME}/receipts/"
# 서명된 주소의 유효 시간(초)
URL_SECONDS = 300

# 서울 리전 주소(bucket.s3.ap-northeast-2.amazonaws.com)로 서명한다.
# 전역 주소로 서명하면 만든 지 얼마 안 된 버킷에서 다른 주소로 넘겨져(307) 브라우저 업로드가 CORS로 실패할 수 있다
s3 = boto3.client("s3", region_name = REGION,
                  config = Config(signature_version = "s3v4", s3 = {"addressing_style": "virtual"}))
dynamodb = boto3.resource("dynamodb", region_name = REGION)
receipts = dynamodb.Table(TABLE_NAME)
categories = dynamodb.Table(CATEGORY_TABLE_NAME)

# owner, status는 DynamoDB 예약어라 식 안에서는 #o, #s로 쓴다
NAMES = {"#o": "owner", "#s": "status"}

# 현재 시간 (ISO 문자열). created_at에 씀
def now():
    return datetime.now(timezone.utc).isoformat(timespec = "seconds")

# 지금 시각 (epoch 초, int). 시험이 이 함수를 바꿔서 시간을 흘린다
def epoch():
    return int(time.time())

# 조건부 쓰기의 조건이 깨졌는지 (그 사이 다른 요청이 바꿨다는 뜻)
def condition_failed(e):
    return e.response["Error"]["Code"] == "ConditionalCheckFailedException"

# DynamoDB는 숫자를 Decimal로 돌려준다. 칸이 없으면 None
def to_int(value):
    return None if value is None else int(value)

# [카테고리] - 사업명(대동제, MT). owner마다 따로
# 있으면 그대로 두고, 없으면 만든 시각과 함께 추가
def add_category(owner, name):
    try:
        categories.put_item(Item = {"owner": owner, "name": name, "created_at": now()},
                            ConditionExpression = "attribute_not_exists(#o)",
                            ExpressionAttributeNames = {"#o": "owner"})
    except ClientError as e:
        if not condition_failed(e):
            raise

# 만든 순서대로. DynamoDB는 name 순으로 주니 받은 뒤 다시 정렬한다
def list_categories(owner):
    items = query_all(categories, KeyConditionExpression = Key("owner").eq(owner))
    items.sort(key = lambda item: (item["created_at"], item["name"]))

    return [item["name"] for item in items]

# 카테고리 한 줄만 지우기 (안의 영수증은 main.py가 먼저 지움)
def delete_category(owner, name):
    categories.delete_item(Key = {"owner": owner, "name": name})

# Query는 한 번에 1MB까지만 준다. LastEvaluatedKey가 없을 때까지 이어 읽는다
def query_all(table, **kwargs):
    items = []

    while True:
        response = table.query(**kwargs)
        items += response["Items"]

        if "LastEvaluatedKey" not in response:
            return items

        kwargs["ExclusiveStartKey"] = response["LastEvaluatedKey"]

# [사진]
# 정해진 모양의 파일 이름만 받는다. 그 이름의 S3 키를 돌려준다
def photo_path(name):
    if not re.fullmatch(r"[0-9a-f]{32}\.(jpg|png)", name):
        raise ApiError(400, "invalid_input", "사진 주소가 올바르지 않습니다")

    return "receipts/" + name

# AWS에서는 브라우저가 S3에 바로 올려서 서버가 사진을 받지 않는다
def save_photo(name, data):
    raise ApiError(404, "not_found", "사진은 upload_url로 S3에 바로 올립니다")

# S3에서 사진을 읽어 JPEG/PNG인지 확인
def read_image(name):
    try:
        response = s3.get_object(Bucket = BUCKET_NAME, Key = photo_path(name))
    except ClientError as e:
        if e.response["Error"]["Code"] in ("NoSuchKey", "404"):
            raise ApiError(400, "invalid_input", "올린 사진을 찾을 수 없습니다")

        raise

    # 서명된 POST가 5MB를 막지만, 한 번 더 본다 (받기 전에 크기부터)
    if response["ContentLength"] > MAX_BYTES:
        response["Body"].close()  # 안 읽은 연결을 돌려준다
        raise ApiError(400, "invalid_input", "사진이 5MB를 넘습니다")

    image = response["Body"].read()

    # 확장자가 아니라 앞부분 바이트로 형식을 확인한다
    if image.startswith(b"\xff\xd8\xff"):
        return image, "image/jpeg"

    if image.startswith(b"\x89PNG\r\n\x1a\n"):
        return image, "image/png"

    raise ApiError(400, "invalid_input", "JPEG 또는 PNG 사진만 올릴 수 있습니다")

# 사진을 올릴 곳: 서명된 POST. 키 하나, 형식 하나, 1B~5MB, 5분. 조건이 어긋나면 S3가 저장하지 않는다
# -> {"url": "https://버킷.s3.ap-northeast-2.amazonaws.com/", "fields": {"key": ..., "Content-Type": ..., 서명들}}
def upload_url(name, content_type):
    post = s3.generate_presigned_post(Bucket = BUCKET_NAME,
                                      Key = "receipts/" + name,
                                      Fields = {"Content-Type": content_type},
                                      Conditions = [{"Content-Type": content_type},
                                                    ["content-length-range", 1, MAX_BYTES]],
                                      ExpiresIn = URL_SECONDS)

    return {"url": post["url"], "fields": post["fields"]}

# 사진을 볼 주소: 5분짜리 S3 GET 주소 (원본 비교 창)
def image_url(name):
    return s3.generate_presigned_url("get_object",
                                     Params = {"Bucket": BUCKET_NAME, "Key": "receipts/" + name},
                                     ExpiresIn = URL_SECONDS)

# [지출 내역]
# 항목 하나를 강한 일관성으로 읽는다 (처리 직후 다시 오는 요청이 옛 값을 읽지 않게)
def read_item(request_id):
    return receipts.get_item(Key = {"request_id": request_id}, ConsistentRead = True).get("Item")

# 항목 -> transition.decide가 보는 모양
def to_state(item):
    error = json.loads(item["body"]).get("error")

    return {"status": item["status"],
            "attempts": to_int(item.get("attempts")),
            "started_at": to_int(item.get("started_at")),
            "error_type": error["error_type"] if error else None}

# 영수증 처리를 시작해도 되는지 정한다. -> "started" / "done" / "busy"
# 다음에 할 일은 transition.decide가 정하고, 여기서는 그대로 조건부로 쓴다 (조건이 깨지면 그 사이 남이 바꾼 것이니 "busy")
# 다른 owner가 쓰는 request_id면 404
def start_request(owner, request_id, project_name, photo, masked):
    t = epoch()
    item = read_item(request_id)

    if item is not None and item["owner"] != owner:
        raise ApiError(404, "not_found", "해당 요청을 찾을 수 없습니다")

    action = transition.decide(to_state(item) if item else None, t)

    if action == "done" or action == "busy":
        return action

    try:
        if action == "insert":
            new = {"request_id": request_id,
                   "owner": owner,
                   "project_name": project_name,
                   "project_key": owner + "#" + project_name,
                   "status": "PROCESSING",
                   "attempts": 1,
                   "started_at": t,
                   "created_at": now(),
                   "body": json.dumps({"photo": photo}, ensure_ascii = False)}

            # None이면 칸을 아예 쓰지 않는다 (직접 입력과 구분)
            if masked is not None:
                new["masked"] = bool(masked)

            receipts.put_item(Item = new, ConditionExpression = "attribute_not_exists(request_id)")

            return "started"

        attempts = to_int(item["attempts"])

        if action == "restart":
            # project_name, photo, masked는 처음 값 그대로. 지난 결과(prediction, error)만 비운다
            body = {**json.loads(item["body"]), "prediction": None, "error": None}
            receipts.update_item(Key = {"request_id": request_id},
                                 UpdateExpression = "SET #s = :processing, attempts = :next, started_at = :now, body = :body",
                                 ConditionExpression = "#o = :o AND #s = :cur AND attempts = :n",
                                 ExpressionAttributeNames = NAMES,
                                 ExpressionAttributeValues = {":processing": "PROCESSING",
                                                              ":next": attempts + 1,
                                                              ":now": t,
                                                              ":body": json.dumps(body, ensure_ascii = False),
                                                              ":o": owner,
                                                              ":cur": item["status"],
                                                              ":n": attempts})

            return "started"

        # give_up: 3번째까지 멈췄으면 FAILED로 바꿔 끝낸다
        body = {**json.loads(item["body"]), "prediction": None,
                "error": {"error_type": "internal_error", "message": "처리 중 오류가 발생했습니다"}}
        receipts.update_item(Key = {"request_id": request_id},
                             UpdateExpression = "SET #s = :failed, body = :body",
                             ConditionExpression = "#o = :o AND #s = :processing AND attempts = :n",
                             ExpressionAttributeNames = NAMES,
                             ExpressionAttributeValues = {":failed": "FAILED",
                                                          ":body": json.dumps(body, ensure_ascii = False),
                                                          ":o": owner,
                                                          ":processing": "PROCESSING",
                                                          ":n": attempts})

        return "done"

    except ClientError as e:
        if condition_failed(e):
            return "busy"

        raise

# 아직 PROCESSING인 내 영수증만 결과로 바꾼다. body는 기존 body에 합친다(photo가 남게).
# 그 사이 직접 입력됐거나 지워졌으면 아무것도 안 함 (오류도 없음)
def finish_request(owner, request_id, status, paid_at, body):
    item = read_item(request_id)

    if item is None or item["owner"] != owner:
        return

    merged = {**json.loads(item["body"]), **body}
    values = {":status": status,
              ":body": json.dumps(merged, ensure_ascii = False),
              ":o": owner,
              ":processing": "PROCESSING"}

    # paid_at이 없으면 칸을 지운다 (null을 넣으면 인덱스 키 형식 오류로 거절됨)
    if paid_at is None:
        update = "SET #s = :status, body = :body REMOVE paid_at"
    else:
        update = "SET #s = :status, body = :body, paid_at = :paid_at"
        values[":paid_at"] = paid_at

    try:
        receipts.update_item(Key = {"request_id": request_id},
                             UpdateExpression = update,
                             ConditionExpression = "attribute_exists(request_id) AND #o = :o AND #s = :processing",
                             ExpressionAttributeNames = NAMES,
                             ExpressionAttributeValues = values)
    except ClientError as e:
        if not condition_failed(e):
            raise

# 직접 입력하거나 고친 내역. 이미 있으면 덮어쓰고(project_name, 사진, attempts, masked는 그대로), 없으면 새로 만든다.
# 다른 owner의 request_id면 False
def save_manual(owner, request_id, project_name, paid_at, body):
    item = read_item(request_id)

    try:
        if item is not None:
            if item["owner"] != owner:
                return False

            merged = {**json.loads(item["body"]), **body}
            values = {":succeeded": "SUCCEEDED",
                      ":body": json.dumps(merged, ensure_ascii = False),
                      ":o": owner}

            if paid_at is None:
                update = "SET #s = :succeeded, body = :body REMOVE paid_at"
            else:
                update = "SET #s = :succeeded, body = :body, paid_at = :paid_at"
                values[":paid_at"] = paid_at

            receipts.update_item(Key = {"request_id": request_id},
                                 UpdateExpression = update,
                                 ConditionExpression = "attribute_exists(request_id) AND #o = :o",
                                 ExpressionAttributeNames = NAMES,
                                 ExpressionAttributeValues = values)

            return True

        # attempts, started_at, masked 칸 없음 (직접 입력은 처리한 게 아니라서)
        new = {"request_id": request_id,
               "owner": owner,
               "project_name": project_name,
               "project_key": owner + "#" + project_name,
               "status": "SUCCEEDED",
               "created_at": now(),
               "body": json.dumps(body, ensure_ascii = False)}

        if paid_at is not None:
            new["paid_at"] = paid_at

        receipts.put_item(Item = new, ConditionExpression = "attribute_not_exists(request_id)")

        return True

    except ClientError as e:
        if condition_failed(e):
            return False

        raise

# 내역과 사진을 함께 지운다. 다른 owner의 것이면 False (아무것도 안 지움)
def delete_receipt(owner, request_id):
    item = read_item(request_id)

    if item is None or item["owner"] != owner:
        return False

    try:
        response = receipts.delete_item(Key = {"request_id": request_id},
                                        ConditionExpression = "attribute_exists(request_id) AND #o = :o",
                                        ExpressionAttributeNames = {"#o": "owner"},
                                        ExpressionAttributeValues = {":o": owner},
                                        ReturnValues = "ALL_OLD")
    except ClientError as e:
        if condition_failed(e):
            return False

        raise

    # 지운 항목의 body에 적힌 사진 이름으로 S3 사진도 지운다
    photo = json.loads(response["Attributes"]["body"]).get("photo")

    if photo:
        s3.delete_object(Bucket = BUCKET_NAME, Key = photo_path(photo))

    return True

# 응답 모양. owner, started_at, created_at, project_key는 넣지 않는다. 칸이 없으면 None
def to_dict(item):
    masked = item.get("masked")

    return {"request_id": item["request_id"],
            "project_name": item["project_name"],
            "status": item["status"],
            "attempts": to_int(item.get("attempts")),
            "masked": None if masked is None else bool(masked),
            **json.loads(item["body"])}

# 영수증 정보. 없거나 다른 owner의 것이면 None
def get_receipt(owner, request_id):
    item = read_item(request_id)

    if item is None or item["owner"] != owner:
        return None

    return to_dict(item)

# 성공한 것만 결제 일시 순으로. 보조 인덱스 by_project(project_key + paid_at)로 읽는다 (Scan 안 씀)
def list_by_category(owner, project_name):
    items = query_all(receipts,
                      IndexName = "by_project",
                      KeyConditionExpression = Key("project_key").eq(owner + "#" + project_name),
                      FilterExpression = Attr("status").eq("SUCCEEDED"),
                      ScanIndexForward = True)

    return [to_dict(item) for item in items]
