"""Load a small hand-written vocabulary into an empty vocab schema.

Athena's vocabularies need an account and are licensed per user, so CI cannot download them.
The golden tests and the CI pipeline run (PRD 8.4) use tests/golden/vocabulary.json instead: a
few concepts, mappings and ancestors, enough for the dbt project to build and its tests to run.
Refuses a vocab schema that already holds concepts, so it never mixes with a real release.

Usage (the pipeline workflow; later files add to earlier ones):
    uv run python -m ohdsi.vocab.fixture tests/golden/vocabulary.json tests/pipeline/vocabulary.json
"""

import argparse
import json
import sys
from pathlib import Path

import psycopg
from psycopg.rows import TupleRow

from hdp_env import warehouse_dsn

Conn = psycopg.Connection[TupleRow]


def load_fixture(conn: Conn, path: Path) -> dict[str, int]:
    vocabulary = json.loads(path.read_text())
    with conn.cursor() as cur:
        cur.executemany(
            "INSERT INTO vocab.vocabulary (vocabulary_id, vocabulary_name, vocabulary_reference,"
            " vocabulary_version, vocabulary_concept_id) VALUES (%s, %s, %s, %s, %s)",
            vocabulary.get("vocabulary", []),
        )
        cur.executemany(
            "INSERT INTO vocab.concept (concept_id, concept_name, domain_id, vocabulary_id,"
            " concept_class_id, standard_concept, concept_code, valid_start_date,"
            " valid_end_date) VALUES (%s, %s, %s, %s, %s, %s, %s, '1970-01-01', '2099-12-31')",
            vocabulary.get("concept", []),
        )
        cur.executemany(
            "INSERT INTO vocab.concept_relationship (concept_id_1, concept_id_2, relationship_id,"
            " valid_start_date, valid_end_date) VALUES (%s, %s, %s, '1970-01-01', '2099-12-31')",
            vocabulary.get("concept_relationship", []),
        )
        cur.executemany(
            "INSERT INTO vocab.concept_ancestor (ancestor_concept_id, descendant_concept_id,"
            " min_levels_of_separation, max_levels_of_separation) VALUES (%s, %s, %s, %s)",
            vocabulary.get("concept_ancestor", []),
        )
    return {
        table: len(vocabulary.get(table, []))
        for table in ("vocabulary", "concept", "concept_relationship", "concept_ancestor")
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("paths", type=Path, nargs="+")
    args = parser.parse_args(argv)
    with psycopg.connect(warehouse_dsn()) as conn:
        conn.execute("SET LOCAL ROLE engineer")
        row = conn.execute("SELECT count(*) FROM vocab.concept").fetchone()
        if row and row[0]:
            print(f"vocab.concept already holds {row[0]:,} concepts: not loading", file=sys.stderr)
            return 1
        loaded = {str(path): load_fixture(conn, path) for path in args.paths}
    print(json.dumps(loaded))
    return 0


if __name__ == "__main__":
    sys.exit(main())
