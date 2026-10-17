"""
M2 第二次獨立驗收（acceptance-v002-run1）：從已保存的 report.json 畫 REPORT 第 12 節的圖（SVG），不重跑照片或驗收。

    python app/modules/evidence_ocr/reports/acceptance_v002_run1/make_charts.py

- 只讀同一個資料夾的 report.json（#113 正式批次的結果），輸出 accuracy.svg、latency.svg
- 只畫三種自動方法；人工框選是參考，不畫進來（REPORT 另外用表列）
- 不用 matplotlib（主程式環境沒有），直接寫 SVG 文字，GitHub 上就能看
"""

import json
from pathlib import Path

HERE = Path(__file__).resolve().parent
METHODS = (("baseline_tesseract", "baseline（原圖 Tesseract）", "#9aa0a6"),
           ("improved_tesseract", "Tesseract 改良版", "#4c78a8"),
           ("improved_paddle", "Paddle 改良版", "#f58518"))
FONT = "font-family='Noto Sans TC, Microsoft JhengHei, PingFang TC, sans-serif'"


def load_scored(path: Path = HERE / "report.json") -> dict:
    """讀 report.json 的 scored（三種自動方法的分子分母）。"""
    return json.loads(path.read_text(encoding="utf-8"))["scored"]


def accuracy_items(scored: dict) -> list[tuple[str, str, float | None, dict]]:
    """
    要畫的四個指標：(名稱, 門檻說明, 門檻值 %, {方法: (百分比, 分子/分母)})。
    CER 越低越好，跟其他三項方向相反，所以分開一組、門檻線標「≤」。
    """
    def pick(key):
        return {method: (None if scored[method][key]["rate"] is None else scored[method][key]["rate"] * 100,
                         scored[method][key]["exact"]) for method, _, _ in METHODS}

    return [("警報碼正確率", "≥ 90%", 90.0, pick("alarm_accuracy")),
            ("數值＋單位正確率", "≥ 85%", 85.0, pick("reading_accuracy")),
            ("不可讀照片召回率", "≥ 90%", 90.0, pick("unreadable_recall")),
            ("完整文字 CER（越低越好）", "≤ 12%", 12.0, pick("cer_whole"))]


def _bar_group_svg(title: str, groups: list[tuple[str, str, float | None, dict]], unit: str, y_max: float,
                   height: int = 360) -> str:
    """
    畫一張分組長條圖：每組三根（三種方法），每組一條門檻虛線；長條上方寫數值和分子/分母。
    沒有數值（例如分母 0）的畫一個「無法判定」標記，不畫成 0。
    """
    width = max(660, 180 + len(groups) * 210)       # 至少要放得下標題和三個圖例
    top, bottom, left = 56, 70, 56
    plot_h = height - top - bottom

    def y(value: float) -> float:
        return top + plot_h * (1 - value / y_max)

    parts = [f"<svg xmlns='http://www.w3.org/2000/svg' width='{width}' height='{height}' viewBox='0 0 {width} {height}' {FONT}>",
             f"<rect width='{width}' height='{height}' fill='#ffffff'/>",
             f"<text x='{left}' y='28' font-size='17' font-weight='bold' fill='#202124'>{title}</text>"]
    # 圖例
    for index, (_, label, color) in enumerate(METHODS):
        x = left + index * 190
        parts.append(f"<rect x='{x}' y='{height - 26}' width='12' height='12' fill='{color}'/>"
                     f"<text x='{x + 18}' y='{height - 16}' font-size='12' fill='#3c4043'>{label}</text>")
    # 格線
    for step in range(0, int(y_max) + 1, int(y_max // 4) or 1):
        parts.append(f"<line x1='{left}' x2='{width - 20}' y1='{y(step):.1f}' y2='{y(step):.1f}' stroke='#e8eaed'/>"
                     f"<text x='{left - 8}' y='{y(step) + 4:.1f}' font-size='11' text-anchor='end' fill='#5f6368'>{step}{unit}</text>")
    for group_index, (name, rule, threshold, values) in enumerate(groups):
        x0 = left + 20 + group_index * 210
        for bar_index, (method, _, color) in enumerate(METHODS):
            value, exact = values[method]
            x = x0 + bar_index * 52
            if value is None:
                parts.append(f"<text x='{x + 20}' y='{y(0) - 8:.1f}' font-size='10' text-anchor='middle' fill='#5f6368'>無法判定</text>")
                continue
            parts.append(f"<rect x='{x}' y='{y(value):.1f}' width='40' height='{y(0) - y(value):.1f}' fill='{color}'/>"
                         f"<text x='{x + 20}' y='{y(value) - 18:.1f}' font-size='11' text-anchor='middle' fill='#202124'>{value:.1f}{unit}</text>"
                         f"<text x='{x + 20}' y='{y(value) - 5:.1f}' font-size='9' text-anchor='middle' fill='#5f6368'>{exact}</text>")
        if threshold is not None:
            parts.append(f"<line x1='{x0 - 6}' x2='{x0 + 158}' y1='{y(threshold):.1f}' y2='{y(threshold):.1f}' "
                         f"stroke='#d93025' stroke-dasharray='5 3' stroke-width='1.5'/>")
        parts.append(f"<text x='{x0 + 76}' y='{y(0) + 18:.1f}' font-size='12' text-anchor='middle' fill='#202124'>{name}</text>"
                     f"<text x='{x0 + 76}' y='{y(0) + 33:.1f}' font-size='11' text-anchor='middle' fill='#d93025'>門檻 {rule}</text>")
    parts.append("</svg>")
    return "".join(parts)


def accuracy_svg(scored: dict) -> str:
    return _bar_group_svg("acceptance-v002-run1：三種自動方法（同一批 30 張，紅色虛線是契約門檻）",
                          accuracy_items(scored), "%", 100.0, height=400)


def latency_svg(scored: dict) -> str:
    """暖機後單張 p95（秒），門檻 5 秒。"""
    values = {method: (scored[method]["latency_ms"]["p95"] / 1000, f"中位數 {scored[method]['latency_ms']['median'] / 1000:.2f} 秒")
              for method, _, _ in METHODS}
    return _bar_group_svg("正式 Mac 暖機後單張 p95（秒，紅色虛線 = 5 秒門檻）",
                          [("單張 p95", "≤ 5 秒", 5.0, values)], " 秒", 6.0, height=340)


def main() -> int:
    scored = load_scored()
    (HERE / "accuracy.svg").write_text(accuracy_svg(scored), encoding="utf-8")
    (HERE / "latency.svg").write_text(latency_svg(scored), encoding="utf-8")
    print(f"→ {HERE / 'accuracy.svg'}、{HERE / 'latency.svg'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
