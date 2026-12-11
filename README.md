# trafikverket-mcp

An unofficial [MCP](https://modelcontextprotocol.io) server for live Swedish rail and road traffic data from [Trafikverket's open API](https://data.trafikverket.se). Not affiliated with Trafikverket.

Ask your AI assistant things like *"When's the next train from Uppsala to Stockholm, and is it delayed?"* or *"Are there any accidents on the E4 in Stockholm right now?"*

## Tools

| Tool | What it does |
|---|---|
| `search_station` | Find stations by name, e.g. "Göteborg" → `Göteborg C (G)` |
| `get_departures` | Upcoming departures with delays, tracks, cancellations, notices and the station's own screen messages. Give `to` for direct trains between two stations, with arrival times |
| `get_arrivals` | Same, for arrivals |
| `get_train` | Every stop of one train by number, with delays and where it was last reported |
| `get_rail_disruptions` | Rail disruptions and engineering works: cause, affected stations, expected end. For a station, also its notices and replacement buses |
| `get_road_incidents` | Accidents, roadworks and obstacles by county and/or road number |
| `get_road_status` | Road surface conditions (winter only, 1 Nov–30 Apr) by county, road or place, and live road weather near a place |

Stations can be given by name or signature (`Stockholm Central` or `Cst`). Ambiguous names return the candidates instead of guessing.

## Benchmark: MCP vs. calling the API directly

Five traveller questions, each asked 3 times in headless Claude Code: once with only this server's tools, once with no MCP and only `curl` against Trafikverket's raw XML API. Each answer was then checked against Trafikverket's recorded data for the minute it was asked.

| Model | MCP tokens | Raw API tokens | Fewer tokens with MCP | MCP correct | Raw API correct | API-equivalent cost (MCP / raw) |
|---|---:|---:|---:|:-:|:-:|---:|
| Claude Opus | 91,021 | 335,620 | 3.7× | **15/15** | 13/15 | $0.25 / $0.75 |
| Claude Haiku | 96,072 | 729,344 | 7.6× | 9/15 | 6/15 | $0.007 / $0.045 |

- **The MCP uses about the same tokens whichever model runs it** (91k–96k for all five questions). Without it, the cost depends on how well the model works out the XML API: Opus needed 3–12 turns per question, Haiku 5–22.
- **The smaller the model, the more the MCP saves**: 3.7× fewer tokens for Opus, 7.6× for Haiku.
- **The two runs saw different traffic.** Haiku ran on Wed 9 Dec at about 21:30 and hit two cases the server handles badly (below); Opus ran on Fri 11 Dec at about 20:05, when neither came up. So the correctness columns are not a clean model comparison.
- Token counts include Claude Code's own system prompt in every run. Costs are API-equivalent; on a Claude subscription the runs count toward usage limits instead.

Both charts use the same token axis, so bar lengths can be compared between them.

### Claude Opus

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/benchmark-opus-dark.svg">
  <img alt="Bar chart: with the MCP server Claude Opus used 91,021 tokens over five questions and answered 15 of 15 runs correctly; calling the raw API it used 335,620 tokens and answered 13 of 15 correctly." src="docs/benchmark-opus-light.svg">
</picture>

| Question | MCP tokens | Raw API tokens | MCP correct | Raw API correct |
|---|---:|---:|:-:|:-:|
| Q1 Uppsala → Stockholm | 14,166 | 36,505 | 3/3 | 3/3 |
| Q2 Göteborg: next track | 14,765 | 26,562 | 3/3 | 1/3 |
| Q3 Malmö: delayed arrivals | 17,483 | 76,499 | 3/3 | 3/3 |
| Q4 E4 accidents/roadworks | 17,419 | 94,822 | 3/3 | 3/3 |
| Q5 Lund → Köpenhamn (Swedish) | 27,189 | 101,232 | 3/3 | 3/3 |
| **Total** | **91,021** | **335,620** | **15/15** | **13/15** |

- **3.7× fewer tokens.** With the MCP, Opus needed 2–4 turns per question; raw, 3–12 turns and 1.8–5.4× as many tokens per question.
- **Every MCP answer was correct.** Opus picked up through-trains via `to` (Q1), a train 5 minutes late that hadn't left yet (Q2), and live disruption notices that explain the delays (Q3).
- **Two raw misses:** both in Q2, where Opus skipped a delayed train that was still at the platform and named the next ones instead.

### Claude Haiku

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/benchmark-haiku-dark.svg">
  <img alt="Bar chart: with the MCP server Claude Haiku used 96,072 tokens over five questions and answered 9 of 15 runs correctly; calling the raw API it used 729,344 tokens and answered 6 of 15 correctly." src="docs/benchmark-haiku-light.svg">
</picture>

| Question | MCP tokens | Raw API tokens | MCP correct | Raw API correct |
|---|---:|---:|:-:|:-:|
| Q1 Uppsala → Stockholm | 15,282 | 113,545 | 1/3 | 0/3 |
| Q2 Göteborg: next track | 15,794 | 158,264 | 2/3 | 2/3 |
| Q3 Malmö: delayed arrivals | 16,976 | 82,558 | 0/3 | 0/3 |
| Q4 E4 accidents/roadworks | 18,962 | 210,383 | 3/3 | 3/3 |
| Q5 Lund → Köpenhamn (Swedish) | 29,057 | 164,594 | 3/3 | 1/3 |
| **Total** | **96,072** | **729,344** | **9/15** | **6/15** |

- **7.6× fewer tokens.** With the MCP, Haiku needed 2–5 turns per question. Without it, it took 5–22 turns to work out the XML query language, and used 5–11× as many tokens per question on average.
- **More correct answers, but not all.** The misses show where the server can still improve: a replacement bus that had already left still showed as the next departure (Q2), a train running 66 minutes late dropped out of the arrivals window (Q3), and Haiku left out a train that stops at Stockholm C on its way to Örebro (Q1).

### Run it yourself

Needs a logged-in `claude` CLI and `TRAFIKVERKET_API_KEY`:

```bash
uv run python bench/compare_tokens.py --model opus --runs 3
uv run python bench/make_chart.py bench/results/<run>.json bench/grades/<run>.json 250000
```

Grades are written by hand in `bench/grades/`, one entry per answer with the reason. A train counts as delayed from 5 minutes, as in Trafikverket's own punctuality figures.

## Setup

1. Get a free API key at <https://data.trafikverket.se>.
2. Add the server to Claude Code:

   ```bash
   claude mcp add trafikverket -e TRAFIKVERKET_API_KEY=your-key -- uv run --directory /path/to/trafikverket-mcp trafikverket-mcp
   ```

   Or to Claude Desktop's `claude_desktop_config.json`:

   ```json
   {
     "mcpServers": {
       "trafikverket": {
         "command": "uv",
         "args": ["run", "--directory", "/path/to/trafikverket-mcp", "trafikverket-mcp"],
         "env": { "TRAFIKVERKET_API_KEY": "your-key" }
       }
     }
   }
   ```

## Development

```bash
uv sync
uv run pytest
npx @modelcontextprotocol/inspector uv run trafikverket-mcp
```

Tests run against a mocked API, so they need no key or network.

## Design

- **Small, task-shaped tools** instead of exposing Trafikverket's raw XML query language.
- **Trimmed responses**: only the fields a person cares about, with times as `HH:MM` and delays in minutes.
- **Station cache**: the station list is fetched once, so names resolve locally and destinations show as names instead of codes.
- **Errors the model can act on**: missing keys, API errors and ambiguous stations come back as clear messages.
