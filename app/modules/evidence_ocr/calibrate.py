"""
M2 改良版的信心門檻：只用驗證組（validation）選出來，存成 improved_thresholds.json（docs/02 第 6.1 節、第 7.2 節第 4 點）。

怎麼跑（Windows 命令提示字元）：

    python -m app.modules.evidence_ocr.calibrate                     （Tesseract）
    python -m app.modules.evidence_ocr.calibrate --engine paddle     （Paddle，要在 Paddle 伺服器環境）

    會印出每個候選門檻的結果表，並更新那個引擎的門檻檔（要一起提交）：
    Tesseract 寫 app\\modules\\evidence_ocr\\improved_thresholds.json、Paddle 寫 improved_thresholds_paddle.json。

讀字引擎只看 --engine（不帶就是 Tesseract，跟以前一樣），不看 RTU_OCR_ENGINE：
    產品 2026-10-17 起預設 Paddle，但門檻檔跟引擎一一對應；以前跟著環境變數走，沒設時會用 Paddle 讀、
    卻寫進 Tesseract 的門檻檔、記 Tesseract 的管線（組長複查 #114）。現在讀字引擎、門檻檔、pipeline、版本都照 --engine。
    選了 Paddle 卻有照片因 Paddle 出錯改走 Tesseract，直接停下、不寫檔（那是 Tesseract 的候選）。

為什麼只能用驗證組：
    契約第 6.1 節把資料分成三份：開發組（70 張）用來設計方法與規則、驗證組（20 張）用來調信心門檻、
    鎖定測試組（30 張）留給組長最後正式評分。這支程式寫死只讀 validation，沒有參數可以改成別的組；
    讀資料時也是先用文字挑出 validation 的那幾行才解析（evaluation.load_split），holdout 完全不會被讀到。

怎麼選（事先定好的規則，不是看結果挑一個好看的）：

    1. 驗證組每一張都跑一次改良版，但「先不套門檻」（improved.NO_THRESHOLDS），記下每個候選欄位的信心和對錯：
         警報碼：改良版想輸出的警報碼 vs 答案（答案沒有警報碼、卻想輸出 → 算錯）
         讀值：  每個想輸出的讀值 vs 答案裡同名的讀值（名稱、數值、單位全對才算對；答案沒有這個名稱 → 算錯）
       被品質檢查擋下的照片沒有候選欄位，不影響門檻。
    2. 候選門檻 0.00、0.05、0.10、…、1.00。每個門檻 t：信心 ≥ t 的欄位會輸出，算「輸出的欄位裡有幾 % 是錯的」。
    3. 選「錯的比例 ≤ 5%」的門檻裡最小的那個（門檻越小，輸出越多、需要人工補的越少）。
       5% 來自契約第 9 節「高信心錯誤率 ≤ 5%」：寧可多請人工確認，也不要安靜地輸出錯的值。
       門檻 1.00 時幾乎什麼都不輸出，錯的比例一定是 0，所以一定選得出來；選到很高的門檻就代表「信心分不出對錯」，報告要照實寫。
    警報碼和讀值分開選（兩種欄位的信心分布不一樣）。

限制（要寫進報告）：
    驗證組只有 20 張（可讀 15 張），門檻的估計很粗。
    PR #63（只有 Tesseract）這一條：
      thr-v1（2026-10-09，quality-v2）：4 個候選警報碼（全部讀對）、27 個候選讀值。
      thr-v2（2026-10-10，quality-v3 後重選，組長要求：換了品質規則，進到候選的照片就不一樣）：
      5 個候選警報碼（全部讀對）、29 個候選讀值（錯 14 個）；選出的數值跟 thr-v1 相同（警報碼 0.00、讀值 0.85）。
      thr-v3（2026-10-10，quality-v4 後重選）：數值不變。
    點陣分支（m2-step5-accuracy）這一條，原本也叫 thr-v2、thr-v3，跟上面撞名，2026-10-11 合併時改稱 thr-dm-*：
      thr-dm-v2（點陣＋screen-v1）：0.00／0.00。
      thr-dm-v3（2026-10-09，點陣模板＋三個修正＋找螢幕 screen-v2＋quality-v3）：警報碼 11 個候選全對 → 0.00；
      讀值 41 個候選錯 1 個（錯誤率 2.4% ≤ 5%）→ 0.00。門檻 0.00 等於信心門檻沒有擋任何欄位，
      把關靠的是「格式不對就不輸出」；development 的讀錯會照樣輸出。
    合併 PR #63（quality-v4）之後管線又變了，而且第 5 步 E／D 點（組長 10/11）還要改，
    方法固定後再照同一條規則用 validation 選 thr-v4。
      thr-v4（2026-10-11，E／D 點固定後：點陣＋screen-v2＋quality-v4＋pre-v4＋text-v1）：警報碼 11 個候選全對 → 0.00；
      讀值 41 個候選錯 1 個（2.4%）→ 0.00。候選與每個門檻的統計表跟 thr-dm-v3 相同。
      同日加上把關規則 gate-v1（模板認不出來的欄位不輸出，組長 10/11）後照規則重跑一次：候選、統計表、數值都相同，
      只更新記錄的 pipeline（多 gate-v1），版本名稱仍是 thr-v4。
      同日把關規則改成 gate-v2（「ALARM NONE」跟其他警報列同時出現判衝突，組長 10/11 第 5 點）後照規則再重跑一次
      （第 6 步分支，validation 又多用一次）：候選、統計表、數值都相同，只更新 pipeline（gate-v2），版本名稱仍是 thr-v4。
    警報碼全對時規則選出 0.00，等於信心門檻沒有擋任何警報碼，把關靠的是「格式不對就不輸出」；
    不能改用 development 選門檻（契約第 6.1 節）。
    正式成績以組長在鎖定測試組跑的結果為準。
"""

