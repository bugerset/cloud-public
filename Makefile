# sam build가 부른다 (infra/template.yaml의 BuildMethod: makefile).
# CodeUri가 프로젝트 루트라서 Makefile도 루트에 있어야 한다.
# --use-container로 빌드해야 pydantic 같은 바이너리가 Lambda(리눅스)에 맞게 깔린다.

build-ApiFunction:
	pip install --no-cache-dir -r requirements.txt -t "$(ARTIFACTS_DIR)"
	mkdir -p "$(ARTIFACTS_DIR)/server" "$(ARTIFACTS_DIR)/web"
	cp server/*.py "$(ARTIFACTS_DIR)/server/"
	cp web/index.html "$(ARTIFACTS_DIR)/web/"
	cp infra/lambda_entry.py "$(ARTIFACTS_DIR)/"
