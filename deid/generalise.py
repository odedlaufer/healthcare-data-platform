"""Generalise the quasi-identifiers kept in the de-identified zone (FR-DE3, HIPAA Safe Harbor).

- ZIP codes keep their first 3 digits, and become 000 where the 3-digit area has 20,000
  people or fewer (the prefixes HHS lists from the 2000 Census).
- People over 89 have no birth date, only a flag; the age is taken at death, or at the build
  date for the living.
- Gender is one of FHIR's codes, whatever the source wrote.
"""

from datetime import date

from mpi.standardise import postcode

# Safe Harbor: 3-digit ZIP areas with 20,000 people or fewer (HHS guidance, 2000 Census).
RESTRICTED_ZIP3 = frozenset(
    {
        "036",
        "059",
        "063",
        "102",
        "203",
        "556",
        "692",
        "790",
        "821",
        "823",
        "830",
        "831",
        "878",
        "879",
        "884",
        "890",
        "893",
    }
)
OLDEST_AGE_KEPT = 89

_GENDERS = {
    "male": "male",
    "m": "male",
    "female": "female",
    "f": "female",
    "other": "other",
    "unknown": "unknown",
    "u": "unknown",
}


def zip3(value: str | None) -> str | None:
    """The first 3 digits of a 5-digit ZIP code; 000 for a restricted area; None otherwise."""
    five = postcode(value)
    if five is None:
        return None
    return "000" if five[:3] in RESTRICTED_ZIP3 else five[:3]


def age(born: date, on: date) -> int:
    return on.year - born.year - ((on.month, on.day) < (born.month, born.day))


def aged_90_plus(born: date | None, died: date | None, today: date) -> bool:
    """Over 89 at death, or today for the living. Unknown birth dates are not."""
    return born is not None and age(born, died or today) > OLDEST_AGE_KEPT


def gender(value: str | None) -> str:
    return _GENDERS.get((value or "").strip().lower(), "unknown")
