"""Score the live census (DQ-13, DQ-14, PRD Phase 5 gate) and record it in ops.census_check.

- DQ-14: at the end of every simulated day of the replay, and when it ends, the census from
  census.bed_history equals truth.adt_census for every unit.
- DQ-13: no bed is held by two visits at the same time.
- Latency: p95 from the listener receiving a message to the census applying it is under 5 s.

Run after the replay has finished; only this step reads the truth.

Usage (normally through `make adt-score`):
    uv run python -m adt.score [--no-record]
"""

import argparse
import json
import sys
from collections.abc import Iterable
from datetime import UTC, datetime

import psycopg
from psycopg.rows import TupleRow
from psycopg.types.json import Jsonb

from hdp_env import warehouse_dsn

LATENCY_GATE_MS = 5000.0
Conn = psycopg.Connection[TupleRow]


def compare(
    truth: Iterable[tuple[datetime, str, int]], live: dict[tuple[datetime, str], int]
) -> list[dict[str, object]]:
    """Every (instant, unit) where the live census differs from the truth."""
    return [
        {"at": at.isoformat(), "unit": unit, "truth": expected, "live": live.get((at, unit), 0)}
        for at, unit, expected in truth
        if live.get((at, unit), 0) != expected
    ]


def score(conn: Conn) -> dict[str, object]:
    truth = conn.execute(
        "SELECT minute, unit, occupied FROM truth.adt_census"
        " WHERE minute = date_trunc('day', minute)"
        " OR minute = (SELECT max(minute) FROM truth.adt_census)"
        " ORDER BY minute, unit"
    ).fetchall()
    instants = sorted({row[0] for row in truth})
    live = {
        (row[0], row[1]): int(row[2])
        for row in conn.execute(
            "SELECT t.at, b.unit, count(*) FROM unnest(%s::timestamptz[]) AS t(at)"
            " JOIN census.bed_history b ON b.from_at <= t.at"
            " AND coalesce(b.to_at, 'infinity') > t.at GROUP BY t.at, b.unit",
            (instants,),
        ).fetchall()
    }
    shared = conn.execute(
        "SELECT count(*) FROM census.bed_history a JOIN census.bed_history b"
        " ON a.unit = b.unit AND a.bed = b.bed AND a.visit_id < b.visit_id"
        " AND a.from_at < coalesce(b.to_at, 'infinity')"
        " AND b.from_at < coalesce(a.to_at, 'infinity')"
    ).fetchone()
    counts = conn.execute(
        "SELECT count(*), count(*) FILTER (WHERE outcome = 'held'),"
        " count(*) FILTER (WHERE outcome = 'review'),"
        " percentile_cont(0.5) WITHIN GROUP (ORDER BY latency_ms)"
        " FILTER (WHERE outcome = 'applied'),"
        " percentile_cont(0.95) WITHIN GROUP (ORDER BY latency_ms)"
        " FILTER (WHERE outcome = 'applied')"
        " FROM census.applied_message"
    ).fetchone()
    if shared is None or counts is None:
        raise RuntimeError("an aggregate query returned no row")
    p50, p95 = counts[3], counts[4]
    return {
        "instants": len(instants),
        "mismatches": compare(((r[0], r[1], int(r[2])) for r in truth), live),
        "shared_beds": int(shared[0]),
        "messages": int(counts[0]),
        "held": int(counts[1]),
        "in_review": int(counts[2]),
        "latency_p50_ms": round(float(p50), 1) if p50 is not None else None,
        "latency_p95_ms": round(float(p95), 1) if p95 is not None else None,
    }


def passed(result: dict[str, object]) -> dict[str, bool]:
    p95 = result["latency_p95_ms"]
    return {
        "dq13_passed": result["shared_beds"] == 0,
        "dq14_passed": bool(result["instants"]) and not result["mismatches"],
        "latency_passed": isinstance(p95, float) and p95 < LATENCY_GATE_MS,
    }


def record(conn: Conn, result: dict[str, object]) -> str:
    run_id = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    conn.execute(
        "INSERT INTO ops.census_check (run_id, instants, mismatches, shared_beds, messages, held,"
        " in_review, latency_p50_ms, latency_p95_ms) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)",
        (
            run_id,
            result["instants"],
            Jsonb(result["mismatches"]),
            result["shared_beds"],
            result["messages"],
            result["held"],
            result["in_review"],
            result["latency_p50_ms"],
            result["latency_p95_ms"],
        ),
    )
    return run_id


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--no-record", action="store_true")
    args = parser.parse_args(argv)
    with psycopg.connect(warehouse_dsn()) as conn:
        conn.execute("SET TimeZone = 'UTC'")
        result = score(conn)
        if not args.no_record:
            result = {"run": record(conn, result), **result}
    gates = passed(result)
    mismatches = result["mismatches"]
    shown = {**result, "mismatches": mismatches[:10] if isinstance(mismatches, list) else []}
    print(
        json.dumps(
            {
                **shown,
                "mismatch_count": len(mismatches) if isinstance(mismatches, list) else 0,
                **gates,
            },
            indent=2,
        )
    )
    return 0 if all(gates.values()) else 1


if __name__ == "__main__":
    sys.exit(main())
