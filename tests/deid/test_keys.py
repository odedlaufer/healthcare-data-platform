"""FR-DE1 and FR-DE2: keyed pseudonyms and per-person date shifts."""

from collections import Counter

import pytest

from deid.keys import KEY_NAME, Keys, load_key

KEY = bytes(range(32))


def test_person_key_is_a_stable_keyed_hmac() -> None:
    keys = Keys(KEY)
    person_key = keys.person_key("hospital_a/123")
    assert person_key == keys.person_key("hospital_a/123")
    assert len(person_key) == 64
    assert int(person_key, 16) >= 0
    assert person_key != keys.person_key("hospital_a/124")
    assert person_key != Keys(bytes(32)).person_key("hospital_a/123")  # another key


def test_date_shift_is_stable_nonzero_and_within_a_year() -> None:
    keys = Keys(KEY)
    shifts = [keys.date_shift(f"hospital_a/{n}") for n in range(20_000)]
    assert shifts[:50] == [keys.date_shift(f"hospital_a/{n}") for n in range(50)]
    assert all(-365 <= s <= 365 and s != 0 for s in shifts)
    assert min(shifts) == -365
    assert max(shifts) == 365
    counts = Counter(s > 0 for s in shifts)
    assert abs(counts[True] - counts[False]) < 600  # about half each way


def test_record_key_is_a_positive_bigint_of_source_kind_and_id() -> None:
    keys = Keys(KEY)
    key = keys.record_key("hospital_a", "Encounter", "e1")
    assert 0 <= key < 2**63
    assert key == keys.record_key("hospital_a", "Encounter", "e1")
    assert key != keys.record_key("mimic", "Encounter", "e1")
    assert key != keys.record_key("hospital_a", "Condition", "e1")
    assert key != keys.record_key("hospital_a", "Encounter", "e2")


def test_fields_cannot_run_into_each_other() -> None:
    keys = Keys(KEY)
    assert keys.record_key("a", "bc", "d") != keys.record_key("ab", "c", "d")


def test_a_short_key_is_refused() -> None:
    with pytest.raises(ValueError, match="32 bytes"):
        Keys(bytes(16))


def test_load_key_reads_hex_from_the_secrets(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(KEY_NAME, KEY.hex())
    assert load_key() == KEY


@pytest.mark.parametrize(("value", "message"), [("not hex", "hex"), ("ab" * 16, "at least 32")])
def test_load_key_refuses_a_bad_key(
    monkeypatch: pytest.MonkeyPatch, value: str, message: str
) -> None:
    monkeypatch.setenv(KEY_NAME, value)
    with pytest.raises(ValueError, match=message):
        load_key()
