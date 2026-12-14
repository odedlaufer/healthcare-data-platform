"""The business glossary, with owners (GOV-9, ADR-016).

One glossary, ``hdp_clinical``, owned by the data stewards, with three branches:

- OMOP CDM: each CDM table the platform builds, owned by data engineering.
- Concept sets: the visit kinds, the HbA1c tests and the condition groups the marts use,
  owned by the data stewards. The condition groups are read from the dbt seed
  (dbt/seeds/condition_groups.csv), so the glossary cannot drift from the models.
- Measures: the definitions behind the marts (readmission, length of stay, the diabetes
  cohort and HbA1c control, ED arrivals, small-cell suppression), owned by clinical analytics,
  with ADR-013 as their reference.

Each term is attached to the tables it describes (a glossary tag on the table), so a table's
page in the catalog shows what it means and who answers for it. Owners are teams, since the
platform's people are roles (PRD 7.1), not named users.

Idempotent: teams, the glossary and its terms are created or updated by name, and a table is
tagged only once. Prints counts only.

Usage (normally through `make catalog-sync`):
    uv run python -m catalog.glossary
"""

import csv
import json
import sys
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx

from catalog import provision
from catalog.ingest import DATABASE, SERVICE
from hdp_env import secret

GLOSSARY = "hdp_clinical"
REPO = "https://github.com/odedlaufer/healthcare-data-platform/blob/main"
ADR_013 = {"name": "ADR-013", "endpoint": f"{REPO}/docs/adr/ADR-013-mart-definitions.md"}
SEED = Path(__file__).resolve().parents[1] / "dbt" / "seeds" / "condition_groups.csv"

TEAMS = {
    "data_stewards": (
        "Data stewards",
        "Answer for what data means and who may see it: the glossary, concept sets, tag review.",
    ),
    "data_engineering": (
        "Data engineering",
        "Build and run the pipelines from FHIR to the OMOP CDM.",
    ),
    "clinical_analytics": (
        "Clinical analytics",
        "Define and review the measures the marts and dashboards report.",
    ),
}


@dataclass(frozen=True, slots=True)
class Term:
    name: str
    display: str
    description: str
    owner: str
    parent: str | None = None
    assets: tuple[str, ...] = ()
    synonyms: tuple[str, ...] = ()
    references: tuple[dict[str, str], ...] = field(default_factory=tuple)


BRANCHES = (
    Term(
        "omop_cdm",
        "OMOP CDM",
        "The OMOP Common Data Model 5.4 tables the platform builds from the de-identified zone "
        "(schema cdm). Dates are each person's shifted dates.",
        "data_engineering",
    ),
    Term(
        "concept_sets",
        "Concept sets",
        "Sets of OMOP concepts or source codes that the measures select records by.",
        "data_stewards",
    ),
    Term(
        "measures",
        "Measures",
        "The definitions behind the marts and the dashboards (ADR-013).",
        "clinical_analytics",
        references=(ADR_013,),
    ),
)

OMOP_TABLES = {
    "person": (
        "Person",
        "One row per de-identified person: gender, year of birth, race, ethnicity.",
    ),
    "observation_period": (
        "Observation period",
        "The span of time each person's records cover; rates count only time observed.",
    ),
    "visit_occurrence": (
        "Visit occurrence",
        "Encounters with care: inpatient (9201), emergency (9203), ED to inpatient (262) "
        "and outpatient.",
    ),
    "visit_detail": (
        "Visit detail",
        "Parts of a visit, such as an ICU stay inside a hospital stay (ADR-011).",
    ),
    "condition_occurrence": (
        "Condition occurrence",
        "Diagnoses and problems recorded for a person.",
    ),
    "drug_exposure": ("Drug exposure", "Medications ordered or given."),
    "procedure_occurrence": ("Procedure occurrence", "Procedures performed."),
    "measurement": ("Measurement", "Lab results and vital signs, with value and unit."),
    "observation": ("Observation", "Clinical facts that are not measurements or conditions."),
    "death": ("Death", "Date of death, where known."),
    "condition_era": ("Condition era", "Continuous spans of a condition, built from its records."),
    "drug_era": ("Drug era", "Continuous spans of exposure to an ingredient."),
    "provider": ("Provider", "Clinicians, by specialty; no names."),
    "care_site": ("Care site", "Units and sites where care was given, per source."),
    "location": ("Location", "Generalised places: state and 3-digit ZIP only."),
}

