# trafikverket-mcp

An unofficial [MCP](https://modelcontextprotocol.io) server for live Swedish rail and road traffic data from [Trafikverket's open API](https://data.trafikverket.se). Not affiliated with Trafikverket.

Ask your AI assistant things like *"When's the next train from Uppsala to Stockholm, and is it delayed?"* or *"Are there any accidents on the E4 in Stockholm right now?"*

## Tools

| Tool | What it does |
|---|---|
| `search_station` | Find stations by name, e.g. "Göteborg" → `Göteborg Central (G)` |
| `get_departures` | Upcoming departures with delays, tracks, cancellations and notices |
| `get_arrivals` | Same, for arrivals |
| `get_road_incidents` | Accidents, roadworks and obstacles by county and/or road number |

Stations can be given by name or signature (`Stockholm Central` or `Cst`). Ambiguous names return the candidates instead of guessing.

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
