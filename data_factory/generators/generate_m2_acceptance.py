"""
M2 第二次獨立驗收（acceptance-v002）的新畫面、拍攝清單與標註骨架（組長 2026-10-16 定案方案，
app/modules/evidence_ocr/ACCEPTANCE_V002.md）

    python -m data_factory.generators.generate_m2_acceptance --out <新的空資料夾>      重畫一次（只能寫到新的空資料夾）

防覆寫：輸出資料夾裡已經有任何檔案（圖片、人工標註、METHOD_LOCK.json、SEALED.json…）就拒絕、什麼都不寫；
也不能寫進 data_factory/releases/acceptance-v002 裡面。提交的資料夾不用、也不能重畫。

產生的東西：
- 20 個新的可讀畫面（同一套畫法：generate_m2.py 的版面、配色、5×7 點陣字）
  - 01～10 直接輸出成乾淨圖 images/clean/m2acc_clean_XX.png
  - 11～20 是給閔暄手機拍的拍攝目標 capture_targets/m2acc_target_XX.png
  - 至少 15 個有警報碼；警報碼全部是沒用過的新代碼（NEW_ALARMS）；外氣風門開度避開 draft-v001 產生器用過的值
    （EXISTING_OAD_VALUES），所以整張內容一定不會跟既有照片一樣。設備代碼、單一讀值可以重複。
- 一張「螢幕開著但空白」的拍攝目標（空白螢幕負例用）
- labels.jsonl：30 筆標註骨架（docs/02 第 6.3 節，欄位跟 draft-v001 一樣）
  - 乾淨圖 10 筆：答案由畫法算出，manual_review 還是 pending（閔暄核對後才確認）
  - 手機照 10 筆、不可讀／無關 10 筆：file_status 是 pending_capture，拍好後用 label_app 標螢幕四角與品質
- 同一個畫面拍出來的照片（可讀照和拍壞的負例）用同一個 source_scene_id，不當成不同設備的獨立證據

內容由固定的亂數種子（SEED）決定，重畫一次一模一樣；測試會比對提交的圖片和標註骨架的 SHA-256（tests/data_factory/test_m2_acceptance_targets.py）。
"""

import argparse
import json
import random
import sys
from pathlib import Path
from typing import Any

from data_factory.generators.generate_m2 import BACKGROUNDS, Canvas, _draw_panel

ROOT = Path(__file__).resolve().parents[2]
DATASET_ID = "acceptance-v002"
RELEASE_DIR = ROOT / "data_factory" / "releases" / DATASET_ID   # 提交的正式資料夾（m2/ 在裡面），產生器不寫進來
SEED = 20261016
# 新的示範警報碼：不用 draft-v001 開發／驗證（E07、E12、E23）、鎖定測試（E05、E18、E31）用過的，
# 也不用 ReliaTel 手冊裡真的有的 E05、E07、E12（拿去查手冊會查到不相干的故障）
NEW_ALARMS = ("E09", "E14", "E16", "E21", "E27", "E33", "E36", "E39")
# draft-v001 產生器（generate_m2._panel_values）的外氣風門開度只有這四個值；新畫面避開，整張內容就不會照搬
EXISTING_OAD_VALUES = {5, 22, 35, 48}
NO_ALARM_SCREENS = (7, 10, 15, 19)        # 這 4 個畫面沒有警報碼（ALARM NONE），其他 16 個有
ORIGIN_CLEAN = "自製合成畫面（data_factory/generators/generate_m2_acceptance.py），無第三方版權"
ORIGIN_PHONE = "手機實拍新的拍攝目標（自行拍攝，無第三方版權）"
ORIGIN_NEGATIVE = "手機實拍負例（自行拍攝，無第三方版權）"

