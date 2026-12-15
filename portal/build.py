"""Build the platform portal: one local page from the warehouse, at data/portal/index.html.

The page says, at the moment it is built:

- what each zone holds, from the identified raw zone to the marts and the live census;
- whether each gate passed on its last run, read from the ops tables the gates write to
  (accounting, validation, matching, the leak scan, mapping, DQD, the census), and the open
  audit alerts;
- which vocabulary the CDM is coded against (a full Athena release, or the small test
  vocabulary CI and ``make demo`` use);
- where each tool is, and whether it answers now.

Counts only: the page shows no record, so it can be built by the admin and read by anyone.
A gate that has never run says so, with the command that runs it.

Usage (normally through ``make portal``):
    uv run python -m portal.build [--out data/portal/index.html] [--no-open]
"""

import argparse
import html
import sys
import webbrowser
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
import psycopg
from psycopg.rows import TupleRow

from docsite.build import FONTS, STYLE
from hdp_env import warehouse_dsn

Conn = psycopg.Connection[TupleRow]
Row = tuple[Any, ...]

OUT = Path("data/portal/index.html")
DOCS_SITE = "https://odedlaufer.github.io/healthcare-data-platform/"
REPO = "https://github.com/odedlaufer/healthcare-data-platform"
# Fewer concepts than this is the test vocabulary (tests/golden, tests/pipeline), not Athena.
FULL_VOCABULARY = 100_000


@dataclass(frozen=True, slots=True)
class Gate:
    name: str
    target: str
    result: str
    passed: bool | None  # None: never run
    when: datetime | None
    run_with: str


@dataclass(frozen=True, slots=True)
class Zone:
    title: str
    side: str  # identified or deidentified
    counts: tuple[tuple[str, int | None], ...]


@dataclass(frozen=True, slots=True)
class Service:
    name: str
    url: str
    purpose: str
    start_with: str
    up: bool


@dataclass(frozen=True, slots=True)
class Snapshot:
    built_at: datetime
    zones: tuple[Zone, ...]
    gates: tuple[Gate, ...]
    vocabulary: str
    services: tuple[Service, ...]


def _pct(value: float) -> str:
    return f"{value * 100:.1f}%"


def _n(value: Any) -> str:
    return f"{int(value):,}"


# Each gate: name, target, the command that runs it, the query for its last result (the
# last column is when it ran; a NULL first column means it has never run), and how to read it.
@dataclass(frozen=True, slots=True)
class GateSpec:
    name: str
    target: str
    run_with: str
    sql: str
    judge: Callable[[Row], tuple[str, bool]]


def _accounting(row: Row) -> tuple[str, bool]:
    matched, lines, sources = row[0], row[1], row[2]
    detail = f"{_n(lines)} exported lines from {_n(sources)} source{'s' * (sources != 1)}"
    return (
        f"{detail}, each loaded or quarantined" if matched else f"{detail} do not add up"
    ), bool(matched)


def _validation(row: Row) -> tuple[str, bool]:
    lowest, sampled = row[0], row[1]
    return f"lowest {_pct(lowest)} across {_n(sampled)} sampled resources", lowest >= 0.99


def _matching(row: Row) -> tuple[str, bool]:
    precision, recall, passed = row[0], row[1], row[2]
    return f"precision {_pct(precision)}, recall {_pct(recall or 0)}", bool(passed)


def _deid(row: Row) -> tuple[str, bool]:
    matched, rows = row[0], row[1]
    return (
        f"{_n(rows)} rows, every one accounted for, no date-shift errors"
        if matched
        else "rows unaccounted for or dates shifted inconsistently"
    ), bool(matched)


def _leak(row: Row) -> tuple[str, bool]:
    findings, scanned, planted_found, planted, passed = row[0], row[1], row[2], row[3], row[4]
    return (
        f"{_n(findings)} findings in {_n(scanned)} values; "
        f"{_n(planted_found)} of {_n(planted)} planted identifiers left"
    ), bool(passed)


def _mapping(row: Row) -> tuple[str, bool]:
    lowest, where = row[0], row[1]
    return f"lowest {_pct(float(lowest))}, in {where}", float(lowest) >= 0.98


