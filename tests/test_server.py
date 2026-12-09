import re
import sys
from datetime import datetime, timezone
import xml.etree.ElementTree as ET

import httpx
import pytest
from mcp.client import Client

from trafikverket_mcp.client import AnyOf, Filter, TrafikverketClient, build_request, dateadd
from trafikverket_mcp import disruptions, road_status, trains
from trafikverket_mcp.server import create_server

STATIONS = [
    {"LocationSignature": "Cst", "AdvertisedLocationName": "Stockholm C"},
    {"LocationSignature": "Sst", "AdvertisedLocationName": "Stockholm Södra"},
    {"LocationSignature": "G", "AdvertisedLocationName": "Göteborg C"},
    {"LocationSignature": "U", "AdvertisedLocationName": "Uppsala C"},
    {"LocationSignature": "K", "AdvertisedLocationName": "Katrineholm C"},
    {"LocationSignature": "Mc", "AdvertisedLocationName": "Malmö C"},
    {"LocationSignature": "Dk.kh", "AdvertisedLocationName": "Köpenhamn H"},
    {"LocationSignature": "Suc", "AdvertisedLocationName": "Sundsvall C",
     "Geometry": {"WGS84": "POINT (17.3149 62.3866)"}},
]
for _station in STATIONS:
    _station["Advertised"] = True

TODAY = "2026-12-09T00:00:00.000+01:00"
YESTERDAY = "2026-12-08T00:00:00.000+01:00"


def announcement(train, activity, station, time, run=TODAY, **fields):
    return {"AdvertisedTrainIdent": train, "ActivityType": activity, "LocationSignature": station,
            "AdvertisedTimeAtLocation": f"2026-12-{time}:00.000+01:00",
            "ScheduledDepartureDateTime": run, "Advertised": True, **fields}


SNABBTAG = [{"Code": "PNA014", "Description": "SJ Snabbtåg"}]
TO_G = [{"LocationName": "G", "Order": 0}]
FROM_CST = [{"LocationName": "Cst", "Order": 0}]

ANNOUNCEMENTS = [
    # Train 100 to Uppsala has already left: dropped from the board.
    announcement("100", "Avgang", "Cst", "09T09:50", TimeAtLocation="2026-12-09T09:51:00.000+01:00",
                 ToLocation=[{"LocationName": "U", "Order": 0}]),
    announcement("100", "Ankomst", "U", "09T10:30"),
    # Train 421 Cst -> Katrineholm -> Göteborg, 12 minutes late.
    announcement("421", "Avgang", "Cst", "09T10:05", EstimatedTimeAtLocation="2026-12-09T10:17:00.000+01:00",
                 TrackAtLocation="14", Canceled=False, ProductInformation=SNABBTAG,
                 Deviation=[{"Code": "ANA027", "Description": "Signalfel"}],
                 FromLocation=FROM_CST, ToLocation=TO_G),
    announcement("421", "Ankomst", "K", "09T11:00", EstimatedTimeAtLocation="2026-12-09T11:10:00.000+01:00",
                 FromLocation=FROM_CST, ToLocation=TO_G),
    announcement("421", "Avgang", "K", "09T11:02", TrackAtLocation="2",
                 FromLocation=FROM_CST, ToLocation=TO_G),
    announcement("421", "Ankomst", "G", "09T13:05", FromLocation=FROM_CST, ToLocation=TO_G),
    # Yesterday's 421, finished, still inside get_train's window.
    announcement("421", "Ankomst", "K", "08T11:00", run=YESTERDAY,
                 TimeAtLocation="2026-12-08T11:01:00.000+01:00"),
    announcement("421", "Ankomst", "G", "08T13:05", run=YESTERDAY,
                 TimeAtLocation="2026-12-08T13:06:00.000+01:00"),
    # Train 77 to Uppsala.
    announcement("77", "Avgang", "Cst", "09T10:10", ToLocation=[{"LocationName": "U", "Order": 0}]),
    announcement("77", "Ankomst", "U", "09T10:48"),
    # From Malmö into Denmark, where Trafikverket publishes no arrivals.
    announcement("1141", "Avgang", "Mc", "09T10:35", ToLocation=[{"LocationName": "Dk.kh", "Order": 0}]),
    announcement("1143", "Avgang", "Mc", "09T10:50", ToLocation=[{"LocationName": "Dk.hel", "Order": 0}],
                 ViaToLocation=[{"LocationName": "Dk.kh", "Order": 0}]),
    announcement("1200", "Avgang", "Mc", "09T10:55", ToLocation=[{"LocationName": "G", "Order": 0}]),
]