# 10 張手機照的拍法（CAPTURE.md 的角度、遠近、光線，每張組合都不同）；建議的品質問題照實際照片在標註頁改
PHONE_CAPTURE = {
    11: ("正面", "近（面板佔畫面約 80%）", "一般室內燈"),
    12: ("左斜約 20°", "中（約 50%）", "關大燈，只剩螢幕光"),
    13: ("右斜約 20°", "遠（約 30%）", "螢幕亮度調到約 30%"),
    14: ("由下往上約 15°", "近（面板佔畫面約 80%）", "檯燈或窗光造成反光（不要蓋到字）"),
    15: ("由上往下約 15°", "中（約 50%）", "一般室內燈"),
    16: ("正面", "遠（約 30%）", "關大燈，只剩螢幕光"),
    17: ("左斜約 20°", "近（面板佔畫面約 80%）", "螢幕亮度調到約 30%"),
    18: ("右斜約 20°", "中（約 50%）", "檯燈或窗光造成反光（不要蓋到字）"),
    19: ("由下往上約 15°", "遠（約 30%）", "一般室內燈"),
    20: ("由上往下約 15°", "近（面板佔畫面約 80%）", "關大燈，只剩螢幕光"),
}
# 10 張不可讀／無關：編號 → (種類, 要顯示的畫面編號或 None, 拍攝要求)
NEGATIVE_CAPTURE = {
    21: ("blur", 11, "顯示目標 11，拍的時候手晃或沒對焦，拍到人也讀不出字"),
    22: ("blur", 12, "顯示目標 12，對焦在背景（螢幕整個糊掉），人也讀不出字"),
    23: ("overexposed", 13, "顯示目標 13，螢幕亮度調到最高、正對強光或曝光補償拉到最亮，字被洗白讀不出來"),
    24: ("cropped", 14, "顯示目標 14，構圖只拍到螢幕的一角（大半在照片外），讀不到完整內容"),
    25: ("glare", 15, "顯示目標 15，用檯燈或窗光在螢幕上造成大片反光，蓋住警報碼和讀值"),
    26: ("blank", None, "螢幕關掉（黑畫面），拍整個面板"),
    27: ("blank", "white", "全螢幕顯示 capture_targets/m2acc_blank_27.png（空白畫面），拍整個面板"),
    28: ("unrelated", None, "跟設備無關：辦公室門牌或公告"),
    29: ("unrelated", None, "跟設備無關：桌上的物品（鍵盤、水杯等）"),
    30: ("unrelated", None, "跟設備無關：白板或牆上的海報"),
}
NEGATIVE_ISSUES = {"blur": ["blur"], "overexposed": ["overexposed"], "cropped": ["cropped"], "glare": ["glare"],
                   "blank": ["blank"], "unrelated": []}


def _values(number: int) -> dict[str, Any]:
    """第 number 個畫面的內容（固定種子；每個畫面自己一個亂數，改一個不會影響其他）。"""
    rng = random.Random(f"{SEED}-{number}")
    alarm = None if number in NO_ALARM_SCREENS else NEW_ALARMS[(number - 1) % len(NEW_ALARMS)]
    oad = rng.choice([value for value in range(0, 101) if value not in EXISTING_OAD_VALUES])
    return {
        "asset_id": f"RTU-{rng.randint(1, 30):02d}",
        "alarm_code": alarm,
        "status": "FAULT" if alarm else "NORMAL",
        "readings": [
            {"name": "SAT", "value": round(rng.uniform(10.0, 16.9), 1), "unit": "C"},
            {"name": "RAT", "value": round(rng.uniform(19.0, 27.9), 1), "unit": "C"},
            {"name": "OAD", "value": oad, "unit": "%"},
        ],
    }


