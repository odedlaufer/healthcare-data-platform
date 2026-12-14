"""Create the Metabase dashboards through Metabase's API (FR-ADT5, FR-AN6).

Each dashboard reads through its own data source, which logs in to the warehouse as a member
of one narrow role, so no Metabase login reaches identified or person-level data:

- "Bed census": census_dashboard, in census_viewer (the census count views).
- "Clinical quality": research_dashboard, in researcher (the small-cell-suppressed views).
- "Data quality": quality_dashboard, in quality_viewer (run histories in ops).
- "Governance": governance_dashboard, in audit_viewer (the audit count views).

Idempotent: everything is found by name and created only when missing; the questions' SQL
and the dashboards' layout are set to what is here. On first start the admin account is
created with the setup token (secret METABASE_ADMIN_PASSWORD); later runs log in with it.

Usage (normally through `make metabase-up`):
    uv run python -m metabase.provision
"""

import json
import os
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

import httpx

from hdp_env import secret

ADMIN_EMAIL = "admin@hdp.local"
READY_TIMEOUT_SECONDS = 300.0


@dataclass(frozen=True, slots=True)
class Source:
    name: str
    user: str
    password_secret: str
    schema: str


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


@dataclass(frozen=True, slots=True)
class Board:
    name: str
    description: str
    source: Source
    questions: tuple[Question, ...] = field(default_factory=tuple)


CENSUS = Source(
    "HDP census (counts only)", "census_dashboard", "CENSUS_DASHBOARD_PASSWORD", "census"
)
RESEARCH = Source(
    "HDP research (suppressed views)", "research_dashboard", "RESEARCH_DASHBOARD_PASSWORD", "marts"
)
QUALITY = Source("HDP data quality", "quality_dashboard", "QUALITY_DASHBOARD_PASSWORD", "ops")
GOVERNANCE = Source(
    "HDP governance (audit counts)",
    "governance_dashboard",
    "GOVERNANCE_DASHBOARD_PASSWORD",
    "audit",
)
SOURCES = (CENSUS, RESEARCH, QUALITY, GOVERNANCE)


def _bar(dimensions: list[str], metrics: list[str]) -> dict[str, Any]:
    return {"graph.dimensions": dimensions, "graph.metrics": metrics}


