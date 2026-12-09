"""Rail disruptions: operative events, station notices and replacement buses."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from pydantic import BaseModel

from .client import Filter, TrafikverketClient, dateadd
from .roads import county_number
from .stations import StationDirectory

# Show events that start within this many hours, besides those already underway.
UPCOMING_HOURS = 24
# How far ahead to look for replacement buses.
BUS_WINDOW_HOURS = 12
MAX_AFFECTED_STATIONS = 12


class Disruption(BaseModel):
    headline: str
    description: str | None
    cause: str | None
    starts: str | None
    ends: str | None
    affected_stations: list[str]


class ReplacementBus(BaseModel):
    replaces_trains: list[str]
    status: str | None
    departs: str | None
    stop: str | None
    next_stops: list[str]


class RailDisruptions(BaseModel):
    station: str | None
    disruptions: list[Disruption]
    station_notices: list[str] | None
    replacement_buses: list[ReplacementBus] | None
    note: str


def _now() -> datetime:
    return datetime.now(timezone.utc)


async def get_disruptions(
    client: TrafikverketClient,
    stations: StationDirectory,
    station_text: str | None,
    county: str | None,
    limit: int,
) -> RailDisruptions:
    station = await stations.resolve(station_text) if station_text else None

    filters = [
        Filter("EQ", "Deleted", "false"),
        # Events without a public message are internal and hard to read.
        Filter("EXISTS", "TrafficImpact.PublicMessage.Header", "true"),
        Filter("LT", "StartDateTime", dateadd(UPCOMING_HOURS)),
        Filter("GT", "TrafficImpact.EndDateTime", "$now"),
    ]
    if station:
        filters.append(
            Filter("EQ", "TrafficImpact.SelectedSection.SectionLocation.Signature", station.signature)
        )
    if county:
        filters.append(Filter("EQ", "CountyNo", str(county_number(county))))

    events = await client.query(
        "OperativeEvent",
        filters=filters,
        include=["StartDateTime", "EventType.Description", "TrafficImpact"],
    )
    now = _now()
    signature = station.signature if station else None
    found = [
        (start, d)
        for event in events
        if (pair := await _to_disruption(event, stations, now, signature))
        for start, d in [pair]
    ]
    # Underway first, newest first (fresh incidents matter more than months-long works),
    # then those still to start, soonest first.
    underway = sorted((p for p in found if p[0] <= now), key=lambda p: p[0], reverse=True)
    upcoming = sorted((p for p in found if p[0] > now), key=lambda p: p[0])
    disruptions = [d for _, d in underway + upcoming]

    notices = buses = None
    if station:
        notices = await station_notices(client, station.signature)
        buses = await replacement_buses(client, stations, station.signature, limit)

    return RailDisruptions(
        station=station.name if station else None,
        disruptions=disruptions[:limit],
        station_notices=notices,
        replacement_buses=buses,
        note=_note(len(disruptions), limit, station is not None),
    )


def _note(found: int, limit: int, has_station: bool) -> str:
    parts = [
        f"Disruptions underway or starting within {UPCOMING_HOURS} h."
        if found
        else f"No disruptions underway or starting within {UPCOMING_HOURS} h."
    ]
    if found > limit:
        parts.append(f"{found - limit} more not shown: raise `limit`.")
    if not has_station:
        parts.append("Give `station` to also see station notices and replacement buses.")
    return " ".join(parts)


def _affected_locations(impact: dict[str, Any]) -> list[dict[str, Any]]:
    return [
        location
        for section in impact.get("SelectedSection") or []
        for location in section.get("SectionLocation") or []
        if location.get("Affected") and location.get("Signature")
    ]


def _end(impact: dict[str, Any]) -> datetime | None:
    end = (impact.get("PublicMessage") or {}).get("EndDateTime") or impact.get("EndDateTime")
    return datetime.fromisoformat(end) if end else None


async def _to_disruption(
    event: dict[str, Any], stations: StationDirectory, now: datetime, station: str | None
) -> tuple[datetime, Disruption] | None:
    """(start, disruption), or None if no public message about it is in force."""

    def is_relevant(impact: dict[str, Any]) -> bool:
        end = _end(impact)
        return (
            bool((impact.get("PublicMessage") or {}).get("Header"))
            and (end is None or end > now)
            # The API matches a station anywhere in the section, even where it is unaffected.
            and (station is None or any(l["Signature"] == station for l in _affected_locations(impact)))
        )

    impacts = [i for i in event.get("TrafficImpact") or [] if is_relevant(i)]
    if not impacts:
        return None
    # An event can be re-forecast several times; the impact reaching furthest is the current one.
    impact = max(impacts, key=lambda i: _end(i) or datetime.max.replace(tzinfo=timezone.utc))
    message = impact["PublicMessage"]

    locations = _affected_locations(impact)
    locations.sort(key=lambda location: location.get("LocationOrder", 0))
    names = list(dict.fromkeys([await stations.name_of(l["Signature"]) for l in locations]))
    if len(names) > MAX_AFFECTED_STATIONS:
        names = [*names[:MAX_AFFECTED_STATIONS], f"and {len(names) - MAX_AFFECTED_STATIONS} more"]

    start = message.get("StartDateTime") or event.get("StartDateTime")
    return datetime.fromisoformat(start) if start else now, Disruption(
        headline=message["Header"],
        description=(message.get("Description") or "").strip() or None,
        cause=(event.get("EventType") or {}).get("Description"),
        starts=_date_time(message.get("StartDateTime") or event.get("StartDateTime")),
        ends=_date_time(message.get("EndDateTime") or impact.get("EndDateTime")),
        affected_stations=names,
    )


async def station_notices(client: TrafikverketClient, signature: str) -> list[str]:
    """Messages shown on the station's screens and platform signs right now."""
    rows = await client.query(
        "TrainStationMessage",
        filters=[
            Filter("EQ", "LocationCode", signature),
            Filter("EQ", "Deleted", "false"),
            Filter("LT", "StartDateTime", "$now"),
            Filter("GT", "EndDateTime", "$now"),
        ],
        include=["FreeText"],
    )
    # The same text is often shown on several screens.
    texts = (" ".join((row.get("FreeText") or "").split()) for row in rows)
    return list(dict.fromkeys(text for text in texts if text))