def values_at(data, path: str) -> list:
    """Every value at a dotted path, through lists: like the API, 'Stops.Stop.PlaceSignature'
    matches if any stop has it."""
    values = [data]
    for key in path.split("."):
        next_values = []
        for value in values:
            for item in value if isinstance(value, list) else [value]:
                if isinstance(item, dict) and key in item:
                    next_values.append(item[key])
        values = next_values
    return [v for value in values for v in (value if isinstance(value, list) else [value])]


def passes(condition: ET.Element, row: dict) -> bool:
    """Apply the request's EQ/NE/AND/OR filters, nested fields included. Range and EXISTS
    filters are not checked: the code re-checks times itself, and tests cover that."""
    if condition.tag in ("FILTER", "AND"):
        return all(passes(c, row) for c in condition)
    if condition.tag == "OR":
        return any(passes(c, row) for c in condition)
    if condition.tag in ("EQ", "NE"):
        values = [str(v).lower() for v in values_at(row, condition.get("name"))]
        hit = condition.get("value").lower() in values
        return hit if condition.tag == "EQ" else not hit
    return True


# Stockholm C right now: one notice shown on two screens.
STATION_MESSAGES = [
    {"LocationCode": "Cst", "Deleted": False, "MediaType": "Monitor",
     "FreeText": "Stockholm C-Norrköping: \nFörseningar kan kvarstå."},
    {"LocationCode": "Cst", "Deleted": False, "MediaType": "Plattformsskylt",
     "FreeText": "Stockholm C-Norrköping:   Förseningar kan kvarstå."},
    {"LocationCode": "G", "Deleted": False, "FreeText": "Hiss ur funktion."},
]

OPERATIVE_EVENTS = [
    {"OperativeEventId": "O1", "Deleted": False, "StartDateTime": "2026-12-09T09:25:00.000+01:00",
     "EventType": {"Description": "Spårväxel"}, "CountyNo": [1],
     "TrafficImpact": [
         {"EndDateTime": "2026-12-09T09:34:00.000+01:00"},  # no public message: skipped
         {"EndDateTime": "2026-12-09T12:00:00.000+01:00",
          "PublicMessage": {"Header": "Växelfel", "Description": "Förseningar vid Katrineholm.\n",
                            "StartDateTime": "2026-12-09T09:30:00.000+01:00",
                            "EndDateTime": "2026-12-09T12:00:00.000+01:00"},
          "SelectedSection": [{"SectionLocation": [
              {"Signature": "K", "Affected": True, "LocationOrder": 2},
              {"Signature": "Cst", "Affected": True, "LocationOrder": 1},
              {"Signature": "U", "Affected": False, "LocationOrder": 3}]}]},
     ]},
    {"OperativeEventId": "O2", "Deleted": False, "StartDateTime": "2025-09-06T14:32:00.000+02:00",
     "EventType": {"Description": "Banarbete"}, "CountyNo": [14],
     "TrafficImpact": [{"EndDateTime": "2027-08-31T23:59:00.000+02:00",
                        "PublicMessage": {"Header": "Banarbete Göteborg-Alingsås",
                                          "StartDateTime": "2025-09-06T14:32:00.000+02:00",
                                          "EndDateTime": "2027-08-31T23:59:00.000+02:00"}}]},
]