def screens() -> list[dict[str, Any]]:
    """20 個新畫面：版面 A／B 交替、配色 0～4 輪流；01～10 是乾淨圖、11～20 是拍攝目標。"""
    result = []
    for number in range(1, 21):
        layout, theme = ("A" if number % 2 else "B"), number % len(BACKGROUNDS)
        values = _values(number)
        canvas = Canvas(color=BACKGROUNDS[theme])
        annotation = _draw_panel(canvas, values, layout, theme)
        use = "clean" if number <= 10 else "phone"
        result.append({
            "number": number, "use": use, "layout": layout, "theme": theme, "values": values,
            "annotation": annotation, "canvas": canvas,
            "image_id": f"M2-ACC2-{'CLEAN' if use == 'clean' else 'PHONE'}-{number:02d}",
            "source_scene_id": f"M2-ACC2-SRC-{number:02d}",
            "path": (Path("images/clean") / f"m2acc_clean_{number:02d}.png" if use == "clean"
                     else Path("capture_targets") / f"m2acc_target_{number:02d}.png"),
        })
    return result


def _pending_review() -> dict[str, Any]:
    return {"status": "pending", "reviewer": None, "notes": None}


def _clean_row(screen: dict[str, Any]) -> dict[str, Any]:
    annotation, values = screen["annotation"], screen["values"]
    return {
        "augmentation": None,
        "file_path": screen["path"].as_posix(),
        "file_status": "ready",
        "ground_truth": {"alarm_code": values["alarm_code"], "asset_id": values["asset_id"],
                         "normalized_text": annotation["normalized_text"], "readings": annotation["readings"],
                         "screen_region": annotation["screen_region"], "status": values["status"],
                         "text_regions": annotation["text_regions"]},
        "image_id": screen["image_id"],
        "kind": "clean_generated",
        "manual_review": _pending_review(),
        "origin": ORIGIN_CLEAN,
        "quality_issues": [],
        "quality_status": "readable",
        "screen_template_id": f"{screen['layout']}{screen['theme']}",
        "source_scene_id": screen["source_scene_id"],
        "split": DATASET_ID,
        "synthetic": True,
    }


def _phone_row(screen: dict[str, Any]) -> dict[str, Any]:
    annotation, values = screen["annotation"], screen["values"]
    angle, distance, light = PHONE_CAPTURE[screen["number"]]
    suggested = (["skew"] if angle != "正面" else []) + (["glare"] if "反光" in light else [])
    instruction = f"全螢幕顯示 {screen['path'].as_posix()} 後拍一次：{angle}、{distance}、{light}；面板 4 個角都要拍進去，人眼要讀得清楚"
    return {
        "augmentation": None,
        "capture": {"angle": angle, "distance": distance, "light": light, "instruction": instruction,
                    "suggested_quality_issues": suggested},
        "capture_batch": DATASET_ID,
        "capture_instruction": instruction,
        "capture_target_path": screen["path"].as_posix(),
        "file_path": f"images/phone/m2acc_phone_{screen['number']:02d}.jpeg",
        "file_status": "pending_capture",
        "ground_truth": {"alarm_code": values["alarm_code"], "asset_id": values["asset_id"], "bbox_pending_human_label": True,
                         "normalized_text": annotation["normalized_text"],
                         "readings": [{**{key: item[key] for key in ("name", "value", "unit")}, "bbox": None}
                                      for item in annotation["readings"]],
                         "reference_text_regions": annotation["text_regions"], "screen_region": None,
                         "status": values["status"], "text_regions": []},
        "image_id": screen["image_id"],
        "kind": "phone_recapture",
        "manual_review": _pending_review(),
        "origin": ORIGIN_PHONE,
        "quality_issues": suggested,
        "quality_status": "readable",
        "screen_template_id": f"{screen['layout']}{screen['theme']}",
        "source_scene_id": screen["source_scene_id"],
        "split": DATASET_ID,
        "synthetic": False,
    }


