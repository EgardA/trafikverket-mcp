"""Draw the benchmark chart for the README: tokens and correctness, MCP vs. raw API.

    uv run python bench/make_chart.py bench/results/<run>.json bench/grades/<run>.json [axis-max]

Give the same axis-max (in tokens, e.g. 250000) to charts that are shown side by side,
so equal bar lengths mean equal token counts across them.

The grades file is written by hand after checking each answer against Trafikverket's
recorded data, one entry per answer with the reason. Writes docs/benchmark-<model>-light.svg
and docs/benchmark-<model>-dark.svg, and prints a Markdown table to paste under the chart.
"""

from __future__ import annotations

import json
import statistics
import sys
from pathlib import Path
from xml.sax.saxutils import escape

ROOT = Path(__file__).resolve().parent.parent
DOCS = ROOT / "docs"

SHORT = {
    1: "Uppsala → Stockholm",
    2: "Göteborg: next track",
    3: "Malmö: delayed arrivals",
    4: "E4 accidents/roadworks",
    5: "Lund → Köpenhamn (Swedish)",
}

THEMES = {
    "light": {
        "surface": "#ffffff", "ink": "#191919", "ink2": "#666666", "grid": "#e7e7e7",
        "axis": "#c2c2c2", "mcp": "#257de0", "raw": "#f47230",
    },
    "dark": {
        "surface": "#191919", "ink": "#efefef", "ink2": "#9c9c9c", "grid": "#303030",
        "axis": "#474747", "mcp": "#338ced", "raw": "#e76624",
    },
}
MODES = [("mcp", "MCP server"), ("raw", "Raw API")]
FONT = 'system-ui, -apple-system, &quot;Segoe UI&quot;, sans-serif'

# Layout
W = 880
LABEL_X = 16           # question labels
BAR_X = 250            # bar baseline
BAR_W = 400            # longest bar
CORRECT_X = 720        # correctness squares
TOP = 112
BAR_H = 12
PAIR_GAP = 2           # surface gap between the two bars of a question
ROW_GAP = 18
SQ = 12


def load(results_path: str, grades_path: str):
    results = json.loads(Path(results_path).read_text(encoding="utf-8"))
    grades = {(g["q"], g["mode"], g["run"]): g["correct"]
              for g in json.loads(Path(grades_path).read_text(encoding="utf-8"))}
    model = results[0].get("model", "")
    questions = sorted({r["q"] for r in results})
    stats = {}
    for q in questions:
        for mode, _ in MODES:
            runs = sorted((r for r in results if r["q"] == q and r["mode"] == mode),
                          key=lambda r: r["run"])
            stats[(q, mode)] = {
                "tokens": statistics.mean(r["total"] for r in runs),
                "cost": statistics.mean(r["cost_usd"] for r in runs),
                "correct": [grades[(q, mode, r["run"])] for r in runs],
            }
    return model, questions, stats


def nice_ticks(top: float) -> list[int]:
    step = next(s for s in (10_000, 20_000, 25_000, 50_000, 100_000, 200_000) if top / s <= 5)
    return list(range(0, int(top) + step, step))


def bar(x: float, y: float, w: float, h: float, color: str) -> str:
    """A bar anchored at the baseline with a 4px rounded data end."""
    r = min(4, w / 2, h / 2)
    return (f'<path d="M{x},{y} H{x + w - r} Q{x + w},{y} {x + w},{y + r} V{y + h - r} '
            f'Q{x + w},{y + h} {x + w - r},{y + h} H{x} Z" fill="{color}"/>')


