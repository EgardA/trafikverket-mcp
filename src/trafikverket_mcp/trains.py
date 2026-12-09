"""Departures and arrivals at a station, and the full route of a single train."""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from enum import StrEnum
from itertools import groupby
from typing import Any

from mcp.server.mcpserver.exceptions import ToolError
from pydantic import BaseModel

from .client import AnyOf, Filter, TrafikverketClient, dateadd
from .disruptions import station_notices
from .stations import StationDirectory

# How far past the departure window to look for the train reaching `to`.
# The longest Swedish runs (Stockholm–Narvik) take about 19 hours.
LONGEST_RUN_HOURS = 20

# The most `window_hours` the tools accept.
MAX_WINDOW_HOURS = 12


def _now() -> datetime:
    return datetime.now(timezone.utc)


class Activity(StrEnum):
    DEPARTURE = "Avgang"
    ARRIVAL = "Ankomst"


class Train(BaseModel):
    train_number: str | None
    product: str | None
    destination: list[str] | None = None
    origin: list[str] | None = None
    scheduled: str | None
    expected: str | None
    delay_minutes: int | None
    track: str | None
    canceled: bool
    notices: list[str]
    arrives: str | None = None


class StationBoard(BaseModel):
    station: str
    signature: str
    to: str | None = None
    station_notices: list[str]
    trains: list[Train]
    not_shown: int = 0
    note: str


class Stop(BaseModel):
    station: str
    arrives: str | None
    departs: str | None
    delay_minutes: int | None
    track: str | None
    canceled: bool
    passed: bool


class TrainRoute(BaseModel):
    train_number: str
    run_date: str | None
    product: str | None
    origin: list[str]
    destination: list[str]
    last_reported_at: str | None
    notices: list[str]
    stops: list[Stop]


FIELDS = [
    "AdvertisedTrainIdent",
    "AdvertisedTimeAtLocation",
    "EstimatedTimeAtLocation",
    "TimeAtLocation",
    "TrackAtLocation",
    "Canceled",
    "Deviation",
    "ProductInformation",
    "FromLocation",
    "ToLocation",
    "ViaToLocation",
]


async def get_station_board(
    client: TrafikverketClient,
    stations: StationDirectory,
    station_text: str,
    activity: Activity,
    window_hours: int,
    limit: int,
    to_text: str | None = None,
) -> StationBoard:
    station = await stations.resolve(station_text)
    to_station = await stations.resolve(to_text) if to_text else None
    if to_station == station:
        raise ToolError("The station and `to` are the same station.")

    rows, notices = await asyncio.gather(
        client.query(
            "TrainAnnouncement",
            filters=[
                Filter("EQ", "ActivityType", activity),
                Filter("EQ", "LocationSignature", station.signature),
                Filter("EQ", "Advertised", "true"),
                # From 15 minutes ago, to catch delayed trains that haven't left yet.
                Filter("GT", "AdvertisedTimeAtLocation", "$dateadd(-00:15:00)"),
                Filter("LT", "AdvertisedTimeAtLocation", dateadd(window_hours)),
            ],
            include=FIELDS,
            orderby="AdvertisedTimeAtLocation",
        ),
        station_notices(client, station.signature),
    )

    not_yet_happened = [row for row in rows if not row.get("TimeAtLocation")]

    arrivals: dict[int, dict[str, Any]] = {}
    if to_station:
        arrivals = await _arrivals_later_at(
            client, to_station.signature, not_yet_happened, window_hours
        )
        # Trafikverket has no arrivals at foreign stations (e.g. Köpenhamn H), so also keep
        # trains that list `to` as their destination or as a stop on the way, unless their
        # arrival there is canceled.
        not_yet_happened = [
            row
            for row in not_yet_happened
            if (id(row) in arrivals and not arrivals[id(row)].get("Canceled"))
            or (id(row) not in arrivals and _lists_station(row, to_station.signature))
        ]

    shown, not_shown = not_yet_happened[:limit], not_yet_happened[limit:]
    trains = []
    for row in shown:
        train = await _to_train(row, activity, stations)
        if arrival := arrivals.get(id(row)):
            train.arrives = _clock_time(
                arrival.get("EstimatedTimeAtLocation") or arrival.get("AdvertisedTimeAtLocation")
            )
        trains.append(train)

    return StationBoard(
        station=station.name,
        signature=station.signature,
        to=to_station.name if to_station else None,
        station_notices=notices,
        trains=trains,
        not_shown=len(not_shown),
        note=_coverage_note(trains, len(not_shown), window_hours, has_to=to_station is not None),
    )


