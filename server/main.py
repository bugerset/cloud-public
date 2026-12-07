# 실행: .venv/bin/uvicorn main:app --app-dir server --reload
# http://localhost:8000
import hashlib
import json
import os
import re
import secrets
import time
import uuid

from fastapi import Depends, FastAPI, Header, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse

# 기존에는 브라우저 -> uvicorn -> FastAPI -> uvicorn -> 브라우저
# AWS는 API Gateway -> Mangum(통역사) -> FastAPI -> Mangum -> Gateway -> 브라우저
from mangum import Mangum

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# 프로젝트 루트의 .env에서 API 키를 읽는다
if os.path.exists(os.path.join(ROOT, ".env")):
    for line in open(os.path.join(ROOT, ".env"), encoding = "utf-8"):
        if "=" in line and not line.startswith("#"):
            key, value = line.strip().split("=", 1)
            os.environ.setdefault(key, value)

# [AWS Lambda] .env가 없으니 SSM(AWS의 비밀값 보관함)에서 키를 꺼냄
# (로컬에서는 돌지 않는다)
param = os.environ.get("CLAUDE_API_KEY_PARAM")

# AWS에서 돌고, 아직 API 열쇠가 없으면
if param and not os.environ.get("ANTHROPIC_API_KEY"):
    # boto3는 AWS를 부르는 라이브러리 (AWS 환경에서만 사용하니 여기서 import)
    import boto3

    # 암호화(SecureString)해서 넣어둔 키라 꺼낼 때 풀어달라고 함
    response = boto3.client("ssm").get_parameter(Name = param, WithDecryption = True)
    # 키로 설정함
    os.environ["ANTHROPIC_API_KEY"] = response["Parameter"]["Value"]

import extract
import store
import validate
from errors import ApiError
from schema import CategoryRequest, ManualRequest, ReceiptRequest, UploadRequest

app = FastAPI(title = "총무 지출 관리")

# 단체 코드 모양: 영문, 숫자, _, - 22자 (secrets.token_urlsafe(16)의 길이)
GROUP_CODE_PATTERN = re.compile(r"[A-Za-z0-9_-]{22}")

# 헤더 X-Group-Code -> owner (32자리 16진수). 경로 함수가 Depends로 받아 씀
# (코드 원문은 여기서 해시만 하고 버림. 로그나 store에는 owner만 넘어감)
def get_owner(x_group_code: str | None = Header(default=None)):
    # 없거나 모양이 틀리면 401 (예: "abc")
    if x_group_code is None or not GROUP_CODE_PATTERN.fullmatch(x_group_code):
        raise ApiError(401, "unauthorized", "단체 코드가 없거나 올바르지 않습니다")

    return hashlib.sha256(x_group_code.encode()).hexdigest()[:32]

# exception_handler는 fastapi 함수 ()에 있는 오류가 나면 이 함수가 받을게~
# ApiError가 호출되면 아래 함수로 JSON 반환을 해줌.
# ApiError는 errors.py에 클래스로 있음.
@app.exception_handler(ApiError)
def handle_api_error(request, e):
    return JSONResponse(status_code = e.status, content = {"error": {"error_type": e.error_type, "message": e.message}})

# 저 ()에는 값 검증을 했는데 이상한거 말하는거.
@app.exception_handler(RequestValidationError)
def handle_bad_request(request, e):
    return handle_api_error(request, ApiError(400, "invalid_input", "요청 형식이 맞지 않습니다"))

