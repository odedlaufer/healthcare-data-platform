"""The platform portal: each gate read from its last run, a gate never run says how to run it,
the vocabulary in use is named, and the page shows counts only."""

from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import httpx
import psycopg
import pytest

from hdp_env import warehouse_dsn
from portal import build

WHEN = datetime(2026, 12, 15, 9, 30, tzinfo=UTC)


def _spec(name: str) -> build.GateSpec:
    return next(spec for spec in build.GATES if spec.name.startswith(name))


def test_a_gate_with_no_run_says_how_to_run_it() -> None:
    for row in (None, (None, None, None)):
        gate = build.gate(_spec("PHI leak"), row)
        assert gate.passed is None and gate.result == "not run yet"
        assert gate.run_with == "make deid-scan" and gate.when is None


@pytest.mark.parametrize(
    ("name", "row", "result", "passed"),
    [
        (
            "Resource accounting",
            (True, 2_319_427, 2, WHEN),
            "2,319,427 exported lines from 2 sources, each loaded or quarantined",
            True,
        ),
        (
            "Resource accounting",
            (False, 10, 1, WHEN),
            "10 exported lines from 1 source do not add up",
            False,
        ),
        (
            "FHIR validation",
            (0.995, 1200, WHEN),
            "lowest 99.5% across 1,200 sampled resources",
            True,
        ),
        (
            "FHIR validation",
            (0.98, 1200, WHEN),
            "lowest 98.0% across 1,200 sampled resources",
            False,
        ),
        ("Patient matching", (1.0, 0.9933, True, WHEN), "precision 100.0%, recall 99.3%", True),
        ("Patient matching", (1.0, None, False, WHEN), "precision 100.0%, recall 0.0%", False),
        (
            "De-identification",
            (True, 2_733_196, WHEN),
            "2,733,196 rows, every one accounted for, no date-shift errors",
            True,
        ),
        (
            "De-identification",
            (False, 5, WHEN),
            "rows unaccounted for or dates shifted inconsistently",
            False,
        ),
        (
            "PHI leak",
            (0, 129_264, 0, 9_026, True, WHEN),
            "0 findings in 129,264 values; 0 of 9,026 planted identifiers left",
            True,
        ),
        (
            "Vocabulary mapping",
            (Decimal("0.9912"), "measurement (hospital_a)", None),
            "lowest 99.1%, in measurement (hospital_a)",
            True,
        ),
        (
            "Vocabulary mapping",
            (Decimal("0.4"), "drug_exposure (hospital_a)", None),
            "lowest 40.0%, in drug_exposure (hospital_a)",
            False,
        ),
        ("Data Quality", (0.957, 0, True, WHEN), "95.7% passed; 0 required checks failed", True),
        (
            "Census accuracy",
            (366, 0, 0, True, WHEN),
            "0 mismatches at 366 instants; 0 beds with two occupants",
            True,
        ),
        ("Census latency", (6.7, True, WHEN), "p95 6.7 ms", True),
        ("Audit alerts", (0, 0, None), "none raised", True),
        ("Audit alerts", (1, 4, WHEN), "1 open of 4 raised", False),
    ],
)
def test_each_gate_reads_its_last_run(
    name: str, row: tuple[Any, ...], result: str, passed: bool
) -> None:
    gate = build.gate(_spec(name), row)
    assert (gate.result, gate.passed) == (result, passed)
    assert gate.when == row[-1]


def test_the_vocabulary_in_use_is_named() -> None:
    assert build.vocabulary(None, None).startswith("No vocabulary is loaded")
    assert "small test vocabulary (52 concepts)" in build.vocabulary(52, None)
    full = build.vocabulary(4_634_023, "v5.0 09-DEC-26")
    assert full == "The CDM is coded against Athena v5.0 09-DEC-26 (4,634,023 concepts)."


def test_a_service_is_running_when_it_answers_at_all() -> None:
    def refused(url: str, timeout: float) -> None:
        raise httpx.ConnectError("refused")

    assert build.probe("http://127.0.0.1:1", get=lambda url, timeout: None)
    assert not build.probe("http://127.0.0.1:1", get=refused)
    up = build.services(check=lambda url: "43000" in url)
    assert [s.name for s in up if s.up] == ["Metabase"]


def _snapshot() -> build.Snapshot:
    zones = (
        build.Zone("Raw zone", "identified", (("patients", 2_894), ("records", None))),
        build.Zone("OMOP CDM", "deidentified", (("people", 2_694),)),
    )
    gates = (
        build.gate(_spec("PHI leak"), (0, 10, 0, 5, True, WHEN)),
        build.gate(_spec("Data Quality"), None),
        build.gate(_spec("Audit alerts"), (1, 1, WHEN)),
    )
    services = (
        build.Service(
            "Metabase <b>", "http://127.0.0.1:43000", "Dashboards", "make metabase-up", False
        ),
    )
    return build.Snapshot(WHEN, zones, gates, "Coded against <test>", services)


def test_the_page_shows_zones_gates_and_tools() -> None:
    page = build.render(_snapshot())
    assert (
        "read from the warehouse at 2026-12-15 09:30 UTC. 1 of 2 gates that have run passed" in page
    )
    assert "<dt>2,894</dt><dd>patients</dd>" in page and "<dt>&ndash;</dt><dd>records</dd>" in page
    assert '<span class="pass">passed</span>' in page and '<span class="fail">failed</span>' in page
    assert "not run: <code>make cdm-dqd</code>" in page
    assert "not running: <code>make metabase-up</code>" in page
    assert "Metabase &lt;b&gt;" in page and "Coded against &lt;test&gt;" in page
    assert page.index('class="side identified"') < page.index('class="side deidentified"')


def test_main_writes_the_page_without_opening_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    class FakeConnection:
        def __enter__(self) -> "FakeConnection":
            return self

        def __exit__(self, *exc: object) -> None:
            return None

    snapshot = _snapshot()
    monkeypatch.setattr(build, "warehouse_dsn", lambda: "postgresql://")
    monkeypatch.setattr("portal.build.psycopg.connect", lambda dsn, autocommit: FakeConnection())
    monkeypatch.setattr(build, "collect", lambda conn: (snapshot.zones, snapshot.gates, "v"))
    monkeypatch.setattr(build, "services", lambda: snapshot.services)
    opened: list[str] = []
    monkeypatch.setattr("webbrowser.open", opened.append)
    out = tmp_path / "portal" / "index.html"
    assert build.main(["--out", str(out), "--no-open"]) == 0
    assert "Platform portal" in out.read_text() and opened == []


@pytest.mark.integration
def test_the_portal_reads_the_live_warehouse() -> None:
    with psycopg.connect(warehouse_dsn(), autocommit=True) as conn:
        zones, gates, vocabulary = build.collect(conn)
    assert next(z.title for z in zones) == "Raw zone"
    assert len(gates) == len(build.GATES)
    assert vocabulary
