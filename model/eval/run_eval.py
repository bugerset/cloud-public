# 실행
#   .venv/bin/python model/eval/run_eval.py                         사진마다 Claude로 읽고 채점 (돈 듦)
#   .venv/bin/python model/eval/run_eval.py --file results/xxx.json  저장된 결과로 채점만 (Claude 안 부름)
#   .venv/bin/python model/eval/run_eval.py --gate                  지금 프롬프트의 최근 결과가 기준을 넘는지 판정 (Claude 안 부름)
#   .venv/bin/python model/eval/run_eval.py --masked                가린 사본(hf_001_가림.jpg)이 있으면 그걸 읽고 채점 (돈 듦, results/가림/에 저장)
import argparse
import csv
import json
import os
import re
import sys
import time
from difflib import SequenceMatcher

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))

# 서버 코드(server/)를 그대로 불러 쓰려고 경로에 추가 (그래야 서버와 같은 model_version이 나옴)
sys.path.insert(0, os.path.join(ROOT, "server"))

# .env에서 API 키 읽기 (main.py와 같은 방식. extract.py는 키를 직접 안 읽음)
if os.path.exists(os.path.join(ROOT, ".env")):
    for line in open(os.path.join(ROOT, ".env"), encoding = "utf-8"):
        if "=" in line and not line.startswith("#"):
            key, value = line.strip().split("=", 1)
            os.environ.setdefault(key, value)

import extract
import validate
from errors import ApiError

# 영수증이 아닌 사진. 정답표에 없고, 거절(not_a_receipt)되는지만 센다
NOT_RECEIPTS = ["관련없는사진1.jpg", "숫자이미지1.jpg", "엑셀이미지1.jpg", "영수증유사1.jpg", "영수증유사2.jpg"]

# 게이트 기준 (수행계획서 5장). 업체(store_name)는 여기 없으니 참고로만 출력됨
GATE = {"total": 0.95, "paid_at": 0.95, "items": 0.85}

# [정답표 읽기]
# 품목당 한 줄인 CSV -> 사진별로 묶기 {"hf_001.jpg": {"total": .., "items": [..]}}
# labels.csv(사람이 확인)에 있는 사진은 그걸 쓰고, 없으면 labels_draft.csv(초안)를 쓴다
def load_labels():
    labels = {}

    for name in ("labels.csv", "labels_draft.csv"):
        rows = list(csv.DictReader(open(os.path.join(HERE, name), encoding = "utf-8")))
        
        # 이미 labels.csv에서 읽은 사진은 초안으로 덮어쓰지 않음
        files = {row["file"] for row in rows} - set(labels)

        for row in rows:
            if row["file"] not in files:
                continue

            label = labels.setdefault(row["file"], {"source": name,
                                                    "store_name": row["store_name"] or None,
                                                    "paid_at": row["paid_at"],
                                                    "total": int(row["total"]),
                                                    "items": []})

            # 카드 전표처럼 품목이 없는 사진은 item_name 칸이 비어 있음
            if row["item_name"]:
                label["items"].append({"name": row["item_name"],
                                       "unit_price": int(row["unit_price"]),
                                       "quantity": int(row["quantity"]),
                                       "amount": int(row["amount"])})

    return labels

# [Claude로 읽기]
# 사진 한 장 -> {"prediction": .., "needs_review": .., "error_type": ..}
def read_one(path):
    image = open(path, "rb").read()
    media_type = "image/png" if path.endswith(".png") else "image/jpeg"

    try:
        # usage = {"input_tokens", "output_tokens"}. 채점 결과에 토큰 칸으로 남김
        receipt, usage = extract.extract(image, media_type)
    # Claude 호출 자체가 실패하면 읽은 값이 없음
    except ApiError as e:
        # 호출이 실패하면 토큰 수도 알 수 없음
        return {"prediction": None, "needs_review": None, "error_type": e.error_type,
                "input_tokens": None, "output_tokens": None}

    # 검증에서 걸려도(low_confidence 등) 읽은 값은 채점하려고 남겨 둠
    try:
        needs_review, error_type = validate.check(receipt), None
    except ApiError as e:
        needs_review, error_type = None, e.error_type

    return {"prediction": receipt.model_dump(), "needs_review": needs_review, "error_type": error_type,
            "input_tokens": usage["input_tokens"], "output_tokens": usage["output_tokens"]}