# Its message ended at 09:00, though another impact without a message runs on: not shown.
OPERATIVE_EVENTS.append(
    {"OperativeEventId": "O3", "Deleted": False, "StartDateTime": "2026-12-09T08:00:00.000+01:00",
     "EventType": {"Description": "Signalfel"}, "CountyNo": [1],
     "TrafficImpact": [
         {"EndDateTime": "2026-12-09T09:00:00.000+01:00",
          "PublicMessage": {"Header": "Signalfel Uppsala", "EndDateTime": "2026-12-09T09:00:00.000+01:00"}},
         {"EndDateTime": "2026-12-09T18:00:00.000+01:00"}]})

REPLACEMENT_TRAFFIC = [
    {"Deleted": False, "Status": "ordered",
     "ReplacesTrains": {"ReplacesTrain": [{"AdvertisedTrainIdent": "421"}]},
     "Stops": {"Stop": [
         {"PlaceSignature": "Cst", "StopDescription": "Cst, Vasagatan hpl 2", "Sequence": 1,
          "PlannedDepartureTime": "2026-12-09T11:00:00.000+01:00"},
         {"StopDescription": "Södertälje Syd busshpl", "Sequence": 2,
          "PlannedDepartureTime": "2026-12-09T11:40:00.000+01:00"},
         {"PlaceSignature": "K", "Sequence": 3}]}},
    # Already left Stockholm C, though its last stop is still to come: not shown.
    {"Deleted": False, "Status": "started",
     "ReplacesTrains": {"ReplacesTrain": [{"AdvertisedTrainIdent": "77"}]},
     "Stops": {"Stop": [
         {"PlaceSignature": "Cst", "Sequence": 1, "PlannedDepartureTime": "2026-12-09T09:00:00.000+01:00"},
         {"PlaceSignature": "U", "Sequence": 2, "PlannedDepartureTime": "2026-12-09T10:30:00.000+01:00"}]}},
]

ROAD_CONDITIONS = [
    {"Deleted": False, "RoadNumber": "E 4", "RoadNumberNumeric": 4, "CountyNo": [22],
     "LocationText": "E 4 Sundsvall Trafikplats Skönsmon - Gnarp", "ConditionCode": 2,
     "ConditionText": "Besvärligt (risk för)", "ConditionInfo": ["Lössnö"],
     "Warning": ["Risk för halka"], "Cause": ["Snöfall"], "Measure": ["Plogning 20:00-23:00"],
     "StartTime": "2026-12-09T21:02:50.220+01:00"},
    {"Deleted": False, "RoadNumber": "Väg 86", "RoadNumberNumeric": 86, "CountyNo": [22],
     "LocationText": "Väg 86 Sundsvall - Indal", "ConditionCode": 1, "ConditionText": "Normalt"},
    {"Deleted": False, "RoadNumber": "E 4", "RoadNumberNumeric": 4, "CountyNo": [3],
     "LocationText": "E 4 Uppsala - Tierp", "ConditionCode": 1, "ConditionText": "Normalt"},
    {"Deleted": False, "RoadNumber": "Väg 55", "RoadNumberNumeric": 55, "CountyNo": [3],
     "LocationText": "Väg 55 Uppsalavägen", "ConditionCode": 1, "ConditionText": "Normalt"},
]


def weather_point(id_, name, lon, lat, air):
    return {"Id": id_, "Name": name, "Geometry": {"WGS84": f"POINT ({lon} {lat})"},
            "Observation": {"Sample": "2026-12-09T21:00:03.001+01:00",
                            "Air": {"Temperature": {"Value": air}, "VisibleDistance": {"Value": 674}},
                            "Surface": {"Temperature": {"Value": air - 2}},
                            "Weather": {"Precipitation": "snow"},
                            "Aggregated10minutes": {"Wind": {"SpeedAverage": {"Value": 2.5},
                                                             "SpeedMax": {"Value": 5.9}}}}}


