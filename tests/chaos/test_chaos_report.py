"""The fault-injection harness's own logic (PRD 8.5): results are kept per scenario and the
document always lists all five, with the last result of each."""

from pathlib import Path

import pytest

from chaos import report, run, scenarios


def _result(ident: str, passed: bool) -> report.Result:
    return report.Result(ident, passed, "2026-12-14 10:00", ["did a thing"], ["saw a thing"])


def test_the_document_lists_every_scenario_with_its_last_result(tmp_path: Path) -> None:
    report.save(_result("CH-2", True), tmp_path)
    report.save(_result("CH-5", False), tmp_path)
    text = report.render(report.load_all(tmp_path))
    assert "| CH-2 | Plant a real-looking SSN" in text
    assert "| PASS | 2026-12-14 10:00 |" in text
    assert "| CH-5 |" in text and "| FAIL |" in text
    assert text.count("| not run |") == 3
    assert "Observed (FAIL):" in text
    assert text.count("Not run yet.") == 3


def test_a_new_result_replaces_the_last(tmp_path: Path) -> None:
    report.save(_result("CH-3", False), tmp_path)
    report.save(_result("CH-3", True), tmp_path)
    assert report.load_all(tmp_path)["CH-3"].passed is True


def test_write_renders_the_saved_results(tmp_path: Path) -> None:
    report.save(_result("CH-1", True), tmp_path / "results")
    document = report.write(tmp_path / "results", tmp_path / "fault-injection.md")
    assert "| CH-1 | Bulk export interrupted |" in document.read_text()


def test_the_scenarios_match_the_prd() -> None:
    assert [s.id for s in report.SCENARIOS] == ["CH-1", "CH-2", "CH-3", "CH-4", "CH-5"]
    assert list(scenarios.SCENARIOS) == ["ch1", "ch2", "ch3", "ch4", "ch5"]


def test_the_dag_scans_deid_before_it_builds_the_cdm(tmp_path: Path) -> None:
    assert scenarios.dag_scans_before_build()
    late = tmp_path / "dag.py"
    late.write_text('platform("cdm_build", ...) >> platform("phi_scan_deid", ...)')
    assert not scenarios.dag_scans_before_build(late)


def test_only_ssn_findings_count_for_ch2() -> None:
    scan = {
        "findings": [
            {"column": "deid.document_reference.note_text", "detector": "US_SSN", "values": 1},
            {"column": "deid.observation.value_text", "detector": "DATE", "values": 2},
        ]
    }
    assert [f["detector"] for f in scenarios._ssn_findings(scan)] == ["US_SSN"]
    assert scenarios._ssn_findings(None) == []


def test_a_landing_key_names_its_run() -> None:
    assert scenarios._run_of("hospital_a/bulk/20261214T091500Z/Patient/00001.ndjson.gz") == (
        "20261214T091500Z"
    )


def test_module_returns_the_exit_code_and_any_json() -> None:
    code, output, _ = scenarios.module(["json.tool", "--help"])
    assert code == 0
    assert output is None


def test_run_saves_each_result_and_fails_when_one_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.chdir(tmp_path)
    (tmp_path / "docs").mkdir()
    monkeypatch.setattr(
        run,
        "SCENARIOS",
        {"ch2": lambda: _result("CH-2", True), "ch5": lambda: _result("CH-5", False)},
    )
    assert run.main(["all"]) == 1
    assert (tmp_path / "data/chaos/ch-2.json").is_file()
    assert "| CH-5 |" in (tmp_path / "docs/fault-injection.md").read_text()
    assert "wrote docs/fault-injection.md" in capsys.readouterr().out


def test_a_crashing_scenario_is_recorded_and_the_others_still_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.chdir(tmp_path)
    (tmp_path / "docs").mkdir()

    def crash() -> report.Result:
        raise RuntimeError("no census")

    monkeypatch.setattr(run, "SCENARIOS", {"ch3": crash, "ch5": lambda: _result("CH-5", True)})
    assert run.main(["all"]) == 1
    saved = report.load_all(tmp_path / "data/chaos")
    assert saved["CH-3"].observed == ["The scenario stopped with RuntimeError: no census"]
    assert saved["CH-5"].passed is True
    assert "RuntimeError" in capsys.readouterr().err
