"""Load Clinic B's ground truth into truth.patient_links (FR-SRC3).

The table is replaced in one transaction, as the engineer role that owns it, and the load
fails unless every data row of the file arrived.

Usage (normally through `make clinic-b`):
    uv run python -m sources.clinic_b.load_truth data/clinic_b/truth_patient_links.csv
"""

import argparse
import csv
import sys
from pathlib import Path

import psycopg
from psycopg.rows import TupleRow

from hdp_env import warehouse_dsn
from sources.clinic_b.io import TRUTH_COLUMNS

COPY_SQL = (
    "COPY truth.patient_links (clinic_b_mrn, hospital_a_patient_id, noise) "
    "FROM STDIN WITH (FORMAT csv, HEADER true)"
)


def load(conn: psycopg.Connection[TupleRow], path: Path) -> int:
    """Replace truth.patient_links with the file's rows inside the caller's transaction.
    Empty Hospital A ids become NULL. Returns the number of rows loaded."""
    with path.open(newline="") as handle:
        reader = csv.reader(handle)
        header = tuple(next(reader, ()))
        if header != TRUTH_COLUMNS:
            raise ValueError(f"unexpected columns in {path.name}: {header}")
        file_rows = sum(1 for _ in reader)

    conn.execute("SET LOCAL ROLE engineer")
    conn.execute("TRUNCATE truth.patient_links")
    with conn.cursor() as cur, cur.copy(COPY_SQL) as copy, path.open("rb") as handle:
        while chunk := handle.read(1 << 20):
            copy.write(chunk)
    row = conn.execute("SELECT count(*) FROM truth.patient_links").fetchone()
    table_rows = int(row[0]) if row else 0
    conn.execute("RESET ROLE")
    if table_rows != file_rows:
        raise RuntimeError(f"row accounting failed: {file_rows} in file, {table_rows} loaded")
    return table_rows


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("path", type=Path, help="truth_patient_links.csv")
    args = parser.parse_args(argv)
    with psycopg.connect(warehouse_dsn()) as conn:
        rows = load(conn, args.path)
    print(f"truth.patient_links: {rows} rows loaded")
    return 0


if __name__ == "__main__":
    sys.exit(main())
