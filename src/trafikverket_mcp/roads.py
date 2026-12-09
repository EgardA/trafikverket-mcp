"""Road incidents: accidents, roadworks and other disruptions."""

from __future__ import annotations

from typing import Any, Literal

from mcp.server.mcpserver.exceptions import ToolError
from pydantic import BaseModel

from .client import Filter, TrafikverketClient

MessageType = Literal["Olycka", "Vägarbete", "Hinder", "Trafikmeddelande", "Restriktion"]

COUNTY_NUMBERS = {
    "stockholm": 1,
    "uppsala": 3,
    "södermanland": 4,
    "östergötland": 5,
    "jönköping": 6,
    "kronoberg": 7,
    "kalmar": 8,
    "gotland": 9,
    "blekinge": 10,
    "skåne": 12,
    "halland": 13,
    "västra götaland": 14,
    "värmland": 17,
    "örebro": 18,
    "västmanland": 19,
    "dalarna": 20,
    "gävleborg": 21,
    "västernorrland": 22,
    "jämtland": 23,
    "västerbotten": 24,
    "norrbotten": 25,
}


class Incident(BaseModel):
    type: str | None
    headline: str | None
    details: str | None
    road: str | None
    location: str | None
    severity: str | None
    starts: str | None
    ends: str | None


def county_number(name: str) -> int:
    """'Skåne', 'skåne län' -> 12"""
    key = name.strip().casefold().removesuffix(" län")
    if key not in COUNTY_NUMBERS:
        raise ToolError(f"Unknown county '{name}'. Known counties: {', '.join(COUNTY_NUMBERS)}")
    return COUNTY_NUMBERS[key]


async def get_incidents(
    client: TrafikverketClient,
    county: str | None,
    road_number: int | None,
    message_type: MessageType | None,
    limit: int,
) -> list[Incident]:
    if county is None and road_number is None:
        raise ToolError("Give a county, a road number, or both.")

    county_no = county_number(county) if county else None

    filters = []
    if county_no is not None:
        filters.append(Filter("EQ", "Deviation.CountyNo", str(county_no)))
    if road_number is not None:
        filters.append(Filter("EQ", "Deviation.RoadNumberNumeric", str(road_number)))
    if message_type is not None:
        filters.append(Filter("EQ", "Deviation.MessageType", message_type))

    situations = await client.query("Situation", filters=filters, limit=limit * 2)

    # A situation can hold several deviations; keep only the ones that match.
    def is_wanted(deviation: dict[str, Any]) -> bool:
        return (
            (county_no is None or county_no in (deviation.get("CountyNo") or []))
            and (road_number is None or deviation.get("RoadNumberNumeric") == road_number)
            and (message_type is None or deviation.get("MessageType") == message_type)
        )

    deviations = [
        deviation
        for situation in situations
        for deviation in situation.get("Deviation") or []
        if is_wanted(deviation)
    ]
    return [_to_incident(d) for d in deviations[:limit]]


def _to_incident(deviation: dict[str, Any]) -> Incident:
    return Incident(
        type=deviation.get("MessageType"),
        headline=deviation.get("Header") or deviation.get("MessageCode"),
        details=deviation.get("Message"),
        road=deviation.get("RoadNumber"),
        location=deviation.get("LocationDescriptor"),
        severity=deviation.get("SeverityText"),
        starts=deviation.get("StartTime"),
        ends=deviation.get("EndTime"),
    )
