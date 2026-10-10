"""產生報告用的簡單 SVG 圖（不依賴 matplotlib，任何電腦都能重跑）。"""

from html import escape

COLORS = ["#0d6efd", "#198754", "#dc3545", "#fd7e14", "#6f42c1", "#6c757d"]
WIDTH, HEIGHT, PAD = 520, 380, 50


def _x(v: float) -> float:
    return PAD + v * (WIDTH - 2 * PAD)


def _y(v: float) -> float:
    return HEIGHT - PAD - v * (HEIGHT - 2 * PAD)


def _frame(title: str, x_label: str, y_label: str) -> list[str]:
    parts = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{WIDTH}" height="{HEIGHT + 20 * 5}" font-family="sans-serif" font-size="12">',
        '<rect width="100%" height="100%" fill="white"/>',
        f'<text x="{WIDTH / 2}" y="20" text-anchor="middle" font-size="14">{escape(title)}</text>',
        f'<rect x="{PAD}" y="{PAD}" width="{WIDTH - 2 * PAD}" height="{HEIGHT - 2 * PAD}" fill="none" stroke="#999"/>',
        f'<text x="{WIDTH / 2}" y="{HEIGHT - 12}" text-anchor="middle">{escape(x_label)}</text>',
        f'<text x="14" y="{HEIGHT / 2}" text-anchor="middle" transform="rotate(-90 14 {HEIGHT / 2})">{escape(y_label)}</text>',
    ]
    for tick in (0, 0.25, 0.5, 0.75, 1.0):
        parts.append(f'<text x="{_x(tick)}" y="{HEIGHT - PAD + 16}" text-anchor="middle">{tick:g}</text>')
        parts.append(f'<text x="{PAD - 6}" y="{_y(tick) + 4}" text-anchor="end">{tick:g}</text>')
    return parts


def _legend(parts: list[str], names: list[str]) -> None:
    for index, name in enumerate(names):
        y = HEIGHT + 10 + index * 18
        parts.append(f'<rect x="{PAD}" y="{y - 9}" width="12" height="12" fill="{COLORS[index % len(COLORS)]}"/>')
        parts.append(f'<text x="{PAD + 18}" y="{y + 1}">{escape(name)}</text>')


def line_chart(title: str, x_label: str, y_label: str, series: dict[str, list[tuple[float, float]]],
               diagonal: bool = False) -> str:
    parts = _frame(title, x_label, y_label)
    if diagonal:
        parts.append(f'<line x1="{_x(0)}" y1="{_y(0)}" x2="{_x(1)}" y2="{_y(1)}" stroke="#bbb" stroke-dasharray="4 4"/>')
    for index, points in enumerate(series.values()):
        if not points:
            continue
        path = " ".join(f"{_x(x):.1f},{_y(y):.1f}" for x, y in points)
        color = COLORS[index % len(COLORS)]
        parts.append(f'<polyline points="{path}" fill="none" stroke="{color}" stroke-width="2"/>')
        if diagonal:
            parts.extend(f'<circle cx="{_x(x):.1f}" cy="{_y(y):.1f}" r="3" fill="{color}"/>' for x, y in points)
    _legend(parts, list(series))
    parts.append("</svg>")
    return "\n".join(parts)