def svg(theme: str, model: str, questions: list[int], stats: dict, axis_max: int | None) -> str:
    c = THEMES[theme]
    row_h = 2 * BAR_H + PAIR_GAP
    plot_h = len(questions) * row_h + (len(questions) - 1) * ROW_GAP
    ticks = nice_ticks(max([axis_max or 0, *(s["tokens"] for s in stats.values())]))
    scale = BAR_W / ticks[-1]
    totals = {m: sum(stats[(q, m)]["tokens"] for q in questions) for m, _ in MODES}
    correct = {m: sum(sum(stats[(q, m)]["correct"]) for q in questions) for m, _ in MODES}
    runs = {m: sum(len(stats[(q, m)]["correct"]) for q in questions) for m, _ in MODES}
    cost = {m: sum(stats[(q, m)]["cost"] for q in questions) for m, _ in MODES}
    H = TOP + plot_h + 104

    out = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{W}" height="{H}" viewBox="0 0 {W} {H}" '
        f'font-family="{FONT}" role="img" aria-labelledby="t d">',
        f'<title id="t">Trafikverket MCP vs. raw API on {escape(model)}</title>',
        f'<desc id="d">With the MCP server, {escape(model)} used {totals["mcp"]:,.0f} tokens in total '
        f'and answered {correct["mcp"]} of {runs["mcp"]} runs correctly. Calling the raw API it used '
        f'{totals["raw"]:,.0f} tokens and answered {correct["raw"]} of {runs["raw"]} correctly.</desc>',
        f'<rect width="{W}" height="{H}" rx="8" fill="{c["surface"]}"/>',
        f'<text x="{LABEL_X}" y="34" font-size="18" font-weight="600" fill="{c["ink"]}">'
        f'Claude {escape(model.capitalize())}: Trafikverket MCP vs. raw API</text>',
        f'<text x="{LABEL_X}" y="56" font-size="13" fill="{c["ink2"]}">'
        f'Mean tokens per question over 3 runs, and how many runs gave a correct answer '
        f'(checked against Trafikverket\'s recorded data)</text>',
    ]

    # Legend
    lx = LABEL_X
    for mode, name in MODES:
        out.append(f'<rect x="{lx}" y="74" width="12" height="12" rx="2" fill="{c[mode]}"/>')
        out.append(f'<text x="{lx + 18}" y="84.5" font-size="13" fill="{c["ink"]}">{name}</text>')
        lx += 18 + len(name) * 7.4 + 24

    # Column headers
    out.append(f'<text x="{BAR_X}" y="{TOP - 10}" font-size="12" fill="{c["ink2"]}">Tokens</text>')
    out.append(f'<text x="{CORRECT_X}" y="{TOP - 10}" font-size="12" fill="{c["ink2"]}">'
               f'Correct (of 3)</text>')

    # Gridlines and ticks
    for t in ticks:
        x = BAR_X + t * scale
        color = c["axis"] if t == 0 else c["grid"]
        out.append(f'<line x1="{x}" y1="{TOP - 2}" x2="{x}" y2="{TOP + plot_h + 2}" '
                   f'stroke="{color}" stroke-width="1"/>')
        label = "0" if t == 0 else f"{t // 1000}k"
        out.append(f'<text x="{x}" y="{TOP + plot_h + 18}" font-size="11" text-anchor="middle" '
                   f'fill="{c["ink2"]}" style="font-variant-numeric: tabular-nums">{label}</text>')

    for i, q in enumerate(questions):
        y0 = TOP + i * (row_h + ROW_GAP)
        out.append(f'<text x="{LABEL_X}" y="{y0 + row_h / 2 + 4.5}" font-size="13" '
                   f'fill="{c["ink"]}">Q{q} {escape(SHORT.get(q, ""))}</text>')
        for j, (mode, name) in enumerate(MODES):
            y = y0 + j * (BAR_H + PAIR_GAP)
            s = stats[(q, mode)]
            w = max(s["tokens"] * scale, 2)
            out.append(f'<g><title>Q{q} · {name}: {s["tokens"]:,.0f} tokens on average, '
                       f'{sum(s["correct"])}/3 correct</title>')
            out.append(bar(BAR_X, y, w, BAR_H, c[mode]))
            out.append(f'<text x="{BAR_X + w + 6}" y="{y + BAR_H - 2}" font-size="11" '
                       f'fill="{c["ink2"]}" style="font-variant-numeric: tabular-nums">'
                       f'{s["tokens"] / 1000:,.0f}k</text></g>')
            # Correctness: filled square = correct run, outline = wrong.
            for k, ok in enumerate(s["correct"]):
                x = CORRECT_X + k * (SQ + 4)
                if ok:
                    out.append(f'<rect x="{x}" y="{y}" width="{SQ}" height="{SQ}" rx="2" fill="{c[mode]}"/>')
                else:
                    out.append(f'<rect x="{x + 0.75}" y="{y + 0.75}" width="{SQ - 1.5}" '
                               f'height="{SQ - 1.5}" rx="2" fill="none" stroke="{c[mode]}" '
                               f'stroke-width="1.5"/>')
            out.append(f'<text x="{CORRECT_X + 3 * (SQ + 4) + 6}" y="{y + BAR_H - 2}" font-size="11" '
                       f'fill="{c["ink2"]}">{sum(s["correct"])}/3</text>')

    # Totals
    ty = TOP + plot_h + 50
    out.append(f'<line x1="{LABEL_X}" y1="{ty - 18}" x2="{W - 16}" y2="{ty - 18}" '
               f'stroke="{c["grid"]}" stroke-width="1"/>')
    for j, (mode, name) in enumerate(MODES):
        y = ty + j * 22
        out.append(f'<rect x="{LABEL_X}" y="{y - 10}" width="12" height="12" rx="2" fill="{c[mode]}"/>')
        out.append(
            f'<text x="{LABEL_X + 18}" y="{y}" font-size="13" fill="{c["ink"]}">'
            f'<tspan font-weight="600">{name}</tspan>'
            f'<tspan fill="{c["ink2"]}">  ·  {totals[mode]:,.0f} tokens  ·  '
            f'${cost[mode]:.3f} API-equivalent  ·  {correct[mode]}/{runs[mode]} correct</tspan></text>')
    ratio = totals["raw"] / totals["mcp"]
    out.append(f'<text x="{W - 16}" y="{ty + 11}" font-size="22" font-weight="600" text-anchor="end" '
               f'fill="{c["ink"]}">{ratio:.1f}× fewer tokens</text>')
    out.append(f'<text x="{W - 16}" y="{ty + 30}" font-size="12" text-anchor="end" '
               f'fill="{c["ink2"]}">with the MCP server</text>')
    out.append("</svg>")
    return "\n".join(out)


