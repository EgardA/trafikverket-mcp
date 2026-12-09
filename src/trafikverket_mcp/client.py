"""Async client for Trafikverket's open data API."""

from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Any
from xml.sax.saxutils import quoteattr

import httpx

API_URL = "https://api.trafikinfo.trafikverket.se/v2/data.json"

# Check these against Trafikverket's docs when upgrading.
SCHEMAS: dict[str, tuple[str, str | None]] = {
    "TrainAnnouncement": ("1.9", None),
    "TrainStation": ("1.5", "rail.infrastructure"),
    "Situation": ("1.5", None),
}


class TrafikverketError(Exception):
    """The API rejected the request or could not be reached."""


@dataclass
class Filter:
    """A filter element, e.g. Filter("EQ", "LocationSignature", "Cst")."""

    op: str
    name: str
    value: str

    def to_xml(self) -> str:
        return f"<{self.op} name={quoteattr(self.name)} value={quoteattr(self.value)} />"


def build_request(
    api_key: str,
    objecttype: str,
    filters: list[Filter] | None = None,
    include: list[str] | None = None,
    limit: int | None = None,
    orderby: str | None = None,
) -> str:
    version, namespace = SCHEMAS[objecttype]
    attrs = f"objecttype={quoteattr(objecttype)} schemaversion={quoteattr(version)}"
    if namespace:
        attrs += f" namespace={quoteattr(namespace)}"
    if limit is not None:
        attrs += f" limit={quoteattr(str(limit))}"
    if orderby:
        attrs += f" orderby={quoteattr(orderby)}"

    body = ""
    if filters:
        body += "<FILTER><AND>" + "".join(f.to_xml() for f in filters) + "</AND></FILTER>"
    for field in include or []:
        body += f"<INCLUDE>{field}</INCLUDE>"

    return (
        f"<REQUEST><LOGIN authenticationkey={quoteattr(api_key)} />"
        f"<QUERY {attrs}>{body}</QUERY></REQUEST>"
    )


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

    async def query(self, objecttype: str, **kwargs: Any) -> list[dict[str, Any]]:
        xml = build_request(self.api_key, objecttype, **kwargs)
        try:
            resp = await self._http.post(
                API_URL, content=xml.encode(), headers={"Content-Type": "text/xml"}
            )
        except httpx.HTTPError as exc:
            raise TrafikverketError(f"Could not reach Trafikverket: {exc}") from exc

        try:
            data = resp.json()
        except ValueError:
            raise TrafikverketError(f"Trafikverket returned HTTP {resp.status_code}")

        results = data.get("RESPONSE", {}).get("RESULT", [])
        if not results:
            raise TrafikverketError(f"Unexpected response (HTTP {resp.status_code})")
        result = results[0]
        if "ERROR" in result:
            raise TrafikverketError(result["ERROR"].get("MESSAGE", "Unknown API error"))
        return result.get(objecttype, [])
