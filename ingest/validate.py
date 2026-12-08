"""Validate a sample of a landed FHIR source with the HAPI FHIR validator (FR-ING2, DQ-02).

A resource is sampled when a hash of the seed, its type and its id falls under the sample rate
(default 5%), so the sample does not depend on file order and the same resources are sampled
again in later runs. Each sampled line is sent as exported to ``[type]/$validate`` on the HAPI
server, which validates against FHIR R4 and the profiles the resource declares in
``meta.profile`` (US Core 6.1.0 for Synthea, stored in HAPI with its HL7 terminology).

Issues are classified per resource:

- **failed**: at least one error or fatal issue that is not terminology-unchecked.
- **terminology unchecked**: every error is about an element whose code system the validator
  does not have (LOINC, SNOMED CT and RxNorm are licensed or too large to load into HAPI). An
  error counts as unchecked only when, for the same element, the validator also reports that
  the code system is unknown or could not be found, so a wrong code in a code system HAPI does
  have still fails. These resources pass; the codes are checked against the OMOP vocabularies
  in Phase 4 (FR-CDM3, DQ-11).
- **passed**: everything else, including terminology-unchecked resources.

Per resource type, ops.fhir_validation records sampled, passed and terminology-unchecked
counts, and ops.fhir_validation_issue the error and warning issues grouped by message id and
element path. The results are committed first; the run then fails if any type passes under
the threshold (99%, DQ-02).

A published release (MIMIC) is validated against base FHIR R4: its ``meta.profile`` is set
aside before sending, because its draft IG is built on US Core 4.0.0 and HAPI holds US Core
6.1.0 for Hospital A. Base R4 still checks structure, cardinality, datatypes and required
bindings. ops.fhir_validation records which profiles each run was held to (``declared`` or
``base_r4``).

Usage (normally through `make fhir-validate` and `make mimic-validate`):
    uv run python -m ingest.validate --source hospital_a [--run RUN] [--rate 0.05]
    uv run python -m ingest.validate --source mimic [--run 2.1.0]
"""

import argparse
import hashlib
import json
import re
import sys
import time
from collections import Counter
from collections.abc import Callable, Iterable, Iterator, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

import httpx
import psycopg
from psycopg.rows import TupleRow

from hdp_env import fhir_url, warehouse_dsn
from ingest.landing import landing_client
from ingest.raw_load import (
    DEFAULT_RELEASE,
    SOURCES,
    iter_lines,
    latest_run,
    read_manifest,
    release_manifest,
)

if TYPE_CHECKING:
    from mypy_boto3_s3 import S3Client

Conn = psycopg.Connection[TupleRow]

THRESHOLD = 0.99
DEFAULT_RATE = 0.05
DEFAULT_SEED = 20261201
ERRORS = frozenset({"error", "fatal"})
REPORTED = frozenset({"error", "fatal", "warning"})
MESSAGE_ID = "http://hl7.org/fhir/StructureDefinition/operationoutcome-message-id"
TERMINOLOGY_PREFIX = "Terminology_"
# How the validator words "this code system is not loaded": the three forms HAPI 8.12 uses.
UNAVAILABLE_SYSTEM = re.compile(
    r"CodeSystem (?:'[^']*' )?(?:is unknown|could not be found|is ignored/not-present)"
)
_ID = re.compile(r'"id"\s*:\s*"([^"\\]+)"')
_INDEX = re.compile(r"\[\d+\]")
RETRY_STATUSES = frozenset({502, 503, 504})
OUTCOME_STATUSES = frozenset({200, 400, 412, 422})


# Sampling ----------------------------------------------------------------------------------


def sample_point(resource_type: str, resource_id: str, seed: int) -> float:
    """A resource's place in [0, 1), from a hash of seed, type and id."""
    digest = hashlib.sha256(f"{seed}:{resource_type}/{resource_id}".encode()).digest()
    return int.from_bytes(digest[:8], "big") / 2**64


