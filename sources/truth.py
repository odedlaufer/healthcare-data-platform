"""Load ground-truth files into the truth schema (FR-SRC3, FR-SRC4).

A truth table is replaced in one transaction, as the engineer role that owns it, and the load
fails unless the file has exactly the expected columns and every data row arrived.
"""

import csv
from pathlib import Path

import psycopg
from psycopg import sql
from psycopg.rows import TupleRow


def replace_table(
    conn: psycopg.Connection[TupleRow], table: str, columns: tuple[str, ...], path: Path
) -> int:
    """Replace ``table`` (schema.name) with the CSV file's rows inside the caller's transaction.
    Empty unquoted fields become NULL. Returns the number of rows loaded."""
    with path.open(newline="") as handle:
        reader = csv.reader(handle)
        header = tuple(next(reader, ()))
        if header != columns:
            raise ValueError(f"unexpected columns in {path.name}: {header}")
        file_rows = sum(1 for _ in reader)

    target = sql.Identifier(*table.split("."))
    copy_sql = sql.SQL("COPY {} ({}) FROM STDIN WITH (FORMAT csv, HEADER true)").format(
        target, sql.SQL(", ").join(map(sql.Identifier, columns))
    )
    conn.execute("SET LOCAL ROLE engineer")
    conn.execute(sql.SQL("TRUNCATE {}").format(target))
    with conn.cursor() as cur, cur.copy(copy_sql) as copy, path.open("rb") as handle:
        while chunk := handle.read(1 << 20):
            copy.write(chunk)
    row = conn.execute(sql.SQL("SELECT count(*) FROM {}").format(target)).fetchone()
    table_rows = int(row[0]) if row else 0
    conn.execute("RESET ROLE")
    if table_rows != file_rows:
        raise RuntimeError(f"row accounting failed: {file_rows} in file, {table_rows} loaded")
    return table_rows