import argparse
import hashlib
import json
import math
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

import numpy as np

from app.modules.evidence_ocr import evaluation, improved

SPLIT = "validation"                 # 寫死：信心門檻只能用驗證組選
GRID = [round(step * 0.05, 2) for step in range(21)]       # 0.00、0.05、…、1.00
MAX_ACCEPTED_ERROR_RATE = 0.05       # 輸出的欄位裡，錯的比例上限（契約第 9 節高信心錯誤率 ≤ 5%）
# 版本：PR #63 那一條 thr-v1（quality-v2）、thr-v2（quality-v3）、thr-v3（quality-v4）；
# 點陣分支原本的 thr-v2、thr-v3 跟它撞名，2026-10-11 合併時改稱 thr-dm-v2、thr-dm-v3（見檔案開頭）。
# 下一次選（點陣＋screen-v2＋quality-v4＋E／D 點的新欄位固定後）是 thr-v4
# 2026-10-13 誤擋修正（quality-v5＋pre-v5＋gate-v3）固定後重選是 thr-v5
THRESHOLDS_VERSION = "thr-v5"
# Paddle 的門檻（improved_thresholds_paddle.json）：2026-10-14 用同一條規則在 validation 選出（REPORT 第 11 節）。
# 之後 Paddle 管線改了要重選時，先把這個版本號往後改
PADDLE_THRESHOLDS_VERSION = "thr-e9b-1"
VERSIONS = {"tesseract": THRESHOLDS_VERSION, "paddle": PADDLE_THRESHOLDS_VERSION}


def collect_candidates(rows: list[dict[str, Any]], run: Callable[[np.ndarray], improved.ImprovedResult],
                       load: Callable[[dict[str, Any]], np.ndarray]) -> dict[str, list[dict[str, Any]]]:
    """
    每一張跑一次「不套門檻」的改良版，收集候選欄位：{"alarm_code": [...], "reading": [...]}，
    每一筆是 {"image_id", "confidence", "correct"}。
    """
    alarms: list[dict[str, Any]] = []
    readings: list[dict[str, Any]] = []
    for row in rows:
        result = run(load(row))
        if "engine_fallback" in result.details:
            raise ValueError(f"{row['image_id']} 因 Paddle 出錯改走 Tesseract（{result.details['engine_fallback']['error']}）："
                             "這是 Tesseract 的候選，不能拿來選 Paddle 門檻；請在裝好 Paddle 的環境重跑")
        truth = row["ground_truth"]
        candidate = result.candidates
        if candidate.get("alarm_code") is not None:
            alarms.append({"image_id": row["image_id"], "confidence": candidate["alarm_confidence"],
                           "correct": evaluation.alarm_of(candidate["alarm_code"])
                           == evaluation.alarm_of(truth.get("alarm_code"))})
        truth_by_name = {reading["name"]: reading for reading in truth.get("readings", [])}
        for reading in candidate.get("readings", []):
            expected = truth_by_name.get(reading["name"])
            correct = (expected is not None and reading["unit"] == expected["unit"]
                       and math.isclose(reading["value"], expected["value"], abs_tol=1e-9))
            readings.append({"image_id": row["image_id"], "name": reading["name"],
                             "confidence": reading["confidence"], "correct": correct})
    return {"alarm_code": alarms, "reading": readings}


