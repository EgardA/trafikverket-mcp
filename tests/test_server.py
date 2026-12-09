import re

import httpx
import pytest
from mcp.client import Client

from trafikverket_mcp.client import Filter, TrafikverketClient, build_request
from trafikverket_mcp.server import create_server

STATIONS = [
    {"LocationSignature": "Cst", "AdvertisedLocationName": "Stockholm Central"},
    {"LocationSignature": "Sst", "AdvertisedLocationName": "Stockholm Södra"},
    {"LocationSignature": "G", "AdvertisedLocationName": "Göteborg Central"},
    {"LocationSignature": "U", "AdvertisedLocationName": "Uppsala Central"},
]

DEPARTURES = [
    {   # already left: should be dropped
        "AdvertisedTrainIdent": "100",
        "AdvertisedTimeAtLocation": "2026-12-09T09:50:00.000+01:00",
        "TimeAtLocation": "2026-12-09T09:51:00.000+01:00",
        "ToLocation": [{"LocationName": "U", "Order": 0}],
    },
    {
        "AdvertisedTrainIdent": "421",
        "AdvertisedTimeAtLocation": "2026-12-09T10:05:00.000+01:00",
        "EstimatedTimeAtLocation": "2026-12-09T10:17:00.000+01:00",
        "TrackAtLocation": "14",
        "Canceled": False,
        "ProductInformation": [{"Code": "PNA014", "Description": "SJ Snabbtåg"}],
        "Deviation": [{"Code": "ANA027", "Description": "Signalfel"}],
        "ToLocation": [{"LocationName": "G", "Order": 0}],
    },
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
        data = {"TrainStation": STATIONS, "TrainAnnouncement": DEPARTURES,
                "Situation": SITUATIONS}[objecttype]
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


async def test_search_station(server):
    _, result = await call(server, "search_station", query="stockholm")
    assert [s["signature"] for s in result] == ["Cst", "Sst"]


async def test_departures_resolve_names_and_delays(server, requests_seen):
    is_error, result = await call(server, "get_departures", station="Stockholm Central")
    assert not is_error
    assert result["signature"] == "Cst"
    assert result["trains"] == [{
        "train_number": "421", "product": "SJ Snabbtåg",
        "destination": ["Göteborg Central"], "origin": None,
        "scheduled": "10:05", "expected": "10:17", "delay_minutes": 12,
        "track": "14", "canceled": False, "notices": ["Signalfel"],
    }]
    assert '<EQ name="ActivityType" value="Avgang" />' in requests_seen[-1]


async def test_station_list_is_cached(server, requests_seen):
    await call(server, "get_departures", station="Cst")
    await call(server, "get_arrivals", station="Cst")
    assert sum('objecttype="TrainStation"' in r for r in requests_seen) == 1


async def test_ambiguous_station_is_reported(server):
    is_error, text = await call(server, "get_departures", station="Stockholm")
    assert is_error and "ambiguous" in text and "Stockholm Södra (Sst)" in text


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
