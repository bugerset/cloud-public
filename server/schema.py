from typing import Annotated, List, Literal, Optional

from pydantic import BaseModel, Field, StrictBool, StringConstraints

# 사업명·가게명: 앞뒤 공백을 지운 뒤 1~100자. ("   "는 400. 지우지 않으면 DynamoDB가 빈 키를 거절해 500이 나고 영수증이 PROCESSING에 남음)
Name = Annotated[str, StringConstraints(strip_whitespace = True, min_length = 1, max_length = 100)]


# [Claude가 채우는 추출 스키마] (카드번호, 승인번호, 전화번호, 사업자번호 X)
# Item 하나의 (이름, 단위 가격, 수량, 금액)
class Item(BaseModel):
    name: str
    unit_price: int
    quantity: int
    amount: int

# Receipt (영수증인가, 가게명, 언제 결제, 총 가격, 아이템)
# Optional은 Null일 수 있다는거
class Receipt(BaseModel):
    is_receipt: bool
    store_name: Optional[str]   # None이여도 좋습니다~
    paid_at: Optional[str]      # "YYYY-MM-DD HH:MM", 시각이 없으면 "YYYY-MM-DD"
    total: Optional[int]
    items: List[Item]           # 위에 있는 Item틀

# [화면이 서버에 보내는 요청 본문]
# 화면의 카테고리가 사업명(코캠, 대동제)이다. 아래의 형식으로
class CategoryRequest(BaseModel):
    name: Name

# 영수증 사진 업로드를 요청하면~
class UploadRequest(BaseModel):
    project_name: Name
    content_type: Literal["image/jpeg", "image/png"]

class Options(BaseModel):
    project_name: Name
    # 사진에서 카드번호 등을 가렸는지 (꼭 있어야 함. true/false만, "true" 글자는 400)
    masked: StrictBool

# 영수증 업로드를 하면~ 이 형식으로
class ReceiptRequest(BaseModel):
    request_id: str = Field(min_length = 1, max_length = 64)
    input_s3_uri: str
    options: Options

# 사람이 직접 입력하거나 고친 내역. 
# (이미 request_id가 있으면 그 내역을 덮어씀)
class ManualRequest(BaseModel):
    request_id: Optional[str] = Field(default = None, max_length = 64)
    project_name: Name
    store_name: Name
    paid_at: str
    total: int = Field(gt = 0)
    items: List[Item] = []