async def replacement_buses(
    client: TrafikverketClient, stations: StationDirectory, signature: str, limit: int
) -> list[ReplacementBus]:
    """Replacement buses leaving `signature` in the next hours."""
    rows = await client.query(
        "ReplacementTraffic",
        filters=[
            Filter("EQ", "Deleted", "false"),
            Filter("NE", "Status", "canceled"),
            Filter("NE", "Status", "finished"),
            Filter("EQ", "Stops.Stop.PlaceSignature", signature),
            Filter("GT", "Stops.Stop.PlannedDepartureTime", "$now"),
            Filter("LT", "Stops.Stop.PlannedDepartureTime", dateadd(BUS_WINDOW_HOURS)),
        ],
        include=[
            "Status",
            "ReplacesTrains",
            "Stops.Stop.PlaceSignature",
            "Stops.Stop.StopDescription",
            "Stops.Stop.PlannedDepartureTime",
            "Stops.Stop.Sequence",
        ],
    )

    now = _now()
    departures: list[tuple[str, ReplacementBus]] = []
    for row in rows:
        stops = sorted((row.get("Stops") or {}).get("Stop") or [], key=lambda s: s.get("Sequence", 0))
        # The filters match on any stop, so find the one at this station, still to come.
        here = next(
            (
                i
                for i, stop in enumerate(stops)
                if stop.get("PlaceSignature") == signature
                and stop.get("PlannedDepartureTime")
                and datetime.fromisoformat(stop["PlannedDepartureTime"]) > now
                and i < len(stops) - 1
            ),
            None,
        )
        if here is None:
            continue
        stop = stops[here]
        next_stops = [await _stop_name(s, stations) for s in stops[here + 1 :]]
        trains = ((row.get("ReplacesTrains") or {}).get("ReplacesTrain")) or []
        departures.append((
            stop["PlannedDepartureTime"],
            ReplacementBus(
                replaces_trains=[t["AdvertisedTrainIdent"] for t in trains if t.get("AdvertisedTrainIdent")],
                status=row.get("Status"),
                departs=_date_time(stop["PlannedDepartureTime"]),
                stop=stop.get("StopDescription"),
                next_stops=[name for i, name in enumerate(next_stops) if i == 0 or name != next_stops[i - 1]],
            ),
        ))

    departures.sort(key=lambda pair: pair[0])
    return [bus for _, bus in departures[:limit]]


async def _stop_name(stop: dict[str, Any], stations: StationDirectory) -> str:
    if signature := stop.get("PlaceSignature"):
        return await stations.name_of(signature)
    return stop.get("StopDescription") or "?"


def _date_time(timestamp: str | None) -> str | None:
    """'2026-12-09T10:05:00.000+01:00' -> '2026-12-09 10:05'"""
    if not timestamp:
        return None
    return datetime.fromisoformat(timestamp).strftime("%Y-%m-%d %H:%M")