def _dqd(row: Row) -> tuple[str, bool]:
    rate, required_failed, passed = row[0], row[1], row[2]
    return f"{_pct(rate or 0)} passed; {_n(required_failed)} required checks failed", bool(passed)


def _census(row: Row) -> tuple[str, bool]:
    instants, mismatches, shared, passed = row[0], row[1], row[2], row[3]
    return (
        f"{_n(mismatches)} mismatches at {_n(instants)} instants; "
        f"{_n(shared)} beds with two occupants"
    ), bool(passed)


def _latency(row: Row) -> tuple[str, bool]:
    p95, passed = row[0], row[1]
    return f"p95 {p95:,.1f} ms", bool(passed)


def _alerts(row: Row) -> tuple[str, bool]:
    open_alerts, raised = row[0], row[1]
    if not raised:
        return "none raised", True
    return f"{_n(open_alerts)} open of {_n(raised)} raised", open_alerts == 0


GATES = (
    GateSpec(
        "Resource accounting (DQ-03)",
        "exported = loaded + quarantined",
        "make fhir-flatten",
        "WITH latest AS (SELECT DISTINCT ON (source) source, run_id FROM ops.resource_accounting"
        " ORDER BY source, recorded_at DESC)"
        " SELECT bool_and(a.matched), sum(a.exported_lines), count(DISTINCT a.source),"
        " max(a.recorded_at) FROM ops.resource_accounting a JOIN latest USING (source, run_id)",
        _accounting,
    ),
    GateSpec(
        "FHIR validation (DQ-02)",
        "≥ 99% per resource type",
        "make fhir-validate",
        "WITH latest AS (SELECT DISTINCT ON (source) source, run_id FROM ops.fhir_validation"
        " ORDER BY source, validated_at DESC)"
        " SELECT min(v.pass_rate), sum(v.sampled), max(v.validated_at)"
        " FROM ops.fhir_validation v JOIN latest USING (source, run_id)",
        _validation,
    ),
    GateSpec(
        "Patient matching (DQ-07)",
        "precision ≥ 99%, recall ≥ 95%",
        "make mpi-score",
        "SELECT precision, recall, dq07_passed, scored_at FROM ops.match_score"
        " ORDER BY scored_at DESC LIMIT 1",
        _matching,
    ),
    GateSpec(
        "De-identification accounting (DQ-09)",
        "every row kept, intervals unchanged",
        "make deid-build",
        "WITH latest AS (SELECT run_id FROM ops.deid_accounting ORDER BY recorded_at DESC LIMIT 1)"
        " SELECT bool_and(matched), sum(deid_rows), max(recorded_at)"
        " FROM ops.deid_accounting JOIN latest USING (run_id)",
        _deid,
    ),
    GateSpec(
        "PHI leak scan (DQ-08)",
        "0 findings",
        "make deid-scan",
        "SELECT findings, values_scanned, planted_found, planted_values, dq08_passed, scanned_at"
        " FROM ops.phi_scan ORDER BY scanned_at DESC LIMIT 1",
        _leak,
    ),
    GateSpec(
        "Vocabulary mapping (DQ-11)",
        "≥ 98% per source and table",
        "make cdm-gate",
        "SELECT min(rate), (array_agg(cdm_table || ' (' || source || ')' ORDER BY rate))[1],"
        " NULL::timestamptz FROM ops.mapping_rate WHERE gated AND rate IS NOT NULL",
        _mapping,
    ),
    GateSpec(
        "Data Quality Dashboard (DQ-12)",
        "≥ 95%, no required check failed",
        "make cdm-dqd",
        "SELECT pass_rate, required_failed, dq12_passed, recorded_at FROM ops.dqd_run"
        " ORDER BY recorded_at DESC LIMIT 1",
        _dqd,
    ),
    GateSpec(
        "Census accuracy (DQ-13, DQ-14)",
        "matches the truth at every instant",
        "make adt-score",
        "SELECT instants, jsonb_array_length(mismatches), shared_beds, dq13_passed AND dq14_passed,"
        " recorded_at FROM ops.census_check ORDER BY recorded_at DESC LIMIT 1",
        _census,
    ),
    GateSpec(
        "Census latency",
        "p95 < 5 s",
        "make adt-score",
        "SELECT latency_p95_ms, latency_passed, recorded_at FROM ops.census_check"
        " WHERE latency_p95_ms IS NOT NULL ORDER BY recorded_at DESC LIMIT 1",
        _latency,
    ),
    GateSpec(
        "Audit alerts (GOV-6)",
        "every alert reviewed",
        "make audit-load",
        "SELECT count(*) FILTER (WHERE acknowledged_at IS NULL), count(*), max(raised_at)"
        " FROM audit.alerts",
        _alerts,
    ),
)


