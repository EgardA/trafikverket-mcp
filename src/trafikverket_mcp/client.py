"""Low-level client for Trafikverket's open data API.

Every request is a POST of an XML query, for example:

    <REQUEST>
      <LOGIN authenticationkey="..." />
      <QUERY objecttype="TrainStation" schemaversion="1.5" namespace="rail.infrastructure">
        <FILTER><AND><EQ name="Advertised" value="true" /></AND></FILTER>
        <INCLUDE>AdvertisedLocationName</INCLUDE>
      </QUERY>
    </REQUEST>
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Any
from xml.sax.saxutils import quoteattr

import httpx
from mcp.server.mcpserver.exceptions import ToolError

API_URL = "https://api.trafikinfo.trafikverket.se/v2/data.json"


@dataclass(frozen=True)
class Schema:
    version: str
    namespace: str | None = None


# Check these against Trafikverket's docs when upgrading.
SCHEMAS = {
    "TrainAnnouncement": Schema("1.9"),
    "TrainStation": Schema("1.5", namespace="rail.infrastructure"),
    "Situation": Schema("1.6", namespace="road.trafficinfo"),
}


class TrafikverketError(ToolError):
    """The API rejected the request or could not be reached.

    Subclassing ToolError means the message is shown to the model as is.
    """


@dataclass(frozen=True)
class Filter:
    """One filter condition, e.g. Filter("EQ", "LocationSignature", "Cst")."""

    operator: str
    field: str
    value: str

    def to_xml(self) -> str:
        return f"<{self.operator} name={quoteattr(self.field)} value={quoteattr(self.value)} />"


def build_request(
    api_key: str,
    objecttype: str,
    filters: list[Filter] | None = None,
    include: list[str] | None = None,
    limit: int | None = None,
    orderby: str | None = None,
) -> str:
    schema = SCHEMAS[objecttype]

    query_attributes = {
        "objecttype": objecttype,
        "schemaversion": schema.version,
        "namespace": schema.namespace,
        "limit": str(limit) if limit is not None else None,
        "orderby": orderby,
    }
    attributes = " ".join(
        f"{name}={quoteattr(value)}" for name, value in query_attributes.items() if value
    )

    body = ""
    if filters:
        conditions = "".join(f.to_xml() for f in filters)
        body += f"<FILTER><AND>{conditions}</AND></FILTER>"
    for field in include or []:
        body += f"<INCLUDE>{field}</INCLUDE>"

    login = f"<LOGIN authenticationkey={quoteattr(api_key)} />"
    return f"<REQUEST>{login}<QUERY {attributes}>{body}</QUERY></REQUEST>"


class TrafikverketClient:
    def __init__(self, api_key: str | None = None, http: httpx.AsyncClient | None = None):
        self._api_key = api_key
        self._http = http or httpx.AsyncClient(timeout=20)

    @property
    def api_key(self) -> str:
        key = self._api_key or os.environ.get("TRAFIKVERKET_API_KEY")
        if not key:
            raise TrafikverketError(
                "TRAFIKVERKET_API_KEY is not set. Get a free key at "
                "https://data.trafikverket.se and add it to the server's environment."
            )
        return key

    async def query(self, objecttype: str, **options: Any) -> list[dict[str, Any]]:
        """Run one query and return the list of objects it found."""
        xml = build_request(self.api_key, objecttype, **options)
        response = await self._post(xml)
        result = self._first_result(response)

        if "ERROR" in result:
            raise TrafikverketError(result["ERROR"].get("MESSAGE", "Unknown API error"))
        return result.get(objecttype, [])

    async def _post(self, xml: str) -> httpx.Response:
        try:
            return await self._http.post(
                API_URL, content=xml.encode(), headers={"Content-Type": "text/xml"}
            )
        except httpx.HTTPError as exc:
            raise TrafikverketError(f"Could not reach Trafikverket: {exc}") from exc

    @staticmethod
    def _first_result(response: httpx.Response) -> dict[str, Any]:
        try:
            results = response.json()["RESPONSE"]["RESULT"]
            return results[0]
        except (ValueError, KeyError, IndexError):
            raise TrafikverketError(
                f"Unexpected response from Trafikverket (HTTP {response.status_code})"
            )
