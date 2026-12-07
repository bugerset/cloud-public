# 영수증 처리 상태 전이. store 구현(SQLite, 가짜, DynamoDB)이 다 같은 규칙을 쓰려고 한 곳에 둠
# store는 항목을 읽고 -> decide -> 그 결과대로 조건부로 쓴다 (docs/store_인터페이스.md)
MAX_ATTEMPTS = 3
# PROCESSING이 이 시간(초) 넘게 안 끝나면 멈춘 걸로 보고 넘겨받는다
STALE_SECONDS = 60
# 다시 보내면 다시 처리해 볼 만한 실패 (나머지 실패는 다시 해도 같음)
RETRYABLE = {"upstream_error", "internal_error"}

# item: None(없음) 또는 {"status", "attempts", "started_at", "error_type"}, now와 started_at은 epoch 초(int)
# -> "insert" 새로 넣음 / "restart" 다시 처리 / "done" 저장된 결과를 줌 / "busy" 남이 처리 중 / "give_up" 포기하고 FAILED로 끝냄
# 예: decide({"status": "FAILED", "attempts": 1, "started_at": 0, "error_type": "upstream_error"}, 100) == "restart"
def decide(item, now):
    if item is None:
        return "insert"

    if item["status"] == "SUCCEEDED":
        return "done"

    if item["status"] == "FAILED":
        if item["error_type"] in RETRYABLE and item["attempts"] < MAX_ATTEMPTS:
            return "restart"

        return "done"

    # PROCESSING
    if now - item["started_at"] < STALE_SECONDS:
        return "busy"

    return "restart" if item["attempts"] < MAX_ATTEMPTS else "give_up"