WEATHER_POINTS = [
    weather_point("326", "Uppsala", 17.65582, 59.94895, -1.0),
    weather_point("2227", "Skönsmon", 17.30, 62.37, -4.4),
    weather_point("2228", "Graninge", 17.0136, 63.11954, -6.0),  # ~80 km from Sundsvall
]


SITUATIONS = [{
    "Deviation": [
        {"MessageType": "Olycka", "Header": "Trafikolycka", "RoadNumber": "E4",
         "RoadNumberNumeric": 4, "CountyNo": [1], "LocationDescriptor": "E4 vid Rotebro"},
        {"MessageType": "Vägarbete", "RoadNumber": "Väg 73",
         "RoadNumberNumeric": 73, "CountyNo": [1]},
    ]
}]


def fake_api(requests: list[str]):
    def handler(request: httpx.Request) -> httpx.Response:
        body = request.content.decode()
        requests.append(body)
        objecttype = re.search(r'objecttype="(\w+)"', body).group(1)
        data = {"TrainStation": STATIONS, "TrainAnnouncement": ANNOUNCEMENTS,
                "Situation": SITUATIONS, "TrainStationMessage": STATION_MESSAGES,
                "OperativeEvent": OPERATIVE_EVENTS, "ReplacementTraffic": REPLACEMENT_TRAFFIC,
                "RoadCondition": ROAD_CONDITIONS, "WeatherMeasurepoint": WEATHER_POINTS}[objecttype]
        query_filter = ET.fromstring(body).find("QUERY/FILTER")
        if query_filter is not None:
            data = [row for row in data if passes(query_filter, row)]
        return httpx.Response(200, json={"RESPONSE": {"RESULT": [{objecttype: data}]}})
    return handler


@pytest.fixture
def requests_seen():
    return []


@pytest.fixture
def server(requests_seen):
    http = httpx.AsyncClient(transport=httpx.MockTransport(fake_api(requests_seen)))
    return create_server(TrafikverketClient(api_key="test-key", http=http))


async def call(server, name, **args):
    async with Client(server) as client:
        result = await client.call_tool(name, args)
    if result.is_error:
        return True, result.content[0].text
    data = result.structured_content
    return False, data.get("result", data)


def test_build_request_escapes_values():
    xml = build_request("k", "TrainStation", filters=[Filter("EQ", "Name", '"<x>&')])
    assert 'namespace="rail.infrastructure"' in xml
    assert "value='\"&lt;x&gt;&amp;'" in xml


def test_build_request_with_or_group():
    xml = build_request("k", "TrainAnnouncement", filters=[
        AnyOf((Filter("EQ", "AdvertisedTrainIdent", "1"), Filter("EQ", "AdvertisedTrainIdent", "2")))])
    assert '<OR><EQ name="AdvertisedTrainIdent" value="1" /><EQ name="AdvertisedTrainIdent" value="2" /></OR>' in xml


@pytest.mark.parametrize("hours, expected", [
    (2, "$dateadd(02:00:00)"), (-12, "$dateadd(-12:00:00)"), (30, "$dateadd(1.06:00:00)")])
def test_dateadd(hours, expected):
    assert dateadd(hours) == expected


async def test_search_station(server):
    _, result = await call(server, "search_station", query="stockholm")
    assert [s["signature"] for s in result] == ["Cst", "Sst"]


async def test_departures_resolve_names_and_delays(server, requests_seen):
    is_error, result = await call(server, "get_departures", station="Stockholm Central")
    assert not is_error
    assert result["signature"] == "Cst"
    assert [t["train_number"] for t in result["trains"]] == ["421", "77"]
    assert result["trains"][0] == {
        "train_number": "421", "product": "SJ Snabbtåg",
        "destination": ["Göteborg C"], "origin": None,
        "scheduled": "10:05", "expected": "10:17", "delay_minutes": 12,
        "track": "14", "canceled": False, "notices": ["Signalfel"], "arrives": None,
    }
    board_query = next(r for r in requests_seen if 'objecttype="TrainAnnouncement"' in r)
    assert '<EQ name="ActivityType" value="Avgang" />' in board_query