def is_sampled(resource_type: str, resource_id: str, seed: int, rate: float) -> bool:
    """Deterministic, order-independent sampling by hash of seed, type and id."""
    return sample_point(resource_type, resource_id, seed) < rate


def line_id(line: str) -> str | None:
    """The resource id of an NDJSON line. Exporters write ``id`` before any nested element, so
    the first ``"id"`` key is the resource's; a line that does not match is parsed."""
    match = _ID.search(line)
    if match:
        return match.group(1)
    try:
        resource = json.loads(line)
    except json.JSONDecodeError:
        return None
    value = resource.get("id") if isinstance(resource, dict) else None
    return str(value) if value else None


def strip_profiles(line: str) -> str:
    """The resource without ``meta.profile``, so the validator holds it to base FHIR R4."""
    resource = json.loads(line)
    meta = resource.get("meta")
    if not isinstance(meta, dict) or "profile" not in meta:
        return line
    del meta["profile"]
    if not meta:
        del resource["meta"]
    return json.dumps(resource, separators=(",", ":"))


def sample(
    lines: Iterable[str], resource_type: str, seed: int, rate: float
) -> Iterator[tuple[str, str]]:
    """The sampled lines with their ids. Lines without an id are left to FR-ING4 quarantine."""
    for line in lines:
        resource_id = line_id(line)
        if resource_id is not None and is_sampled(resource_type, resource_id, seed, rate):
            yield resource_id, line


# Classifying an OperationOutcome -----------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Issue:
    severity: str
    code: str
    message_id: str
    path: str


@dataclass(frozen=True, slots=True)
class Outcome:
    """One validated resource: its verdict and its reported issues."""

    resource_type: str
    resource_id: str
    failed: bool
    terminology_unchecked: bool
    issues: tuple[Issue, ...]


def _message_id(issue: dict[str, Any]) -> str:
    for extension in issue.get("extension") or []:
        if extension.get("url") == MESSAGE_ID:
            return str(extension.get("valueString") or "")
    return ""


def _expression(issue: dict[str, Any]) -> str:
    expressions = issue.get("expression") or issue.get("location") or [""]
    return str(expressions[0])


def generic_path(expression: str) -> str:
    """An element path without list indexes, to group issues: ``Patient.extension.value...``."""
    return _INDEX.sub("", expression)


def classify(resource_type: str, resource_id: str, outcome: dict[str, Any]) -> Outcome:
    """The verdict for one resource from its OperationOutcome (see the module docstring)."""
    issues = [issue for issue in outcome.get("issue") or [] if isinstance(issue, dict)]
    unchecked_elements = {
        _expression(issue)
        for issue in issues
        if _message_id(issue).startswith(TERMINOLOGY_PREFIX)
        and UNAVAILABLE_SYSTEM.search(str(issue.get("diagnostics") or ""))
    }
    failed = False
    unchecked = False
    for issue in issues:
        if issue.get("severity") not in ERRORS:
            continue
        if (
            _message_id(issue).startswith(TERMINOLOGY_PREFIX)
            and _expression(issue) in unchecked_elements
        ):
            unchecked = True
        else:
            failed = True
    reported = tuple(
        Issue(
            str(issue.get("severity")),
            str(issue.get("code") or ""),
            _message_id(issue),
            generic_path(_expression(issue)),
        )
        for issue in issues
        if issue.get("severity") in REPORTED
    )
    return Outcome(resource_type, resource_id, failed, unchecked and not failed, reported)


# Calling the validator ---------------------------------------------------------------------


