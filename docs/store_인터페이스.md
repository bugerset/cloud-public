# store.py를 AWS로 바꿀 때 (이영서 → 조윤주)

`main.py`는 저장이 필요하면 `store.함수()`만 부른다. 그래서 `server/store.py`의 **함수 이름·입력·출력·오류는 그대로 두고 속만** SQLite → DynamoDB, 파일 → S3로 바꾸면 된다. 이 문서만 보고 쓸 수 있게 계약을 모두 적었다. 로컬 구현은 `server/store.py`, 같은 계약을 dict로 만든 시험용 가짜는 `tests/fake_store.py`, 예전 S3·DynamoDB 코드는 `git show 256c367:app/store.py`.

**끝나면 `tests/test_store_contract.py`를 DynamoDB 버전에도 돌려 본다.** 같은 시험을 가짜와 로컬 `store.py`에 돌리고 있어서, 통과하면 계약대로 동작하는 것이다.

## 1. 환경 변수

| 이름 | 누가 읽나 | 값 |
|---|---|---|
| `BUCKET_NAME` | `store.py` (AWS) | 사진 버킷 이름 |
| `TABLE_NAME` | `store.py` (AWS) | 지출 내역 테이블(`Receipts`) 이름 |
| `CATEGORY_TABLE_NAME` | `store.py` (AWS) | 카테고리 테이블(`Categories`) 이름. 이름은 정하기 나름이고 아직 정해진 값이 없다 |
| `STORE_DATA_DIR` | `store.py` (로컬) | 사진과 DB 파일을 둘 폴더. 없으면 프로젝트의 `data/`. 시험이 임시 폴더로 바꿔서 쓴다. AWS 버전은 읽지 않는다 |
| `CLAUDE_API_KEY_PARAM` | `main.py` | SSM 파라미터 이름 (예: `/chongmu/anthropic-api-key`) |

## 2. owner

- 단체 코드로 만든 문자열이다. `sha256(단체 코드)`의 앞 32자리(16진수). `main.py`가 만들어서 넘기고, **store는 모양을 검사하지 않는다.** (`main.py`는 요청 헤더 `X-Group-Code`에서 만든다. 헤더가 없거나 모양이 틀리면 store까지 오지 않고 401)
- **영수증과 카테고리는 owner가 같은 것만 보이고 바뀐다.** 다른 owner의 `request_id`를 넘기면 아래 표의 "다른 owner일 때"대로 한다. 존재 여부를 알려 주지 않으려고 "없음"과 똑같이 보이게 한다.
- 사진 함수(`photo_path`, `save_photo`, `read_image`, `upload_url`, `image_url`)는 owner를 받지 않는다. `main.py`가 영수증 owner를 확인한 뒤에 사진 이름을 쓴다.

## 3. 함수

`ApiError(status, error_type, message)`는 `server/errors.py`의 것을 그대로 쓴다.

| 함수 | 돌려주는 값 | 다른 owner일 때 | 하는 일 |
|---|---|---|---|
| `add_category(owner, name)` | `None` | (owner별로 따로 있음) | 있으면 그대로 두고, 없으면 만든 시각과 함께 추가 |
| `list_categories(owner)` | `list[str]` | (owner별로 따로 있음) | 만든 순서 `(created_at, name)`으로 정렬한 이름들 |
| `delete_category(owner, name)` | `None` | (owner별로 따로 있음) | 카테고리 한 줄만 지움. 안의 영수증은 `main.py`가 먼저 지움 |
| `photo_path(name)` | 경로 또는 S3 키 `receipts/{name}` | 해당 없음 | 이름이 `[0-9a-f]{32}\.(jpg\|png)`가 아니면 `ApiError(400, "invalid_input", ...)` |
| `save_photo(name, data)` | `None` | 해당 없음 | **로컬만.** AWS에서는 필요 없음(4장) |
| `read_image(name)` | `(bytes, media_type)` | 해당 없음 | 사진을 읽어 JPEG/PNG인지 앞부분 바이트로 확인. 5MB 넘거나 없거나 다른 형식이면 `ApiError(400, "invalid_input", ...)` |
| `upload_url(name, content_type)` | `{"url": str, "fields": dict}` | 해당 없음 | 사진을 올릴 곳. 로컬은 `{"url": "files/{name}", "fields": {}}`. AWS는 4장 |
| `image_url(name)` | `str` | 해당 없음 | 사진을 볼 주소. 로컬은 `"files/{name}"`. AWS는 5분짜리 S3 GET 주소 |
| `start_request(owner, request_id, project_name, photo, masked)` | `"started"` / `"done"` / `"busy"` | `ApiError(404, "not_found", ...)` | 처리를 시작해도 되는지 정한다. 5장 |
| `finish_request(owner, request_id, status, paid_at, body)` | `None` | 아무것도 안 씀 (오류 없음) | 아직 `PROCESSING`인 내 영수증의 `status`, `paid_at`을 바꾸고 `body`를 기존 body에 합침(`{**old, **body}`). `attempts`, `started_at`, `masked`, `photo`는 안 건드림. `PROCESSING`이 아니거나(직접 입력된 뒤, 지워진 뒤) 없으면 **아무것도 안 쓰고 오류도 없음** |
| `save_manual(owner, request_id, project_name, paid_at, body)` | `bool` | `False` (아무것도 안 씀) | 없으면 `SUCCEEDED`로 새로 만든다(`attempts`, `started_at`, `masked` 칸 없음) → `True`. 같은 owner 것이면 덮어쓴다(`status`=`SUCCEEDED`, `paid_at`, body 합침) → `True`. 덮어써도 **`project_name`, `project_key`, 사진, `attempts`, `masked`는 그대로** |
| `get_receipt(owner, request_id)` | `dict` 또는 `None` | `None` | 모양은 아래 |
| `delete_receipt(owner, request_id)` | `bool` | `False` (아무것도 안 지움) | 내역과 사진을 함께 지움. 지웠으면 `True` |
| `list_by_category(owner, project_name)` | `list[dict]` | 안 보임(빈 리스트) | `SUCCEEDED`만 `paid_at` 순. `dict` 모양은 `get_receipt`와 같음 |

