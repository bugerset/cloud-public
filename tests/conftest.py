# 실행: .venv/bin/python -m pytest   (프로젝트 루트에서)
# pytest가 테스트 전에 먼저 읽는 파일. 서버 코드 경로와 가짜 store, 가짜 Claude를 준비한다
import os
import sys

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "server"))
sys.path.insert(0, HERE)

# main.py가 "import store"를 하기 전에 가짜를 끼워 넣음 (진짜 store.py는 아예 안 불림)
import fake_store
sys.modules["store"] = fake_store

from fastapi.testclient import TestClient

import extract
import main

# 테스트가 쓰는 단체 코드 (모양만 맞으면 됨)
GROUP_CODE = "A" * 22

# 서버에 요청을 보내는 가짜 브라우저. 테스트마다 저장소를 비운다
# (Claude는 아래 claude로 정한 답만 돌려줌. 안 정하면 실수로 진짜를 부르지 않게 실패시킴)
@pytest.fixture
def client(monkeypatch):
    fake_store.reset()

    def no_claude(image, media_type):
        raise AssertionError("테스트에서 진짜 Claude를 부르면 안 됨")

    monkeypatch.setattr(extract, "extract", no_claude)

    # 단체 코드 헤더를 기본으로 붙임 (없으면 401). 22자 base64url
    return TestClient(main.app, headers = {"X-Group-Code": GROUP_CODE})

# Claude 답을 정해 둔다. claude(receipt) 또는 claude(ApiError(...))
# 돌려준 리스트에 불린 횟수가 쌓임
@pytest.fixture
def claude(monkeypatch):
    calls = []

    def set_answer(answer):
        def fake(image, media_type):
            calls.append(media_type)

            if isinstance(answer, Exception):
                raise answer

            # extract는 (읽은 결과, 토큰 수)를 돌려줌
            return answer, {"input_tokens": 100, "output_tokens": 50}

        monkeypatch.setattr(extract, "extract", fake)

        return calls

    return set_answer
