"""MCP server exposing Swedish train and road traffic data from Trafikverket."""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Any, Literal

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp_types import ToolAnnotations
from pydantic import Field

from .client import Filter, TrafikverketClient, TrafikverketError

COUNTIES = {
    "stockholm": 1, "uppsala": 3, "södermanland": 4, "östergötland": 5,
    "jönköping": 6, "kronoberg": 7, "kalmar": 8, "gotland": 9, "blekinge": 10,
    "skåne": 12, "halland": 13, "västra götaland": 14, "värmland": 17,
    "örebro": 18, "västmanland": 19, "dalarna": 20, "gävleborg": 21,
    "västernorrland": 22, "jämtland": 23, "västerbotten": 24, "norrbotten": 25,
}

READ_ONLY = ToolAnnotations(readOnlyHint=True, openWorldHint=True)


def _hhmm(ts: str | None) -> str | None:
    return datetime.fromisoformat(ts).strftime("%H:%M") if ts else None


def _delay_minutes(advertised: str | None, estimated: str | None) -> int | None:
    if not advertised or not estimated:
        return None
    delta = datetime.fromisoformat(estimated) - datetime.fromisoformat(advertised)
    return round(delta.total_seconds() / 60)


def _descriptions(items: list[dict[str, Any]] | None) -> list[str]:
    return [i["Description"] for i in items or [] if i.get("Description")]


class StationDirectory:
    """Caches the station list so names and signatures can be resolved locally."""

    def __init__(self, client: TrafikverketClient):
        self._client = client
        self._by_signature: dict[str, str] = {}

    async def load(self) -> dict[str, str]:
        if not self._by_signature:
            rows = await self._client.query(
                "TrainStation",
                filters=[Filter("EQ", "Advertised", "true")],
                include=["AdvertisedLocationName", "LocationSignature"],
            )
            self._by_signature = {
                r["LocationSignature"]: r["AdvertisedLocationName"] for r in rows
            }
        return self._by_signature

    async def name(self, signature: str) -> str:
        return (await self.load()).get(signature, signature)

    async def search(self, query: str) -> list[dict[str, str]]:
        q = query.strip().casefold()
        stations = await self.load()
        exact, prefix, contains = [], [], []
        for sig, name in stations.items():
            n = name.casefold()
            if q in (n, sig.casefold()):
                exact.append((sig, name))
            elif n.startswith(q):
                prefix.append((sig, name))
            elif q in n:
                contains.append((sig, name))
        return [{"signature": s, "name": n} for s, n in exact + prefix + contains]

    async def resolve(self, station: str) -> tuple[str, str]:
        matches = await self.search(station)
        if not matches:
            raise ToolError(f"No station matches '{station}'. Try search_station.")
        top = matches[0]
        is_exact = station.strip().casefold() in (
            top["name"].casefold(), top["signature"].casefold()
        )
        if not is_exact and len(matches) > 1:
            options = ", ".join(f"{m['name']} ({m['signature']})" for m in matches[:8])
            raise ToolError(f"'{station}' is ambiguous. Did you mean: {options}?")
        return top["signature"], top["name"]


