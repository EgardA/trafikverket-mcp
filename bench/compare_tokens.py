"""Compare token usage: answering traffic questions with the MCP server vs. without it.

Each question is sent to headless Claude Code (`claude -p`) twice:

  mcp  - only this repo's MCP tools are available (no built-in tools).
  raw  - no MCP; Claude gets Bash (curl) and WebFetch, the API endpoint and the
         key in $TRAFIKVERKET_API_KEY, and must write Trafikverket's XML queries itself.

Usage numbers come from the JSON that `claude -p --output-format json` prints.

    uv run python bench/compare_tokens.py                 # all questions, both modes
    uv run python bench/compare_tokens.py --model haiku --runs 3
    uv run python bench/compare_tokens.py --only 1 --modes raw

Needs TRAFIKVERKET_API_KEY in the environment or in .env, and a logged-in `claude` CLI.
Runs use your claude.ai subscription login (Anthropic API keys are removed from the
child environment), so they count toward your plan's usage limits, not API billing.
The "cost" columns are what the same tokens would cost at API prices, for comparison.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import statistics
import subprocess
import sys
import tempfile
import time
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
RESULTS_DIR = ROOT / "bench" / "results"

QUESTIONS = [
    "When are the next three trains from Uppsala to Stockholm Central, and are any delayed?",
    "Which track does the next departure from Göteborg Central leave from?",
    "List the trains arriving at Malmö Central in the next hour that are delayed or cancelled.",
    "Are there any accidents or roadworks on the E4 in Stockholm county right now?",
    "När måste jag senast åka ifrån Lund C för att hinna med att ta ett tåg från Malmö C till Köpenhamn?",
]

RAW_PROMPT = """\
You have no special tools for this. Use Trafikverket's open data API directly.
Endpoint: POST XML to https://api.trafikinfo.trafikverket.se/v2/data.json
(Content-Type: text/xml). The API key is in the environment variable
TRAFIKVERKET_API_KEY; pass it with <LOGIN authenticationkey="..."/>.
Documentation: https://data.trafikverket.se/documentation
Answer the question concisely for a traveller."""

MCP_PROMPT = "Answer the question concisely for a traveller."


def load_api_key() -> str:
    key = os.environ.get("TRAFIKVERKET_API_KEY")
    env_file = ROOT / ".env"
    if not key and env_file.exists():
        for line in env_file.read_text(encoding="utf-8").splitlines():
            name, _, value = line.partition("=")
            if name.strip() == "TRAFIKVERKET_API_KEY":
                key = value.strip().strip('"').strip("'")
    if not key:
        sys.exit("TRAFIKVERKET_API_KEY is not set (environment or .env).")
    return key


def mcp_config(path: Path, api_key: str) -> None:
    uv = shutil.which("uv") or "uv"
    config = {
        "mcpServers": {
            "trafikverket": {
                "command": uv,
                "args": ["run", "--directory", str(ROOT), "trafikverket-mcp"],
                "env": {"TRAFIKVERKET_API_KEY": api_key},
            }
        }
    }
    path.write_text(json.dumps(config), encoding="utf-8")


def command(mode: str, question: str, model: str, config_path: Path) -> list[str]:
    claude = shutil.which("claude") or "claude"
    base = [
        claude, "-p", question,
        "--output-format", "json",
        "--model", model,
        "--no-session-persistence",
        "--strict-mcp-config",
        "--max-turns", "25",
    ]
    if mode == "mcp":
        return base + [
            "--mcp-config", str(config_path),
            "--tools", "",
            "--allowedTools", "mcp__trafikverket__*",
            "--append-system-prompt", MCP_PROMPT,
        ]
    return base + [
        "--tools", "Bash,WebFetch",
        "--allowedTools", "Bash", "WebFetch",
        "--append-system-prompt", RAW_PROMPT,
    ]


def summarize(raw: dict) -> dict:
    """Totals across every model the run used (Claude Code may call a small model on the side)."""
    totals = {"input": 0, "cache_write": 0, "cache_read": 0, "output": 0, "cost_usd": 0.0}
    for usage in (raw.get("modelUsage") or {}).values():
        totals["input"] += usage.get("inputTokens", 0)
        totals["cache_write"] += usage.get("cacheCreationInputTokens", 0)
        totals["cache_read"] += usage.get("cacheReadInputTokens", 0)
        totals["output"] += usage.get("outputTokens", 0)
        totals["cost_usd"] += usage.get("costUSD", 0.0)
    if not raw.get("modelUsage"):  # older CLI versions
        usage = raw.get("usage") or {}
        totals.update(
            input=usage.get("input_tokens", 0),
            cache_write=usage.get("cache_creation_input_tokens", 0),
            cache_read=usage.get("cache_read_input_tokens", 0),
            output=usage.get("output_tokens", 0),
        )
    totals["cost_usd"] = raw.get("total_cost_usd", totals["cost_usd"])
    totals["total"] = totals["input"] + totals["cache_write"] + totals["cache_read"] + totals["output"]
    totals["turns"] = raw.get("num_turns")
    totals["seconds"] = round((raw.get("duration_ms") or 0) / 1000, 1)
    totals["error"] = bool(raw.get("is_error")) or raw.get("subtype") != "success"
    totals["answer"] = raw.get("result", "")
    return totals


def run_one(mode: str, question: str, model: str, config_path: Path, workdir: Path, api_key: str) -> dict:
    # Drop Anthropic API credentials so the CLI uses your claude.ai subscription login.
    env = {k: v for k, v in os.environ.items() if k not in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN")}
    env["TRAFIKVERKET_API_KEY"] = api_key
    started = time.time()
    proc = subprocess.run(
        command(mode, question, model, config_path),
        cwd=workdir, env=env, capture_output=True, text=True, encoding="utf-8", timeout=900,
    )
    try:
        raw = json.loads(proc.stdout)
    except json.JSONDecodeError:
        return {
            "error": True, "answer": (proc.stderr or proc.stdout)[-2000:],
            "total": 0, "input": 0, "cache_write": 0, "cache_read": 0, "output": 0,
            "cost_usd": 0.0, "turns": None, "seconds": round(time.time() - started, 1),
        }
    return summarize(raw)


def report(results: list[dict], model: str) -> str:
    lines = [
        f"# MCP vs. no MCP: token usage ({model})",
        "",
        f"Run {datetime.now():%Y-%m-%d %H:%M}. Totals are input + cache write + cache read + output tokens.",
        "",
        "| # | Question | Mode | Total tokens | Output | Turns | API-equiv. cost (USD) | Time (s) | OK |",
        "|---|---|---|---:|---:|---:|---:|---:|:-:|",
    ]
    for r in results:
        lines.append(
            f"| {r['q']} | {QUESTIONS[r['q'] - 1][:55]} | {r['mode']} | {r['total']:,} | "
            f"{r['output']:,} | {r['turns']} | {r['cost_usd']:.4f} | {r['seconds']} | "
            f"{'no' if r['error'] else 'yes'} |"
        )

    lines += ["", "## Mean per question (successful runs)", "",
              "| # | MCP tokens (min-max) | Raw tokens (min-max) | Raw / MCP | MCP turns | Raw turns "
              "| MCP API-equiv. cost | Raw API-equiv. cost | Runs ok (MCP/raw) |",
              "|---|---:|---:|---:|---:|---:|---:|---:|:-:|"]
    sums = {"mcp": [0.0, 0.0], "raw": [0.0, 0.0]}
    for q in sorted({r["q"] for r in results}):
        stats, ok = {}, {}
        for mode in ("mcp", "raw"):
            runs = [r for r in results if r["q"] == q and r["mode"] == mode and not r["error"]]
            ok[mode] = f"{len(runs)}/{len([r for r in results if r['q'] == q and r['mode'] == mode])}"
            if runs:
                tokens = [r["total"] for r in runs]
                stats[mode] = {
                    "tokens": statistics.mean(tokens), "lo": min(tokens), "hi": max(tokens),
                    "turns": statistics.mean(r["turns"] or 0 for r in runs),
                    "cost": statistics.mean(r["cost_usd"] for r in runs),
                }
                sums[mode][0] += stats[mode]["tokens"]
                sums[mode][1] += stats[mode]["cost"]

        def cell(mode: str) -> str:
            s = stats.get(mode)
            return f"{s['tokens']:,.0f} ({s['lo']:,}-{s['hi']:,})" if s else "-"

        if len(stats) == 2:
            ratio = stats["raw"]["tokens"] / stats["mcp"]["tokens"]
            lines.append(f"| {q} | {cell('mcp')} | {cell('raw')} | {ratio:.1f}x | "
                         f"{stats['mcp']['turns']:.1f} | {stats['raw']['turns']:.1f} | "
                         f"{stats['mcp']['cost']:.4f} | {stats['raw']['cost']:.4f} | {ok['mcp']} / {ok['raw']} |")
        else:
            lines.append(f"| {q} | {cell('mcp')} | {cell('raw')} | - | - | - | - | - | {ok['mcp']} / {ok['raw']} |")
    if sums["mcp"][0] and sums["raw"][0]:
        lines.append(f"| **all** | **{sums['mcp'][0]:,.0f}** | **{sums['raw'][0]:,.0f}** | "
                     f"**{sums['raw'][0] / sums['mcp'][0]:.1f}x** | | | **{sums['mcp'][1]:.4f}** | "
                     f"**{sums['raw'][1]:.4f}** | |")

    lines += ["", "## Answers", ""]
    for r in results:
        answer = (r["answer"] or "").strip().replace("\n", "\n> ")
        lines += [f"**Q{r['q']} · {r['mode']} · run {r['run']}**", "", f"> {answer}", ""]
    return "\n".join(lines)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--model", default="sonnet", help="model alias or id (default: sonnet)")
    parser.add_argument("--runs", type=int, default=1, help="runs per question and mode")
    parser.add_argument("--only", type=int, nargs="*", help="question numbers to run (1-based)")
    parser.add_argument("--modes", nargs="*", default=["mcp", "raw"], choices=["mcp", "raw"])
    args = parser.parse_args()

    api_key = load_api_key()
    picked = args.only or list(range(1, len(QUESTIONS) + 1))
    RESULTS_DIR.mkdir(parents=True, exist_ok=True)

    results = []
    # An empty working dir keeps project files and CLAUDE.md out of both runs.
    # The MCP config (which holds the key) lives outside it, so raw runs can't read it.
    with tempfile.TemporaryDirectory(prefix="tv-bench-") as tmp,             tempfile.TemporaryDirectory(prefix="tv-bench-cfg-") as cfg:
        workdir = Path(tmp)
        config_path = Path(cfg) / "mcp.json"
        mcp_config(config_path, api_key)
        for q in picked:
            for run in range(1, args.runs + 1):
                for mode in args.modes:
                    print(f"Q{q} {mode} run {run} ...", end=" ", flush=True)
                    r = run_one(mode, QUESTIONS[q - 1], args.model, config_path, workdir, api_key)
                    r.update(q=q, mode=mode, run=run, model=args.model, question=QUESTIONS[q - 1])
                    results.append(r)
                    status = "ERROR" if r["error"] else "ok"
                    print(f"{status}: {r['total']:,} tokens, ${r['cost_usd']:.4f}, {r['turns']} turns")

    stamp = f"{datetime.now():%Y%m%d-%H%M%S}"
    (RESULTS_DIR / f"{stamp}.json").write_text(json.dumps(results, indent=2, ensure_ascii=False), encoding="utf-8")
    md_path = RESULTS_DIR / f"{stamp}.md"
    md_path.write_text(report(results, args.model), encoding="utf-8")
    print(f"\nReport: {md_path}")


if __name__ == "__main__":
    main()