def validate_one(
    client: httpx.Client,
    resource_type: str,
    resource_id: str,
    line: str,
    attempts: int = 3,
    sleep: Callable[[float], None] = time.sleep,
) -> Outcome:
    """Validate one resource; transient server errors are retried."""
    for attempt in range(1, attempts + 1):
        response = client.post(
            f"{resource_type}/$validate",
            content=line.encode("utf-8"),
            headers={"Content-Type": "application/fhir+json", "Accept": "application/fhir+json"},
        )
        if response.status_code in OUTCOME_STATUSES:
            body = response.json()
            if body.get("resourceType") == "OperationOutcome":
                return classify(resource_type, resource_id, body)
        if response.status_code not in RETRY_STATUSES or attempt == attempts:
            raise RuntimeError(
                f"$validate {resource_type}/{resource_id}: HTTP {response.status_code}"
                f" {response.text[:300]}"
            )
        sleep(2.0 * attempt)
    raise AssertionError("unreachable")


@dataclass(slots=True)
class TypeResult:
    resource_type: str
    exported_lines: int = 0
    sampled: int = 0
    passed: int = 0
    terminology_unchecked: int = 0
    issues: Counter[Issue] = field(default_factory=Counter)
    resources: Counter[Issue] = field(default_factory=Counter)

    def add(self, outcome: Outcome) -> None:
        self.sampled += 1
        self.passed += not outcome.failed
        self.terminology_unchecked += outcome.terminology_unchecked
        self.issues.update(outcome.issues)
        self.resources.update(set(outcome.issues))

    @property
    def pass_rate(self) -> float | None:
        return self.passed / self.sampled if self.sampled else None


def validate_run(
    client: httpx.Client,
    s3: "S3Client",
    source: str,
    run: str,
    rate: float = DEFAULT_RATE,
    seed: int = DEFAULT_SEED,
    workers: int = 8,
) -> dict[str, TypeResult]:
    """Validate the sampled resources of every landed file of a Bulk Data run."""
    return validate_manifest(client, s3, read_manifest(s3, source, run), rate, seed, workers)


def validate_manifest(
    client: httpx.Client,
    s3: "S3Client",
    manifest: dict[str, Any],
    rate: float = DEFAULT_RATE,
    seed: int = DEFAULT_SEED,
    workers: int = 8,
    base_r4: bool = False,
) -> dict[str, TypeResult]:
    """Validate the sampled resources of every file in the manifest; results per type. With
    ``base_r4``, declared profiles are set aside (``strip_profiles``). A type too small for
    its sample to include anything (MIMIC has one Organization) has its resource with the
    lowest sample point validated instead, so every exported type is checked at least once."""
    results: dict[str, TypeResult] = {}
    first: dict[str, tuple[float, str, str]] = {}  # per type: lowest sample point, id, line
    with ThreadPoolExecutor(workers) as pool:
        for output in manifest["outputs"]:
            result = results.setdefault(output["type"], TypeResult(output["type"]))
            resource_type = output["type"]
            chosen: list[tuple[str, str]] = []
            for line in iter_lines(s3, output):  # one pass, so a large file is never held
                result.exported_lines += 1
                resource_id = line_id(line)
                if resource_id is None:
                    continue  # left to FR-ING4 quarantine
                point = sample_point(resource_type, resource_id, seed)
                if resource_type not in first or point < first[resource_type][0]:
                    first[resource_type] = (point, resource_id, line)
                if point < rate:
                    chosen.append((resource_id, line))
            ids = [resource_id for resource_id, _ in chosen]
            lines = [strip_profiles(line) if base_r4 else line for _, line in chosen]
            for outcome in pool.map(
                validate_one, [client] * len(chosen), [resource_type] * len(chosen), ids, lines
            ):
                result.add(outcome)
    for resource_type, result in results.items():
        if result.sampled == 0 and resource_type in first:
            _, resource_id, line = first[resource_type]
            line = strip_profiles(line) if base_r4 else line
            result.add(validate_one(client, resource_type, resource_id, line))
    return dict(sorted(results.items()))


# Recording ---------------------------------------------------------------------------------