def table(questions: list[int], stats: dict) -> str:
    lines = ["| Question | MCP tokens | Raw API tokens | MCP correct | Raw API correct |",
             "|---|---:|---:|:-:|:-:|"]
    for q in questions:
        m, r = stats[(q, "mcp")], stats[(q, "raw")]
        lines.append(f"| Q{q} {SHORT.get(q, '')} | {m['tokens']:,.0f} | {r['tokens']:,.0f} | "
                     f"{sum(m['correct'])}/3 | {sum(r['correct'])}/3 |")
    tot = {mode: (sum(stats[(q, mode)]["tokens"] for q in questions),
                  sum(sum(stats[(q, mode)]["correct"]) for q in questions)) for mode, _ in MODES}
    n = 3 * len(questions)
    lines.append(f"| **Total** | **{tot['mcp'][0]:,.0f}** | **{tot['raw'][0]:,.0f}** | "
                 f"**{tot['mcp'][1]}/{n}** | **{tot['raw'][1]}/{n}** |")
    return "\n".join(lines)


def main() -> None:
    if len(sys.argv) not in (3, 4):
        sys.exit(__doc__)
    model, questions, stats = load(sys.argv[1], sys.argv[2])
    axis_max = int(sys.argv[3]) if len(sys.argv) == 4 else None
    DOCS.mkdir(exist_ok=True)
    for theme in THEMES:
        path = DOCS / f"benchmark-{model}-{theme}.svg"
        path.write_text(svg(theme, model, questions, stats, axis_max), encoding="utf-8")
    sys.stdout.reconfigure(encoding="utf-8")
    print(table(questions, stats))


if __name__ == "__main__":
    main()
