"""
Golden Case 001 步驟 3 的面板圖（組長；docs/06 第 9 節）

用 M2 資料工廠同一套畫法（generate_m2.py 的版面 A、配色 1，跟原本用的 M2-CLEAN-002 一樣）畫一張 Golden Case 專用的合成圖。
圖上的設備、警報碼、讀數都照 golden_case.json 步驟 3 的預期結果：
- 讀數跟步驟 4 的 M3 感測片段最後一筆一樣（外氣風門卡在全開 100%），整個故事前後對得上
- 警報碼用 E23：M2 開發用的示範代碼。ReliaTel 手冊裡真的有 E-05、E-07、E-12，用那些拿去查手冊會查到不相干的故障

重畫一次（在 rtu-maintenance-platform 資料夾裡）：
    python -m data_factory.generators.golden_case_panel
改了預期結果就要重畫，並把印出來的 SHA-256 更新到 golden_case.json 的 assets。
"""

import hashlib
import json
import struct
import zlib
from pathlib import Path
from typing import Any

from data_factory.generators.generate_m2 import BACKGROUNDS, Canvas, _draw_panel

ROOT = Path(__file__).resolve().parents[2]
FIXTURE = ROOT / "fixtures" / "golden_case_001"
LAYOUT_ID, THEME = "A", 1  # 跟原本的 M2-CLEAN-002 一樣
UNITS = {"SAT": "C", "RAT": "C", "OAD": "%"}


def _panel_step() -> dict[str, Any]:
    case = json.loads((FIXTURE / "golden_case.json").read_text(encoding="utf-8"))
    return next(step for step in case["steps"] if step["module"] == "M2")


def _status_on_panel(expected: dict[str, Any]) -> str:
    """面板上「STATUS ×××」那一行：預期寫在 full_text_contains（M2 沒有 status 這個結構化欄位，組長 10/16 分開核對）。"""
    phrase = next(text for text in expected["full_text_contains"] if text.startswith("STATUS "))
    return phrase.split(" ", 1)[1]


def panel_values() -> dict[str, Any]:
    """golden_case.json 步驟 3 的預期結果 → 要畫在面板上的內容（設備是上傳時帶的關聯資料，面板上也畫同一台）。"""
    expected = _panel_step()["expected"]
    return {"asset_id": expected["asset_id"], "alarm_code": expected["alarm_code"], "status": _status_on_panel(expected),
            "readings": [{"name": name, "value": value, "unit": UNITS[name]}
                         for name, value in expected["readings"].items()]}


def render(path: Path) -> Path:
    """畫面板圖，存成 PNG。"""
    canvas = Canvas(color=BACKGROUNDS[THEME])
    _draw_panel(canvas, panel_values(), LAYOUT_ID, THEME)
    canvas.write_png(path)
    return path


def pixels(path: Path) -> bytes:
    """PNG 裡的畫面內容（解壓縮後的像素）。不同電腦的壓縮結果可能不一樣，比對畫面要比這個。"""
    data, compressed, offset = path.read_bytes(), b"", 8
    while offset < len(data):
        (length,), kind = struct.unpack(">I", data[offset:offset + 4]), data[offset + 4:offset + 8]
        if kind == b"IDAT":
            compressed += data[offset + 8:offset + 8 + length]
        offset += 12 + length
    return zlib.decompress(compressed)


def main() -> int:
    path = render(FIXTURE / _panel_step()["input"]["image"])
    print(f"已畫好 {path.relative_to(ROOT).as_posix()}，SHA-256：{hashlib.sha256(path.read_bytes()).hexdigest()}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