ZONES: tuple[tuple[str, str, tuple[tuple[str, str], ...]], ...] = (
    (
        "Raw zone",
        "identified",
        (
            (
                "patients",
                "SELECT (SELECT count(*) FROM raw_phi.fhir_patient)"
                " + (SELECT count(*) FROM raw_phi.clinic_b_patient)",
            ),
            (
                "records",
                "SELECT sum(n_live_tup)::bigint FROM pg_stat_user_tables"
                " WHERE schemaname = 'raw_phi'",
            ),
        ),
    ),
    (
        "Patient index",
        "identified",
        (
            ("people", "SELECT count(*) FROM mpi.golden_person"),
            ("linked records", "SELECT count(*) FROM mpi.person_links"),
        ),
    ),
    (
        "Live bed census",
        "identified",
        (
            ("beds occupied now", "SELECT count(*) FILTER (WHERE occupied) FROM census.bed_state"),
            ("messages applied", "SELECT count(*) FROM census.applied_message"),
        ),
    ),
    (
        "De-identified",
        "deidentified",
        (
            ("people", "SELECT count(*) FROM deid.person"),
            (
                "records",
                "SELECT sum(n_live_tup)::bigint FROM pg_stat_user_tables WHERE schemaname = 'deid'",
            ),
        ),
    ),
    (
        "OMOP CDM",
        "deidentified",
        (
            ("people", "SELECT count(*) FROM cdm.person"),
            (
                "visits and events",
                "SELECT (SELECT count(*) FROM cdm.visit_occurrence)"
                " + (SELECT count(*) FROM cdm.condition_occurrence)"
                " + (SELECT count(*) FROM cdm.drug_exposure)"
                " + (SELECT count(*) FROM cdm.procedure_occurrence)"
                " + (SELECT count(*) FROM cdm.measurement)"
                " + (SELECT count(*) FROM cdm.observation)",
            ),
        ),
    ),
    (
        "Marts",
        "deidentified",
        (
            (
                "marts",
                "SELECT count(*) FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace"
                " WHERE n.nspname = 'marts' AND c.relkind IN ('r', 'v', 'm')"
                " AND c.relname NOT LIKE 'researcher\\_%'",
            ),
            (
                "researcher views",
                "SELECT count(*) FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace"
                " WHERE n.nspname = 'marts' AND c.relkind IN ('r', 'v', 'm')"
                " AND c.relname LIKE 'researcher\\_%'",
            ),
        ),
    ),
)

# (name, url, what it is for, how to start it)
SERVICES = (
    (
        "Airflow",
        "http://127.0.0.1:48080",
        "Runs the pipelines, in order, every day",
        "make airflow-up",
    ),
    (
        "Metabase",
        "http://127.0.0.1:43000",
        "Dashboards: clinical quality, bed census, data quality, governance",
        "make metabase-up",
    ),
    (
        "OpenMetadata",
        "http://127.0.0.1:48585",
        "Catalog: lineage, PII and PHI tags, business glossary",
        "make catalog-up",
    ),
    (
        "HAPI FHIR",
        "http://127.0.0.1:48090/fhir",
        "Hospital A's FHIR server, the source system",
        "make fhir-up",
    ),
    ("RabbitMQ", "http://127.0.0.1:48672", "The ADT feed's durable queues", "make adt-up"),
)


def _query(conn: Conn, sql: str) -> Row | None:
    """The query's first row, or None when a relation it reads does not exist yet."""
    try:
        return conn.execute(sql).fetchone()
    except (psycopg.errors.UndefinedTable, psycopg.errors.InvalidSchemaName):
        return None


