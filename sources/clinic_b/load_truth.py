"""Load Clinic B's ground truth into truth.patient_links (FR-SRC3).

Usage (normally through `make clinic-b`):
    uv run python -m sources.clinic_b.load_truth data/clinic_b/truth_patient_links.csv
"""

import argparse
import sys
from pathlib import Path

import psycopg
from psycopg.rows import TupleRow

from hdp_env import warehouse_dsn
from sources.clinic_b.io import TRUTH_COLUMNS
from sources.truth import replace_table


def load(conn: psycopg.Connection[TupleRow], path: Path) -> int:
    """Replace truth.patient_links with the file's rows inside the caller's transaction.
    Empty Hospital A ids become NULL. Returns the number of rows loaded."""
    return replace_table(conn, "truth.patient_links", TRUTH_COLUMNS, path)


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