async def test_board_says_when_it_is_cut_off(server):
    _, result = await call(server, "get_departures", station="Cst", limit=1)
    assert [t["train_number"] for t in result["trains"]] == ["421"]
    assert result["not_shown"] == 1
    assert result["note"].startswith("Cut off: 1 more trains") and "10:05" in result["note"]


async def test_board_says_later_trains_may_run(server):
    _, result = await call(server, "get_departures", station="Cst")
    assert result["not_shown"] == 0
    assert "All trains in the next 2 h are shown" in result["note"]


async def test_departures_to_a_station_on_the_way(server):
    # 421 is bound for Göteborg but stops at Katrineholm; 77 does not.
    is_error, result = await call(server, "get_departures", station="Cst", to="Katrineholm")
    assert not is_error
    assert result["to"] == "Katrineholm C"
    assert [(t["train_number"], t["arrives"]) for t in result["trains"]] == [("421", "11:10")]


async def test_departures_to_a_station_without_arrivals(server):
    # No arrival rows at Köpenhamn H: match on destination and via stops instead.
    _, result = await call(server, "get_departures", station="Malmö Central", to="Köpenhamn H")
    assert [t["train_number"] for t in result["trains"]] == ["1141", "1143"]


async def test_departures_to_end_station(server):
    _, result = await call(server, "get_departures", station="Cst", to="Uppsala")
    assert [(t["train_number"], t["arrives"]) for t in result["trains"]] == [("77", "10:48")]


async def test_departures_to_same_station_is_an_error(server):
    is_error, text = await call(server, "get_departures", station="Cst", to="Stockholm C")
    assert is_error and "same station" in text


async def test_get_train_follows_todays_run(server, at_ten_on_dec_9):
    is_error, result = await call(server, "get_train", train_number="421")
    assert not is_error
    assert result["origin"] == ["Stockholm C"] and result["destination"] == ["Göteborg C"]
    assert result["run_date"] == "2026-12-09"
    assert result["product"] == "SJ Snabbtåg" and result["notices"] == ["Signalfel"]
    assert result["last_reported_at"] is None
    assert result["stops"] == [
        {"station": "Stockholm C", "arrives": None, "departs": "10:05", "delay_minutes": 12,
         "track": "14", "canceled": False, "passed": False},
        {"station": "Katrineholm C", "arrives": "11:00", "departs": "11:02", "delay_minutes": 10,
         "track": "2", "canceled": False, "passed": False},
        {"station": "Göteborg C", "arrives": "13:05", "departs": None, "delay_minutes": None,
         "track": None, "canceled": False, "passed": False},
    ]


async def test_get_train_unknown_number(server):
    is_error, text = await call(server, "get_train", train_number="99999")
    assert is_error and "No train 99999" in text


@pytest.mark.parametrize("text", ["Stockholm C", "stockholm central", "Stockholm Centralstation", "cst"])
async def test_central_station_spellings(server, text):
    is_error, result = await call(server, "get_departures", station=text)
    assert not is_error and result["signature"] == "Cst"


async def test_station_list_is_cached(server, requests_seen):
    await call(server, "get_departures", station="Cst")
    await call(server, "get_arrivals", station="Cst")
    assert sum('objecttype="TrainStation"' in r for r in requests_seen) == 1


async def test_ambiguous_station_is_reported(server):
    is_error, text = await call(server, "get_departures", station="Stock")
    assert is_error and "ambiguous" in text and "Stockholm Södra (Sst)" in text


@pytest.mark.parametrize("city, signature", [("Stockholm", "Cst"), ("göteborg", "G"), ("Malmö", "Mc")])
async def test_city_name_means_its_central_station(server, city, signature):
    # "Stockholm" also prefixes Stockholm Södra, as "Lund" prefixes Lunderskov.
    is_error, result = await call(server, "get_departures", station=city)
    assert not is_error and result["signature"] == signature


