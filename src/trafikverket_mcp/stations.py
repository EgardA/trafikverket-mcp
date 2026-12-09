"""Train station lookup.

Trafikverket identifies stations by short signatures ("Cst" is Stockholm Central).
The full list is small, so we fetch it once and search it locally.
"""

from __future__ import annotations

from dataclasses import dataclass

from mcp.server.mcpserver.exceptions import ToolError

from .client import Filter, TrafikverketClient


@dataclass(frozen=True)
class Station:
    signature: str
    name: str

    def matches_exactly(self, text: str) -> bool:
        text = text.strip().casefold()
        return text in (self.name.casefold(), self.signature.casefold())


class StationDirectory:
    def __init__(self, client: TrafikverketClient):
        self._client = client
        self._names_by_signature: dict[str, str] = {}

    async def _load(self) -> dict[str, str]:
        if not self._names_by_signature:
            rows = await self._client.query(
                "TrainStation",
                filters=[Filter("EQ", "Advertised", "true")],
                include=["AdvertisedLocationName", "LocationSignature"],
            )
            self._names_by_signature = {
                row["LocationSignature"]: row["AdvertisedLocationName"] for row in rows
            }
        return self._names_by_signature

    async def name_of(self, signature: str) -> str:
        names = await self._load()
        return names.get(signature, signature)

    async def search(self, text: str) -> list[Station]:
        """Stations matching `text`, best matches first: exact, then prefix, then substring."""
        query = text.strip().casefold()
        exact, starts_with, contains = [], [], []

        for signature, name in (await self._load()).items():
            station = Station(signature, name)
            if station.matches_exactly(query):
                exact.append(station)
            elif name.casefold().startswith(query):
                starts_with.append(station)
            elif query in name.casefold():
                contains.append(station)

        return exact + starts_with + contains

    async def resolve(self, text: str) -> Station:
        """The one station `text` refers to, or a ToolError listing the candidates."""
        matches = await self.search(text)

        if not matches:
            raise ToolError(f"No station matches '{text}'. Try search_station.")

        best = matches[0]
        if best.matches_exactly(text) or len(matches) == 1:
            return best

        candidates = ", ".join(f"{s.name} ({s.signature})" for s in matches[:8])
        raise ToolError(f"'{text}' is ambiguous. Did you mean: {candidates}?")
