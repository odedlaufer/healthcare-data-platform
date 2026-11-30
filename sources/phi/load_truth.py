"""Load the planted-PHI answer key into truth.injected_phi (FR-SRC4).

Usage (normally through `make plant-phi`):
    uv run python -m sources.phi.load_truth data/phi/truth_injected_phi.csv
"""

import argparse
import sys
from pathlib import Path

import psycopg
from psycopg.rows import TupleRow

from hdp_env import warehouse_dsn
from sources.phi.hapi import TRUTH_COLUMNS
from sources.truth import replace_table


def load(conn: psycopg.Connection[TupleRow], path: Path) -> int:
    """Replace truth.injected_phi with the file's rows inside the caller's transaction."""
    return replace_table(conn, "truth.injected_phi", TRUTH_COLUMNS, path)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("path", type=Path, help="truth_injected_phi.csv")
    args = parser.parse_args(argv)
    with psycopg.connect(warehouse_dsn()) as conn:
        rows = load(conn, args.path)
    print(f"truth.injected_phi: {rows} rows loaded")
    return 0


if __name__ == "__main__":
    sys.exit(main())
