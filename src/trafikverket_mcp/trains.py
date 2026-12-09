"""Departures and arrivals at a station."""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from typing import Any

from pydantic import BaseModel

from .client import Filter, TrafikverketClient
from .stations import StationDirectory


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


class StationBoard(BaseModel):
    station: str
    signature: str
    trains: list[Train]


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
]


async def get_station_board(
    client: TrafikverketClient,
    stations: StationDirectory,
    station_text: str,
    activity: Activity,
    window_hours: int,
    limit: int,
) -> StationBoard:
    station = await stations.resolve(station_text)

    rows = await client.query(
        "TrainAnnouncement",
        filters=[
            Filter("EQ", "ActivityType", activity),
            Filter("EQ", "LocationSignature", station.signature),
            Filter("EQ", "Advertised", "true"),
            # From 15 minutes ago, to catch delayed trains that haven't left yet.
            Filter("GT", "AdvertisedTimeAtLocation", "$dateadd(-00:15:00)"),
            Filter("LT", "AdvertisedTimeAtLocation", f"$dateadd({window_hours:02d}:00:00)"),
        ],
        include=FIELDS,
        orderby="AdvertisedTimeAtLocation",
    )

    not_yet_happened = [row for row in rows if not row.get("TimeAtLocation")]
    trains = [await _to_train(row, activity, stations) for row in not_yet_happened[:limit]]

    return StationBoard(station=station.name, signature=station.signature, trains=trains)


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