# 요청마다 로그 한 줄 {} -> JSON 문자열. (업체, 금액은 넣지 않는다)
# 시각은 한 번만 재서 timestamp와 _aws.Timestamp에 같이 씀
# attempts: 몇 번째 시도, masked: 사진을 가렸는지, usage: {"input_tokens", "output_tokens"} 또는 None(Claude 호출 전 실패)
def record(request_id, status, error_type, latency_ms, attempts, masked, usage):
    now_ms = time.time_ns() // 1_000_000
    # 예: 2026-11-20T03:12:45.123Z (UTC, 밀리초)
    timestamp = time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(now_ms // 1000)) + ".%03dZ" % (now_ms % 1000)
    succeeded = status == "SUCCEEDED"

    print(json.dumps({"timestamp": timestamp,
                      "request_id": request_id,
                      "status": status,
                      "model_version": extract.model_version(),
                      # 배포할 때 커밋 번호를 넣음. 없으면(로컬 실행) "local"
                      "code_version": os.environ.get("CODE_VERSION", "local"),
                      "error_type": error_type,
                      "latency_ms": latency_ms,
                      "attempts": attempts,
                      "masked": masked,
                      "input_tokens": usage["input_tokens"] if usage else None,
                      "output_tokens": usage["output_tokens"] if usage else None,
                      "service": "receipts",
                      "success_count": 1 if succeeded else 0,
                      "error_count": 0 if succeeded else 1,
                      # CloudWatch가 이 칸을 보고 같은 줄의 숫자(success_count 등)를 지표로 뽑음
                      "_aws": {"Timestamp": now_ms,
                               "CloudWatchMetrics": [{"Namespace": "Chongmu",
                                                      "Dimensions": [["service"]],
                                                      "Metrics": [{"Name": "success_count", "Unit": "Count"},
                                                                  {"Name": "error_count", "Unit": "Count"},
                                                                  {"Name": "latency_ms", "Unit": "Milliseconds"}]}]}}))

# GET : 가져와라, POST : 거기에 올린다
# 아래 주소로 GET 요청이 오면 아래 함수 실행하겠음
@app.get("/")
def index():
    # 웹 페이지를 띄우겠다는 소리
    return FileResponse(os.path.join(ROOT, "web", "index.html"))

# 새 단체 코드 발급 (헤더 없이 부름). 서버는 코드를 저장하지 않는다
# 예: {"code": "k3J9x_Qm2VbL0aTzYw4R7g"}
@app.post("/groups")
def create_group():
    return {"code": secrets.token_urlsafe(16)}

# 사업명들 리스트 가져와 (JSON으로 받아옴)
@app.get("/categories")
def list_categories(owner = Depends(get_owner)):
    return {"categories": store.list_categories(owner)}

# 사업명 추가할게요 (JSON으로 넣어줌)
@app.post("/categories")
def add_category(req: CategoryRequest, owner = Depends(get_owner)):
    store.add_category(owner, req.name.strip())

    return {"categories": store.list_categories(owner)}

# 사업명 지울게요. 안에 있는 영수증도 같이 지움 (되묻는 건 화면이 함)
# (:path는 이름에 "/"가 있어도 통째로 받으려고. 예: MT/엠티)
@app.delete("/categories/{name:path}")
def delete_category(name: str, owner = Depends(get_owner)):
    # 성공한 영수증부터 하나씩 지움 (delete_receipt가 사진까지 같이 지워줌)
    for item in store.list_by_category(owner, name):
        store.delete_receipt(owner, item["request_id"])

    # 마지막에 하나씩 삭제함
    store.delete_category(owner, name)

    return {"categories": store.list_categories(owner)}

# [사진 올리기]
# 1단계: 올릴 주소를 내준다. AWS에서는 S3의 임시 주소가 된다.
# (req 올리는데, UploadRequest 형식으로. JSON 반환)
# (owner는 안 쓰지만 헤더 검사는 해야 해서 dependencies로만 걸어둠)
@app.post("/uploads", dependencies = [Depends(get_owner)])
def create_upload(req: UploadRequest):
    # uuid.uuid4().hex는 32자리 16진수(hexa) 문자열. (PK)
    request_id = uuid.uuid4().hex

    # 이름은 이 32자리(16진수).jpg/png로 저장
    name = request_id + (".png" if req.content_type == "image/png" else ".jpg")

    # input_s3_uri에 PHOTO_PREFIX 붙혀서, 나중에 주소 엉뚱한거 아닌지 검토함.
    # upload_url = {"url", "fields"}. AWS는 fields를 담아 POST, 로컬은 fields가 비어 있고 PUT
    return {"request_id": request_id, "upload_url": store.upload_url(name, req.content_type),
            "input_s3_uri": store.PHOTO_PREFIX + name}

# 2단계: 화면이 그 주소로 사진을 보낸다 (안에서 await를 써야 해서 async 붙임)
@app.put("/files/{name}")
async def put_photo(name: str, request: Request):
    # await로 본문 바이트를 다 읽어올때까지..
    store.save_photo(name, await request.body())

    return {}

# 사진 불러오기
@app.get("/files/{name}")
def get_photo(name: str):
    path = store.photo_path(name)

    if not os.path.exists(path):
        raise ApiError(404, "not_found", "사진을 찾을 수 없습니다")

    return FileResponse(path)

# [영수증 읽기]
# 3단계: 사진 읽기 -> Claude -> 검증 -> 저장 -> 응답
@app.post("/receipts")
def create_receipt(req: ReceiptRequest, owner = Depends(get_owner)):
    started = time.time()                            # 걸린 시간 측정하려고
    request_id = req.request_id                      # pk
    project_name = req.options.project_name.strip()  # 사업명

    # 업로드 주소가 내가 설정한게 아니면
    if not req.input_s3_uri.startswith(store.PHOTO_PREFIX):
        raise ApiError(400, "invalid_input", "input_s3_uri가 이 서비스의 업로드 주소가 아닙니다")

    # 앞의 PHOTO_PREFIX 떼고 파일 이름만 가져옴
    photo = req.input_s3_uri[len(store.PHOTO_PREFIX):]
    # 그냥 파일 이름이 정해진 모양인지 검사만 하려고
    store.photo_path(photo)

    # 사진 이름은 "request_id.확장자"여야 함 (남의 사진 주소를 내 번호로 보내는 것 막음. 예: abc.jpg는 request_id가 abc일 때만)
    if os.path.splitext(photo)[0] != request_id:
        raise ApiError(400, "invalid_input", "사진 이름이 요청 번호와 다릅니다")

    # 작업 시작하자..
    # (같은 request_id가 다시 오면 저장된 결과를 그대로 돌려줌. 단, upstream_error 등으로 실패한 건은 store가 다시 처리하게 함)
    result = store.start_request(owner, request_id, project_name, photo, req.options.masked)

    # 같은 번호가 지금 처리 중 (동시에 두 번 와도 Claude를 두 번 부르지 않음)
    if result == "busy":
        raise ApiError(409, "in_progress", "이 영수증은 처리 중입니다")

    # 이미 끝난 건 저장된 결과 그대로
    if result == "done":
        return store.get_receipt(owner, request_id)

    # 이번이 몇 번째 시도인지 (실패 뒤 다시 보내면 2)
    attempts = store.get_receipt(owner, request_id)["attempts"]

    # 일단 사업명 추가하고
    store.add_category(owner, project_name)

    # Claude 토큰 수. 호출 전에 실패하면 None으로 남음
    usage = None

    try:
        # img, type(문자열로) 가져오기
        image, media_type = store.read_image(photo)

        # Receipt 객체로 LLM 응답 받아와봐
        receipt, usage = extract.extract(image, media_type)

        # AI로 검사하는게 아니라 코드로 값을 검사해봄
        needs_review = validate.check(receipt)

    # 만약 try에서 오류가 발생했으면?
    except Exception as e:
        # 그 에러가 ApiError가 아니면 (예상 못한 오류) -> 500 ApiError로 바꿔줌
        if not isinstance(e, ApiError):
            e = ApiError(500, "internal_error", "처리 중 오류가 발생했습니다")

        latency_ms = int((time.time() - started) * 1000)
        body = {"prediction": None,
                "model_version": extract.model_version(),
                "latency_ms": latency_ms,
                "error": {"error_type": e.error_type, "message": e.message}}

        # 어떻게 나왔는지 DB에 기록 (이건 실패한거임)
        store.finish_request(owner, request_id, "FAILED", None, body)

        # 로그 찍고
        record(request_id, "FAILED", e.error_type, latency_ms, attempts, req.options.masked, usage)

        # JSON이 어떤 오류를 찍었는지 반환함.
        return JSONResponse(status_code = e.status, content = {"request_id": request_id, **body})

    # 잘 되었으면,
    # 얼마나 걸렸는지랑, 필요한 정보들 실어서 전달
    latency_ms = int((time.time() - started) * 1000)
    body = {"prediction": {"store_name": receipt.store_name,
                           "paid_at": receipt.paid_at,
                           "total": receipt.total,
                           "items": [item.model_dump() for item in receipt.items],
                           "needs_review": needs_review},
            "model_version": extract.model_version(),
            "latency_ms": latency_ms,
            "error": None}

    store.finish_request(owner, request_id, "SUCCEEDED", receipt.paid_at, body)
    record(request_id, "SUCCEEDED", None, latency_ms, attempts, req.options.masked, usage)

    return {"request_id": request_id, **body}


# [직접 입력/수정]
# 인식에 실패한 영수증을 손으로 넣거나, 잘못 읽은 내역을 고친다. Claude를 부르지 않는다.
@app.post("/receipts/manual")
def save_manual(req: ManualRequest, owner = Depends(get_owner)):
    # 결제 형식이 안맞으면
    if validate.parse_paid_at(req.paid_at) is None:
        raise ApiError(400, "invalid_input", "결제 일시 형식이 맞지 않습니다")

    request_id = req.request_id or uuid.uuid4().hex
    project_name = req.project_name.strip()

    # 사람이 확인한 내용이므로 needs_review는 False로 설정함
    body = {"prediction": {"store_name": req.store_name.strip(),
                           "paid_at": req.paid_at,
                           "total": req.total,
                           "items": [item.model_dump() for item in req.items],
                           "needs_review": False},
            "model_version": "manual",
            "latency_ms": None,
            "error": None}

    # 다른 단체의 request_id면 아무것도 안 쓰고 404
    if not store.save_manual(owner, request_id, project_name, req.paid_at, body):
        raise ApiError(404, "not_found", "해당 요청을 찾을 수 없습니다")

    store.add_category(owner, project_name)

    return store.get_receipt(owner, request_id)

# [조회, 삭제]
# 사업명 누르면 -> 결제 일시 순으로 정보 가져옴
@app.get("/receipts")
def list_receipts(project_name: str, owner = Depends(get_owner)):
    return {"project_name": project_name, "receipts": store.list_by_category(owner, project_name)}

# 영수증 정보 가져오기
def find(owner, request_id):
    item = store.get_receipt(owner, request_id)

    if item is None:
        raise ApiError(404, "not_found", "해당 요청을 찾을 수 없습니다")

    return item

# 어떤 특정 영수증 정보를 가져오려면 -> find 함수 사용해라
@app.get("/receipts/{request_id}")
def get_receipt(request_id: str, owner = Depends(get_owner)):
    return find(owner, request_id)

# 원본과 비교 창이 쓰는 사진 주소. (AWS에서는 S3의 5분짜리 조회 주소가 된다)
@app.get("/receipts/{request_id}/image")
def get_receipt_image(request_id: str, owner = Depends(get_owner)):

    # 그 정보에서 사진만 가져오기
    photo = find(owner, request_id).get("photo")

    # 사진 못찾겠으면 404
    if photo is None:
        raise ApiError(404, "not_found", "원본 사진이 없습니다")

    # 주소 발급해줌
    return {"url": store.image_url(photo)}

# 영수증 제거하기
@app.delete("/receipts/{request_id}")
def delete_receipt(request_id: str, owner = Depends(get_owner)):
    if not store.delete_receipt(owner, request_id):
        raise ApiError(404, "not_found", "해당 요청을 찾을 수 없습니다")

    return {}

# [Lambda 연결]
# Lambda가 부르는 함수. event(dict) -> FastAPI 요청 -> 응답 -> dict로 번역해줌
# 켜지면(cold start) main을 다 훑고, 그 뒤로는 이것만 불러서 빠르게동작함.
handler = Mangum(app)