CONCEPT_SETS = (
    Term(
        "inpatient_visit",
        "Inpatient visit",
        "Visits with concept 9201 (inpatient) or 262 (emergency room and inpatient): the stays "
        "that readmission and length of stay count.",
        "data_stewards",
        "concept_sets",
        ("cdm.visit_occurrence", "marts.readmissions_30d", "marts.length_of_stay"),
        ("Hospital stay", "Admission"),
    ),
    Term(
        "emergency_visit",
        "Emergency visit",
        "Visits with concept 9203 (emergency room) or 262 (emergency room and inpatient).",
        "data_stewards",
        "concept_sets",
        ("cdm.visit_occurrence", "marts.ed_trends", "marts.ed_top_conditions"),
        ("ED visit", "ER visit"),
    ),
    Term(
        "icu_stay",
        "ICU stay",
        "Visit details with concept 32037 (intensive care), within an inpatient visit.",
        "data_stewards",
        "concept_sets",
        ("cdm.visit_detail", "marts.length_of_stay"),
    ),
    Term(
        "hba1c_test",
        "HbA1c test",
        "Haemoglobin A1c results in percent: LOINC 4548-4 and 17856-6.",
        "data_stewards",
        "concept_sets",
        ("cdm.measurement", "marts.diabetes_hba1c"),
        ("Glycated haemoglobin", "A1c"),
    ),
)

MEASURES = (
    Term(
        "readmission_30d",
        "30-day readmission",
        "Every inpatient stay is an index stay. A readmission is the person's next inpatient "
        "stay starting after the discharge and within 30 days; a stay starting before the "
        "discharge is a transfer or overlap. A rate counts only index stays the person is "
        "observed for 30 days after.",
        "clinical_analytics",
        "measures",
        ("marts.readmissions_30d", "marts.researcher_readmissions_by_year"),
        ("Readmission rate",),
        (ADR_013,),
    ),
    Term(
        "unplanned_readmission",
        "Unplanned readmission",
        "A 30-day readmission that came through the emergency department, or followed an ED "
        "visit in the day before.",
        "clinical_analytics",
        "measures",
        ("marts.readmissions_30d",),
        (),
        (ADR_013,),
    ),
    Term(
        "length_of_stay",
        "Length of stay",
        "Days from admission to discharge of inpatient stays, with MIMIC's ICU stays apart, by "
        "unit and condition group (the first by priority among the stay's conditions, else "
        "other): count, mean, median and 90th percentile.",
        "clinical_analytics",
        "measures",
        ("marts.length_of_stay", "marts.researcher_length_of_stay"),
        ("LOS",),
        (ADR_013,),
    ),
    Term(
        "diabetes_cohort",
        "Diabetes cohort",
        "Persons with a condition in the diabetes group.",
        "clinical_analytics",
        "measures",
        ("marts.diabetes_hba1c", "marts.researcher_diabetes_hba1c"),
        (),
        (ADR_013,),
    ),
    Term(
        "hba1c_control",
        "HbA1c control",
        "A person in the diabetes cohort is in control when their last HbA1c is below 7.0 % "
        "(dbt var hba1c_control_below). A person never tested is neither in nor out of "
        "control.",
        "clinical_analytics",
        "measures",
        ("marts.diabetes_hba1c", "marts.researcher_diabetes_hba1c"),
        ("Glycaemic control",),
        (ADR_013,),
    ),
    Term(
        "ed_arrivals",
        "ED arrivals",
        "Emergency visits by day and hour of arrival, and the conditions recorded at them, ranked.",
        "clinical_analytics",
        "measures",
        ("marts.ed_trends", "marts.ed_top_conditions", "marts.researcher_ed_visits_by_hour"),
        ("ED trends",),
        (ADR_013,),
    ),
    Term(
        "small_cell_suppression",
        "Small-cell suppression",
        "In a researcher view, a count from 1 to 10 is shown as NULL, and so is any rate or "
        "statistic built from one (dbt var small_cell_below, FR-AN5; tested by DQ-15).",
        "data_stewards",
        "measures",
        (
            "marts.researcher_readmissions_by_year",
            "marts.researcher_length_of_stay",
            "marts.researcher_diabetes_hba1c",
            "marts.researcher_ed_visits_by_hour",
        ),
        ("Small cell rule",),
        (ADR_013,),
    ),
)


