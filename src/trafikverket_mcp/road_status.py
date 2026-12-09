"""Road surface conditions and live road weather."""

from __future__ import annotations

import re
from datetime import datetime, timezone
from math import asin, cos, radians, sin, sqrt
from typing import Any

from mcp.server.mcpserver.exceptions import ToolError
from pydantic import BaseModel

from .client import AnyOf, Filter, TrafikverketClient
from .roads import county_number
from .stations import StationDirectory, normalize, parse_point

# Weather stations further than this from a place are not "at" it.
NEARBY_KM = 40
MAX_WEATHER_STATIONS = 3
# Trafikverket only reports road conditions in winter.
CONDITION_SEASON = "1 November to 30 April"


class RoadConditionReport(BaseModel):
    road: str | None
    location: str | None
    condition: str | None
    details: list[str]
    causes: list[str]
    measures: list[str]
    since: str | None


class WeatherReading(BaseModel):
    station: str
    distance_km: float | None
    measured_at: str | None
    air_temp_c: float | None
    surface_temp_c: float | None
    precipitation: str | None
    wind_ms: float | None
    gusts_ms: float | None
    visibility_m: float | None


class RoadStatus(BaseModel):
    conditions: list[RoadConditionReport]
    weather: list[WeatherReading]
    note: str | None = None


def _now() -> datetime:
    return datetime.now(timezone.utc)


class WeatherStations:
    """Trafikverket's road weather stations. Their names and positions rarely change, so they
    are fetched once; their readings are fetched fresh for each call."""

    def __init__(self, client: TrafikverketClient):
        self._client = client
        self._stations: list[tuple[str, str, tuple[float, float] | None]] = []

    async def _load(self) -> list[tuple[str, str, tuple[float, float] | None]]:
        if not self._stations:
            rows = await self._client.query(
                "WeatherMeasurepoint", include=["Id", "Name", "Geometry.WGS84"]
            )
            self._stations = [
                (row["Id"], row["Name"], parse_point((row.get("Geometry") or {}).get("WGS84")))
                for row in rows
                if row.get("Id") and row.get("Name")
            ]
        return self._stations

    async def near(
        self, place: str, train_stations: StationDirectory
    ) -> list[tuple[str, float | None]]:
        """(id, distance in km) of the weather stations for `place`.

        First by name ("Uppsala"); otherwise the nearest to a train station of that name.
        """
        stations = await self._load()
        query = normalize(place)
        # "Sundsvall" names "Sundsvall" and "Sundsvall 2", but not "Hälsingslund" for "Lund".
        by_name = [s for s in stations if normalize(s[1]).split()[:len(query.split())] == query.split()]
        if by_name:
            return [(s[0], None) for s in by_name[:MAX_WEATHER_STATIONS]]

        matches = await train_stations.search(place)
        center = await train_stations.coordinates_of(matches[0].signature) if matches else None
        if center is None:
            return []
        distances = sorted(
            (_km_between(center, point), id_) for id_, _, point in stations if point
        )
        return [(id_, round(km, 1)) for km, id_ in distances[:MAX_WEATHER_STATIONS] if km <= NEARBY_KM]


async def get_road_status(
    client: TrafikverketClient,
    train_stations: StationDirectory,
    weather_stations: WeatherStations,
    county: str | None,
    road_number: int | None,
    place: str | None,
    limit: int,
) -> RoadStatus:
    if county is None and road_number is None and place is None:
        raise ToolError("Give a county, a road number, a place, or a combination.")

    conditions = await _conditions(client, county, road_number, place, limit)
    weather = await _weather(client, train_stations, weather_stations, place) if place else []

    notes = []
    if not conditions:
        month = _now().month
        if 5 <= month <= 10:
            notes.append(f"Trafikverket only reports road conditions from {CONDITION_SEASON}.")
        else:
            notes.append("No road condition reports match.")
    if not place:
        notes.append("Give `place` for live road weather readings.")
    elif not weather:
        notes.append(f"No road weather station found within {NEARBY_KM} km of '{place}'.")
    return RoadStatus(conditions=conditions, weather=weather, note=" ".join(notes) or None)


