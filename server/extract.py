import base64
import hashlib
import json
import os

import anthropic

from errors import ApiError
from schema import Receipt

MODEL_ID = "claude-haiku-5-5"

# 이 문자열이나 schema.py의 Receipt가 바뀌면 model_version이 바뀐다.
PROMPT = """이 사진은 한국의 영수증일 수 있습니다. 사진에서 지출 내역을 읽어 주세요.

읽을 항목
- is_receipt: 영수증이면 true, 아니면 false
- store_name: 업체(매장) 이름
- paid_at: 결제 일시. "YYYY-MM-DD HH:MM" 형식. 시각이 없으면 "YYYY-MM-DD"
- total: 실제로 결제한 총 금액(원). 쉼표 없는 정수. 할인까지 뺀 금액이며, 합계와 카드 결제 금액이 다르면 카드 결제 금액
- items: 품목마다 품목명(name), 단가(unit_price), 수량(quantity), 금액(amount)

규칙
- 사진에 보이는 값만 적습니다. 흐리거나 잘려서 읽을 수 없는 값은 추측하지 말고 null로 둡니다.
- 품목명 아래에 붙은 상품 코드는 품목명에 넣지 않습니다.
- 할인 줄은 금액을 음수로 해서 품목에 넣습니다. 수량은 1, 단가는 금액과 같은 음수로 하고, 이름은 영수증에 찍힌 할인 문구 그대로 적습니다.
- 카드번호, 승인번호, 전화번호, 사업자번호는 읽지 않습니다.
- 영수증이 아니면 is_receipt를 false로 하고 나머지는 null과 빈 목록으로 둡니다.
"""

client = None

# 어떤 모델, 어떤 지시문으로 읽었는지 알아보는 꼬리표 (DIGEST 추가)
def model_version():
    schema = json.dumps(Receipt.model_json_schema(), sort_keys = True)
    digest = hashlib.sha256((PROMPT + schema).encode("utf-8")).hexdigest()

    return f"{MODEL_ID}+{digest[:8]}"

# 요청 세팅 (객체)
def get_client():
    global client

    if client is None:
        # API key 없으면
        if not os.environ.get("ANTHROPIC_API_KEY"):
            raise ApiError(502, "upstream_error", ".env에 ANTHROPIC_API_KEY가 없습니다")

        # 12초씩 최대 두 번. 합쳐도 30초를 넘지 않는다.
        client = anthropic.Anthropic(timeout = 12.0, max_retries = 1)

    return client

# 사진, 지시문, 답의 모양(Receipt)을 함께 보낸다. 
# 답은 Receipt 객체로 돌아옴
def extract(image, media_type):
    try:
        # get_client().'messages'.'parse', ''는 다 anthropic lib 내장된거
        response = get_client().messages.parse(
            model = MODEL_ID,
            max_tokens = 16000,
            messages = [{
                "role": "user",
                "content": [
                    # 넣는거 image, base64 인코딩, jpg/png, ASCII로 디코딩해라
                    {"type": "image",
                     "source": {"type": "base64",
                                "media_type": media_type,
                                "data": base64.standard_b64encode(image).decode("ascii")}},
                    # type은 text로, PROMPT 입력
                    {"type": "text", "text": PROMPT},
                ],
            }],
            output_format = Receipt,
            # class Receipt(BaseModel):
            #     is_receipt: bool
            #     store_name: Optional[str]
            #     paid_at: Optional[str]
            #     total: Optional[int]
            #     items: List[Item]
        )

    # 시간 초과, 429, 5xx, 응답 형식 오류가 모두 APIError 아래에 있다
    except anthropic.APIError:
        raise ApiError(502, "upstream_error", "AI 서비스가 응답하지 않습니다")

    # 중간에 잘렸거나 거절된 응답은 (답 없는것도 포함) 쓰지 않는다
    if response.stop_reason != "end_turn" or response.parsed_output is None:
        raise ApiError(502, "upstream_error", "AI 서비스의 응답을 읽을 수 없습니다")

    # 아니면 결과 받아옴
    # 토큰 사용량. 결과와 같이 (receipt, usage)로 돌려줌
    usage = {"input_tokens": response.usage.input_tokens, "output_tokens": response.usage.output_tokens}

    return response.parsed_output, usage
