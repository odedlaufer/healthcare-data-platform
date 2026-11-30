"""Read Clinic B's view of a person from a FHIR R4 Patient resource (FR-SRC3)."""

from datetime import date
from typing import Any

from sources.clinic_b.noise import Demographics


def _official_name(patient: dict[str, Any]) -> dict[str, Any]:
    names = patient.get("name") or [{}]
    return next((name for name in names if name.get("use") == "official"), names[0])


def _home_phone(patient: dict[str, Any]) -> str | None:
    phones = [
        t for t in patient.get("telecom", []) if t.get("system") == "phone" and t.get("value")
    ]
    home = next((t for t in phones if t.get("use") == "home"), phones[0] if phones else None)
    return str(home["value"]) if home else None


def is_living(patient: dict[str, Any]) -> bool:
    """Clinic B only sees living patients."""
    return not patient.get("deceasedDateTime") and not patient.get("deceasedBoolean")


def demographics(patient: dict[str, Any]) -> Demographics:
    """The identifying fields of a Patient: first given name, family name, birth date, sex,
    first address line, city, state, postal code and home phone. Missing text becomes ""."""
    name = _official_name(patient)
    given = name.get("given") or [""]
    address = (patient.get("address") or [{}])[0]
    lines = address.get("line") or [""]
    return Demographics(
        given_name=str(given[0]),
        family_name=str(name.get("family", "")),
        birth_date=date.fromisoformat(patient["birthDate"]),
        sex=str(patient.get("gender", "unknown")),
        address_line=str(lines[0]),
        city=str(address.get("city", "")),
        state=str(address.get("state", "")),
        postal_code=str(address.get("postalCode", "")),
        phone=_home_phone(patient),
    )
