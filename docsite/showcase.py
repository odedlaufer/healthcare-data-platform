"""What the site's front page says about the platform: the figures, the screenshots, what each
part does and what it is built with. Every figure here comes from a committed document or a
recorded run (docs/benchmarks.md, the vocabulary load, make check, ADR count, the census
replay); update them with the run they come from."""

from dataclasses import dataclass

GITHUB = "https://github.com/odedlaufer/healthcare-data-platform"

# (figure, what it counts)
FIGURES = (
    ("2,294", "synthetic patients in the hospital, 600 more in a clinic, 100 from MIMIC-IV"),
    ("2.3 million", "FHIR resources exported, flattened and accounted for line by line"),
    ("4.6 million", "OHDSI vocabulary concepts the CDM is coded against"),
    ("2,034", "automated tests, 81% coverage, on every pull request"),
)


@dataclass(frozen=True, slots=True)
class Shot:
    image: str
    title: str
    caption: str
    alt: str


SHOTS = (
    Shot(
        "clinical-quality.jpg",
        "Clinical quality, from the OMOP CDM",
        "Readmission rates, length of stay, diabetes control and emergency arrivals, from "
        "small-cell-suppressed views: a researcher never sees a count under 11.",
        "Metabase dashboard with 30-day readmission rate by year, HbA1c control, mean length "
        "of stay by condition group and emergency arrivals by hour of day.",
    ),
    Shot(
        "bed-census.jpg",
        "A live bed census, from HL7 v2 messages",
        "Admissions, transfers and discharges arrive over MLLP and update occupancy as they "
        "happen. Scored against the truth: 0 mismatches at 366 instants, p95 latency 6.7 ms.",
        "Metabase dashboard with occupied beds by unit now, total occupied beds, and occupied "
        "beds by hour over seven simulated days.",
    ),
    Shot(
        "lineage.jpg",
        "Lineage from one FHIR resource type to every mart",
        "In the OpenMetadata catalog, the FHIR Encounter flows through the raw, de-identified "
        "and CDM tables to the marts; each step names the pipeline and task that does it.",
        "OpenMetadata lineage graph fanning out from the FHIR Encounter endpoint through about "
        "thirty tables.",
    ),
)


@dataclass(frozen=True, slots=True)
class Part:
    zone: str  # identified, boundary or deidentified: where in the diagram it works
    title: str
    text: str
    built_with: str


PARTS = (
    Part(
        "identified",
        "Ingestion",
        "Exports a hospital's records through the FHIR Bulk Data API, lands them unchanged and "
        "flattens them into typed tables. Every exported line is either loaded or quarantined "
        "with a reason, and an interrupted export is never half-loaded.",
        "HAPI FHIR, FHIR Bulk Data, S3-compatible storage, Python",
    ),
    Part(
        "identified",
        "Patient matching",
        "Finds the same person across a hospital and a clinic with probabilistic record "
        "linkage, scored against ground truth at several noise levels. Uncertain pairs wait for "
        "a data steward to decide.",
        "Splink, PostgreSQL",
    ),
    Part(
        "boundary",
        "De-identification",
        "Replaces identifiers with keyed pseudonyms, moves each person's dates by a fixed "
        "offset so intervals survive, keeps only state and 3-digit ZIP, and scrubs clinical "
        "notes. A leak scan with planted test identifiers fails the run if anything is left.",
        "HMAC-SHA256, Microsoft Presidio, spaCy",
    ),
    Part(
        "deidentified",
        "OMOP Common Data Model",
        "Builds OMOP CDM 5.4 from the de-identified zone with tested SQL models, gated on "
        "vocabulary mapping and the OHDSI Data Quality Dashboard. A new vocabulary release is "
        "built and checked beside the live one before it is switched in.",
        "dbt, OHDSI Athena vocabularies, Data Quality Dashboard and Achilles (R)",
    ),
    Part(
        "identified",
        "Real-time bed census",
        "Receives HL7 v2 admit, transfer and discharge messages over MLLP, queues them "
        "durably, and keeps occupancy current even when messages arrive late, twice or out of "
        "order.",
        "HL7 v2, MLLP, RabbitMQ quorum queues",
    ),
    Part(
        "across",
        "Governance",
        "Five roles from data steward to researcher, row-level security by source, masking "
        "views and small-cell suppression. Every query on identified data is audited, with "
        "alerts; the catalog holds lineage, PII and PHI tags and a business glossary.",
        "PostgreSQL row-level security, pgaudit, OpenMetadata, Metabase",
    ),
)

ZONE_LABEL = {
    "identified": "Identified zone",
    "boundary": "The boundary",
    "deidentified": "De-identified zone",
    "across": "Across every zone",
}

# (how it is checked, where to see it)
CHECKS = (
    (
        "Four CI workflows: lint, types and tests; the permission matrix on a fresh database; "
        "200 patients from FHIR to OMOP; this site.",
        f"{GITHUB}/actions",
    ),
    (
        "Five faults injected into the running platform, from an interrupted export to an "
        "unauthorised query; all five handled as designed.",
        "fault-injection.html",
    ),
    (
        "Golden tests: hand-written FHIR resources through the real pipeline to known OMOP rows.",
        f"{GITHUB}/tree/main/tests/golden",
    ),
    (
        "Seventeen architecture decision records: what was chosen, what was not, and why.",
        "#decisions",
    ),
)

STACK = (
    ("Data", "PostgreSQL 16, dbt, OMOP CDM 5.4, OHDSI tools in R"),
    ("Pipelines", "Apache Airflow 3, RabbitMQ, HL7 v2, FHIR R4, S3-compatible object storage"),
    ("Privacy and access", "Presidio, keyed hashing, row-level security, pgaudit"),
    ("Catalog and dashboards", "OpenMetadata, Metabase"),
    ("Engineering", "Python 3.12, uv, mypy strict, ruff, pytest, Docker Compose, GitHub Actions"),
)