def condition_groups(seed: Path = SEED) -> list[Term]:
    """One term per condition group in the dbt seed."""
    groups: dict[str, dict[str, Any]] = defaultdict(lambda: {"ancestors": set(), "codes": []})
    with seed.open(newline="") as handle:
        for row in csv.DictReader(handle):
            group = groups[row["condition_group"]]
            group["priority"] = int(row["priority"])
            group["ancestors"].add(row["ancestor_concept_id"])
            group["codes"].append(row["snomed_code"])
    return [
        Term(
            f"condition_group_{name}",
            f"Condition group: {name.replace('_', ' ')}",
            f"Conditions whose standard concept descends from OMOP concept "
            f"{', '.join(sorted(g['ancestors']))}, or, while unmapped, whose source code is one "
            f"of SNOMED {', '.join(g['codes'])}. Priority {g['priority']}: a stay with several "
            "conditions takes the group of highest priority (seed condition_groups).",
            "data_stewards",
            "concept_sets",
            ("omop_stage.condition_group_events", "marts.length_of_stay"),
            (),
            (ADR_013,),
        )
        for name, g in sorted(groups.items(), key=lambda item: item[1]["priority"])
    ]


def terms() -> list[Term]:
    omop = [
        Term(table, display, description, "data_engineering", "omop_cdm", (f"cdm.{table}",))
        for table, (display, description) in OMOP_TABLES.items()
    ]
    return [*BRANCHES, *omop, *CONCEPT_SETS, *condition_groups(), *MEASURES]


def _put(catalog: httpx.Client, path: str, body: dict[str, Any]) -> dict[str, Any]:
    response = catalog.put(path, json=body)
    response.raise_for_status()
    result: dict[str, Any] = response.json()
    return result


def _team_ref(teams: dict[str, str], name: str) -> list[dict[str, str]]:
    return [{"id": teams[name], "type": "team"}]


def tag_table(catalog: httpx.Client, table: str, term_fqn: str) -> bool:
    """Attach a glossary term to a table; False when it already was."""
    response = catalog.get(
        f"/api/v1/tables/name/{SERVICE}.{DATABASE}.{table}", params={"fields": "tags"}
    )
    if response.status_code == 404:
        raise LookupError(f"table {table} is not in the catalog: run make catalog-sync")
    response.raise_for_status()
    entity = response.json()
    existing = entity.get("tags")
    if any(tag["tagFQN"] == term_fqn for tag in existing or []):
        return False
    label = {"tagFQN": term_fqn, "source": "Glossary", "labelType": "Manual", "state": "Confirmed"}
    op = (
        {"op": "add", "path": "/tags/-", "value": label}
        if existing is not None
        else {"op": "add", "path": "/tags", "value": [label]}
    )
    response = catalog.patch(
        f"/api/v1/tables/{entity['id']}",
        content=json.dumps([op]),
        headers={"Content-Type": "application/json-patch+json"},
    )
    response.raise_for_status()
    return True


def sync(catalog: httpx.Client) -> dict[str, int]:
    teams = {
        name: _put(
            catalog,
            "/api/v1/teams",
            {"name": name, "displayName": display, "description": about, "teamType": "Group"},
        )["id"]
        for name, (display, about) in TEAMS.items()
    }
    _put(
        catalog,
        "/api/v1/glossaries",
        {
            "name": GLOSSARY,
            "displayName": "Clinical data glossary",
            "description": "What the platform's clinical data means: the OMOP tables, the concept "
            "sets and the measures, with who answers for each (GOV-9).",
            "owners": _team_ref(teams, "data_stewards"),
        },
    )
    fqns: dict[str, str] = {}
    tagged = 0
    all_terms = terms()
    for term in all_terms:
        body: dict[str, Any] = {
            "glossary": GLOSSARY,
            "name": term.name,
            "displayName": term.display,
            "description": term.description,
            "owners": _team_ref(teams, term.owner),
        }
        if term.parent:
            body["parent"] = fqns[term.parent]
        if term.synonyms:
            body["synonyms"] = list(term.synonyms)
        if term.references:
            body["references"] = list(term.references)
        fqns[term.name] = str(_put(catalog, "/api/v1/glossaryTerms", body)["fullyQualifiedName"])
        for table in term.assets:
            tagged += tag_table(catalog, table, fqns[term.name])
    return {
        "teams": len(teams),
        "terms": len(all_terms),
        "table_links": sum(len(t.assets) for t in all_terms),
        "table_links_added": tagged,
    }


def main() -> int:
    with httpx.Client(base_url=provision.catalog_url(), timeout=60) as catalog:
        provision.log_in(catalog, secret("OPENMETADATA_ADMIN_PASSWORD"))
        result = sync(catalog)
    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
