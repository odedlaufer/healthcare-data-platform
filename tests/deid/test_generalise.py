"""FR-DE3: ZIP codes to 3 digits, ages over 89 grouped, gender codes."""

from datetime import date

import pytest

from deid.generalise import RESTRICTED_ZIP3, age, aged_90_plus, gender, zip3


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("02118", "021"),
        ("02118-1234", "021"),
        ("021181234", "021"),
        ("03601", "000"),  # restricted: under 20,000 people
        ("89301", "000"),
        ("0211", None),
        ("", None),
        (None, None),
    ],
)
def test_zip3(value: str | None, expected: str | None) -> None:
    assert zip3(value) == expected


def test_the_restricted_list_is_the_17_safe_harbor_prefixes() -> None:
    assert len(RESTRICTED_ZIP3) == 17
    assert all(len(prefix) == 3 and prefix.isdigit() for prefix in RESTRICTED_ZIP3)


@pytest.mark.parametrize(
    ("born", "on", "expected"),
    [
        (date(1936, 12, 8), date(2026, 12, 8), 90),
        (date(1936, 12, 9), date(2026, 12, 8), 89),
        (date(2000, 2, 29), date(2001, 2, 28), 0),
        (date(2000, 2, 29), date(2001, 3, 1), 1),
    ],
)
def test_age(born: date, on: date, expected: int) -> None:
    assert age(born, on) == expected


TODAY = date(2026, 12, 8)


def test_the_living_are_aged_on_the_build_date() -> None:
    assert aged_90_plus(date(1936, 12, 8), None, TODAY)  # 90 today
    assert not aged_90_plus(date(1936, 12, 9), None, TODAY)  # 89 until tomorrow


def test_the_dead_are_aged_at_death() -> None:
    assert not aged_90_plus(date(1920, 1, 1), date(2000, 1, 1), TODAY)  # died at 80
    assert aged_90_plus(date(1920, 1, 1), date(2010, 1, 1), TODAY)  # died at 90


def test_an_unknown_birth_date_is_not_aged() -> None:
    assert not aged_90_plus(None, None, TODAY)


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("male", "male"),
        ("F", "female"),
        (" Female ", "female"),
        ("other", "other"),
        ("U", "unknown"),
        ("x", "unknown"),
        (None, "unknown"),
    ],
)
def test_gender(value: str | None, expected: str) -> None:
    assert gender(value) == expected