BOARDS = (
    Board(
        "Bed census",
        "Live bed census, counts only (FR-ADT5).",
        CENSUS,
        (
            Question(
                "Occupied beds by unit, now",
                "SELECT unit, occupied FROM census.census_by_unit ORDER BY unit",
                "bar",
                _bar(["unit"], ["occupied"]),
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
                _bar(["hour", "unit"], ["occupied"]),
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
                _bar(["day"], ["arrivals", "departures"]),
                14,
                0,
                24,
                8,
            ),
        ),
    ),
    Board(
        "Clinical quality",
        "Readmissions, length of stay, HbA1c control and ED arrivals, from the researcher views:"
        " counts under 11 are suppressed (FR-AN1 to AN6, ADR-013).",
        RESEARCH,
        (
            Question(
                "30-day readmission rate by year",
                "SELECT discharge_year::text AS discharge_year, source, readmission_rate"
                " FROM marts.researcher_readmissions_by_year"
                " WHERE readmission_rate IS NOT NULL ORDER BY discharge_year, source",
                "bar",
                _bar(["discharge_year", "source"], ["readmission_rate"]),
                0,
                0,
                16,
                7,
            ),
            Question(
                "HbA1c control in the diabetes cohort",
                "SELECT cohort, tested, in_control, share_in_control"
                " FROM marts.researcher_diabetes_hba1c",
                "table",
                {},
                0,
                16,
                8,
                7,
            ),
            Question(
                "Mean length of stay by condition group (days)",
                "SELECT condition_group, unit, stays, los_days_mean"
                " FROM marts.researcher_length_of_stay WHERE stays IS NOT NULL"
                " ORDER BY los_days_mean DESC",
                "bar",
                _bar(["condition_group", "unit"], ["los_days_mean"]),
                7,
                0,
                12,
                8,
            ),
            Question(
                "Emergency arrivals by hour of day",
                "SELECT arrival_hour, source, visits FROM marts.researcher_ed_visits_by_hour"
                " WHERE visits IS NOT NULL ORDER BY arrival_hour, source",
                "bar",
                _bar(["arrival_hour", "source"], ["visits"]),
                7,
                12,
                12,
                8,
            ),
        ),
    ),
    Board(
        "Data quality",
        "The quality gates run after run: DQD (DQ-12), vocabulary mapping (DQ-11), patient"
        " matching (DQ-07), PHI leak scans (DQ-08) and the census (DQ-13, DQ-14) (FR-AN6).",
        QUALITY,
        (
            Question(
                "DQD pass rate by run",
                "SELECT recorded_at, pass_rate, dq12_passed FROM ops.dqd_run ORDER BY recorded_at",
                "line",
                _bar(["recorded_at"], ["pass_rate"]),
                0,
                0,
                12,
                7,
            ),
            Question(
                "DQD checks by category, latest run",
                "SELECT category, (counts ->> 'passed')::int AS passed,"
                " (counts ->> 'failed')::int AS failed"
                " FROM ops.dqd_run, jsonb_each(by_category) AS c(category, counts)"
                " WHERE run_id = (SELECT run_id FROM ops.dqd_run ORDER BY recorded_at DESC LIMIT 1)"
                " ORDER BY category",
                "bar",
                _bar(["category"], ["passed", "failed"]),
                0,
                12,
                12,
                7,
            ),
            Question(
                "Vocabulary mapping rate by source and table (DQ-11)",
                "SELECT source, cdm_table, records, rate, gated FROM ops.mapping_rate"
                " ORDER BY source, cdm_table",
                "table",
                {},
                7,
                0,
                12,
                8,
            ),
            Question(
                "Patient matching precision and recall (DQ-07)",
                "SELECT scored_at, noise_level, precision, recall, dq07_passed"
                " FROM ops.match_score ORDER BY scored_at",
                "table",
                {},
                7,
                12,
                12,
                8,
            ),
            Question(
                "PHI leak scans (DQ-08)",
                "SELECT scanned_at, columns_scanned, values_scanned, findings, planted_found,"
                " dq08_passed FROM ops.phi_scan ORDER BY scanned_at",
                "table",
                {},
                15,
                0,
                12,
                6,
            ),
            Question(
                "Census checks (DQ-13, DQ-14, latency)",
                "SELECT recorded_at, instants, jsonb_array_length(mismatches) AS mismatches,"
                " shared_beds, latency_p95_ms, dq13_passed, dq14_passed, latency_passed"
                " FROM ops.census_check ORDER BY recorded_at",
                "table",
                {},
                15,
                12,
                12,
                6,
            ),
        ),
    ),
    Board(
        "Governance",
        "Who touched identified data, when and how much, and the alerts raised (GOV-5, GOV-6)."
        " Counts only.",
        GOVERNANCE,
        (
            Question(
                "Statements on identified data by day and client",
                "SELECT day, via, sum(statements) AS statements"
                " FROM audit.identified_access_by_day GROUP BY day, via ORDER BY day",
                "bar",
                _bar(["day", "via"], ["statements"]),
                0,
                0,
                16,
                7,
            ),
            Question(
                "Open alerts",
                "SELECT coalesce(sum(open), 0) AS open_alerts FROM audit.alerts_by_day",
                "scalar",
                {},
                0,
                16,
                8,
                7,
            ),
            Question(
                "Who reads identified data, last 30 days",
                "SELECT user_name, via, audit_class, sum(statements) AS statements"
                " FROM audit.identified_access_by_day WHERE day > current_date - 30"
                " GROUP BY user_name, via, audit_class ORDER BY statements DESC",
                "table",
                {},
                7,
                0,
                12,
                8,
            ),
            Question(
                "Alerts by day and rule",
                "SELECT day, rule, sum(alerts) AS alerts FROM audit.alerts_by_day"
                " GROUP BY day, rule ORDER BY day",
                "bar",
                _bar(["day", "rule"], ["alerts"]),
                7,
                12,
                12,
                8,
            ),
        ),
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


LOGIN_ATTEMPTS = 12
LOGIN_RETRY_SECONDS = 5.0


def log_in(
    client: httpx.Client, password: str, sleep: Callable[[float], None] = time.sleep
) -> None:
    """Create the admin on first start, then log in; the session goes on every request.

    Just after Metabase (re)starts it can answer its health check and still refuse a correct
    login for a while, so a 401 or a 5xx is retried for up to a minute."""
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
    for attempt in range(1, LOGIN_ATTEMPTS + 1):
        response = client.post("/api/session", json={"username": ADMIN_EMAIL, "password": password})
        if response.status_code == 200 or attempt == LOGIN_ATTEMPTS:
            break
        if response.status_code != 401 and response.status_code < 500:
            break
        sleep(LOGIN_RETRY_SECONDS)
    response.raise_for_status()
    client.headers["X-Metabase-Session"] = response.json()["id"]


def find(items: Any, name: str) -> dict[str, Any] | None:
    rows = items.get("data", items) if isinstance(items, dict) else items
    return next((item for item in rows if item.get("name") == name), None)


def data_source(client: httpx.Client, source: Source, password: str) -> int:
    details = {
        "host": os.environ.get("HDP_METABASE_PG_HOST", "postgres"),
        "port": 5432,
        "dbname": "healthcare",
        "user": source.user,
        "password": password,
        "ssl": False,
        "schema-filters-type": "inclusion",
        "schema-filters-patterns": source.schema,
    }
    existing = find(client.get("/api/database").json(), source.name)
    if existing:
        client.put(f"/api/database/{existing['id']}", json={"details": details}).raise_for_status()
        return int(existing["id"])
    response = client.post(
        "/api/database", json={"engine": "postgres", "name": source.name, "details": details}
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


def dashboard(client: httpx.Client, board: Board, cards: list[tuple[int, Question]]) -> int:
    existing = find(client.get("/api/dashboard").json(), board.name)
    if existing:
        dashboard_id = int(existing["id"])
    else:
        response = client.post(
            "/api/dashboard", json={"name": board.name, "description": board.description}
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


def provision(
    client: httpx.Client, admin_password: str, passwords: dict[str, str]
) -> dict[str, Any]:
    """``passwords``: each source's login password, by its secret's name."""
    wait_until_ready(client)
    log_in(client, admin_password)
    databases = {
        source.name: data_source(client, source, passwords[source.password_secret])
        for source in SOURCES
    }
    result: dict[str, Any] = {"databases": databases, "dashboards": {}}
    for board in BOARDS:
        cards = [(question(client, databases[board.source.name], q), q) for q in board.questions]
        dashboard_id = dashboard(client, board, cards)
        result["dashboards"][board.name] = f"{metabase_url()}/dashboard/{dashboard_id}"
    return result


def main() -> int:
    with httpx.Client(base_url=metabase_url(), timeout=60) as client:
        result = provision(
            client,
            secret("METABASE_ADMIN_PASSWORD"),
            {source.password_secret: secret(source.password_secret) for source in SOURCES},
        )
    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
