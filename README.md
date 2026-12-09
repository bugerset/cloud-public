# 총무 지출 관리

영수증 사진을 올리면 AI가 업체·결제 일시·총액·품목을 읽어 카테고리별 지출목록과 CSV로 만들어 줍니다. 클라우드컴퓨팅 기말 팀 프로젝트(이영서, 조윤주).

- 배포 주소: `https://fmbssxtbke.execute-api.ap-northeast-2.amazonaws.com/`
- 사용자: 대학 동아리·학생회 총무. 영수증 내용을 사업평가서 지출목록에 옮겨 적는 일을 줄입니다. 원본 영수증 제출을 대신하지는 않습니다.

## 구성

```mermaid
flowchart LR
    U[총무 / 웹 화면] --> G[API Gateway]
    G --> L[Lambda]
    U -- 사진 업로드 --> S[(S3 영수증 원본)]
    L --> S
    L --> D[(DynamoDB 장부)]
    L --> C[Claude API]
    L --> W[CloudWatch 로그·지표]
    P[SSM Parameter Store] -. API 키 .-> L
```

| 서비스 | 역할 |
|---|---|
| API Gateway + Lambda | API와 처리(검증, 추출, 저장) |
| S3 | 사진 저장. 공개 차단, 암호화, 180일 뒤 삭제 |
| DynamoDB | 지출 내역과 처리 상태 |
| Claude API (Haiku 5.5) | 영수증 읽기 |
| SSM Parameter Store | API 키 보관 |
| CloudWatch | 로그, 지표, 알람, 대시보드 |

## 동작

1. 화면에서 카테고리를 고르고 사진을 올린다(가릴 곳은 직접 칠한다). 사진은 S3로 바로 올라간다.
2. 서버가 사진을 읽어 Claude에 보내고, 결과를 코드로 다시 검증해 저장한다.
3. 결제 일시 순 목록, 원본과 나란히 비교, CSV 내려받기.

오류는 종류별로 응답한다: 영수증 아님·읽기 실패 422, 형식·크기 400, 처리 중 409, AI 장애 502. 품목 합이 총액과 다르면 200이지만 검토 표시가 붙는다. 실패한 요청도 `request_id`로 DynamoDB와 로그에 남는다.

## AI 품질

평가셋은 영수증 21장과 영수증이 아닌 사진 5장(`model/eval/`). 현재 프롬프트 `58adfd34`, 3번 평균.

| 지표 | 목표 | 실측 |
|---|---|---|
| 총 금액 | 95% 이상 | 100% |
| 결제 일시 | 95% 이상 | 100% |
| 품목 | 85% 이상 | 98.9% |
| 비영수증 거절 | 5/5 | 5/5 |
| 처리 시간 p95 | 10초 이내 | `[ ]` |

업체명은 기준이 흔들려 판정에서 빼고 참고로만 출력한다.

## 실행

```
python3.12 -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/uvicorn main:app --app-dir server --reload   # http://localhost:8000
```

사진을 읽으려면 루트에 `.env`를 만들고 `ANTHROPIC_API_KEY=…`를 넣는다(Git에 올라가지 않는다).

```
.venv/bin/pip install -r requirements-dev.txt
.venv/bin/python -m pytest -v                      # 키·AWS 계정 없이 돈다
.venv/bin/python model/eval/run_eval.py --gate     # 평가 게이트(Claude를 부르지 않는다)
.venv/bin/python model/eval/run_eval.py            # 평가 실행(API 비용 발생)
```

## 배포와 정리

```
aws ssm put-parameter --name /chongmu/anthropic-api-key --type SecureString --value '<API 키>' --region ap-northeast-2
sam build --use-container
sam deploy --parameter-overrides CodeVersion=$(git rev-parse --short HEAD)
```

정리: 버킷을 비운 뒤 `sam delete --stack-name chongmu`, Anthropic 콘솔에서 API 키 폐기.

## 보안과 운영

- API 키는 SSM에 암호화해 두고 저장소에는 올리지 않는다. Lambda 역할은 이 버킷·테이블·파라미터에만 접근한다.
- 로그는 JSON 한 줄(`request_id`, 상태, `model_version`, `code_version`, 오류 유형, 지연, 토큰 수). 영수증 내용은 남기지 않는다.
- 알람: 5분 동안 `error_count`가 3 이상. 요청 하나 추적은 Logs Insights에서 `filter request_id = "…"`.
- 비용: 월 1,000장 기준 추정 $1 미만. 실측 `[ ]`.

## 폴더

| 폴더 | 내용 |
|---|---|
| `web/` | 화면(HTML 한 파일) |
| `server/` | API와 AI 추출 (`main.py`부터 읽는다) |
| `infra/` | SAM 템플릿 |
| `model/eval/` | 평가 사진, 정답표, 프롬프트, `run_eval.py` |
| `tests/` | pytest |
| `docs/` | 개발 문서 |

## 한계

업체명·품목명 글자를 한두 글자 읽는 오류가 있어 원본 확인이 필요하다. 손글씨 영수증은 범위 밖이고, 개인정보 가리기는 자동이 아니라 사용자가 직접 한다. 평가셋은 21장이다.

## 역할

| 팀원 | 담당 |
|---|---|
| 이영서 | API, AI 추출과 검증, 평가, 화면 |
| 조윤주 | AWS 인프라(SAM), 권한, 배포, 로그·알람, 비용 |