async def _conditions(
    client: TrafikverketClient,
    county: str | None,
    road_number: int | None,
    place: str | None,
    limit: int,
) -> list[RoadConditionReport]:
    filters = [Filter("EQ", "Deleted", "false")]
    if county:
        filters.append(Filter("EQ", "CountyNo", str(county_number(county))))
    if road_number is not None:
        filters.append(Filter("EQ", "RoadNumberNumeric", str(road_number)))

    rows = await client.query("RoadCondition", filters=filters, exclude=["Geometry"])

    if county is None and road_number is None:
        # Only a place: keep the stretches whose description names it as a whole word,
        # so "Lund" does not match "Lundbyleden".
        word = re.compile(rf"(?<!\w){re.escape(normalize(place or ''))}(?!\w)")
        rows = [row for row in rows if word.search(normalize(row.get("LocationText") or ""))]

    # Worst conditions first.
    rows.sort(key=lambda row: row.get("ConditionCode") or 0, reverse=True)
    return [_to_condition(row) for row in rows[:limit]]


def _to_condition(row: dict[str, Any]) -> RoadConditionReport:
    return RoadConditionReport(
        road=row.get("RoadNumber"),
        location=row.get("LocationText"),
        condition=row.get("ConditionText"),
        details=[*(row.get("ConditionInfo") or []), *(row.get("Warning") or [])],
        causes=row.get("Cause") or [],
        measures=row.get("Measure") or [],
        since=row.get("StartTime"),
    )


OBSERVATION_FIELDS = [
    "Id",
    "Name",
    "Observation.Sample",
    "Observation.Air.Temperature.Value",
    "Observation.Air.VisibleDistance.Value",
    "Observation.Surface.Temperature.Value",
    "Observation.Weather.Precipitation",
    "Observation.Aggregated10minutes.Wind.SpeedAverage.Value",
    "Observation.Aggregated10minutes.Wind.SpeedMax.Value",
]


async def _weather(
    client: TrafikverketClient,
    train_stations: StationDirectory,
    weather_stations: WeatherStations,
    place: str,
) -> list[WeatherReading]:
    nearby = await weather_stations.near(place, train_stations)
    if not nearby:
        return []
    distances = dict(nearby)

    rows = await client.query(
        "WeatherMeasurepoint",
        filters=[AnyOf(tuple(Filter("EQ", "Id", id_) for id_ in distances))],
        include=OBSERVATION_FIELDS,
    )
    rows.sort(key=lambda row: list(distances).index(row["Id"]) if row.get("Id") in distances else 99)
    return [_to_reading(row, distances.get(row.get("Id"))) for row in rows]


def _to_reading(row: dict[str, Any], distance_km: float | None) -> WeatherReading:
    observation = row.get("Observation") or {}
    wind = (observation.get("Aggregated10minutes") or {}).get("Wind") or {}
    sample = observation.get("Sample")
    return WeatherReading(
        station=row["Name"],
        distance_km=distance_km,
        measured_at=datetime.fromisoformat(sample).strftime("%Y-%m-%d %H:%M") if sample else None,
        air_temp_c=_value(observation, "Air", "Temperature"),
        surface_temp_c=_value(observation, "Surface", "Temperature"),
        precipitation=(observation.get("Weather") or {}).get("Precipitation"),
        wind_ms=_value(wind, "SpeedAverage"),
        gusts_ms=_value(wind, "SpeedMax"),
        visibility_m=_value(observation, "Air", "VisibleDistance"),
    )


def _value(data: dict[str, Any], *path: str) -> float | None:
    for key in path:
        data = data.get(key) or {}
    return data.get("Value")


def _km_between(a: tuple[float, float], b: tuple[float, float]) -> float:
    """Great-circle distance between two (longitude, latitude) points."""
    lon1, lat1, lon2, lat2 = map(radians, (*a, *b))
    h = sin((lat2 - lat1) / 2) ** 2 + cos(lat1) * cos(lat2) * sin((lon2 - lon1) / 2) ** 2
    return 6371 * 2 * asin(sqrt(h))
