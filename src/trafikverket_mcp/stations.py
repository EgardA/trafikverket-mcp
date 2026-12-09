"""Train station lookup.

Trafikverket identifies stations by short signatures ("Cst" is Stockholm Central).
The full list is small, so we fetch it once and search it locally.
"""

from __future__ import annotations

from dataclasses import dataclass

from mcp.server.mcpserver.exceptions import ToolError

from .client import Filter, TrafikverketClient


def normalize(text: str) -> str:
    """Lowercase, collapse spaces, and spell "Central"/"Centralstation" the way Trafikverket does.

    Trafikverket names central stations "Malmö C", but people write "Malmö Central".
    """
    text = " ".join(text.casefold().split())
    for suffix in (" centralstation", " central"):
        if text.endswith(suffix):
            return text.removesuffix(suffix) + " c"
    return text


def parse_point(wkt: str | None) -> tuple[float, float] | None:
    """'POINT (17.31 62.38)' -> (17.31, 62.38), longitude first as in the WGS84 fields."""
    if not wkt or not wkt.startswith("POINT"):
        return None
    lon, lat = wkt[wkt.index("(") + 1 : wkt.index(")")].split()
    return float(lon), float(lat)


@dataclass(frozen=True)
class Station:
    signature: str
    name: str

    def matches_exactly(self, text: str) -> bool:
        return normalize(text) in (normalize(self.name), self.signature.casefold())

    def is_central_station_of(self, text: str) -> bool:
        """'Lund' -> Lund C: people name the city and mean its central station."""
        return normalize(self.name) == normalize(text) + " c"


class StationDirectory:
    def __init__(self, client: TrafikverketClient):
        self._client = client
        self._names_by_signature: dict[str, str] = {}
        self._coordinates: dict[str, tuple[float, float]] = {}

    async def _load(self) -> dict[str, str]:
        if not self._names_by_signature:
            rows = await self._client.query(
                "TrainStation",
                filters=[Filter("EQ", "Advertised", "true")],
                include=["AdvertisedLocationName", "LocationSignature", "Geometry.WGS84"],
            )
            self._names_by_signature = {
                row["LocationSignature"]: row["AdvertisedLocationName"] for row in rows
            }
            self._coordinates = {
                row["LocationSignature"]: point
                for row in rows
                if (point := parse_point((row.get("Geometry") or {}).get("WGS84")))
            }
        return self._names_by_signature

    async def coordinates_of(self, signature: str) -> tuple[float, float] | None:
        """(longitude, latitude) of a station, if Trafikverket gives one."""
        await self._load()
        return self._coordinates.get(signature)

    async def name_of(self, signature: str) -> str:
        names = await self._load()
        return names.get(signature, signature)

    async def search(self, text: str) -> list[Station]:
        """Stations matching `text`, best matches first: exact, then the city's central
        station, then prefix, then substring."""
        query = normalize(text)
        exact, central, starts_with, contains = [], [], [], []

        for signature, name in (await self._load()).items():
            station = Station(signature, name)
            if station.matches_exactly(query):
                exact.append(station)
            elif station.is_central_station_of(query):
                central.append(station)
            elif normalize(name).startswith(query):
                starts_with.append(station)
            elif query in normalize(name):
                contains.append(station)

        return exact + central + starts_with + contains

    async def resolve(self, text: str) -> Station:
        """The one station `text` refers to, or a ToolError listing the candidates."""
        matches = await self.search(text)

        if not matches:
            raise ToolError(f"No station matches '{text}'. Try search_station.")

        best = matches[0]
        if best.matches_exactly(text) or best.is_central_station_of(text) or len(matches) == 1:
            return best

        candidates = ", ".join(f"{s.name} ({s.signature})" for s in matches[:8])
        raise ToolError(f"'{text}' is ambiguous. Did you mean: {candidates}?")
