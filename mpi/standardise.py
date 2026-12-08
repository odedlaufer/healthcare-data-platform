"""Standardise Hospital A and Clinic B person records for patient matching (FR-MPI1).

The two sources write the same person differently: Hospital A keeps FHIR's mixed-case names,
full state names and formatted phones; Clinic B's practice system writes upper case, US dates
and digits-only phones, and its records carry noise (typos, nicknames, moved addresses,
transposed dates, missing phones). Standardisation removes the differences that are only
formatting, so the matcher (FR-MPI2) compares like with like:

- Names: accents and punctuation removed, lower case; the first given name only, as Clinic B
  keeps only that. ``given_aliases`` adds the formal forms of a nickname from an independent,
  openly licensed list (carltonnorthern/nicknames, Apache-2.0), never the generator's own
  noise table, so matching results are not inflated by knowing how the noise was made.
- Dates: the date of birth as is, plus its year for blocking. Swapped day and month are left
  to the matcher's date comparison.
- Phones: the last 10 digits; anything else is missing.
- Addresses: the first line, lower case, punctuation removed and common words abbreviated
  (street to st, apartment to apt); the ZIP code's first 5 digits; the state as its USPS code.
- Sex: M, F or U.

Records are rebuilt from raw_phi into mpi.person_record in one transaction, as the engineer
role. MIMIC is not included: its patients carry no names or addresses to match on.

Usage (normally through `make mpi-standardise`):
    uv run python -m mpi.standardise
"""

import importlib
import json
import re
import sys
import unicodedata
from collections import Counter
from collections.abc import Iterable, Mapping
from dataclasses import astuple, dataclass
from datetime import date
from typing import Any, LiteralString, Protocol

import psycopg
from psycopg import sql
from psycopg.rows import TupleRow

from hdp_env import warehouse_dsn

Conn = psycopg.Connection[TupleRow]

# USPS street suffixes and unit designators (Publication 28), and directions.
ABBREVIATIONS = {
    "avenue": "ave",
    "boulevard": "blvd",
    "circle": "cir",
    "court": "ct",
    "drive": "dr",
    "expressway": "expy",
    "freeway": "fwy",
    "highway": "hwy",
    "lane": "ln",
    "parkway": "pkwy",
    "place": "pl",
    "road": "rd",
    "square": "sq",
    "street": "st",
    "terrace": "ter",
    "trail": "trl",
    "turnpike": "tpke",
    "apartment": "apt",
    "building": "bldg",
    "floor": "fl",
    "suite": "ste",
    "north": "n",
    "south": "s",
    "east": "e",
    "west": "w",
    "northeast": "ne",
    "northwest": "nw",
    "southeast": "se",
    "southwest": "sw",
}
STATES = {
    "alabama": "AL",
    "alaska": "AK",
    "arizona": "AZ",
    "arkansas": "AR",
    "california": "CA",
    "colorado": "CO",
    "connecticut": "CT",
    "delaware": "DE",
    "district of columbia": "DC",
    "florida": "FL",
    "georgia": "GA",
    "hawaii": "HI",
    "idaho": "ID",
    "illinois": "IL",
    "indiana": "IN",
    "iowa": "IA",
    "kansas": "KS",
    "kentucky": "KY",
    "louisiana": "LA",
    "maine": "ME",
    "maryland": "MD",
    "massachusetts": "MA",
    "michigan": "MI",
    "minnesota": "MN",
    "mississippi": "MS",
    "missouri": "MO",
    "montana": "MT",
    "nebraska": "NE",
    "nevada": "NV",
    "new hampshire": "NH",
    "new jersey": "NJ",
    "new mexico": "NM",
    "new york": "NY",
    "north carolina": "NC",
    "north dakota": "ND",
    "ohio": "OH",
    "oklahoma": "OK",
    "oregon": "OR",
    "pennsylvania": "PA",
    "puerto rico": "PR",
    "rhode island": "RI",
    "south carolina": "SC",
    "south dakota": "SD",
    "tennessee": "TN",
    "texas": "TX",
    "utah": "UT",
    "vermont": "VT",
    "virginia": "VA",
    "washington": "WA",
    "west virginia": "WV",
    "wisconsin": "WI",
    "wyoming": "WY",
}
SEX = {"male": "M", "m": "M", "female": "F", "f": "F"}
_NOT_LETTER = re.compile(r"[^a-z]+")
_NOT_WORD = re.compile(r"[^a-z0-9]+")


class Namer(Protocol):
    """The part of ``nicknames.NickNamer`` that standardisation uses."""

    def canonicals_of(self, name: str) -> set[str]: ...


def plain(value: str | None) -> str:
    """Accents removed, lower case, apostrophes dropped (O'Brien is obrien)."""
    if not value:
        return ""
    decomposed = unicodedata.normalize("NFKD", value)
    without_accents = "".join(c for c in decomposed if not unicodedata.combining(c))
    return without_accents.lower().replace("'", "").replace("\N{RIGHT SINGLE QUOTATION MARK}", "")


def name(value: str | None) -> str | None:
    """A name with only letters, words separated by one space; None when nothing is left."""
    words = _NOT_LETTER.sub(" ", plain(value)).split()
    return " ".join(words) or None


