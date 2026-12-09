"""MCP server for Swedish train and road traffic data from Trafikverket.

This file only declares the tools. The work happens in stations.py, trains.py and roads.py.
"""

from __future__ import annotations

from typing import Annotated

from mcp.server.mcpserver import MCPServer
from mcp_types import ToolAnnotations
from pydantic import Field

from . import roads, trains
from .client import TrafikverketClient
from .stations import Station, StationDirectory

READ_ONLY = ToolAnnotations(readOnlyHint=True, openWorldHint=True)

StationText = Annotated[
    str, Field(description="Station name or signature, e.g. 'Stockholm Central' or 'Cst'")
]
WindowHours = Annotated[int, Field(ge=1, le=12, description="How many hours ahead to look")]
Limit = Annotated[int, Field(ge=1, le=50)]


def create_server(client: TrafikverketClient | None = None) -> MCPServer:
    client = client or TrafikverketClient()
    stations = StationDirectory(client)

    mcp = MCPServer(
        "trafikverket",
        instructions="Live Swedish rail and road traffic data from Trafikverket.",
    )

    @mcp.tool(annotations=READ_ONLY)
    async def search_station(
        query: Annotated[str, Field(description="Part of a station name, e.g. 'Göteborg'")],
    ) -> list[Station]:
        """Find Swedish train stations by name and return their signatures."""
        matches = await stations.search(query)
        return matches[:20]

    @mcp.tool(annotations=READ_ONLY)
    async def get_departures(
        station: StationText, window_hours: WindowHours = 2, limit: Limit = 15
    ) -> trains.StationBoard:
        """Upcoming train departures from a station, with delays, tracks and cancellations."""
        return await trains.get_station_board(
            client, stations, station, trains.Activity.DEPARTURE, window_hours, limit
        )

    @mcp.tool(annotations=READ_ONLY)
    async def get_arrivals(
        station: StationText, window_hours: WindowHours = 2, limit: Limit = 15
    ) -> trains.StationBoard:
        """Upcoming train arrivals at a station, with delays, tracks and cancellations."""
        return await trains.get_station_board(
            client, stations, station, trains.Activity.ARRIVAL, window_hours, limit
        )

    @mcp.tool(annotations=READ_ONLY)
    async def get_road_incidents(
        county: Annotated[str | None, Field(description="County (län), e.g. 'Skåne'")] = None,
        road_number: Annotated[int | None, Field(description="e.g. 4 for the E4")] = None,
        message_type: Annotated[
            roads.MessageType | None,
            Field(description="Accident, roadwork, obstacle, traffic message or restriction"),
        ] = None,
        limit: Limit = 20,
    ) -> list[roads.Incident]:
        """Current road accidents, roadworks and other traffic disruptions in Sweden."""
        return await roads.get_incidents(client, county, road_number, message_type, limit)

    return mcp


def main() -> None:
    create_server().run()
