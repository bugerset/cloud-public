# 상태 전이 표의 모든 줄 (순수 함수라 저장소 없이 시험)
import pytest

from transition import MAX_ATTEMPTS, STALE_SECONDS, decide

NOW = 1_000_000

def item(status, attempts = 1, age = 0, error_type = None):
    return {"status": status, "attempts": attempts, "started_at": NOW - age, "error_type": error_type}

def test_none_inserts():
    assert decide(None, NOW) == "insert"

def test_succeeded_is_done():
    assert decide(item("SUCCEEDED"), NOW) == "done"

@pytest.mark.parametrize("error_type", ["upstream_error", "internal_error"])
def test_retryable_failure_restarts(error_type):
    assert decide(item("FAILED", attempts = 1, error_type = error_type), NOW) == "restart"
    assert decide(item("FAILED", attempts = MAX_ATTEMPTS - 1, error_type = error_type), NOW) == "restart"

@pytest.mark.parametrize("error_type", ["not_a_receipt", "low_confidence", "invalid_input"])
def test_other_failure_is_done(error_type):
    assert decide(item("FAILED", attempts = 1, error_type = error_type), NOW) == "done"

def test_failure_after_max_attempts_is_done():
    assert decide(item("FAILED", attempts = MAX_ATTEMPTS, error_type = "upstream_error"), NOW) == "done"

def test_fresh_processing_is_busy():
    assert decide(item("PROCESSING", age = STALE_SECONDS - 1), NOW) == "busy"

def test_stale_processing_restarts():
    assert decide(item("PROCESSING", attempts = MAX_ATTEMPTS - 1, age = STALE_SECONDS + 1), NOW) == "restart"

def test_stale_processing_at_max_attempts_gives_up():
    assert decide(item("PROCESSING", attempts = MAX_ATTEMPTS, age = STALE_SECONDS + 1), NOW) == "give_up"

def test_fresh_processing_at_max_attempts_is_still_busy():
    assert decide(item("PROCESSING", attempts = MAX_ATTEMPTS, age = 1), NOW) == "busy"