`get_receipt`와 `list_by_category`가 돌려주는 `dict`:

```python
{"request_id": ..., "project_name": ..., "status": ..., "attempts": int | None,
 "masked": bool | None, **body}
```

- 칸이 없으면 `None`이다. `owner`, `started_at`, `created_at`, `project_key`는 넣지 않는다.
- `body`의 `photo`(사진 파일 이름), `prediction`, `error` 등이 `**body`로 풀려서 같은 단계에 나온다.
- `masked`는 `start_request`가 `None`을 받았거나 직접 입력으로 만든 건이면 `None`이다. `None`이면 DynamoDB에서는 칸을 쓰지 않는다.

`start_request`와 시험이 쓰는 "지금 시각"은 `store.epoch()`(epoch 초, `int`)다. 시험이 이 함수를 바꿔서 시간을 흘리므로, AWS 버전도 `time.time()`을 직접 부르지 말고 모듈 수준 `epoch()`를 정의해 쓴다.

## 4. 사진: 서버를 거치지 않고 S3로 바로 올린다

로컬에서는 브라우저가 서버로 사진을 보내고 `save_photo`가 파일로 저장한다. AWS에서는 브라우저가 S3에 직접 올린다(Lambda 요청 크기 제한 때문).

- `save_photo`: **필요 없음**
- `upload_url(name, content_type)`: `generate_presigned_post`로 만든다. 키는 `receipts/{name}`, `Content-Type`을 `content_type`으로 고정, 크기 1B~5MB(`content-length-range`), 유효 300초. 돌려주는 값은 `{"url": 응답의 url, "fields": 응답의 fields}`
- `image_url(name)`: 5분짜리 S3 `GET` 주소를 돌려준다. 원본 비교 창이 쓴다
- `photo_path(name)`: 파일 이름 모양 검사만 남기고 S3 키 `receipts/{name}`을 돌려준다
- `read_image`의 5MB 검사는 그대로 둔다. S3 직접 업로드는 `save_photo`를 거치지 않아서 여기서 걸러야 한다
- **`PHOTO_PREFIX`**: `main.py`가 `store.PHOTO_PREFIX`를 읽어서 요청의 `input_s3_uri`가 이 서비스 주소인지 확인하고, 업로드 응답의 `input_s3_uri`를 `PHOTO_PREFIX + name`으로 만든다. 로컬은 `"local://photos/"`, AWS는 `f"s3://{BUCKET_NAME}/receipts/"`

## 5. 상태 전이

store 구현이 셋(로컬 SQLite, 시험용 가짜, DynamoDB)이라 규칙을 세 번 쓰지 않게, **"다음에 할 일"은 `server/transition.py`의 `decide(item, now)`가 정한다.** 순수 함수라 AWS에서도 그대로 `import transition`해서 쓴다. store는 항목을 읽고 → `decide` → 결과대로 **조건부로** 쓴다.

- `item`: 없으면 `None`, 있으면 `{"status", "attempts", "started_at", "error_type"}` (`error_type`은 `FAILED`일 때 `body["error"]["error_type"]`, 아니면 `None`)
- `now`, `started_at`, `attempts`는 모두 `int` (epoch 초)
- 상수: `MAX_ATTEMPTS = 3`, `STALE_SECONDS = 60`, `RETRYABLE = {"upstream_error", "internal_error"}`

