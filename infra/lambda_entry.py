# Lambda가 처음 부르는 파일. server/main.py를 고치지 않고 그대로 올리려고 둔다.
#
# Lambda 안의 모양 (/var/task)
#   lambda_entry.py      ← 이 파일
#   server/main.py ...   ← main.py가 ROOT(= server의 상위 폴더)/web/index.html을 찾으므로
#   web/index.html          server/와 web/을 나란히 둔다
#   fastapi/ mangum/ ... ← 패키지
#
# main.py는 `import extract`처럼 같은 폴더 기준으로 import하므로 server/를 경로에 넣는다.
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "server"))

# main.py의 `import store`가 로컬용(SQLite, 파일) 대신 AWS용(DynamoDB, S3)을 받게 먼저 끼워 넣는다.
# (로컬 store.py는 불러오는 순간 data/ 폴더를 만드는데, Lambda는 /var/task에 쓸 수 없다)
import store_aws  # noqa: E402

sys.modules["store"] = store_aws

from main import handler  # noqa: E402