def threshold_table(candidates: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """每個候選門檻：會輸出幾個、其中錯幾個、錯的比例。"""
    table = []
    for threshold in GRID:
        accepted = [item for item in candidates if item["confidence"] >= threshold]
        wrong = sum(1 for item in accepted if not item["correct"])
        table.append({"threshold": threshold, "accepted": len(accepted), "wrong": wrong,
                      "correct": len(accepted) - wrong,
                      "error_rate": round(wrong / len(accepted), 4) if accepted else 0.0})
    return table


def choose_threshold(table: list[dict[str, Any]]) -> float:
    """錯的比例 ≤ MAX_ACCEPTED_ERROR_RATE 的門檻裡，最小的那個（規則見檔案開頭第 3 點）。"""
    return next(item["threshold"] for item in table if item["error_rate"] <= MAX_ACCEPTED_ERROR_RATE)


def _rows_fingerprint(rows: list[dict[str, Any]]) -> str:
    """用到的驗證組資料的指紋（image_id 和答案的 SHA-256），之後可以確認門檻是用哪一版資料選的。"""
    content = json.dumps([[row["image_id"], row["ground_truth"], row["quality_status"]] for row in rows],
                         ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(content.encode("utf-8")).hexdigest()


def pipeline_of(engine: str) -> str:
    """
    門檻是在哪一版管線選的（model_version 去掉引擎版本和門檻版本），寫進門檻檔的 pipeline。
    Paddle 模式的管線不一樣：品質規則 quality-v5p、沒有版面模式 psm6、不做點陣重認（reread-none）。
    """
    if engine == "paddle":
        version = improved.build_model_version("paddleocr-(engine)", improved.NO_THRESHOLDS, reread_version=None)
    else:
        version = improved.build_model_version("(engine)", improved.NO_THRESHOLDS)
    return version.rsplit("+", 1)[0]


def calibrate(*, engine: str = evaluation.DEFAULT_ENGINE, labels_file: Path = evaluation.LABELS_FILE,
              load: Callable[[dict[str, Any]], np.ndarray] = evaluation.image_pixels,
              run: Callable[[np.ndarray], improved.ImprovedResult] | None = None) -> dict[str, Any]:
    """
    選出 engine（tesseract／paddle，不看 RTU_OCR_ENGINE）的門檻，回傳要寫進那個引擎門檻檔的內容。
    load、run 可以換成假的（測試用）。
    """
    if engine not in evaluation.ENGINES:
        raise ValueError(f"讀字引擎只能是 {'、'.join(evaluation.ENGINES)}")
    rows = evaluation.load_split(SPLIT, labels_file=labels_file)
    run = run or (lambda pixels: improved.run_improved(pixels, evidence_id="(calibrate)", sha256="(calibrate)",
                                                        thresholds=improved.NO_THRESHOLDS))
    with evaluation.using_engine(engine):
        candidates = collect_candidates(rows, run, load)
    tables = {name: threshold_table(items) for name, items in candidates.items()}
    return {
        "version": VERSIONS[engine],
        "alarm_code": choose_threshold(tables["alarm_code"]),
        "reading": choose_threshold(tables["reading"]),
        "selected_on": SPLIT,
        "selected_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "rule": f"信心 ≥ 門檻才輸出；選『輸出欄位錯誤率 ≤ {MAX_ACCEPTED_ERROR_RATE:.0%}』的門檻中最小的（grid 0.05）",
        "pipeline": pipeline_of(engine),
        "images": len(rows),
        "data_fingerprint": _rows_fingerprint(rows),
        "tables": tables,
        "candidates": candidates,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="M2 改良版：只用驗證組選信心門檻")
    parser.add_argument("--engine", choices=evaluation.ENGINES, default=evaluation.DEFAULT_ENGINE,
                        help="要選哪個讀字引擎的門檻（預設 tesseract，跟以前一樣；不看 RTU_OCR_ENGINE）")
    args = parser.parse_args(argv)
    try:
        content = calibrate(engine=args.engine)
    except ValueError as error:
        print(error, file=sys.stderr)
        return 2
    path = evaluation.thresholds_file(args.engine)
    # newline="\n"：Windows 上 write_text 預設會轉成 CRLF，指定 LF 才跟 Mac 產生的一樣
    path.write_text(json.dumps(content, ensure_ascii=False, indent=2, allow_nan=False) + "\n", encoding="utf-8",
                    newline="\n")
    for name in ("alarm_code", "reading"):
        print(f"\n【{name}】選出的門檻：{content[name]}")
        print("門檻  輸出  對  錯  錯的比例")
        for item in content["tables"][name]:
            print(f"{item['threshold']:.2f}  {item['accepted']:4d} {item['correct']:3d} {item['wrong']:3d}  "
                  f"{item['error_rate']:.1%}")
    print(f"\n已更新：{path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