`start_request`는 먼저 항목을 **강한 일관성으로 읽는다**(`ConsistentRead=True`). 항목이 있는데 owner가 다르면 `ApiError(404, "not_found", ...)`. 그 뒤:

| 항목 | decide | store가 하는 일 | 돌려줌 |
|---|---|---|---|
| 없음 | `insert` | 새로 넣음: `PROCESSING`, `attempts` 1, `started_at` now | `started` (조건 실패 → `busy`) |
| `SUCCEEDED` | `done` | 없음 | `done` |
| `FAILED`, 에러가 `RETRYABLE`, `attempts` < 3 | `restart` | `PROCESSING`, `attempts`+1, `started_at` now, body의 `prediction`·`error`를 `None`으로 | `started` (조건 실패 → `busy`) |
| `FAILED`, 그 밖 (`not_a_receipt`, `low_confidence`, `invalid_input`, 3번 실패) | `done` | 없음 | `done` |
| `PROCESSING`, `now - started_at` < 60 | `busy` | 없음 | `busy` |
| `PROCESSING`, 60초 이상, `attempts` < 3 | `restart` | 위와 같음 | `started` (조건 실패 → `busy`) |
| `PROCESSING`, 60초 이상, `attempts` ≥ 3 | `give_up` | `FAILED`로 바꾸고 body에 `{"prediction": None, "error": {"error_type": "internal_error", "message": "처리 중 오류가 발생했습니다"}}`를 합침 | `done` (조건 실패 → `busy`) |

`restart`·`give_up`에서 `project_name`, `photo`, `masked`는 **처음 값 그대로**다(안 건드린다). 같은 `request_id`로 다른 값을 보내도 무시한다.

### 각 쓰기의 DynamoDB 조건

조건이 깨지면(`ConditionalCheckFailedException`) 그 사이 다른 요청이 바꾼 것이다. 다시 읽지 않고 아래 표대로 처리한다. `status`는 예약어라 `ExpressionAttributeNames`(`#s`)를 써야 한다.

| 쓰기 | 호출 | `ConditionExpression` | 조건 실패하면 |
|---|---|---|---|
| `start_request` insert | `PutItem` (`attempts` 1, `started_at` now, `created_at`, `project_key`, `masked`는 `None`이 아닐 때만) | `attribute_not_exists(request_id)` | `"busy"` |
| `start_request` restart | `UpdateItem`: `SET #s = :processing, attempts = :n_plus_1, started_at = :now, body = :body` | `owner = :o AND #s = :cur_status AND attempts = :n` (`:cur_status`는 읽은 값 `FAILED` 또는 `PROCESSING`) | `"busy"` |
| `start_request` give_up | `UpdateItem`: `SET #s = :failed, body = :body` | `owner = :o AND #s = :processing AND attempts = :n` | `"busy"` |
| `finish_request` | `UpdateItem`: `SET #s = :status, paid_at = :paid_at, body = :body` (`paid_at`이 `None`이면 `REMOVE paid_at`) | `attribute_exists(request_id) AND owner = :o AND #s = :processing` | 아무것도 안 함 (오류 없음) |
| `save_manual` 덮어쓰기 | `UpdateItem`: `SET #s = :succeeded, paid_at = :paid_at, body = :body` | `attribute_exists(request_id) AND owner = :o` | `False` |
| `save_manual` 새로 만들기 | `PutItem` (`#s` = `SUCCEEDED`, `attempts`·`started_at`·`masked` 칸 없음) | `attribute_not_exists(request_id)` | `False` |
| `delete_receipt` | `DeleteItem` (`ReturnValues="ALL_OLD"`) | `attribute_exists(request_id) AND owner = :o` | `False` (돌려받은 옛 body의 `photo`로 사진도 지운다) |

`finish_request`·`save_manual`·`delete_receipt`는 body를 합치거나 사진 이름을 알아야 해서 먼저 `GetItem`(`ConsistentRead=True`)으로 읽는다. 읽을 때 owner가 다르거나 없으면 조건 없이 바로 위 표의 "다른 owner일 때"대로 끝낸다. 위 조건은 읽은 뒤에 끼어든 변경을 막는 안전장치다.

`finish_request`의 `status = PROCESSING` 조건이 중요하다. 처리하는 동안(Claude는 몇 초 걸린다) 사용자가 직접 입력하거나 지웠을 수 있는데, 늦게 끝난 처리가 그걸 덮어쓰면 안 된다.

## 6. DynamoDB에 저장할 때

### 테이블

`Receipts`: 키 `request_id`(PK).

