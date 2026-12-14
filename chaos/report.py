"""The fault-injection results as a document (docs/fault-injection.md).

Each scenario's last result is kept as JSON in data/chaos/<id>.json; this renders all of them,
so a document always shows the last run of every scenario, with when it ran.
"""

import json
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

RESULTS_DIR = Path("data/chaos")
DOCUMENT = Path("docs/fault-injection.md")


@dataclass(frozen=True, slots=True)
class Scenario:
    id: str
    fault: str
    expected: str


SCENARIOS = (
    Scenario(
        "CH-1",
        "Bulk export interrupted",
        "Export resumed or restarted; accounting still exact",
    ),
    Scenario(
        "CH-2",
        "Plant a real-looking SSN in a note that the scrubber misses",
        "Leak scan fails the run; nothing published",
    ),
    Scenario(
        "CH-3",
        "Out-of-order and duplicate ADT messages",
        "Census correct; duplicates ignored; out-of-order held then resolved",
    ),
    Scenario(
        "CH-4",
        "New Athena vocabulary release",
        "vocab_refresh DAG validates before switching; DQD compared old vs new",
    ),
    Scenario(
        "CH-5",
        "Unauthorised raw_phi query by analyst role",
        "Denied; audit event and alert raised",
    ),
)
BY_ID = {s.id: s for s in SCENARIOS}


@dataclass(slots=True)
class Result:
    id: str
    passed: bool
    ran_at: str
    how: list[str] = field(default_factory=list)
    observed: list[str] = field(default_factory=list)
    details: dict[str, Any] = field(default_factory=dict)


def save(result: Result, results_dir: Path = RESULTS_DIR) -> Path:
    results_dir.mkdir(parents=True, exist_ok=True)
    path = results_dir / f"{result.id.lower()}.json"
    path.write_text(json.dumps(asdict(result), indent=2, default=str) + "\n")
    return path


def load_all(results_dir: Path = RESULTS_DIR) -> dict[str, Result]:
    results = {}
    for scenario in SCENARIOS:
        path = results_dir / f"{scenario.id.lower()}.json"
        if path.is_file():
            results[scenario.id] = Result(**json.loads(path.read_text()))
    return results


def render(results: dict[str, Result]) -> str:
    lines = [
        "# Fault injection: CH-1 to CH-5",
        "",
        "Each scenario injects one fault into the running platform and checks the outcome the",
        "PRD expects (section 8.5). Run them with `make chaos` (one with `make chaos CH=ch3`);",
        "this page is written from the last run of each. All data is synthetic.",
        "",
        "| Scenario | Fault | Expected | Result | Run at (UTC) |",
        "| --- | --- | --- | --- | --- |",
    ]
    for scenario in SCENARIOS:
        result = results.get(scenario.id)
        outcome = "not run" if result is None else ("PASS" if result.passed else "FAIL")
        when = result.ran_at if result else ""
        lines.append(
            f"| {scenario.id} | {scenario.fault} | {scenario.expected} | {outcome} | {when} |"
        )
    for scenario in SCENARIOS:
        result = results.get(scenario.id)
        lines += ["", f"## {scenario.id}: {scenario.fault}", "", f"Expected: {scenario.expected}."]
        if result is None:
            lines += ["", "Not run yet."]
            continue
        lines += ["", "How:", ""] + [f"- {step}" for step in result.how]
        lines += ["", f"Observed ({'PASS' if result.passed else 'FAIL'}):", ""]
        lines += [f"- {line}" for line in result.observed]
    return "\n".join(lines) + "\n"


def write(results_dir: Path = RESULTS_DIR, document: Path = DOCUMENT) -> Path:
    document.write_text(render(load_all(results_dir)))
    return document
