"""FR-ING4: post-load quarantine rules run in an order where moving a resource cascades."""

from ingest.accounting import EVENT_COLUMN, Accounting, rules
from ingest.flatten import SPECS

CLINICAL = [resource_type for resource_type in SPECS if resource_type != "Patient"]


def test_rules_run_patients_first_and_encounter_references_last() -> None:
    names = [rule.name for rule in rules()]
    order = list(dict.fromkeys(names))
    assert order == [
        "death_before_birth",
        "missing_patient",
        "orphan_patient",
        "encounter_end_before_start",
        "event_before_birth",
        "orphan_encounter",
    ]
    # Each rule's statements are contiguous, so a later rule sees every earlier move.
    assert names == sorted(names, key=order.index)


def test_every_clinical_type_is_checked_against_its_patient() -> None:
    for name in ("missing_patient", "orphan_patient", "event_before_birth"):
        assert [r.resource_type for r in rules() if r.name == name] == CLINICAL


def test_encounter_references_are_checked_where_they_exist() -> None:
    checked = [r.resource_type for r in rules() if r.name == "orphan_encounter"]
    assert checked == [t for t in CLINICAL if "encounter_id" in SPECS[t].columns]
    assert "Encounter" not in checked


def test_every_event_column_is_a_timestamp_of_its_table() -> None:
    assert set(EVENT_COLUMN) == set(CLINICAL)
    for resource_type, column in EVENT_COLUMN.items():
        assert column in SPECS[resource_type].columns


def test_accounting_matches_only_when_lines_balance() -> None:
    assert Accounting("Patient", 4, 1, 3).matched
    assert not Accounting("Patient", 4, 1, 2).matched
