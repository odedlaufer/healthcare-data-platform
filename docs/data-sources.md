# Data sources

All data in this project is synthetic or openly licensed. No real patient data is used beyond
the openly published, de-identified MIMIC-IV demo.

| Source | Role | Licence | Citation |
| --- | --- | --- | --- |
| Synthea v4.0.0 | Hospital A (FHIR R4 in HAPI) and Clinic B's unique patients | Apache 2.0 | Walonoski J, et al. Synthea: An approach, method, and software mechanism for generating synthetic patients and the synthetic electronic health care record. JAMIA. 2018;25(3):230-238. |
| MIMIC-IV Clinical Database Demo on FHIR, v2.1.0 | Third source: 100 de-identified ICU patients, FHIR NDJSON in the landing zone | Open Data Commons Open Database License v1.0 | Bennett A, Ulrich H, Wiedekopf J, Szul P, Grimes J, Johnson A. MIMIC-IV Clinical Database Demo on FHIR (version 2.1.0). PhysioNet. 2025. Also: Bennett AM, et al. MIMIC-IV on FHIR: converting a decade of in-patient data into an exchangeable, interoperable format. JAMIA. 2023;30(4):718-725. And the standard PhysioNet citation (Goldberger et al., Circulation 2000). |
| nicknames (carltonnorthern/nicknames), via PyPI | Given-name nickname list for patient matching (FR-MPI1), independent of the Clinic B generator's noise table | Apache 2.0 | Northern C, et al. github.com/carltonnorthern/nicknames |
| spaCy en_core_web_md 3.8.0, via Presidio | Named-entity model for scrubbing clinical notes (FR-DE4) | MIT | Honnibal M, Montani I, et al. spaCy: Industrial-strength Natural Language Processing in Python. Explosion. github.com/explosion/spacy-models |
| OHDSI MIMIC-IV mappings (`custom_mapping_csv`, commit d209ed3), vendored in `dbt/seeds/ohdsi_mimic` | MIMIC local codes (chart, lab, procedure, output, microbiology items, drug names) to standard concepts | Apache-2.0 | Kallfelz M, Tsvetkova A, et al. MIMIC-IV demo data in the OMOP Common Data Model (version 0.9). PhysioNet, 2021. github.com/OHDSI/MIMIC |
| OHDSI Athena vocabularies (free set only, ADR-005) | OMOP standard vocabularies | Per vocabulary, as listed in Athena | athena.ohdsi.org |

The MIMIC-IV demo is used only for pipeline development and evaluation. No attempt is made
to re-identify anyone in it.
