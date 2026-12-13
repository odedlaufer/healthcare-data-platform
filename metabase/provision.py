"""Create the Metabase dashboards through Metabase's API (FR-ADT5; FR-AN6 later).

Idempotent: everything is found by name and created only when missing, and the questions'
SQL is updated to what is here. Run against the local Metabase:

1. First start: the admin account is created with the setup token (secret
   METABASE_ADMIN_PASSWORD); later runs log in with it.
2. The census data source connects to the healthcare database as census_dashboard, a member
   of census_viewer, which reads the census count views only (secret
   CENSUS_DASHBOARD_PASSWORD; Metabase stores it encrypted).
3. The census questions and the "Bed census" dashboard that shows them.

Usage (normally through `make metabase-up`):
    uv run python -m metabase.provision
"""

import json
import os
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

import httpx

from hdp_env import secret

ADMIN_EMAIL = "admin@hdp.local"
CENSUS_SOURCE = "HDP census (counts only)"
DASHBOARD = "Bed census"
READY_TIMEOUT_SECONDS = 300.0


@dataclass(frozen=True, slots=True)
class Question:
    name: str
    sql: str
    display: str
    settings: dict[str, Any]
    row: int
    col: int
    size_x: int
    size_y: int


QUESTIONS = (
    Question(
        "Occupied beds by unit, now",
        "SELECT unit, occupied FROM census.census_by_unit ORDER BY unit",
        "bar",
        {"graph.dimensions": ["unit"], "graph.metrics": ["occupied"]},
        0,
        0,
        12,
        6,
    ),
    Question(
        "Occupied beds in total, now",
        "SELECT coalesce(sum(occupied), 0) AS occupied FROM census.census_by_unit",
        "scalar",
        {},
        0,
        12,
        12,
        6,
    ),
    Question(
        "Occupied beds by hour, last 7 simulated days",
        "SELECT hour, unit, occupied FROM census.census_by_hour"
        " WHERE hour > (SELECT max(hour) FROM census.census_by_hour) - interval '7 days'"
        " ORDER BY hour, unit",
        "line",
        {"graph.dimensions": ["hour", "unit"], "graph.metrics": ["occupied"]},
        6,
        0,
        24,
        8,
    ),
    Question(
        "Arrivals and departures by simulated day",
        "SELECT date_trunc('day', hour) AS day, sum(arrivals) AS arrivals,"
        " sum(departures) AS departures FROM census.census_by_hour GROUP BY 1 ORDER BY 1",
        "bar",
        {"graph.dimensions": ["day"], "graph.metrics": ["arrivals", "departures"]},
        14,
        0,
        24,
        8,
    ),
)


def metabase_url() -> str:
    return os.environ.get("HDP_METABASE_URL", "http://127.0.0.1:43000")


def wait_until_ready(
    client: httpx.Client,
    timeout: float = READY_TIMEOUT_SECONDS,
    poll: float = 5.0,
    sleep: Callable[[float], None] = time.sleep,
) -> None:
    waited = 0.0
    while True:
        try:
            response = client.get("/api/health", timeout=poll)
            if response.status_code == 200 and response.json().get("status") == "ok":
                return
        except (httpx.TransportError, ValueError):
            pass
        if waited >= timeout:
            raise TimeoutError(f"Metabase did not answer within {timeout:.0f} s")
        sleep(poll)
        waited += poll


def log_in(client: httpx.Client, password: str) -> None:
    """Create the admin on first start, then log in; the session goes on every request."""
    properties = client.get("/api/session/properties").json()
    if not properties.get("has-user-setup"):
        client.post(
            "/api/setup",
            json={
                "token": properties["setup-token"],
                "user": {
                    "email": ADMIN_EMAIL,
                    "first_name": "HDP",
                    "last_name": "Admin",
                    "password": password,
                },
                "prefs": {"site_name": "Healthcare Data Platform", "allow_tracking": False},
            },
        ).raise_for_status()
    response = client.post("/api/session", json={"username": ADMIN_EMAIL, "password": password})
    response.raise_for_status()
    client.headers["X-Metabase-Session"] = response.json()["id"]


def find(items: Any, name: str) -> dict[str, Any] | None:
    rows = items.get("data", items) if isinstance(items, dict) else items
    return next((item for item in rows if item.get("name") == name), None)


def census_source(client: httpx.Client, password: str) -> int:
    details = {
        "host": os.environ.get("HDP_METABASE_PG_HOST", "postgres"),
        "port": 5432,
        "dbname": "healthcare",
        "user": "census_dashboard",
        "password": password,
        "ssl": False,
        "schema-filters-type": "inclusion",
        "schema-filters-patterns": "census",
    }
    existing = find(client.get("/api/database").json(), CENSUS_SOURCE)
    if existing:
        client.put(f"/api/database/{existing['id']}", json={"details": details}).raise_for_status()
        return int(existing["id"])
    response = client.post(
        "/api/database", json={"engine": "postgres", "name": CENSUS_SOURCE, "details": details}
    )
    response.raise_for_status()
    return int(response.json()["id"])


def question(client: httpx.Client, database: int, spec: Question) -> int:
    body = {
        "name": spec.name,
        "dataset_query": {"type": "native", "native": {"query": spec.sql}, "database": database},
        "display": spec.display,
        "visualization_settings": spec.settings,
    }
    existing = find(client.get("/api/card", params={"f": "all"}).json(), spec.name)
    if existing:
        client.put(f"/api/card/{existing['id']}", json=body).raise_for_status()
        return int(existing["id"])
    response = client.post("/api/card", json=body)
    response.raise_for_status()
    return int(response.json()["id"])


def dashboard(client: httpx.Client, cards: list[tuple[int, Question]]) -> int:
    existing = find(client.get("/api/dashboard").json(), DASHBOARD)
    if existing:
        dashboard_id = int(existing["id"])
    else:
        response = client.post(
            "/api/dashboard",
            json={"name": DASHBOARD, "description": "Live bed census, counts only (FR-ADT5)."},
        )
        response.raise_for_status()
        dashboard_id = int(response.json()["id"])
    dashcards = [
        {
            "id": -(index + 1),
            "card_id": card_id,
            "row": spec.row,
            "col": spec.col,
            "size_x": spec.size_x,
            "size_y": spec.size_y,
        }
        for index, (card_id, spec) in enumerate(cards)
    ]
    client.put(f"/api/dashboard/{dashboard_id}", json={"dashcards": dashcards}).raise_for_status()
    return dashboard_id


def provision(client: httpx.Client, admin_password: str, census_password: str) -> dict[str, Any]:
    wait_until_ready(client)
    log_in(client, admin_password)
    database = census_source(client, census_password)
    cards = [(question(client, database, spec), spec) for spec in QUESTIONS]
    dashboard_id = dashboard(client, cards)
    return {
        "database": database,
        "questions": [card_id for card_id, _ in cards],
        "dashboard": f"{metabase_url()}/dashboard/{dashboard_id}",
    }


def main() -> int:
    with httpx.Client(base_url=metabase_url(), timeout=60) as client:
        result = provision(
            client, secret("METABASE_ADMIN_PASSWORD"), secret("CENSUS_DASHBOARD_PASSWORD")
        )
    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