def _coverage_note(
    trains: list[Train], not_shown: int, window_hours: int, has_to: bool
) -> str:
    """Say what the list covers, so a cut-off list is not mistaken for the last train of the day."""
    window = f"the next {window_hours} h"
    if not_shown:
        fix = "Raise `limit` to see them." if has_to else "Raise `limit`, or give `to`, to see them."
        return (
            f"Cut off: {not_shown} more trains in {window} are not shown "
            f"(last shown at {trains[-1].scheduled}). {fix}"
        )
    at_max = window_hours >= MAX_WINDOW_HOURS
    if not trains:
        more = "" if at_max else " Raise `window_hours` (max 12) to look further."
        return f"No trains in {window}.{more}"
    more = "" if at_max else (
        " Later trains may run: raise `window_hours` (max 12) before calling any train the last one."
    )
    return f"All trains in {window} are shown.{more}"


def _lists_station(row: dict[str, Any], signature: str) -> bool:
    locations = (row.get("ToLocation") or []) + (row.get("ViaToLocation") or [])
    return any(location.get("LocationName") == signature for location in locations)


async def _arrivals_later_at(
    client: TrafikverketClient, signature: str, departures: list[dict[str, Any]], window_hours: int
) -> dict[int, dict[str, Any]]:
    """The arrival at `signature` of each departure that stops there later, keyed by id(departure)."""
    numbers = sorted({row["AdvertisedTrainIdent"] for row in departures})
    if not numbers:
        return {}

    rows = await client.query(
        "TrainAnnouncement",
        filters=[
            Filter("EQ", "ActivityType", Activity.ARRIVAL),
            Filter("EQ", "LocationSignature", signature),
            Filter("EQ", "Advertised", "true"),
            AnyOf(tuple(Filter("EQ", "AdvertisedTrainIdent", n) for n in numbers)),
            Filter("GT", "AdvertisedTimeAtLocation", "$dateadd(-00:15:00)"),
            Filter("LT", "AdvertisedTimeAtLocation", dateadd(window_hours + LONGEST_RUN_HOURS)),
        ],
        include=["AdvertisedTrainIdent", "AdvertisedTimeAtLocation", "EstimatedTimeAtLocation",
                 "Canceled"],
        orderby="AdvertisedTimeAtLocation",
    )
    # Canceled arrivals are kept, so the board can tell "won't arrive" from "unknown".
    arrivals_by_number: dict[str, list[dict[str, Any]]] = {}
    for row in rows:
        arrivals_by_number.setdefault(row["AdvertisedTrainIdent"], []).append(row)

    found: dict[int, dict[str, Any]] = {}
    for departure in departures:
        departs = datetime.fromisoformat(departure["AdvertisedTimeAtLocation"])
        # Train numbers repeat daily, so take the first arrival after this departure.
        arrival = next(
            (
                a
                for a in arrivals_by_number.get(departure["AdvertisedTrainIdent"], [])
                if datetime.fromisoformat(a["AdvertisedTimeAtLocation"]) > departs
            ),
            None,
        )
        if arrival:
            found[id(departure)] = arrival
    return found


async def get_train(
    client: TrafikverketClient, stations: StationDirectory, train_number: str
) -> TrainRoute:
    # Find which runs of this number are near now, by any of their stops.
    nearby = await client.query(
        "TrainAnnouncement",
        filters=[
            Filter("EQ", "AdvertisedTrainIdent", train_number),
            Filter("EQ", "Advertised", "true"),
            Filter("GT", "AdvertisedTimeAtLocation", dateadd(-12)),
            Filter("LT", "AdvertisedTimeAtLocation", dateadd(18)),
        ],
        include=[
            "AdvertisedTimeAtLocation", "EstimatedTimeAtLocation", "TimeAtLocation",
            "ScheduledDepartureDateTime",
        ],
        orderby="AdvertisedTimeAtLocation",
    )
    if not nearby:
        raise ToolError(
            f"No train {train_number} runs between 12 hours ago and 18 hours from now."
        )
    run_date = _current_run_date(nearby)

    # Then fetch that whole run: the window above can cut off its start or end.
    filters = [
        Filter("EQ", "AdvertisedTrainIdent", train_number),
        Filter("EQ", "Advertised", "true"),
    ]
    if run_date:
        filters.append(Filter("EQ", "ScheduledDepartureDateTime", run_date))
    else:
        # Without a run date, stay in the window rather than mix several days' runs.
        filters += [
            Filter("GT", "AdvertisedTimeAtLocation", dateadd(-12)),
            Filter("LT", "AdvertisedTimeAtLocation", dateadd(18)),
        ]
    run = await client.query(
        "TrainAnnouncement",
        filters=filters,
        include=[*FIELDS, "ActivityType", "LocationSignature"],
    )
    if not run:
        raise ToolError(f"Could not load the route of train {train_number}. Try again.")
    run.sort(key=_time)
    first = run[0]

    stops = []
    # Consecutive rows at the same station are its arrival and departure.
    for signature, stop_rows in groupby(run, key=lambda row: row["LocationSignature"]):
        stops.append(_to_stop(await stations.name_of(signature), list(stop_rows)))

    notices = list(dict.fromkeys(d for row in run for d in _descriptions(row.get("Deviation"))))
    product = next((p for row in run if (p := _descriptions(row.get("ProductInformation")))), [])
    passed = [stop.station for stop in stops if stop.passed]

    return TrainRoute(
        train_number=train_number,
        run_date=run_date[:10] if run_date else None,
        product=", ".join(product) or None,
        origin=await _station_names(first.get("FromLocation"), stations),
        destination=await _station_names(first.get("ToLocation"), stations),
        last_reported_at=passed[-1] if passed else None,
        notices=notices,
        stops=stops,
    )


