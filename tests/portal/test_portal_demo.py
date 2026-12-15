"""make demo builds from empty: it stops on a platform that already holds patients, and loads
the test vocabulary only when none is loaded."""

from typing import Any

import pytest

from portal import demo


class Response:
    def __init__(self, total: int) -> None:
        self.total = total

    def raise_for_status(self) -> None:
        return None

    def json(self) -> dict[str, Any]:
        return {"resourceType": "Bundle", "total": self.total}


def test_an_empty_platform_may_hold_the_demo() -> None:
    assert demo.check_empty(0, 0) is None


def test_a_platform_with_patients_is_left_alone() -> None:
    reason = demo.check_empty(2_894, 2_294)
    assert reason is not None
    assert (
        "2,894 patients in the warehouse and 2,294 patients in Hospital A's FHIR server" in reason
    )
    assert "COMPOSE_PROJECT_NAME=hdp-demo make up demo" in reason
    only_fhir = demo.check_empty(0, 7)
    assert only_fhir is not None and "7 patients in Hospital A's FHIR server" in only_fhir


def test_the_fhir_server_is_asked_for_a_count_only() -> None:
    calls: list[tuple[str, dict[str, str]]] = []

    def get(url: str, params: dict[str, str], timeout: float) -> Response:
        calls.append((url, params))
        return Response(12)

    assert demo.fhir_patients("http://hapi/fhir", get=get) == 12
    assert calls == [("http://hapi/fhir/Patient", {"_summary": "count"})]


@pytest.mark.parametrize(("warehouse", "fhir", "code"), [(0, 0, 0), (3, 0, 1)])
def test_check_empty_exits_non_zero_on_a_used_platform(
    monkeypatch: pytest.MonkeyPatch, warehouse: int, fhir: int, code: int
) -> None:
    monkeypatch.setattr(demo, "warehouse_dsn", lambda: "postgresql://")
    monkeypatch.setattr(demo, "warehouse_patients", lambda dsn: warehouse)
    monkeypatch.setattr(demo, "fhir_patients", lambda base: fhir)
    assert demo.main(["check-empty"]) == code


@pytest.mark.parametrize(("concepts", "code"), [(0, 0), (52, 1)])
def test_vocab_empty_is_true_only_with_no_concepts(
    monkeypatch: pytest.MonkeyPatch, concepts: int, code: int
) -> None:
    monkeypatch.setattr(demo, "warehouse_dsn", lambda: "postgresql://")
    monkeypatch.setattr(demo, "vocabulary_concepts", lambda dsn: concepts)
    assert demo.main(["vocab-empty"]) == code