| 칸 | 타입 | 설명 |
|---|---|---|
| `request_id` | 문자열 (PK) | |
| `owner` | 문자열 | |
| `project_name` | 문자열 | 처음 값 (덮어써도 안 바뀜) |
| `project_key` | 문자열 | `owner + "#" + project_name`. GSI 키 |
| `status` | 문자열 | `PROCESSING` / `SUCCEEDED` / `FAILED` |
| `paid_at` | 문자열 | `SUCCEEDED`일 때만. `None`이면 **칸을 아예 쓰지 않는다**(`null`로 넣지 않는다) |
| `attempts` | 숫자 | 처리 시도 횟수. 직접 입력으로 만든 건은 칸 없음 |
| `started_at` | 숫자 | 마지막 시작 시각, epoch 초 정수. 직접 입력은 칸 없음 |
| `created_at` | 문자열 | ISO 시각 |
| `masked` | 불리언 | 칸이 없을 수 있음 (`None`이면 안 씀) |
| `body` | 문자열 | `json.dumps` 한 줄. `photo`(사진 파일 이름), `prediction`, `model_version`, `latency_ms`, `error` |

`Categories`: `owner`(PK) + `name`(SK), `created_at`.

### 주의

- **숫자는 `Decimal`로 온다.** `attempts`, `started_at`은 읽을 때 `int()`로 바꾼다. `decide`와 응답(`341000`이 `341000.0`으로 바뀌는 문제)이 모두 `int`를 전제한다. (`masked`는 불리언이라 그대로)
- **`start_request`와 `get_receipt`의 읽기는 `ConsistentRead=True`다.** 처리 직후 다시 보내는 요청이 옛 값을 읽으면 `decide`가 틀린다.
- **`body`는 `json.dumps` 문자열 한 칸으로 넣는다.** 지금 SQLite와 같다. dict를 그대로 넣으면 꺼낼 때 숫자가 `Decimal`이 되어 응답에서 `341000`이 `341000.0`처럼 바뀐다. `project_name`, `status`, `paid_at` 등은 따로 칸으로 둔다
- **`finish_request`는 기존 body에 합친다**(`{**old, **body}`). body의 `photo`는 사진 자체가 아니라 사진 파일 이름(`"3f2a….jpg"`)이다. `start_request`만 이 이름을 넣고 `finish_request`가 받는 body에는 없어서, 덮어쓰면 이름이 사라져 S3의 사진을 못 찾는다(원본 비교 창 404). `photo`는 칸이 아니라 body 안에 둔다
-> main에서 body는 img 번호표가 안붙어서 반환됨. body에 사진 이름도 같이 합쳐서 넣으면 후에 해당 request_id로 이미지를 찾을 수 있음. {"photo" : "3f9.jpg"} request_id.get("photo")
- **`list_by_category`는 보조 인덱스(GSI) `by_project`(`project_key` + `paid_at`)로 읽는다.** `project_key = owner + "#" + project_name`을 쓰면 owner를 가리면서 한 번에 찾는다. DynamoDB는 키(`request_id`)로만 빠르게 찾을 수 있어서, 인덱스 없이 사업명으로 찾으면 표 전체를 훑는다(`Scan`). `status = SUCCEEDED` 필터는 남긴다
  - **예외: 강한 일관성이 아니다.** GSI는 `ConsistentRead=True`를 쓸 수 없어서, 방금 끝난 영수증이 목록에 보이기까지 보통 1초 안쪽으로 늦을 수 있다(로컬 SQLite는 바로 보임). 처리 결정은 `get_receipt`·`start_request`(강한 일관성)로만 하고, 목록은 화면에 보여 주는 데만 쓴다
- **`paid_at`이 `None`이면 칸을 아예 쓰지 않는다**(`null`로 넣지 않는다). 인덱스 키 칸에 문자열이 아닌 값이 들어가면 저장이 거절된다. 칸이 없는 실패 건·처리 중인 건은 인덱스에 안 들어가서 목록에도 자연스럽게 빠진다
- **`list_categories`는 Query 뒤에 `(created_at, name)`으로 정렬해서 돌려준다.** DynamoDB는 정렬 키(`name`) 순으로 주기 때문에 그대로 두면 만든 순서가 아니다
- **카테고리도 서버에 저장한다**(11-16 결정). owner별로 `add_category`, `list_categories`, `delete_category` 동작만 같으면 된다
- **`delete_category(owner, name)`는 카테고리 한 줄만 지운다**(11-17 결정). 안의 영수증은 `main.py`가 `list_by_category` → `delete_receipt`로 먼저 하나씩 지우니(사진 포함), 여기서는 카테고리만 지우면 된다
