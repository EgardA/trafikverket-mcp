"""MCP server for Swedish train and road traffic data from Trafikverket.

This file only declares the tools. The work happens in the modules it imports.
"""

from __future__ import annotations

from typing import Annotated

from mcp.server.mcpserver import MCPServer
from mcp_types import ToolAnnotations
from pydantic import Field

from . import disruptions, road_status, roads, trains
from .client import TrafikverketClient
from .stations import Station, StationDirectory

READ_ONLY = ToolAnnotations(readOnlyHint=True, openWorldHint=True)

StationText = Annotated[
    str, Field(description="Station name or signature, e.g. 'Stockholm Central' or 'Cst'")
]
WindowHours = Annotated[
    int, Field(ge=1, le=trains.MAX_WINDOW_HOURS, description="How many hours ahead to look")
]
Limit = Annotated[int, Field(ge=1, le=50)]
County = Annotated[str | None, Field(description="County (län), e.g. 'Skåne'")]
RoadNumber = Annotated[int | None, Field(description="e.g. 4 for the E4")]


def create_server(client: TrafikverketClient | None = None) -> MCPServer:
    client = client or TrafikverketClient()
    stations = StationDirectory(client)
    weather_stations = road_status.WeatherStations(client)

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
        station: StationText,
        to: Annotated[
            str | None,
            Field(description="Only trains that stop here later, e.g. 'Uppsala'. Adds arrival times."),
        ] = None,
        window_hours: WindowHours = 2,
        limit: Limit = 15,
    ) -> trains.StationBoard:
        """Upcoming train departures from a station, with delays, tracks and cancellations.

        Give `to` to find direct trains between two stations."""
        return await trains.get_station_board(
            client, stations, station, trains.Activity.DEPARTURE, window_hours, limit, to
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
    async def get_train(
        train_number: Annotated[str, Field(description="Train number, e.g. '537'")],
    ) -> trains.TrainRoute:
        """Every stop of one train's current or next run, with times, delays and where it was last seen."""
        return await trains.get_train(client, stations, train_number)

    @mcp.tool(annotations=READ_ONLY)
    async def get_rail_disruptions(
        station: Annotated[
            str | None,
            Field(description="Station name or signature. Adds station notices and replacement buses."),
        ] = None,
        county: County = None,
        limit: Limit = 10,
    ) -> disruptions.RailDisruptions:
        """Rail disruptions and engineering works in Sweden: what happened, affected stations and
        expected end. Give a station for its notices and replacement buses; leave both empty for
        all of Sweden."""
        return await disruptions.get_disruptions(client, stations, station, county, limit)

    @mcp.tool(annotations=READ_ONLY)
    async def get_road_incidents(
        county: County = None,
        road_number: RoadNumber = None,
        message_type: Annotated[
            roads.MessageType | None,
            Field(description="Accident, roadwork, obstacle, traffic message or restriction"),
        ] = None,
        limit: Limit = 20,
    ) -> list[roads.Incident]:
        """Current road accidents, roadworks and other traffic disruptions in Sweden."""
        return await roads.get_incidents(client, county, road_number, message_type, limit)

    @mcp.tool(annotations=READ_ONLY)
    async def get_road_status(
        county: County = None,
        road_number: RoadNumber = None,
        place: Annotated[
            str | None, Field(description="Town or place, e.g. 'Sundsvall'. Needed for weather.")
        ] = None,
        limit: Limit = 20,
    ) -> road_status.RoadStatus:
        """Road surface conditions (slippery, snow, ice) and live road weather: air and surface
        temperature, precipitation, wind and visibility. Conditions are only reported in winter."""
        return await road_status.get_road_status(
            client, stations, weather_stations, county, road_number, place, limit
        )

    return mcp


def main() -> None:
    create_server().run()
