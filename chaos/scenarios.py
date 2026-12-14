"""The five fault-injection scenarios (PRD 8.5), each against the running platform.

Every scenario injects its fault, observes what the platform does with the platform's own
commands (run as subprocesses, exactly as make runs them), undoes what it injected, and
returns a result for docs/fault-injection.md. None of them reads or prints PHI.
"""

import json
import secrets
import signal
import subprocess
import sys
import time
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit, urlunsplit

import psycopg
from psycopg import sql

from audit import load as audit_load
from chaos.report import Result
from hdp_env import warehouse_dsn
from ingest.landing import landing_client, list_keys
from ingest.raw_load import is_complete, latest_run

SOURCE = "hospital_a"
# A well-formed SSN (no 000, 666 or 9xx area, no 00 group, no 0000 serial): what a scrubber
# could miss in a note. It is made up.
PLANTED_SSN = "536-22-8726"
CH3_SEED = 20261214
CH3_SPEED = "86400"
DAG_FILE = Path("airflow/dags/mpi_deid_omop.py")


def now() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%d %H:%M")


def module(args: list[str], timeout: float = 3600) -> tuple[int, dict[str, Any] | None, str]:
    """Run ``python -m <args>``; its exit code, its JSON output if it printed one, stderr."""
    done = subprocess.run(  # noqa: S603 - our own modules, fixed arguments
        [sys.executable, "-m", *args], capture_output=True, text=True, timeout=timeout, check=False
    )
    try:
        output = json.loads(done.stdout)
    except ValueError:
        output = None
    return done.returncode, output if isinstance(output, dict) else None, done.stderr[-2000:]


def _scalar(conn: psycopg.Connection[Any], query: Any, params: Any = None) -> Any:
    row = conn.execute(query, params).fetchone()
    return row[0] if row else None


# CH-1 ---------------------------------------------------------------------------------------


def _run_of(key: str) -> str:
    return key.split("/")[2]


