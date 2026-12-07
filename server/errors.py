# 화면까지 그대로 전달되는 오류. status는 HTTP 상태 코드.
class ApiError(Exception):
    def __init__(self, status, error_type, message):
        super().__init__(message)

        self.status = status
        self.error_type = error_type
        self.message = message