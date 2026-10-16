"""
【10/16 第二版】跟 10/15 第一版一樣的照片、計分、逐張對照，只改兩件事：
① 用 paddle_engine.warm_up() 暖機（兩個讀字器都真的讀過字），冷啟動、暖機後秒數分開記；② 記錄程式載入時間和第一張真照片的時間。
環境：~/Desktop/就業班專題/paddle-server-env（requirements-paddle-server.txt，pip check 通過）。

#99（M2 PaddleOCR）在正式 Mac 上的對照：用 #99 的正式程式（RTU_OCR_ENGINE=paddle）跑閔暄實驗 E9b 同樣的 86 組
（development 手機照＋負例 30、可讀 15 張的模糊 σ1／σ1.7／變暗 45、補拍 11），計分方式照 lab/paddle_finetune/e9b_combined.py，
逐張跟閔暄 Windows 的結果比，並量 Mac 速度。不碰 validation、holdout。
    在專案根目錄（Paddle 伺服器環境，見 requirements-paddle-server.txt）：
    RTU_OCR_ENGINE=paddle ../paddle-server-env/bin/python app/modules/evidence_ocr/reports/paddle_mac_2026-10-16/compare_mac.py \
        . app/modules/evidence_ocr/reports/paddle_mac_2026-10-16/development_86_windows.json <輸出.json>
"""
import json
import math
import sys
import time
from pathlib import Path

PROCESS_START = time.perf_counter()

ROOT = Path(sys.argv[1]).resolve()
sys.path.insert(0, str(ROOT))
import cv2  # noqa: E402
import numpy as np  # noqa: E402
from app.modules.evidence_ocr import evaluation, improved  # noqa: E402
from app.modules.evidence_ocr.image_files import decode_image  # noqa: E402
from app.modules.evidence_ocr import paddle_engine  # noqa: E402
IMPORT_SECONDS = round(time.perf_counter() - PROCESS_START, 3)

R, REG = ROOT / "data_factory/releases/draft-v001/m2", ROOT / "data_factory/regression/m2_false_reject"


def items():   # 跟 e9b_combined.py 一樣
    text_by_target = {}
    for line in open(R / "labels.jsonl", encoding="utf-8"):
        if '"split": "development"' not in line:
            continue
        r = json.loads(line)
        if r["kind"] not in ("phone_recapture", "negative"):
            continue
        g = r["ground_truth"]
        if r["kind"] == "phone_recapture":
            text_by_target[r["capture_target_path"]] = g["normalized_text"]
        yield dict(id=r["image_id"], src="development", truth=r["quality_status"], file=R / r["file_path"],
                   alarm=g.get("alarm_code"), readings=g.get("readings"), text=g.get("normalized_text"))
    for line in open(REG / "labels.jsonl", encoding="utf-8"):
        r = json.loads(line)
        yield dict(id=r["image_id"], src="regression:" + r["condition"], truth=r["quality_status"], file=REG / r["file_path"],
                   alarm=r["alarm_code"], readings=r["readings"], text=text_by_target.get(r["capture_target"]))


def variants(it, im):   # 跟 e9b_combined.py 一樣
    yield "orig", im
    if it["src"] != "development" or it["truth"] != "readable":
        return
    yield "blur3", cv2.GaussianBlur(im, (0, 0), 1.0)
    yield "blur5", cv2.GaussianBlur(im, (0, 0), 5 / 3)
    yield "dark", cv2.convertScaleAbs(im, alpha=0.55, beta=0)