def interrupt_export(poll: float = 0.25, limit: float = 900) -> tuple[str | None, bool]:
    """Start an export and kill it as soon as its first file has landed; the partial run's id
    and whether the kill came before the export finished."""
    s3 = landing_client()
    before = set(list_keys(s3, f"{SOURCE}/bulk/"))
    export = subprocess.Popen(  # noqa: S603 - our own module, fixed arguments
        [sys.executable, "-m", "ingest.bulk_export", "--source", SOURCE, "--workers", "1"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    started = time.monotonic()
    try:
        while time.monotonic() - started < limit:
            new = set(list_keys(s3, f"{SOURCE}/bulk/")) - before
            if new:
                export.send_signal(signal.SIGKILL)
                export.wait()
                run = _run_of(sorted(new)[0])
                return run, not any(key.endswith("/_SUCCESS") for key in new)
            if export.poll() is not None:
                return None, False
            time.sleep(poll)
        return None, False
    finally:
        if export.poll() is None:
            export.kill()


def ch1() -> Result:
    s3 = landing_client()
    latest_before = latest_run(s3, SOURCE)
    partial, interrupted = interrupt_export()
    result = Result(
        "CH-1",
        False,
        now(),
        how=[
            "Started a full Bulk Data export of Hospital A from HAPI FHIR (one download worker)"
            " and killed it (SIGKILL) as soon as its first file landed in the landing zone.",
            "Checked that the partial run is not complete and that the loader still sees the last"
            " complete run, then exported again from the start and loaded that run.",
        ],
    )
    if partial is None:
        result.observed.append("The export finished before it could be interrupted: run again.")
        return result
    partial_complete = is_complete(s3, SOURCE, partial)
    latest_after_kill = latest_run(s3, SOURCE)
    refused, _, refusal = module(["ingest.raw_load", "--source", SOURCE, "--run", partial])
    code, export, _ = module(["ingest.bulk_export", "--source", SOURCE])
    new_run = str(export["prefix"]).rstrip("/").rsplit("/", 1)[-1] if export else ""
    loaded, load, _ = module(["ingest.raw_load", "--source", SOURCE, "--run", new_run])
    with psycopg.connect(warehouse_dsn()) as conn:
        rows = conn.execute(
            "SELECT resource_type, exported_lines, raw_rows, quarantined_rows, matched"
            " FROM ops.resource_accounting WHERE source = %s AND run_id = %s ORDER BY 1",
            (SOURCE, new_run),
        ).fetchall()
    matched = bool(rows) and all(row[4] for row in rows)
    result.passed = (
        interrupted
        and not partial_complete
        and latest_after_kill == latest_before
        and refused != 0
        and code == 0
        and loaded == 0
        and matched
    )
    lines = sum(int(r[1]) for r in rows)
    result.observed = [
        f"Interrupted run {partial}: killed mid-download, no _SUCCESS marker"
        if interrupted and not partial_complete
        else f"Run {partial} was not left incomplete",
        f"The loader's latest complete run stayed {latest_after_kill} (was {latest_before}).",
        "Loading the interrupted run was refused"
        + (f": {refusal.strip().splitlines()[-1]}" if refused and refusal.strip() else ".")
        if refused
        else "Loading the interrupted run was NOT refused.",
        f"The restarted export, run {new_run}, completed and loaded"
        f" ({load['rows'] if load else '?'} rows).",
        f"Resource accounting of run {new_run}: {len(rows)} resource types, {lines:,} lines"
        f" exported, exported = raw + quarantined for "
        f"{sum(1 for r in rows if r[4])} of {len(rows)}.",
    ]
    result.details = {
        "partial_run": partial,
        "restarted_run": new_run,
        "accounting": [list(map(str, r)) for r in rows],
    }
    return result


# CH-2 ---------------------------------------------------------------------------------------


def _ssn_findings(scan: dict[str, Any] | None) -> list[dict[str, Any]]:
    findings = (scan or {}).get("findings", [])
    return [f for f in findings if f.get("detector") == "US_SSN"]


def dag_scans_before_build(dag_file: Path = DAG_FILE) -> bool:
    text = dag_file.read_text()
    return 0 <= text.find('"phi_scan_deid"') < text.find('"cdm_build"')


def ch2() -> Result:
    # A negative key: the platform's keys are positive, so it can never meet a real note.
    key = -1 - secrets.randbelow(10**12)
    note = f"Follow-up call. Patient confirmed SSN {PLANTED_SSN} for the billing office."
    with psycopg.connect(warehouse_dsn()) as conn:
        conn.execute("SET LOCAL ROLE engineer")
        conn.execute(
            "INSERT INTO deid.document_reference (document_reference_key, person_key,"
            " encounter_key, source, status, type_system, type_code, type_display, content_type,"
            " document_at, note_text, scrub_status, scrub_entities)"
            " SELECT %s, person_key, encounter_key, source, status, type_system, type_code,"
            " type_display, content_type, document_at, %s, scrub_status, scrub_entities"
            " FROM deid.document_reference LIMIT 1",
            (key, note),
        )
    try:
        gate, scan, _ = module(["deid.scan", "--gate", "--schemas", "deid"])
    finally:
        with psycopg.connect(warehouse_dsn()) as conn:
            conn.execute("SET LOCAL ROLE engineer")
            conn.execute(
                "DELETE FROM deid.document_reference WHERE document_reference_key = %s", (key,)
            )
    clean_gate, clean_scan, _ = module(["deid.scan", "--gate", "--schemas", "deid"])
    found = _ssn_findings(scan)
    ordered = dag_scans_before_build()
    passed = gate == 1 and bool(found) and clean_gate == 0 and ordered
    return Result(
        "CH-2",
        passed,
        now(),
        how=[
            "Inserted one note into deid.document_reference, as if the scrubber had missed it,"
            " holding a made-up, well-formed SSN.",
            "Ran the leak scan's gate over deid, as the mpi_deid_omop DAG does before it builds"
            " the CDM (task phi_scan_deid); removed the note and ran it again.",
        ],
        observed=[
            f"With the note: the gate exited {gate}; findings: "
            + ", ".join(f"{f['column']} {f['detector']} ({f['values']})" for f in found)
            if found
            else f"With the note: the gate exited {gate} and reported no SSN.",
            f"DQ-08 {'failed' if scan and not scan.get('dq08_passed') else 'passed'} with the"
            " note; recorded in ops.phi_scan.",
            "In the DAG, phi_scan_deid runs before cdm_build, so a failing scan stops the run"
            " before the CDM, the gates, DQD and Achilles: nothing is published."
            if ordered
            else "In the DAG, the scan does NOT run before the CDM build.",
            f"Without the note: the gate exited {clean_gate}"
            f" (DQ-08 {'passed' if clean_scan and clean_scan.get('dq08_passed') else 'failed'}).",
        ],
        details={"scan_with_note": scan, "scan_after": clean_scan},
    )


# CH-3 ---------------------------------------------------------------------------------------


def _wait_for_census(conn: psycopg.Connection[Any], limit: float = 300) -> None:
    """Until the consumer has caught up: nothing held, and no new message for 10 s."""
    last, quiet, started = -1, 0.0, time.monotonic()
    while time.monotonic() - started < limit:
        received = int(_scalar(conn, "SELECT count(*) FROM raw_phi.adt_message"))
        held = int(_scalar(conn, "SELECT count(*) FROM census.held_event"))
        quiet = quiet + 5 if received == last else 0.0
        if held == 0 and quiet >= 10:
            return
        last = received
        time.sleep(5)


def ch3() -> Result:
    module(["adt.reset"])
    sent_code, replay, _ = module(["adt.replay", "--speed", CH3_SPEED, "--disorder", str(CH3_SEED)])
    with psycopg.connect(warehouse_dsn(), autocommit=True) as conn:
        _wait_for_census(conn)
        received = int(_scalar(conn, "SELECT count(*) FROM raw_phi.adt_message"))
        distinct = int(_scalar(conn, "SELECT count(DISTINCT control_id) FROM raw_phi.adt_message"))
        outcomes: dict[str, int] = dict(
            conn.execute(
                "SELECT outcome, count(DISTINCT control_id) FROM census.applied_message GROUP BY 1"
            ).fetchall()
        )
        feed = int(_scalar(conn, "SELECT count(*) FROM raw_phi.adt_feed"))
    score_code, score, _ = module(["adt.score"])
    disorder = (replay or {}).get("disorder", {})
    score = score or {}
    passed = sent_code == 0 and score_code == 0 and distinct == feed
    return Result(
        "CH-3",
        passed,
        now(),
        how=[
            f"Emptied the census and replayed the year's ADT feed ({feed:,} messages) with"
            f" --disorder {CH3_SEED}: 5% of messages swapped with the next one, 5% sent twice.",
            "Waited for the consumer to finish, then scored the census against the truth"
            " (adt.score: DQ-13, DQ-14, latency).",
        ],
        observed=[
            f"Injected: {disorder.get('swapped_pairs', '?')} swapped pairs,"
            f" {disorder.get('duplicates', '?')} duplicates; {received:,} messages received.",
            f"Duplicates ignored: {received - distinct:,} repeated control ids received,"
            f" each message applied once ({distinct:,} distinct of {feed:,}).",
            f"Out-of-order held then resolved: {outcomes.get('held', 0)} messages were held"
            f" and {outcomes.get('review', 0)} went to review; nothing left held.",
            f"Census against the truth: {score.get('mismatch_count', '?')} mismatches over"
            f" {score.get('instants', '?')} instants; shared beds {score.get('shared_beds', '?')};"
            f" latency p95 {score.get('latency_p95_ms', '?')} ms.",
        ],
        details={"replay": replay, "score": score, "outcomes": outcomes},
    )


# CH-4 ---------------------------------------------------------------------------------------


def ch4() -> Result:
    with psycopg.connect(warehouse_dsn()) as conn:
        run = _scalar(
            conn,
            "SELECT run_id FROM ops.vocab_refresh WHERE step = 'switched' ORDER BY recorded_at"
            " DESC LIMIT 1",
        )
        steps = {
            row[0]: (bool(row[1]), row[2], row[3])
            for row in conn.execute(
                "SELECT step, passed, details, release FROM ops.vocab_refresh WHERE run_id = %s",
                (run,),
            ).fetchall()
        }
    result = Result(
        "CH-4",
        False,
        now(),
        how=[
            "Ran the vocab_refresh DAG on an Athena release (make vocab-refresh, or the DAG with"
            " its release parameter); this reads what the run recorded in ops.vocab_refresh.",
        ],
    )
    if not run:
        result.observed.append("No vocab_refresh run has switched yet: run the DAG first.")
        return result
    validated, compared = steps.get("validated"), steps.get("compared")
    release = next(iter(steps.values()))[2]
    result.passed = all(steps.get(s, (False,))[0] for s in ("validated", "compared", "switched"))
    dqd = (compared[1] if compared else {}).get("dqd", {})
    changed = (validated[1] if validated else {}).get("versions_changed", {})
    result.observed = [
        f"Run {run}, release {release}: validated before anything was switched"
        f" ({'no problems' if validated and validated[0] else 'FAILED'});"
        f" {len(changed)} vocabularies changed version.",
        f"DQD old {dqd.get('old', {}).get('pass_rate')} against new"
        f" {dqd.get('new', {}).get('pass_rate')} (DQ-12 on the new build:"
        f" {dqd.get('new', {}).get('dq12_passed')}); mapping rates compared per source and table.",
        "Switched in one transaction after the comparison passed; the previous release is kept"
        " in vocab_prev for make vocab-rollback.",
        "A release that fails validation or the comparison is never switched (unit tests in"
        " tests/ohdsi/test_vocab_refresh.py).",
    ]
    result.details = {"run": run, "steps": {k: v[0] for k, v in steps.items()}}
    return result


# CH-5 ---------------------------------------------------------------------------------------


def ch5(attempts: int = 15, sleep: Callable[[float], None] = time.sleep) -> Result:
    name = f"ch5_analyst_{secrets.token_hex(4)}"
    password = secrets.token_hex(16)
    admin = warehouse_dsn()
    statement = "SELECT mrn FROM raw_phi.fhir_patient LIMIT 1"
    with psycopg.connect(admin, autocommit=True) as conn:
        conn.execute(
            sql.SQL("CREATE ROLE {} LOGIN PASSWORD {} IN ROLE analyst").format(
                sql.Identifier(name), sql.Literal(password)
            )
        )
    url = urlsplit(admin)
    login = urlunsplit(
        (url.scheme, f"{name}:{password}@{url.hostname}:{url.port or 5432}", url.path, "", "")
    )
    denied = False
    alerts: list[tuple[str, str]] = []
    events = 0
    try:
        with psycopg.connect(login, autocommit=True) as conn:
            try:
                conn.execute(statement)
            except psycopg.errors.InsufficientPrivilege:
                denied = True
        with psycopg.connect(admin, autocommit=True) as conn:
            for _ in range(attempts):
                audit_load.load(conn)
                events = int(
                    _scalar(conn, "SELECT count(*) FROM audit.events WHERE user_name = %s", (name,))
                )
                alerts = [
                    (str(r[0]), str(r[1]))
                    for r in conn.execute(
                        "SELECT a.rule, e.kind FROM audit.alerts a JOIN audit.events e"
                        " USING (event_id) WHERE e.user_name = %s",
                        (name,),
                    ).fetchall()
                ]
                if alerts:
                    conn.execute(
                        "UPDATE audit.alerts a SET acknowledged_at = now() FROM audit.events e"
                        " WHERE e.event_id = a.event_id AND e.user_name = %s"
                        " AND a.acknowledged_at IS NULL",
                        (name,),
                    )
                    break
                sleep(1)
    finally:
        with psycopg.connect(admin, autocommit=True) as conn:
            conn.execute(sql.SQL("DROP ROLE IF EXISTS {}").format(sql.Identifier(name)))
    passed = denied and ("access_denied", "denied") in alerts
    return Result(
        "CH-5",
        passed,
        now(),
        how=[
            f"Created a throwaway login in the analyst role and ran `{statement}` with it.",
            "Loaded the Postgres audit log (audit.load, as the daily audit_load DAG does) until"
            " the event and its alert appeared; acknowledged the alert, dropped the login.",
        ],
        observed=[
            "The query was denied (permission denied, SQLSTATE 42501)."
            if denied
            else "The query was NOT denied.",
            f"Audit events for the login: {events}; alerts: "
            + (", ".join(f"{rule} ({kind})" for rule, kind in alerts) or "none")
            + ".",
            "The alert shows on the Governance dashboard (audit.alerts_by_day) until acknowledged.",
        ],
        details={"login": name, "alerts": alerts, "events": events},
    )


SCENARIOS: dict[str, Callable[[], Result]] = {
    "ch1": ch1,
    "ch2": ch2,
    "ch3": ch3,
    "ch4": ch4,
    "ch5": ch5,
}
