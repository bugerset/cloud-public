# validate.check: Claude가 읽은 값을 코드로 다시 검사하는 규칙
from datetime import datetime

import pytest

import validate
from errors import ApiError
from schema import Item, Receipt

# "지금"을 고정 (미래 일시 검사가 실행 날짜에 따라 달라지지 않게)
NOW = datetime(2026, 11, 10, 12, 0, tzinfo = validate.KST)

# 멀쩡한 영수증 하나. 바꾸고 싶은 칸만 넘김 (예: make(total = 0))
def make(**changes):
    fields = {"is_receipt": True,
              "store_name": "케이키친한성",
              "paid_at": "2026-11-06 13:16",
              "total": 21000,
              "items": [Item(name = "미역국세트", unit_price = 10000, quantity = 1, amount = 10000),
                        Item(name = "돈까스정식", unit_price = 11000, quantity = 1, amount = 11000)]}
    fields.update(changes)

    return Receipt(**fields)

def test_ok():
    assert validate.check(make(), NOW) is False

# 시각 없이 날짜만 있어도 통과
def test_date_only_ok():
    assert validate.check(make(paid_at = "2026-11-06"), NOW) is False

# 못 쓰는 결과 -> 422
@pytest.mark.parametrize("changes, error_type", [
    ({"is_receipt": False}, "not_a_receipt"),
    ({"total": None}, "low_confidence"),
    ({"total": 0}, "low_confidence"),
    ({"paid_at": None}, "low_confidence"),
    ({"paid_at": "11월 6일"}, "low_confidence"),
    ({"paid_at": "2027-01-01 10:00"}, "low_confidence"),   # 미래의 영수증도?
])
def test_rejected(changes, error_type):
    with pytest.raises(ApiError) as e:
        validate.check(make(**changes), NOW)

    assert e.value.status == 422
    assert e.value.error_type == error_type

# 쓸 수는 있지만 사람이 봐야 함 -> True
@pytest.mark.parametrize("changes", [
    {"items": []},                                                                          # 품목 없음 (카드 전표)
    {"total": 20000},                                                                       # 품목 합 21000 != 총액
    {"items": [Item(name = "미역국세트", unit_price = 10000, quantity = 2, amount = 21000)]},  # 단가 x 수량 != 금액
])
def test_needs_review(changes):
    assert validate.check(make(**changes), NOW) is True