def gate(spec: GateSpec, row: Row | None) -> Gate:
    if row is None or row[0] is None:
        return Gate(spec.name, spec.target, "not run yet", None, None, spec.run_with)
    result, passed = spec.judge(row)
    return Gate(spec.name, spec.target, result, passed, row[-1], spec.run_with)


def vocabulary(concepts: int | None, version: str | None) -> str:
    if not concepts:
        return "No vocabulary is loaded: run make vocab with an Athena download."
    if concepts < FULL_VOCABULARY:
        return (
            f"The CDM is coded against a small test vocabulary ({concepts:,} concepts), as in "
            "CI, so most codes map to no standard concept and the mapping gate cannot pass. "
            "Load a full Athena release with make vocab for real mapping rates."
        )
    return f"The CDM is coded against Athena {version or 'release'} ({concepts:,} concepts)."


def collect(conn: Conn) -> tuple[tuple[Zone, ...], tuple[Gate, ...], str]:
    zones = tuple(
        Zone(
            title,
            side,
            tuple(
                (
                    label,
                    None if (row := _query(conn, sql)) is None or row[0] is None else int(row[0]),
                )
                for label, sql in counts
            ),
        )
        for title, side, counts in ZONES
    )
    gates = tuple(gate(spec, _query(conn, spec.sql)) for spec in GATES)
    concepts = _query(conn, "SELECT count(*) FROM vocab.concept")
    version = _query(
        conn, "SELECT vocabulary_version FROM vocab.vocabulary WHERE vocabulary_id = 'None'"
    )
    return (
        zones,
        gates,
        vocabulary(concepts[0] if concepts else None, version[0] if version else None),
    )


def probe(url: str, get: Callable[..., Any] = httpx.get) -> bool:
    try:
        get(url, timeout=1.5)
    except httpx.HTTPError:
        return False
    return True


def services(check: Callable[[str], bool] = probe) -> tuple[Service, ...]:
    return tuple(
        Service(name, url, purpose, start_with, check(url))
        for name, url, purpose, start_with in SERVICES
    )


PORTAL_STYLE = """
.zones { display: grid; grid-template-columns: 3fr 3fr; gap: 0 1.25rem; margin-top: 1.25rem; }
.side { border-radius: 4px; padding: 1rem 1.25rem 1.25rem; }
.side.identified { background: var(--identified-tint); }
.side.deidentified { background: var(--deid-tint); }
.side > p { margin: 0 0 0.75rem; font-weight: 600; font-size: 0.95rem; }
.side.identified > p { color: var(--identified); } .side.deidentified > p { color: var(--deid); }
.side .row { display: grid; grid-template-columns: repeat(3, 1fr); gap: 0.75rem; }
.zone { background: #fff; border-radius: 3px; padding: 0.8rem 0.9rem; border: 1px solid; }
.identified .zone { border-color: var(--identified); }
.deidentified .zone { border-color: var(--deid); }
.zone h3 { margin: 0 0 0.5rem; font-family: var(--sans); font-size: 0.98rem; }
.zone dl { margin: 0; }
.zone dt { font-family: var(--serif); font-size: 1.35rem; color: var(--ink); line-height: 1.1; }
.zone dd { margin: 0 0 0.45rem; color: var(--muted); font-size: 0.85rem; }
.vocab { color: var(--muted); max-width: 70ch; margin-top: 1rem; }
td.status { white-space: nowrap; } td.when { white-space: nowrap; color: var(--muted); }
.never { color: var(--muted); }
.tools td:first-child { white-space: nowrap; }
@media (max-width: 900px) { .zones, .side .row { grid-template-columns: 1fr; } }
"""


def _when(value: datetime | None) -> str:
    return f"{value.astimezone(UTC):%Y-%m-%d %H:%M} UTC" if value else ""


def _status(passed: bool | None, run_with: str) -> str:
    if passed is None:
        return f'<span class="never">not run: <code>{html.escape(run_with)}</code></span>'
    return '<span class="pass">passed</span>' if passed else '<span class="fail">failed</span>'