def record(
    conn: Conn,
    source: str,
    run: str,
    rate: float,
    seed: int,
    results: Sequence[TypeResult],
    profiles: str = "declared",
) -> None:
    """Replace the run's validation results in ops, inside the caller's transaction.
    ``profiles`` is what the resources were held to: ``declared`` or ``base_r4``."""
    conn.execute("SET LOCAL ROLE engineer")
    for table in ("ops.fhir_validation_issue", "ops.fhir_validation"):
        conn.execute(
            f"DELETE FROM {table} WHERE source = %s AND run_id = %s",  # noqa: S608 - constant
            (source, run),
        )
    for result in results:
        conn.execute(
            "INSERT INTO ops.fhir_validation (source, run_id, resource_type, sample_rate, seed,"
            " exported_lines, sampled, passed, terminology_unchecked, profiles)"
            " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
            (
                source,
                run,
                result.resource_type,
                rate,
                seed,
                result.exported_lines,
                result.sampled,
                result.passed,
                result.terminology_unchecked,
                profiles,
            ),
        )
        with conn.cursor() as cur:
            cur.executemany(
                "INSERT INTO ops.fhir_validation_issue (source, run_id, resource_type, severity,"
                " issue_code, message_id, path, resources, issues)"
                " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)",
                [
                    (
                        source,
                        run,
                        result.resource_type,
                        issue.severity,
                        issue.code,
                        issue.message_id,
                        issue.path,
                        result.resources[issue],
                        count,
                    )
                    for issue, count in sorted(
                        result.issues.items(), key=lambda item: (-item[1], str(item[0]))
                    )
                ],
            )
    conn.execute("RESET ROLE")


def below_threshold(
    results: Iterable[TypeResult], threshold: float = THRESHOLD
) -> list[TypeResult]:
    """Types whose pass rate is under the DQ-02 threshold (a type with no sample counts)."""
    return [r for r in results if r.pass_rate is None or r.pass_rate < threshold]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--fhir-url", default=fhir_url(), help="default: HDP_FHIR_URL")
    parser.add_argument("--source", default="hospital_a", choices=sorted(SOURCES))
    parser.add_argument(
        "--run", default=None, help="run id or release; omit for the latest full run"
    )
    parser.add_argument("--rate", type=float, default=DEFAULT_RATE, help="sample rate, 0-1")
    parser.add_argument("--seed", type=int, default=DEFAULT_SEED)
    parser.add_argument("--workers", type=int, default=8)
    args = parser.parse_args(argv)
    if not 0 < args.rate <= 1:
        parser.error("--rate must be in (0, 1]")

    started = time.monotonic()
    source = SOURCES[args.source]
    s3 = landing_client()
    if source.kind == "release":
        run = args.run or DEFAULT_RELEASE
        manifest = release_manifest(s3, run)
    else:
        run = args.run or latest_run(s3, source.name)
        manifest = read_manifest(s3, source.name, run)
    base_r4 = source.kind == "release"
    profiles = "base_r4" if base_r4 else "declared"
    base_url = args.fhir_url.rstrip("/") + "/"
    with httpx.Client(base_url=base_url, timeout=httpx.Timeout(120.0, connect=10.0)) as client:
        results = validate_manifest(
            client, s3, manifest, args.rate, args.seed, args.workers, base_r4
        )
    with psycopg.connect(warehouse_dsn()) as conn:
        record(conn, source.name, run, args.rate, args.seed, list(results.values()), profiles)

    failing = below_threshold(results.values())
    summary = {
        "source": source.name,
        "run": run,
        "profiles": profiles,
        "sampled": sum(r.sampled for r in results.values()),
        "by_type": {
            name: {
                "sampled": r.sampled,
                "passed": r.passed,
                "terminology_unchecked": r.terminology_unchecked,
                "pass_rate": None if r.pass_rate is None else round(r.pass_rate, 4),
            }
            for name, r in results.items()
        },
        "seconds": round(time.monotonic() - started, 1),
    }
    print(json.dumps(summary, indent=2))
    if failing:
        names = ", ".join(r.resource_type for r in failing)
        print(f"DQ-02: pass rate under {THRESHOLD:.0%} for {names}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