async def test_road_incidents_filtering(server):
    _, result = await call(server, "get_road_incidents", county="Stockholm län", road_number=4)
    assert len(result) == 1 and result[0]["road"] == "E4"


async def test_road_incidents_requires_a_filter(server):
    is_error, text = await call(server, "get_road_incidents")
    assert is_error and "county" in text


async def test_api_error_becomes_tool_error():
    def handler(request):
        return httpx.Response(401, json={"RESPONSE": {"RESULT": [
            {"ERROR": {"SOURCE": "Authentication", "MESSAGE": "Invalid authentication"}}]}})
    http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    server = create_server(TrafikverketClient(api_key="bad", http=http))
    is_error, text = await call(server, "search_station", query="x")
    assert is_error and "Invalid authentication" in text


@pytest.fixture
def at_ten_on_dec_9(monkeypatch):
    now = lambda: datetime.fromisoformat("2026-12-09T10:00:00+01:00")
    monkeypatch.setattr(disruptions, "_now", now)
    monkeypatch.setattr(road_status, "_now", now)
    monkeypatch.setattr(trains, "_now", now)


async def test_board_shows_station_notices_once(server):
    _, result = await call(server, "get_departures", station="Cst")
    assert result["station_notices"] == ["Stockholm C-Norrköping: Förseningar kan kvarstå."]


async def test_rail_disruptions_for_a_station(server, at_ten_on_dec_9):
    is_error, result = await call(server, "get_rail_disruptions", station="Cst")
    assert not is_error
    assert result["station"] == "Stockholm C"
    newest = result["disruptions"][0]
    assert newest == {
        "headline": "Växelfel", "description": "Förseningar vid Katrineholm.",
        "cause": "Spårväxel", "starts": "2026-12-09 09:30", "ends": "2026-12-09 12:00",
        "affected_stations": ["Stockholm C", "Katrineholm C"],
    }
    assert result["station_notices"] == ["Stockholm C-Norrköping: Förseningar kan kvarstå."]
    assert result["replacement_buses"] == [{
        "replaces_trains": ["421"], "status": "ordered", "departs": "2026-12-09 11:00",
        "stop": "Cst, Vasagatan hpl 2", "next_stops": ["Södertälje Syd busshpl", "Katrineholm C"],
    }]


async def test_rail_disruptions_by_county(server, at_ten_on_dec_9):
    _, result = await call(server, "get_rail_disruptions", county="Västra Götaland")
    assert [d["headline"] for d in result["disruptions"]] == ["Banarbete Göteborg-Alingsås"]
    assert result["replacement_buses"] is None and "Give `station`" in result["note"]


async def test_rail_disruptions_skip_ended_messages(server, at_ten_on_dec_9):
    _, result = await call(server, "get_rail_disruptions", county="Stockholm")
    assert [d["headline"] for d in result["disruptions"]] == ["Växelfel"]


async def test_get_train_shows_latest_run_when_all_have_ended(server, at_ten_on_dec_9, monkeypatch):
    # By 15:00 today's 421 is past its last stop without reporting it, as a canceled run is;
    # yesterday's has ended too. With no later run, show the latest.
    monkeypatch.setattr(trains, "_now", lambda: datetime.fromisoformat("2026-12-09T15:00:00+01:00"))
    _, result = await call(server, "get_train", train_number="421")
    assert [s["station"] for s in result["stops"]] == ["Stockholm C", "Katrineholm C", "Göteborg C"]


async def test_road_status_by_county_and_road(server):
    _, result = await call(server, "get_road_status", county="Västernorrland", road_number=4)
    assert [c["location"] for c in result["conditions"]] == ["E 4 Sundsvall Trafikplats Skönsmon - Gnarp"]
    assert result["conditions"][0]["details"] == ["Lössnö", "Risk för halka"]
    assert result["weather"] == [] and "Give `place`" in result["note"]


