from datetime import datetime, timedelta, timezone

from errors import ApiError

KST = timezone(timedelta(hours = 9))

# 언제 결제한거인지 파싱하는 함수
def parse_paid_at(text):
    for fmt in ("%Y-%m-%d %H:%M", "%Y-%m-%d"):
        try:
            # 글자 -> 날짜로 읽음
            return datetime.strptime(text, fmt).replace(tzinfo = KST)
        # 형식 안맞으면 ValueError
        except ValueError:
            pass

    return None

# Claude의 답을 그대로 믿지 않고 확인한다.
# 쓸 수 없는 결과면 ApiError, 쓸 수는 있지만 사람이 봐야 하면 True(needs_review)를 돌려준다.
def check(receipt, now = None):
    if now is None:
        now = datetime.now(KST)

    # 스키마.py에 Receipt 모양으로 보면 됨.
    # 영수증 맞는지
    if not receipt.is_receipt:
        raise ApiError(422, "not_a_receipt", "영수증이 아닌 사진입니다")
    # 총액이 맞는지
    if receipt.total is None or receipt.total <= 0:
        raise ApiError(422, "low_confidence", "총 금액을 읽지 못했습니다")

    # 결제 시간은 위에 파싱 함수로 문자열 -> 날짜로 바꿔옴
    paid_at = parse_paid_at(receipt.paid_at) if receipt.paid_at else None

    # 미래의 영수증은 말이 안된다.
    # 날짜만 있는 영수증은 00:00으로 읽히므로 하루 여유를 둔다
    if paid_at is None or paid_at > now + timedelta(days = 1):
        raise ApiError(422, "low_confidence", "결제 일시를 읽지 못했습니다")

    # 영수증에 아이템이 없으면, True(리뷰 필요합니다)로 그냥 반환
    if len(receipt.items) == 0:
        return True

    # 아이템의 단위 가격 * 개수 != 그 아이템 금액이면 리뷰 필요.
    for item in receipt.items:
        if item.unit_price * item.quantity != item.amount:
            return True

    # 할인, 봉사료가 있는 영수증은 여기서 걸린다.
    if sum(item.amount for item in receipt.items) != receipt.total:
        return True

    # 위의 검증을 다 통과했으면 문제 없습니다~
    return False