def _zone(zone: Zone) -> str:
    counts = "".join(
        f"<dt>{'&ndash;' if value is None else f'{value:,}'}</dt><dd>{html.escape(label)}</dd>"
        for label, value in zone.counts
    )
    return f'<section class="zone"><h3>{html.escape(zone.title)}</h3><dl>{counts}</dl></section>'


def _side(zones: Sequence[Zone], side: str, label: str) -> str:
    inner = "".join(_zone(z) for z in zones if z.side == side)
    return f'<div class="side {side}"><p>{label}</p><div class="row">{inner}</div></div>'


def render(snapshot: Snapshot) -> str:
    gates = "".join(
        f"<tr><td>{html.escape(g.name)}</td><td>{html.escape(g.target)}</td>"
        f"<td>{html.escape(g.result)}</td>"
        f'<td class="status">{_status(g.passed, g.run_with)}</td>'
        f'<td class="when">{_when(g.when)}</td></tr>'
        for g in snapshot.gates
    )
    tools = "".join(
        f'<tr><td><a href="{html.escape(s.url)}">{html.escape(s.name)}</a></td>'
        f"<td>{html.escape(s.purpose)}</td><td>"
        + (
            '<span class="pass">running</span>'
            if s.up
            else f'<span class="never">not running: <code>{html.escape(s.start_with)}</code></span>'
        )
        + "</td></tr>"
        for s in snapshot.services
    )
    passed = sum(1 for g in snapshot.gates if g.passed)
    ran = sum(1 for g in snapshot.gates if g.passed is not None)
    body = (
        "<main>"
        "<h1>Platform portal</h1>"
        f'<p class="lede">What this platform holds and how its checks went, read from the '
        f"warehouse at {_when(snapshot.built_at)}. {passed} of {ran} gates that have run "
        "passed. Run <code>make portal</code> to read it again.</p>"
        "<h2>Where the data is</h2>"
        '<div class="zones">'
        + _side(snapshot.zones, "identified", "Identified: the steward alone reads these")
        + _side(snapshot.zones, "deidentified", "De-identified: analysts and researchers")
        + "</div>"
        f'<p class="vocab">{html.escape(snapshot.vocabulary)}</p>'
        "<h2>Gates</h2>"
        '<p class="intro">Each gate stops the pipeline, or holds back what it publishes, when '
        "its last run misses the target.</p>"
        "<table><thead><tr><th>Check</th><th>Target</th><th>Last result</th><th>Status</th>"
        f"<th>When</th></tr></thead><tbody>{gates}</tbody></table>"
        "<h2>Tools</h2>"
        '<table class="tools"><thead><tr><th>Tool</th><th>What it is for</th><th>Now</th></tr>'
        f"</thead><tbody>{tools}</tbody></table>"
        "<p>Logins are in <code>.env</code>, created by <code>make secrets</code>. How each part "
        f'works, the reports and the decisions are on the <a href="{DOCS_SITE}">project site</a>. '
        "All data here is synthetic or openly licensed.</p>"
        "</main>"
    )
    return (
        '<!DOCTYPE html>\n<html lang="en"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width, initial-scale=1">'
        "<title>Platform portal, Healthcare Data Platform</title>"
        f'<link rel="stylesheet" href="{FONTS}"><style>{STYLE}{PORTAL_STYLE}</style></head><body>'
        '<header class="bar"><div><span class="name">Healthcare Data Platform</span>'
        f'<a href="{DOCS_SITE}">Project site</a><a href="{REPO}">Source on GitHub</a></div>'
        f"</header>{body}</body></html>\n"
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--out", type=Path, default=OUT)
    parser.add_argument("--no-open", action="store_true", help="write the page only")
    args = parser.parse_args(argv)
    with psycopg.connect(warehouse_dsn(), autocommit=True) as conn:
        zones, gates, vocab = collect(conn)
    snapshot = Snapshot(datetime.now(UTC), zones, gates, vocab, services())
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(render(snapshot))
    print(f"portal: {args.out} ({sum(1 for g in gates if g.passed)} gates passed)")
    if not args.no_open:
        webbrowser.open(args.out.resolve().as_uri())
    return 0


if __name__ == "__main__":
    sys.exit(main())