def first_given(value: str | None) -> str | None:
    """The first given name: Hospital A keeps every given name, Clinic B only the first."""
    full = name(value)
    return full.split()[0] if full else None


def aliases(given: str | None, namer: Namer) -> list[str]:
    """The given name and its formal forms, sorted: jim gives [james, jim]."""
    if not given:
        return []
    found = {given, *(alias.lower() for alias in namer.canonicals_of(given))}
    return sorted(alias for alias in found if alias)


def street(value: str | None) -> str | None:
    """The first address line, lower case, punctuation removed, common words abbreviated."""
    first_line = (value or "").split(", ")[0]
    words = [
        ABBREVIATIONS.get(word, word) for word in _NOT_WORD.sub(" ", plain(first_line)).split()
    ]
    return " ".join(words) or None


def city(value: str | None) -> str | None:
    words = _NOT_WORD.sub(" ", plain(value)).split()
    return " ".join(words) or None


def state(value: str | None) -> str | None:
    """The USPS code of a state name or code; None when it is neither."""
    text = " ".join(_NOT_LETTER.sub(" ", plain(value)).split())
    if len(text) == 2 and text.upper() in STATES.values():
        return text.upper()
    return STATES.get(text)


def postcode(value: str | None) -> str | None:
    """The 5-digit ZIP code; None when there are fewer than 5 digits."""
    digits = "".join(c for c in value or "" if c.isdigit())
    return digits[:5] if len(digits) >= 5 else None


def phone(value: str | None) -> str | None:
    """The last 10 digits of a US phone number (a leading country code 1 is dropped)."""
    digits = "".join(c for c in value or "" if c.isdigit())
    if len(digits) == 11 and digits.startswith("1"):
        digits = digits[1:]
    return digits if len(digits) == 10 else None


def sex(value: str | None) -> str:
    return SEX.get((value or "").strip().lower(), "U")


@dataclass(frozen=True, slots=True)
class PersonRecord:
    source: str
    source_id: str
    given_name: str | None
    given_aliases: list[str]
    family_name: str | None
    birth_date: date | None
    birth_year: int | None
    sex: str
    street: str | None
    city: str | None
    state: str | None
    postcode: str | None
    phone: str | None


def standardise(source: str, row: Mapping[str, Any], namer: Namer) -> PersonRecord:
    """One source record, given as the common fields: source_id, given, family, birth_date,
    sex, street, city, state, postcode and phone."""
    given = first_given(row["given"])
    birth_date: date | None = row["birth_date"]
    return PersonRecord(
        source=source,
        source_id=str(row["source_id"]),
        given_name=given,
        given_aliases=aliases(given, namer),
        family_name=name(row["family"]),
        birth_date=birth_date,
        birth_year=birth_date.year if birth_date else None,
        sex=sex(row["sex"]),
        street=street(row["street"]),
        city=city(row["city"]),
        state=state(row["state"]),
        postcode=postcode(row["postcode"]),
        phone=phone(row["phone"]),
    )


# Both sources read as the same fields.
SOURCE_QUERIES: dict[str, LiteralString] = {
    "hospital_a": """
        SELECT resource_id AS source_id, given_names AS given, family_name AS family,
               birth_date, gender AS sex, address_line AS street, city, state,
               postal_code AS postcode, phone
        FROM raw_phi.fhir_patient WHERE source = 'hospital_a'
    """,
    "clinic_b": """
        SELECT mrn AS source_id, first_name AS given, last_name AS family, dob AS birth_date,
               sex, street, city, state, zip AS postcode, phone
        FROM raw_phi.clinic_b_patient
    """,
}
COLUMNS = tuple(PersonRecord.__dataclass_fields__)


def read_source(conn: Conn, source: str) -> list[dict[str, Any]]:
    with conn.cursor() as cur:
        cur.execute(SOURCE_QUERIES[source])
        names = [column.name for column in cur.description or []]
        return [dict(zip(names, row, strict=True)) for row in cur.fetchall()]


def write_records(conn: Conn, records: Iterable[PersonRecord]) -> None:
    statement = sql.SQL("COPY mpi.person_record ({}) FROM STDIN").format(
        sql.SQL(", ").join(map(sql.Identifier, COLUMNS))
    )
    with conn.cursor() as cur, cur.copy(statement) as copy:
        for record in records:
            copy.write_row(astuple(record))


def rebuild(conn: Conn, namer: Namer) -> dict[str, int]:
    """Rebuild mpi.person_record from raw_phi, inside the caller's transaction. Returns
    records per source."""
    conn.execute("SET LOCAL ROLE engineer")
    records = [
        standardise(source, row, namer)
        for source in SOURCE_QUERIES
        for row in read_source(conn, source)
    ]
    conn.execute("TRUNCATE mpi.person_record")
    write_records(conn, records)
    conn.execute("RESET ROLE")
    return dict(sorted(Counter(record.source for record in records).items()))


def default_namer() -> Namer:
    """The independent nickname list (carltonnorthern/nicknames). Loaded by name so type
    checking does not depend on whether the package ships type information."""
    namer: Namer = importlib.import_module("nicknames").NickNamer()
    return namer


def main() -> int:
    with psycopg.connect(warehouse_dsn()) as conn:
        counts = rebuild(conn, default_namer())
    print(json.dumps({"records": sum(counts.values()), "by_source": counts}, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
