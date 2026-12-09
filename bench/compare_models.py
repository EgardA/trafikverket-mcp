"""Compare benchmark results across models (e.g. Sonnet vs. Haiku).

Give it the result JSON files that compare_tokens.py wrote, one per model:

    uv run python bench/compare_models.py bench/results/A.json bench/results/B.json

Writes bench/results/models-<timestamp>.md and prints its path.
"""

from __future__ import annotations

import json
import statistics
import sys
from collections import defaultdict
from datetime import datetime
from pathlib import Path

RESULTS_DIR = Path(__file__).resolve().parent / "results"


def load(paths: list[str]) -> list[dict]:
    rows = []
    for path in paths:
        for r in json.loads(Path(path).read_text(encoding="utf-8")):
            r.setdefault("model", Path(path).stem)
            rows.append(r)
    return rows


def main() -> None:
    if len(sys.argv) < 3:
        sys.exit(__doc__)
    rows = load(sys.argv[1:])
    models = list(dict.fromkeys(r["model"] for r in rows))
    questions = sorted({r["q"] for r in rows})
    text = {r["q"]: r.get("question", "") for r in rows}

    # (model, mode, q) -> successful runs
    groups: dict[tuple, list[dict]] = defaultdict(list)
    attempts: dict[tuple, int] = defaultdict(int)
    for r in rows:
        key = (r["model"], r["mode"], r["q"])
        attempts[key] += 1
        if not r["error"]:
            groups[key].append(r)

    def mean(model: str, mode: str, q: int, field: str) -> float | None:
        runs = groups.get((model, mode, q))
        return statistics.mean(r[field] for r in runs) if runs else None

    lines = [f"# Model comparison: {' vs. '.join(models)}", "",
             f"Generated {datetime.now():%Y-%m-%d %H:%M} from {len(rows)} runs. "
             "Means over successful runs; cost is API-equivalent USD (billed to your subscription, not the API).", ""]

    # Overview: one row per model and mode.
    lines += ["## Totals (sum of per-question means)", "",
              "| Model | Mode | Tokens | Output tokens | Turns | API-equiv. cost | Time (s) | Runs ok |",
              "|---|---|---:|---:|---:|---:|---:|:-:|"]
    totals: dict[tuple, dict] = {}
    for model in models:
        for mode in ("mcp", "raw"):
            t = {f: sum(mean(model, mode, q, f) or 0 for q in questions)
                 for f in ("total", "output", "turns", "cost_usd", "seconds")}
            ok = sum(len(groups.get((model, mode, q), [])) for q in questions)
            n = sum(attempts.get((model, mode, q), 0) for q in questions)
            totals[(model, mode)] = t
            lines.append(f"| {model} | {mode} | {t['total']:,.0f} | {t['output']:,.0f} | {t['turns']:.1f} | "
                         f"{t['cost_usd']:.4f} | {t['seconds']:.0f} | {ok}/{n} |")

    lines += ["", "## MCP savings by model", "",
              "| Model | Raw / MCP tokens | Raw / MCP cost |", "|---|---:|---:|"]
    for model in models:
        m, r = totals[(model, "mcp")], totals[(model, "raw")]
        if m["total"] and m["cost_usd"]:
            lines.append(f"| {model} | {r['total'] / m['total']:.1f}x | {r['cost_usd'] / m['cost_usd']:.1f}x |")

    lines += ["", "## Per question: mean tokens (API-equiv. cost)", "",
              "| # | Question | " + " | ".join(f"{m} MCP | {m} raw" for m in models) + " |",
              "|---|---|" + "---:|" * (2 * len(models))]
    for q in questions:
        cells = []
        for model in models:
            for mode in ("mcp", "raw"):
                tok, cost = mean(model, mode, q, "total"), mean(model, mode, q, "cost_usd")
                ok, n = len(groups.get((model, mode, q), [])), attempts.get((model, mode, q), 0)
                flag = "" if ok == n else f" ⚠️{ok}/{n}"
                cells.append(f"{tok:,.0f} (${cost:.4f}){flag}" if tok is not None else f"-{flag}")
        lines.append(f"| {q} | {text[q][:50]} | " + " | ".join(cells) + " |")

    lines += ["", "## Answers side by side (run 1)", ""]
    for q in questions:
        lines += [f"### Q{q}: {text[q]}", ""]
        for model in models:
            for mode in ("mcp", "raw"):
                first = next((r for r in rows if r["model"] == model and r["mode"] == mode
                              and r["q"] == q and r["run"] == 1), None)
                if first:
                    answer = (first["answer"] or "").strip().replace("\n", "\n> ")
                    lines += [f"**{model} · {mode}**", "", f"> {answer}", ""]

    out = RESULTS_DIR / f"models-{datetime.now():%Y%m%d-%H%M%S}.md"
    out.write_text("\n".join(lines), encoding="utf-8")
    print(out)


if __name__ == "__main__":
    main()