def score(it, d, ms):   # 跟 e9b_combined.py 一樣
    tr = {x["name"]: (x["value"], x["unit"]) for x in it["readings"] or []}
    outs = {x["name"]: (x["value"], x["unit"]) for x in d.get("readings") or []}
    wrong = [k for k, x in outs.items() if tr.get(k) != x] + (["alarm_code"] if d.get("alarm_code") is not None and d["alarm_code"] != it["alarm"] else [])
    right = [k for k, x in outs.items() if tr.get(k) == x] + (["alarm_code"] if d.get("alarm_code") is not None and d["alarm_code"] == it["alarm"] else [])
    ref = evaluation.normalize(it["text"]) if it["truth"] == "readable" and it["text"] else None
    return dict(status=d["quality_status"], issues=d["quality_issues"], right=right, wrong=wrong, ms=ms,
                screen_text="screen-text-v1" in (d.get("model_version") or ""), model_version=d.get("model_version"),
                err=evaluation.edit_distance(ref, evaluation.normalize(d.get("recognized_text"))) if ref else None,
                chars=len(ref) if ref else None)


def p95(values):
    ordered = sorted(values)
    return ordered[max(0, math.ceil(0.95 * len(ordered)) - 1)] if ordered else None


def main():
    windows = {(r["id"], r["var"]): r["fallback"] for r in json.loads(Path(sys.argv[2]).read_text(encoding="utf-8"))}
    warmup = paddle_engine.warm_up()   # 兩個讀字器各讀兩次：冷啟動、暖機後分開記
    print("暖機：", json.dumps(warmup, ensure_ascii=False), flush=True)
    assert warmup["status"] == "ok", warmup
    warmup_ms = round(sum(r["cold_seconds"] + r["warm_seconds"] for r in warmup["readers"].values()) * 1000)
    rows = []
    for it in items():
        im = decode_image(it["file"].read_bytes())
        for var, v in variants(it, im):
            started = time.perf_counter()
            data = improved.run_improved(v, evidence_id=it["id"], sha256="x").data
            ms = round((time.perf_counter() - started) * 1000)
            mac = score(it, data, ms)
            win = windows.get((it["id"], var))
            same = win is not None and (mac["status"], sorted(mac["right"]), sorted(mac["wrong"]), mac["err"]) == (
                win["status"], sorted(win["right"]), sorted(win["wrong"]), win["err"])
            rows.append(dict(id=it["id"], src=it["src"], var=var, truth=it["truth"], mac=mac, windows=win, same=same))
            print(it["id"], var, mac["status"], f"對 {len(mac['right'])} 錯 {mac['wrong']} 字錯 {mac['err']}",
                  f"{ms} ms", "用字推螢幕框" if mac["screen_text"] else "", "" if same else "←跟 Windows 不同", flush=True)
    macs = [row["mac"] for row in rows]
    readable = [row for row in rows if row["truth"] == "readable"]
    summary = {
        "rows": len(rows), "warmup_ms": warmup_ms, "import_seconds": IMPORT_SECONDS, "warmup": warmup,
        "first_real_photo_ms": rows[0]["mac"]["ms"] if rows else None,
        "p50_ms_all": sorted(m["ms"] for m in macs)[len(macs) // 2],
        "right": sum(len(m["right"]) for m in macs), "wrong": sum(len(m["wrong"]) for m in macs),
        "cer": round(sum(m["err"] or 0 for m in macs if m["chars"]) / sum(m["chars"] or 0 for m in macs if m["chars"]), 4),
        "readable_judged_readable": sum(row["mac"]["status"] == "readable" for row in readable), "readable_rows": len(readable),
        "negatives_blocked": sum(row["mac"]["status"] != "readable" for row in rows if row["truth"] != "readable"),
        "negative_rows": sum(row["truth"] != "readable" for row in rows),
        "screen_text_used": sum(m["screen_text"] for m in macs),
        "p95_ms_orig_and_regression": p95([row["mac"]["ms"] for row in rows if row["var"] == "orig"]),
        "p95_ms_all": p95([m["ms"] for m in macs]), "max_ms": max(m["ms"] for m in macs),
        "same_as_windows": sum(row["same"] for row in rows),
        "different_from_windows": [f"{row['id']} {row['var']}" for row in rows if not row["same"]],
    }
    Path(sys.argv[3]).write_text(json.dumps({"summary": summary, "rows": rows}, ensure_ascii=False, indent=1), encoding="utf-8")
    print(json.dumps(summary, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