def _negative_row(number: int, phone: dict[int, dict[str, Any]]) -> dict[str, Any]:
    kind, shows, instruction = NEGATIVE_CAPTURE[number]
    target = phone.get(shows) if isinstance(shows, int) else None
    row = {
        "augmentation": None,
        "capture": {"instruction": instruction},
        "capture_batch": DATASET_ID,
        "file_path": f"images/negative/m2acc_negative_{number:02d}.jpeg",
        "file_status": "pending_capture",
        "ground_truth": {"alarm_code": None, "normalized_text": "", "readings": [], "screen_region": None, "text_regions": []},
        "image_id": f"M2-ACC2-NEG-{number:02d}",
        "kind": "negative",
        "manual_review": _pending_review(),
        "negative_kind": kind,
        # 新批次的負例種類照拍攝清單固定（過曝、截斷也照實記），不在標註頁改成 draft-v001 的三種替換類別
        "negative_kind_fixed": True,
        "origin": ORIGIN_NEGATIVE,
        "quality_issues": NEGATIVE_ISSUES[kind],
        "quality_status": "unrelated" if kind == "unrelated" else "needs_recapture",
        "screen_template_id": target and f"{target['layout']}{target['theme']}",
        # 拍某一個目標畫面拍壞的，跟那個畫面同一個來源；其他每張自己一個來源
        "source_scene_id": target["source_scene_id"] if target else f"M2-ACC2-SRC-NEG-{number:02d}",
        "split": DATASET_ID,
        "synthetic": False,
    }
    if target:
        row["capture_target_path"] = target["path"].as_posix()
    elif shows == "white":
        row["capture_target_path"] = f"capture_targets/m2acc_blank_{number:02d}.png"
    return row


class OutputRefused(Exception):
    """輸出資料夾已經有資料，或在正式資料夾裡面：拒絕寫入，原檔不動。"""


def check_output(output_dir: Path) -> None:
    """任何寫入前先檢查：只能寫到正式資料夾以外、還不存在或完全空的資料夾。"""
    target = output_dir.resolve()
    release = RELEASE_DIR.resolve()
    if target == release or release in target.parents:
        raise OutputRefused(f"{output_dir} 在正式資料夾 {RELEASE_DIR} 裡面；重畫請用新的空資料夾")
    if target.exists() and (not target.is_dir() or any(target.iterdir())):
        found = sorted(path.name for path in target.iterdir()) if target.is_dir() else [target.name]
        listed = "、".join(found[:5]) + ("等" if len(found) > 5 else "")
        raise OutputRefused(f"{output_dir} 已有資料（{listed}），不覆寫；重畫請用新的空資料夾")


def generate(output_dir: Path) -> list[dict[str, Any]]:
    """畫 20 個畫面和空白目標，寫 labels.jsonl；回傳 30 筆標註。output_dir 要是新的空資料夾。"""
    check_output(output_dir)
    all_screens = screens()
    for screen in all_screens:
        screen["canvas"].write_png(output_dir / screen["path"])
    Canvas(color=(200, 200, 200)).write_png(output_dir / "capture_targets" / "m2acc_blank_27.png")
    phone = {screen["number"]: screen for screen in all_screens if screen["use"] == "phone"}
    rows = ([_clean_row(screen) for screen in all_screens if screen["use"] == "clean"]
            + [_phone_row(screen) for screen in all_screens if screen["use"] == "phone"]
            + [_negative_row(number, phone) for number in sorted(NEGATIVE_CAPTURE)])
    output_dir.mkdir(parents=True, exist_ok=True)
    with (output_dir / "labels.jsonl").open("x", encoding="utf-8") as handle:
        handle.write("".join(json.dumps(row, ensure_ascii=False, sort_keys=True) + "\n" for row in rows))
    return rows


def main() -> int:
    parser = argparse.ArgumentParser(description="重畫 acceptance-v002 的畫面與標註骨架（只寫到新的空資料夾）")
    parser.add_argument("--out", type=Path, required=True, help="新的空資料夾（不能在 data_factory/releases/acceptance-v002 裡面）")
    args = parser.parse_args()
    try:
        rows = generate(args.out)
    except OutputRefused as error:
        print(f"拒絕：{error}", file=sys.stderr)
        return 1
    print(f"已寫入 {args.out}：{len(rows)} 筆標註骨架（乾淨圖 10、手機照 10、不可讀／無關 10）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