async def test_road_status_weather_by_station_name(server):
    _, result = await call(server, "get_road_status", place="Uppsala")
    assert [c["location"] for c in result["conditions"]] == ["E 4 Uppsala - Tierp"]
    assert result["weather"] == [{
        "station": "Uppsala", "distance_km": None, "measured_at": "2026-12-09 21:00", "air_temp_c": -1.0,
        "surface_temp_c": -3.0, "precipitation": "snow", "wind_ms": 2.5, "gusts_ms": 5.9,
        "visibility_m": 674,
    }]


async def test_road_status_weather_near_a_train_station(server):
    # No weather station is called Sundsvall: use the ones near Sundsvall C, within 40 km.
    _, result = await call(server, "get_road_status", place="Sundsvall")
    assert [(w["station"], w["distance_km"]) for w in result["weather"]] == [("Skönsmon", 2.0)]
    assert [c["condition"] for c in result["conditions"]] == ["Besvärligt (risk för)", "Normalt"]


async def test_road_status_out_of_season(server, monkeypatch):
    monkeypatch.setattr(road_status, "_now", lambda: datetime(2026, 7, 1, tzinfo=timezone.utc))
    _, result = await call(server, "get_road_status", county="Skåne")
    assert result["conditions"] == [] and "1 November to 30 April" in result["note"]


async def test_road_status_requires_a_filter(server):
    is_error, text = await call(server, "get_road_status")
    assert is_error and "place" in text


THIS = sys.modules[__name__]


async def test_rail_disruptions_skip_stations_listed_but_not_affected(server, at_ten_on_dec_9):
    # Uppsala is in O1's section but marked unaffected.
    _, result = await call(server, "get_rail_disruptions", station="Uppsala")
    assert result["disruptions"] == []


async def test_rail_disruptions_underway_before_upcoming(server, at_ten_on_dec_9, monkeypatch):
    tomorrow = {"OperativeEventId": "O4", "Deleted": False, "StartDateTime": "2026-12-10T05:00:00.000+01:00",
                "CountyNo": [1], "TrafficImpact": [{"EndDateTime": "2026-12-10T09:00:00.000+01:00",
                    "PublicMessage": {"Header": "Banarbete i natt",
                                      "StartDateTime": "2026-12-10T05:00:00.000+01:00",
                                      "EndDateTime": "2026-12-10T09:00:00.000+01:00"}}]}
    monkeypatch.setattr(THIS, "OPERATIVE_EVENTS", OPERATIVE_EVENTS + [tomorrow])
    _, result = await call(server, "get_rail_disruptions", county="Stockholm", limit=1)
    assert [d["headline"] for d in result["disruptions"]] == ["Växelfel"]
    assert "1 more not shown" in result["note"]


async def test_departures_to_skips_canceled_arrival(server, monkeypatch):
    canceled = [
        announcement("99", "Avgang", "Cst", "09T10:30", ToLocation=TO_G),
        announcement("99", "Ankomst", "G", "09T13:30", Canceled=True),
    ]
    monkeypatch.setattr(THIS, "ANNOUNCEMENTS", ANNOUNCEMENTS + canceled)
    _, result = await call(server, "get_departures", station="Cst", to="Göteborg")
    assert [(t["train_number"], t["arrives"]) for t in result["trains"]] == [("421", "13:05")]


async def test_weather_name_must_start_with_place(server, monkeypatch):
    points = WEATHER_POINTS + [weather_point("1", "Gamla Uppsala", 17.62, 59.89, 0.0),
                               weather_point("2", "Uppsala 2", 17.6, 59.9, 0.0)]
    monkeypatch.setattr(THIS, "WEATHER_POINTS", points)
    _, result = await call(server, "get_road_status", place="Uppsala")
    assert [w["station"] for w in result["weather"]] == ["Uppsala", "Uppsala 2"]