def _current_run_date(rows: list[dict[str, Any]]) -> str | None:
    """The ScheduledDepartureDateTime of the run that is underway or next, when the rows
    hold the same train number on two days. Falls back to the latest run."""
    runs: dict[str, list[dict[str, Any]]] = {}
    for row in sorted(rows, key=_time):
        runs.setdefault(row.get("ScheduledDepartureDateTime") or "", []).append(row)

    # A run is over once its last stop is reported, or its time there has clearly passed
    # (a canceled run never reports).
    cutoff = _now() - timedelta(minutes=30)
    for date, run in runs.items():
        last = run[-1]
        last_time = last.get("EstimatedTimeAtLocation") or last["AdvertisedTimeAtLocation"]
        if not last.get("TimeAtLocation") and datetime.fromisoformat(last_time) > cutoff:
            return date or None
    return list(runs)[-1] or None


def _time(row: dict[str, Any]) -> datetime:
    """When a row is scheduled. Parsed, as string order breaks across a DST change."""
    return datetime.fromisoformat(row["AdvertisedTimeAtLocation"])


def _to_stop(station: str, rows: list[dict[str, Any]]) -> Stop:
    by_activity = {row.get("ActivityType"): row for row in rows}
    arrival = by_activity.get(Activity.ARRIVAL)
    departure = by_activity.get(Activity.DEPARTURE)
    candidates = [row for row in (departure, arrival) if row]

    # Delay from the most solid information: a reported time beats an estimate.
    delay = None
    for field in ("TimeAtLocation", "EstimatedTimeAtLocation"):
        row = next((r for r in candidates if r.get(field)), None)
        if row:
            delay = _minutes_between(row["AdvertisedTimeAtLocation"], row[field])
            break

    return Stop(
        station=station,
        arrives=_clock_time(arrival and arrival.get("AdvertisedTimeAtLocation")),
        departs=_clock_time(departure and departure.get("AdvertisedTimeAtLocation")),
        delay_minutes=delay,
        track=next((r["TrackAtLocation"] for r in candidates if r.get("TrackAtLocation")), None),
        # A train ending early cancels only its departure there, not the stop.
        canceled=all(r.get("Canceled") for r in candidates),
        passed=any(r.get("TimeAtLocation") for r in candidates),
    )


async def _to_train(row: dict[str, Any], activity: Activity, stations: StationDirectory) -> Train:
    scheduled = row.get("AdvertisedTimeAtLocation")
    expected = row.get("EstimatedTimeAtLocation")

    if activity is Activity.DEPARTURE:
        route = {"destination": await _station_names(row.get("ToLocation"), stations)}
    else:
        route = {"origin": await _station_names(row.get("FromLocation"), stations)}

    return Train(
        train_number=row.get("AdvertisedTrainIdent"),
        product=", ".join(_descriptions(row.get("ProductInformation"))) or None,
        scheduled=_clock_time(scheduled),
        expected=_clock_time(expected),
        delay_minutes=_minutes_between(scheduled, expected),
        track=row.get("TrackAtLocation"),
        canceled=bool(row.get("Canceled")),
        notices=_descriptions(row.get("Deviation")),
        **route,
    )


async def _station_names(locations: list[dict] | None, stations: StationDirectory) -> list[str]:
    in_order = sorted(locations or [], key=lambda location: location.get("Order", 0))
    return [await stations.name_of(location["LocationName"]) for location in in_order]


def _descriptions(items: list[dict] | None) -> list[str]:
    return [item["Description"] for item in items or [] if item.get("Description")]


def _clock_time(timestamp: str | None) -> str | None:
    """'2026-12-09T10:05:00.000+01:00' -> '10:05'"""
    if not timestamp:
        return None
    return datetime.fromisoformat(timestamp).strftime("%H:%M")


def _minutes_between(start: str | None, end: str | None) -> int | None:
    if not start or not end:
        return None
    seconds = (datetime.fromisoformat(end) - datetime.fromisoformat(start)).total_seconds()
    return round(seconds / 60)