# [채점]
# 공백과 기호를 지우고 비교 ("케이키친 한성" == "케이키친한성", "(선릉역점)" == "선릉역점")
def norm(text):
    return re.sub(r"[^0-9A-Za-z가-힣]", "", text or "").lower()

# 품목 하나가 맞았는지: 숫자 3개(단가, 수량, 금액)는 정확히, 이름은 사소한 오타까지 봐줌
# 이름 유사도(0~1)가 0.8 이상이면 같다고 봄 ("돈까스정식" vs "돈까스성식" 0.80, "노란색" vs "흰색" 줄 0.73)
def same_item(label, guess):
    if (label["unit_price"], label["quantity"], label["amount"]) != (guess["unit_price"], guess["quantity"], guess["amount"]):
        return False

    return SequenceMatcher(None, norm(label["name"]), norm(guess["name"])).ratio() >= 0.8

# 사진 한 장의 칸마다 맞았는지 (True/False), 품목은 (맞은 수, 정답 품목 수)
def score_one(label, prediction):
    if prediction is None:
        return {"total": False, "paid_at": False, "store_name": False, "items": (0, len(label["items"]))}

    # 정답 품목마다, 아직 안 쓴 예측 품목 중 맞는 게 있으면 맞음
    # (같은 품목이 두 줄인 영수증이 있어서 한 번 쓴 예측은 뺀다. 예: hf_007)
    left = list(prediction["items"])
    hit = 0

    for item in label["items"]:
        for guess in left:
            if same_item(item, guess):
                left.remove(guess)
                hit += 1
                break

    return {"total": prediction["total"] == label["total"],
            "paid_at": prediction["paid_at"] == label["paid_at"],
            "store_name": norm(prediction["store_name"]) == norm(label["store_name"]),
            "items": (hit, len(label["items"]))}

# 전체 정확도: 총액·일시·업체는 사진 수 기준, 품목은 품목 수 기준
def summarize(scores):
    n = len(scores)
    hit = sum(s["items"][0] for s in scores.values())
    total = sum(s["items"][1] for s in scores.values())

    return {"total": sum(s["total"] for s in scores.values()) / n,
            "paid_at": sum(s["paid_at"] for s in scores.values()) / n,
            "store_name": sum(s["store_name"] for s in scores.values()) / n,
            "items": hit / total}

# [게이트]
# 이 model_version으로 돌린 결과 파일 중 가장 최근 것. 없으면 None
# "claude-haiku-5-5+58adfd34" -> "results/claude-haiku-5-5+58adfd34_20261118-0424.json"
# (파일 이름이 "모델버전_날짜-시각.json"이라 이름순 마지막이 가장 최근)
def latest_result(model_version):
    names = sorted(name for name in os.listdir(os.path.join(HERE, "results")) if name.startswith(model_version + "_"))

    return os.path.join("results", names[-1]) if names else None

# [가린 사진]
# 가린 사본이 있으면 그 경로, 없으면 원본 ("hf_001.jpg" -> "receipts/hf_001_가림.jpg")
def masked_path(name):
    path = os.path.join(HERE, "receipts", name.replace(".jpg", "_가림.jpg"))

    return path if os.path.exists(path) else os.path.join(HERE, "receipts", name)

