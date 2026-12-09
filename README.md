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

Five traveller questions, each asked 3 times to Claude Haiku in headless Claude Code: once with only this server's tools, once with no MCP and only `curl` against Trafikverket's raw XML API. Each answer was then checked against Trafikverket's recorded data for the minute it was asked.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/benchmark-dark.svg">
  <img alt="Bar chart: with the MCP server Claude Haiku used 96,072 tokens over five questions and answered 9 of 15 runs correctly; calling the raw API it used 729,344 tokens and answered 6 of 15 correctly." src="docs/benchmark-light.svg">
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
- Token counts include Claude Code's own system prompt in every run. Costs are API-equivalent ($0.007 vs. $0.045 for the whole set); on a Claude subscription the runs count toward usage limits instead.

Run it yourself (needs a logged-in `claude` CLI and `TRAFIKVERKET_API_KEY`):

```bash
uv run python bench/compare_tokens.py --model haiku --runs 3
uv run python bench/make_chart.py bench/results/<run>.json bench/grades/<run>.json
```

Grades are written by hand in `bench/grades/`, one entry per answer with the reason. Results from 9 Dec 2026, about 21:30 CET.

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