def create_server(client: TrafikverketClient | None = None) -> MCPServer:
    client = client or TrafikverketClient()
    stations = StationDirectory(client)
    mcp = MCPServer(
        "trafikverket",
        instructions=(
            "Live Swedish rail and road traffic data from Trafikverket. "
            "Station arguments accept a name ('Stockholm Central') or a signature ('Cst')."
        ),
    )

    async def call(coro):
        try:
            return await coro
        except TrafikverketError as exc:
            raise ToolError(str(exc)) from exc

    @mcp.tool(annotations=READ_ONLY)
    async def search_station(
        query: Annotated[str, Field(description="Part of a station name, e.g. 'Göteborg'")],
    ) -> list[dict[str, str]]:
        """Find Swedish train stations by name and return their signatures."""
        return (await call(stations.search(query)))[:20]

    async def _announcements(station: str, activity: str, window_hours: int, limit: int):
        signature, name = await call(stations.resolve(station))
        rows = await call(client.query(
            "TrainAnnouncement",
            filters=[
                Filter("EQ", "ActivityType", activity),
                Filter("EQ", "LocationSignature", signature),
                Filter("EQ", "Advertised", "true"),
                Filter("GT", "AdvertisedTimeAtLocation", "$dateadd(-00:15:00)"),
                Filter("LT", "AdvertisedTimeAtLocation", f"$dateadd({window_hours:02d}:00:00)"),
            ],
            include=[
                "AdvertisedTrainIdent", "AdvertisedTimeAtLocation", "EstimatedTimeAtLocation",
                "TimeAtLocation", "TrackAtLocation", "Canceled", "Deviation",
                "ProductInformation", "FromLocation", "ToLocation",
            ],
            orderby="AdvertisedTimeAtLocation",
        ))
        locations_key = "ToLocation" if activity == "Avgang" else "FromLocation"
        trains = []
        for r in rows:
            if r.get("TimeAtLocation"):
                continue
            ends = sorted(r.get(locations_key) or [], key=lambda l: l.get("Order", 0))
            trains.append({
                "train": r.get("AdvertisedTrainIdent"),
                "product": ", ".join(_descriptions(r.get("ProductInformation"))) or None,
                "to" if activity == "Avgang" else "from":
                    [await stations.name(l["LocationName"]) for l in ends],
                "scheduled": _hhmm(r.get("AdvertisedTimeAtLocation")),
                "expected": _hhmm(r.get("EstimatedTimeAtLocation")),
                "delay_minutes": _delay_minutes(
                    r.get("AdvertisedTimeAtLocation"), r.get("EstimatedTimeAtLocation")
                ),
                "track": r.get("TrackAtLocation"),
                "canceled": bool(r.get("Canceled")),
                "notices": _descriptions(r.get("Deviation")),
            })
            if len(trains) >= limit:
                break
        return {"station": name, "signature": signature, "trains": trains}

    @mcp.tool(annotations=READ_ONLY)
    async def get_departures(
        station: Annotated[str, Field(description="Station name or signature")],
        window_hours: Annotated[int, Field(ge=1, le=12)] = 2,
        limit: Annotated[int, Field(ge=1, le=50)] = 15,
    ) -> dict[str, Any]:
        """Upcoming train departures from a station, with delays, tracks and cancellations."""
        return await _announcements(station, "Avgang", window_hours, limit)

    @mcp.tool(annotations=READ_ONLY)
    async def get_arrivals(
        station: Annotated[str, Field(description="Station name or signature")],
        window_hours: Annotated[int, Field(ge=1, le=12)] = 2,
        limit: Annotated[int, Field(ge=1, le=50)] = 15,
    ) -> dict[str, Any]:
        """Upcoming train arrivals at a station, with delays, tracks and cancellations."""
        return await _announcements(station, "Ankomst", window_hours, limit)

    @mcp.tool(annotations=READ_ONLY)
    async def get_road_incidents(
        county: Annotated[
            str | None, Field(description="County (län) name, e.g. 'Skåne'")
        ] = None,
        road_number: Annotated[int | None, Field(description="Road number, e.g. 4 for E4")] = None,
        message_type: Annotated[
            Literal["Olycka", "Vägarbete", "Hinder", "Trafikmeddelande", "Restriktion"] | None,
            Field(description="Accident, roadwork, obstacle, traffic message or restriction"),
        ] = None,
        limit: Annotated[int, Field(ge=1, le=50)] = 20,
    ) -> list[dict[str, Any]]:
        """Current road accidents, roadworks and other traffic disruptions in Sweden."""
        if county is None and road_number is None:
            raise ToolError("Give a county, a road number, or both.")
        county_no = None
        if county is not None:
            county_no = COUNTIES.get(county.strip().casefold().removesuffix(" län"))
            if county_no is None:
                raise ToolError(f"Unknown county '{county}'. Known: {', '.join(COUNTIES)}")

        filters: list[Filter] = []
        if county_no is not None:
            filters.append(Filter("EQ", "Deviation.CountyNo", str(county_no)))
        if road_number is not None:
            filters.append(Filter("EQ", "Deviation.RoadNumberNumeric", str(road_number)))
        if message_type is not None:
            filters.append(Filter("EQ", "Deviation.MessageType", message_type))

        situations = await call(client.query("Situation", filters=filters, limit=limit * 2))
        incidents = []
        for s in situations:
            for d in s.get("Deviation") or []:
                if county_no is not None and county_no not in (d.get("CountyNo") or []):
                    continue
                if road_number is not None and d.get("RoadNumberNumeric") != road_number:
                    continue
                if message_type is not None and d.get("MessageType") != message_type:
                    continue
                incidents.append({
                    "type": d.get("MessageType"),
                    "headline": d.get("Header") or d.get("MessageCode"),
                    "details": d.get("Message"),
                    "road": d.get("RoadNumber"),
                    "location": d.get("LocationDescriptor"),
                    "severity": d.get("SeverityText"),
                    "starts": d.get("StartTime"),
                    "ends": d.get("EndTime"),
                })
        return incidents[:limit]

    return mcp


def main() -> None:
    create_server().run()