def main():
    parser = argparse.ArgumentParser()
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--file", help = "이 결과 파일로 채점만 다시 함 (Claude 안 부름)")
    group.add_argument("--gate", action = "store_true", help = "지금 프롬프트의 최근 결과가 기준을 넘는지 판정 (Claude 안 부름)")
    group.add_argument("--masked", action = "store_true", help = "가린 사본이 있으면 그걸 읽고 채점 (results/가림/에 저장)")
    args = parser.parse_args()

    # 게이트는 지금 프롬프트로 돌린 결과만 인정함 (프롬프트를 고치면 model_version이 바뀌어 결과가 없어짐)
    if args.gate:
        args.file = latest_result(extract.model_version())

        if args.file is None:
            print(f"평가 결과 없음: {extract.model_version()} 으로 돌린 결과가 model/eval/results/에 없습니다. 평가를 먼저 돌리세요")
            sys.exit(1)

    labels = load_labels()

    # 저장된 결과가 있으면 그걸 읽고, 없으면 사진마다 Claude 호출
    if args.file:
        saved = json.load(open(os.path.join(HERE, args.file), encoding = "utf-8"))
        model_version, results = saved["model_version"], saved["results"]
        # 가린 사본으로 읽은 사진 이름들 (--masked로 저장한 파일에만 있음)
        masked = saved.get("masked", [])
    else:
        model_version, results, masked = extract.model_version(), {}, []

        for name in sorted(labels) + NOT_RECEIPTS:
            path = masked_path(name) if args.masked else os.path.join(HERE, "receipts", name)

            if path.endswith("_가림.jpg"):
                masked.append(name)

            print(f"읽는 중 {os.path.basename(path)}", flush = True)
            results[name] = read_one(path)

    scores = {name: score_one(labels[name], results[name]["prediction"]) for name in sorted(labels)}
    summary = summarize(scores)

    # 영수증이 아닌 사진마다 거절됐는지 {"관련없는사진1.jpg": True, ..}
    # (비영수증을 넣기 전에 저장한 결과 파일에는 이 사진들이 없어서 빈 dict가 됨)
    rejected = {name: results[name]["error_type"] == "not_a_receipt" for name in NOT_RECEIPTS if name in results}

    # 사진별 O/X 표
    mark = lambda ok: "O" if ok else "X"
    print(f"\n{'사진':<14}{'총액':>4}{'일시':>4}{'업체':>4}{'품목':>8}  오류/검토")

    for name, s in scores.items():
        r = results[name]
        note = r["error_type"] or ("needs_review" if r["needs_review"] else "")
        # 가린 사본으로 읽은 사진은 표시 (가려서 틀린 건지 구분하려고)
        note = f"(가림) {note}" if name in masked else note
        print(f"{name:<14}{mark(s['total']):>4}{mark(s['paid_at']):>4}{mark(s['store_name']):>4}"
              f"{s['items'][0]:>5}/{s['items'][1]:<2}  {note}")

    print(f"\nmodel_version: {model_version}  (사진 {len(scores)}장)")

    for key, value in summary.items():
        # 기준이 있는 칸은 기준과 통과 여부를, 업체는 참고라고 표시
        note = f"기준 {GATE[key]:.0%} {'통과' if value >= GATE[key] else '미달'}" if key in GATE else "참고 (판정 안 함)"
        print(f"  {key:<11}{value:6.1%}  {note}")

    # 비영수증 사진별 O/X와 합계 (O = not_a_receipt로 거절됨)
    print()

    for name, ok in rejected.items():
        print(f"{name:<14}{mark(ok):>4}  {results[name]['error_type'] or '영수증으로 읽음'}")

    if rejected:
        print(f"비영수증 거절 {sum(rejected.values())}/{len(rejected)}")
    else:
        print("비영수증 거절: 이 결과 파일에는 비영수증 사진이 없음")

    # 새로 읽은 결과만 저장 (results/모델버전_날짜시각.json)
    # 가린 사진 결과는 results/가림/에 따로 둠 (게이트가 이걸 최근 결과로 집지 않게)
    if not args.file:
        folder = os.path.join(HERE, "results", "가림" if args.masked else "")
        os.makedirs(folder, exist_ok = True)
        path = os.path.join(folder, f"{model_version}_{time.strftime('%Y%m%d-%H%M')}.json")

        with open(path, "w", encoding = "utf-8") as f:
            json.dump({"model_version": model_version, "summary": summary,
                       "not_receipts": {"rejected": sum(rejected.values()), "total": len(rejected)},
                       "masked": masked, "results": results},
                      f, ensure_ascii = False, indent = 2)

        print(f"\n저장: {os.path.relpath(path, ROOT)}")

    # 기준에 못 미친 칸이 하나라도 있으면 종료 코드 1 (GitHub Actions가 이걸 보고 막음)
    if args.gate:
        failed = [key for key in GATE if summary[key] < GATE[key]]
        print(f"\n게이트: {'실패 (' + ', '.join(failed) + ')' if failed else '통과'}  [{args.file}]")
        sys.exit(1 if failed else 0)

if __name__ == "__main__":
    main()
