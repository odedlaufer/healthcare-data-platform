SHELL := /bin/bash
.DEFAULT_GOAL := help

PACKAGES := sources ingest mpi deid adt metabase audit catalog portal hdp_env
COMPOSE := docker compose --profile core --profile airflow --profile fhir --profile adt --profile metabase --profile openmetadata
VOCAB_DIR ?= data/vocab/v5.0_2026-12-09
# Laptop scale (ADR-007); the PRD full scale is SYNTHEA_POPULATION=10000.
SYNTHEA_POPULATION ?= 2000
SYNTHEA_SEED ?= 20261101
# Records are simulated up to this date (-r and -e), so output never depends on the run date.
SYNTHEA_REFERENCE_DATE ?= 20261101
FHIR_LOAD_LIMIT ?=
FHIR_LOAD_WORKERS ?= 4
# Synthea output set: data/synthea/<set> (hospital_a, or clinic_b_unique for Clinic B).
SYNTHEA_SET ?= hospital_a
SYNTHEA_DIR := data/synthea/$(SYNTHEA_SET)
export SYNTHEA_SET
CLINIC_B_SAMPLE_RATE ?= 0.15
CLINIC_B_NOISE ?= medium
CLINIC_B_SEED ?= 20261103
CLINIC_B_UNIQUE_SEED ?= 20261102
# Matching quality across noise levels and seeds (FR-MPI6): the defaults run last, so the
# warehouse ends on them.
MPI_SWEEP_SEEDS ?= 20261104 $(CLINIC_B_SEED)
MPI_SWEEP_LEVELS ?= low high $(CLINIC_B_NOISE)
PHI_SAMPLE_RATE ?= 0.02
PHI_SEED ?= 20261104
MIMIC_RELEASE ?= 2.1.0
FHIR_EXPORT_SINCE ?=
FHIR_FLATTEN_RUN ?=
FHIR_VALIDATE_RATE ?= 0.05
FHIR_VALIDATE_RUN ?=
ADT_DAYS ?= 365
ADT_SEED ?= 20261213
# Simulated seconds per real second: a simulated day every 10 s.
ADT_SPEED ?= 8640
ADT_REPLAY_LIMIT ?=
# make demo: a small platform from empty, as in CI (PRD 8.4), with 90 days of ADT at a
# simulated day every 2 s.
DEMO_POPULATION ?= 200
DEMO_ADT_DAYS ?= 90
DEMO_ADT_SPEED ?= 43200
# SHA-256 of the release's SHA256SUMS.txt, pinned when the release was adopted.
MIMIC_SUMS_SHA256 ?= 582688e274af7523f4db1cdebcd88395628a0256084bc0cc20b14884a418b69c
# As many unique patients as Clinic B samples from Hospital A (ADR-007), rounded up.
CLINIC_B_UNIQUE_POPULATION ?= $(shell awk 'BEGIN { n = $(SYNTHEA_POPULATION) * $(CLINIC_B_SAMPLE_RATE); printf "%d", (n == int(n)) ? n : int(n) + 1 }')
AIRFLOW_SERVICES := airflow-apiserver airflow-scheduler airflow-dag-processor airflow-triggerer ohdsi-jobs
export HOST_UID ?= $(shell id -u)
export AIRFLOW_UID ?= $(HOST_UID)

.PHONY: help install secrets up airflow-up airflow-requirements fhir-up synthea fhir-load fhir-reset hospital-a clinic-b plant-phi mimic fhir-export fhir-flatten fhir-validate mimic-validate mimic-flatten clinic-b-land clinic-b-load mpi-standardise mpi-match mpi-score mpi-sweep deid-build deid-notes deid-scan cdm-build cdm-gate vocab-refresh vocab-rollback ohdsi-image cdm-dqd cdm-achilles adt-generate adt-up adt-replay adt-reset adt-score metabase-up catalog-up catalog-sync chaos audit-load demo portal down migrate psql vocab lint format typecheck typecheck-ty test test-integration test-golden test-airflow test-fhir test-adt test-metabase test-catalog check

help: ## Show available targets
	@grep -E '^[a-zA-Z_-]+:.*?## ' $(MAKEFILE_LIST) | awk 'BEGIN {FS = ":.*?## "}; {printf "  \033[36m%-18s\033[0m %s\n", $$1, $$2}'

install: ## Install locked dependencies and git hooks
	uv sync --locked
	GIT_CONFIG_GLOBAL=/dev/null uv run prek install

secrets: ## Create missing secrets in .env (mode 600, never committed)
	@sh governance/create_secrets.sh

up: secrets ## Start the core stack, create buckets and apply migrations
	$(COMPOSE) up -d --build --wait postgres seaweedfs
	$(COMPOSE) exec -T seaweedfs sh /opt/hdp/create_buckets.sh
	$(COMPOSE) run --rm migrate up
	$(COMPOSE) run --rm airflow-db-init

airflow-up: up ## Start Airflow on top of the core stack, with the OHDSI job service (ADR-012)
	mkdir -p data/ohdsi
	$(COMPOSE) build airflow-init ohdsi-jobs
	$(COMPOSE) run --rm airflow-init
	$(COMPOSE) up -d --wait $(AIRFLOW_SERVICES)

airflow-requirements: ## Export the platform's locked runtime dependencies for the Airflow image
	uv export --frozen --no-dev --no-emit-project --no-header --quiet -o airflow/requirements.txt

fhir-up: secrets ## Start the HAPI FHIR source system (Hospital A EHR)
	$(COMPOSE) up -d --build --wait hapi-db hapi

synthea: ## Generate Synthea patients (SYNTHEA_SET, SYNTHEA_POPULATION, SYNTHEA_SEED, SYNTHEA_REFERENCE_DATE)
	rm -rf $(SYNTHEA_DIR) && mkdir -p $(SYNTHEA_DIR)
	$(COMPOSE) run --rm --build synthea -c /config/hospital_a.properties -p $(SYNTHEA_POPULATION) -s $(SYNTHEA_SEED) -cs $(SYNTHEA_SEED) -r $(SYNTHEA_REFERENCE_DATE) -e $(SYNTHEA_REFERENCE_DATE) Massachusetts
	cd $(SYNTHEA_DIR)/fhir && mv hospitalInformation*.json hospitalInformation.json && mv practitionerInformation*.json practitionerInformation.json

fhir-load: ## Load Synthea bundles into HAPI (FHIR_LOAD_LIMIT=N loads a sample)
	uv run python -m sources.fhir_load data/synthea/hospital_a/fhir $(if $(FHIR_LOAD_LIMIT),--limit $(FHIR_LOAD_LIMIT)) --workers $(FHIR_LOAD_WORKERS)

fhir-reset: ## Delete the HAPI database (Hospital A source data) for a clean rebuild
	$(COMPOSE) rm -sf hapi hapi-db
	docker volume rm -f $${COMPOSE_PROJECT_NAME:-hdp}_hapi-pgdata

hospital-a: synthea fhir-up ## Generate Hospital A, load it into HAPI, then delete the regenerable JSON
	$(MAKE) fhir-load
	$(MAKE) plant-phi
	rm -rf data/synthea/hospital_a

clinic-b: up fhir-up ## Generate Clinic B from Hospital A in HAPI and load its ground truth (FR-SRC3)
	$(MAKE) synthea SYNTHEA_SET=clinic_b_unique SYNTHEA_POPULATION=$(CLINIC_B_UNIQUE_POPULATION) SYNTHEA_SEED=$(CLINIC_B_UNIQUE_SEED)
	uv run python -m sources.clinic_b --unique-dir data/synthea/clinic_b_unique/fhir --out data/clinic_b --sample-rate $(CLINIC_B_SAMPLE_RATE) --noise-level $(CLINIC_B_NOISE) --seed $(CLINIC_B_SEED) --as-of $(SYNTHEA_REFERENCE_DATE)
	rm -rf data/synthea/clinic_b_unique
	uv run python -m sources.clinic_b.load_truth data/clinic_b/truth_patient_links.csv

plant-phi: up fhir-up ## Plant PHI into a sample of Hospital A notes in HAPI and load the truth (FR-SRC4)
	uv run python -m sources.phi --out data/phi/truth_injected_phi.csv --sample-rate $(PHI_SAMPLE_RATE) --seed $(PHI_SEED) --as-of $(SYNTHEA_REFERENCE_DATE)
	uv run python -m sources.phi.load_truth data/phi/truth_injected_phi.csv

mimic: up ## Download the MIMIC-IV demo on FHIR into the landing zone, checksum-verified (FR-SRC5)
	uv run python -m sources.mimic --release $(MIMIC_RELEASE) --sums-sha256 $(MIMIC_SUMS_SHA256)

fhir-export: up fhir-up ## Export Hospital A from HAPI into the landing zone (FHIR_EXPORT_SINCE=instant for incremental)
	uv run python -m ingest.bulk_export --source hospital_a $(if $(FHIR_EXPORT_SINCE),--since $(FHIR_EXPORT_SINCE))

fhir-flatten: up ## Flatten the latest landed Hospital A export into raw_phi (FHIR_FLATTEN_RUN=run id)
	uv run python -m ingest.raw_load --source hospital_a $(if $(FHIR_FLATTEN_RUN),--run $(FHIR_FLATTEN_RUN))

fhir-validate: up fhir-up ## Validate a sample of the latest landed Hospital A export with HAPI (FHIR_VALIDATE_RATE, FHIR_VALIDATE_RUN)
	uv run python -m ingest.validate --source hospital_a --rate $(FHIR_VALIDATE_RATE) $(if $(FHIR_VALIDATE_RUN),--run $(FHIR_VALIDATE_RUN))

mimic-validate: up fhir-up ## Validate a sample of the landed MIMIC-IV demo against base FHIR R4 (FHIR_VALIDATE_RATE)
	uv run python -m ingest.validate --source mimic --run $(MIMIC_RELEASE) --rate $(FHIR_VALIDATE_RATE)

mimic-flatten: up ## Flatten the landed MIMIC-IV demo into raw_phi (MIMIC_RELEASE)
	uv run python -m ingest.raw_load --source mimic --run $(MIMIC_RELEASE)

clinic-b-land: up ## Land Clinic B's local extract as a nightly drop in the landing zone (FR-ING6)
	uv run python -m ingest.clinic_b land data/clinic_b/patients.csv

clinic-b-load: up ## Validate the newest Clinic B drop and load it into raw_phi (FR-ING6)
	uv run python -m ingest.clinic_b load

mpi-standardise: up ## Standardise Hospital A and Clinic B person records for matching (FR-MPI1)
	uv run python -m mpi.standardise

mpi-match: up ## Link Hospital A and Clinic B into golden persons with Splink (FR-MPI2 to MPI5)
	uv run python -m mpi.match

mpi-score: up ## Score the current match against the ground truth into ops; fails below DQ-07 (FR-MPI6)
	uv run python -m mpi.score --noise-level $(CLINIC_B_NOISE) --seed $(CLINIC_B_SEED) --gate

mpi-sweep: up fhir-up ## Regenerate Clinic B per noise level and seed, then match and score each (FR-MPI6)
	for seed in $(MPI_SWEEP_SEEDS); do for level in $(MPI_SWEEP_LEVELS); do \
	  $(MAKE) --no-print-directory clinic-b clinic-b-land clinic-b-load mpi-standardise mpi-match CLINIC_B_NOISE=$$level CLINIC_B_SEED=$$seed \
	  && uv run python -m mpi.score --noise-level $$level --seed $$seed || exit 1; \
	done; done
	uv run python -m mpi.score --report

deid-build: up ## Build the de-identified zone: pseudonyms, shifted dates, generalised demographics (FR-DE1 to DE3)
	uv run python -m deid.build

deid-notes: up ## Scrub clinical notes into deid with Presidio, after deid-build (FR-DE4; DEID_NOTES_LIMIT=N to time N notes)
	uv run python -m deid.notes $(if $(DEID_NOTES_LIMIT),--limit $(DEID_NOTES_LIMIT)) $(if $(DEID_NOTES_WORKERS),--workers $(DEID_NOTES_WORKERS))

deid-scan: up ## PHI leak scan of deid, cdm and marts, with the planted PHI scored; fails on any finding (FR-DE5, DQ-08)
	uv run python -m deid.scan --gate

cdm-build: up ## dbt build: the OMOP CDM from the de-identified zone, with its tests (FR-CDM2, DQ-10)
	uv run python -m hdp_env.dbt_runner build --full-refresh --exclude tag:dq11

cdm-gate: up ## Publish gate: vocabulary mapping >= 98% per source and OMOP table (DQ-11), after cdm-build
	uv run python -m hdp_env.dbt_runner test --select tag:dq11 --target-path target/dq11

ohdsi-image: ## Build the pinned R image for DQD and Achilles (ADR-003; 10 to 30 min the first time)
	$(COMPOSE) --profile ohdsi build ohdsi

cdm-dqd: up ## OHDSI Data Quality Dashboard on the CDM into results and data/ohdsi/dqd (FR-CDM7), after cdm-build
	mkdir -p data/ohdsi
	$(COMPOSE) --profile ohdsi run --rm ohdsi dqd
	uv run python -m ohdsi.dqd_gate data/ohdsi/dqd/dqd_results.json

cdm-achilles: up ## Achilles characterisation of the CDM into results and data/ohdsi/achilles (FR-CDM8, OBS-3)
	mkdir -p data/ohdsi
	$(COMPOSE) --profile ohdsi run --rm ohdsi achilles

adt-generate: up ## ADT feed from Hospital A's inpatient and emergency encounters, with its truth census (FR-ADT1)
	uv run python -m adt.generate --days $(ADT_DAYS) --seed $(ADT_SEED)

adt-up: up ## Start RabbitMQ, the MLLP listener and the census consumer (FR-ADT2 to ADT4, ADR-004)
	$(COMPOSE) build adt-listener
	$(COMPOSE) up -d --wait rabbitmq adt-listener census-consumer

adt-replay: ## Replay the ADT feed into the MLLP listener (ADT_SPEED simulated seconds per second; needs: make adt-up)
	uv run python -m adt.replay --speed $(ADT_SPEED) $(if $(ADT_REPLAY_LIMIT),--limit $(ADT_REPLAY_LIMIT))

adt-reset: ## Empty the live census and the ADT queues, for a fresh replay (needs: make adt-up)
	uv run python -m adt.reset

chaos: up ## Fault injection CH-1 to CH-5 into docs/fault-injection.md (CH="ch2 ch5" to run some; CH-1 needs fhir-up, CH-3 adt-up)
	uv run python -m chaos.run $(or $(CH),all)

audit-load: ## Load the Postgres audit log into audit.events and raise alerts now (GOV-5, GOV-6; daily in the audit_load DAG)
	uv run python -m audit.load

metabase-up: up ## Start Metabase and create its dashboards (FR-ADT5, FR-AN6); admin login admin@hdp.local, METABASE_ADMIN_PASSWORD in .env
	$(COMPOSE) run --rm metabase-db-init
	$(COMPOSE) up -d --wait metabase
	uv run python -m metabase.provision

catalog-up: up ## Start OpenMetadata, stopping HAPI FHIR and Metabase to make room (GOV-7, ADR-016); admin login admin@open-metadata.org, OPENMETADATA_ADMIN_PASSWORD in .env
	$(COMPOSE) stop hapi hapi-db metabase
	$(COMPOSE) run --rm openmetadata-db-init
	$(COMPOSE) up -d --wait openmetadata
	uv run python -m catalog.provision

catalog-sync: ## Catalogue the warehouse, dbt and the DAGs, with lineage from FHIR to the marts, PII/PHI tags, the glossary and quality results (GOV-7 to GOV-10; needs: make catalog-up, airflow-up, cdm-build)
	@test -f dbt/target/manifest.json || (echo "no dbt manifest: run make cdm-build first" && exit 1)
	$(COMPOSE) run --rm catalog-ingest postgres
	$(COMPOSE) run --rm catalog-ingest dbt
	uv run python -m catalog.lineage
	uv run python -m catalog.classify
	uv run python -m catalog.glossary
	uv run python -m catalog.quality

adt-score: ## Score the live census against the truth: DQ-13, DQ-14 and latency p95 < 5 s (after a replay)
	uv run python -m adt.score

down: ## Stop every service (data volumes are kept)
	$(COMPOSE) down

migrate: ## Apply pending migrations
	$(COMPOSE) run --rm migrate up

psql: ## Open psql as admin
	$(COMPOSE) exec postgres sh -c 'PGPASSWORD="$$(cat /run/secrets/postgres_password)" exec psql -U hdp_admin -d healthcare'

vocab: ## Load Athena vocabularies (VOCAB_DIR=data/vocab/<release>)
	uv run python -m ohdsi.vocab.load_vocab $(VOCAB_DIR)

vocab-refresh: up ## Test a new Athena release beside the live one, then switch (FR-AF3, CH-4; VOCAB_DIR=data/vocab/<release>; rebuild make ohdsi-image first)
	@set -e; run="manual-$$(date -u +%Y%m%dT%H%M%SZ)"; release="$(notdir $(VOCAB_DIR))"; \
	uv run python -m ohdsi.vocab.load_vocab $(VOCAB_DIR) --schema vocab_next; \
	uv run python -m ohdsi.vocab.refresh validate --run-id "$$run" --release "$$release"; \
	uv run python -m ohdsi.vocab.refresh prepare; \
	uv run python -m ohdsi.vocab.refresh test-build; \
	mkdir -p data/ohdsi; $(COMPOSE) --profile ohdsi run --rm ohdsi dqd_next; \
	uv run python -m ohdsi.vocab.refresh compare --run-id "$$run" --release "$$release"; \
	uv run python -m ohdsi.vocab.refresh switch --run-id "$$run" --release "$$release"; \
	uv run python -m hdp_env.dbt_runner build --full-refresh --exclude tag:dq11; \
	uv run python -m ohdsi.vocab.refresh cleanup

vocab-rollback: up ## Put back the release the last vocab-refresh replaced (vocab_prev), then rebuild the CDM
	uv run python -m ohdsi.vocab.refresh rollback --run-id "manual-rollback-$$(date -u +%Y%m%dT%H%M%SZ)"
	uv run python -m hdp_env.dbt_runner build --full-refresh --exclude tag:dq11

lint: ## Lint and check formatting (ruff)
	uv run ruff check .
	uv run ruff format --check .
	uv run python ohdsi/ddl/render_migration.py --check
	uv export --frozen --no-dev --no-emit-project --no-header --quiet | diff -q - airflow/requirements.txt \
		|| (echo "airflow/requirements.txt is out of date: run make airflow-requirements" && exit 1)

format: ## Auto-fix lint issues and format (ruff)
	uv run ruff check --fix .
	uv run ruff format .

typecheck: ## Type-check (mypy strict)
	uv run mypy $(PACKAGES) tests ohdsi chaos docsite

typecheck-ty: ## Type-check with ty (informational, alongside mypy until it matches strict mode)
	uv run ty check

test: ## Run unit tests with coverage (fails under 80%)
	uv run pytest -m "not integration and not airflow and not fhir and not golden and not adt and not metabase and not catalog and not pipeline" $(addprefix --cov=,$(PACKAGES)) --cov-report=term-missing --cov-fail-under=80

test-integration: ## Run integration tests (needs: make up)
	uv run pytest -m integration

test-golden: up ## Golden tests: hand-written FHIR through flatten, deid and dbt to known OMOP rows, in a scratch database (PRD 8.4)
	$(COMPOSE) exec -T postgres sh -c 'PGPASSWORD="$$(cat /run/secrets/postgres_password)" exec psql -q -U hdp_admin -d postgres -c "DROP DATABASE IF EXISTS healthcare_golden WITH (FORCE)" -c "CREATE DATABASE healthcare_golden"'
	$(COMPOSE) run --rm -e HDP_DB=healthcare_golden migrate up
	uv run pytest -m golden

test-airflow: ## Run Airflow tests (needs: make airflow-up)
	uv run pytest -m airflow

test-fhir: ## Run HAPI FHIR tests (needs: make fhir-up)
	uv run pytest -m fhir

test-adt: ## Run the live ADT intake tests (needs: make adt-up)
	uv run pytest -m adt

test-metabase: ## Run the live dashboard tests (needs: make metabase-up)
	uv run pytest -m metabase

test-catalog: ## Run the live catalog tests (needs: make catalog-up catalog-sync)
	uv run pytest -m catalog

ci-pipeline: ## CI only (PRD 8.4, pipeline.yml): 200 Synthea patients through ingest, MPI, de-id, dbt and the leak scan, then the accounting and leakage assertions
	@test "$$CI" = true || (echo "ci-pipeline loads 200 new patients into HAPI and the warehouse: CI only" && exit 1)
	$(MAKE) hospital-a SYNTHEA_POPULATION=200
	$(MAKE) clinic-b SYNTHEA_POPULATION=200
	$(MAKE) fhir-export fhir-flatten clinic-b-land clinic-b-load
	$(MAKE) mpi-standardise mpi-match mpi-score
	uv run python -m ohdsi.vocab.fixture tests/golden/vocabulary.json tests/pipeline/vocabulary.json
	$(MAKE) deid-build deid-notes
	uv run python -m deid.scan --gate --schemas deid
	$(MAKE) cdm-build deid-scan
	uv run pytest -m pipeline

dqd-report: ## Write the DQD sample report for the docs site (docs/dqd-report.md) from the last make cdm-dqd
	uv run python -m ohdsi.dqd_report

docs-site: ## Build the docs site into _site, as docs.yml publishes it (dbt docs too after: uv run python -m hdp_env.dbt_runner docs generate --static)
	uv run --with markdown python -m docsite.build _site

rotate-secret: ## SEC-1: replace one secret in .env with a new value (NAME=<variable>); then restart what uses it, see docs/runbook.md
	@test -n "$(NAME)" || (echo "usage: make rotate-secret NAME=<variable in .env>" && exit 1)
	@grep -q '^$(NAME)=' .env || (echo "$(NAME) is not in .env" && exit 1)
	@case "$(NAME)" in OPENMETADATA_JWT_*) echo "the token key pair is replaced as a pair: see docs/runbook.md" && exit 1;; esac
	@sed -i.bak '/^$(NAME)=/d' .env && rm -f .env.bak && chmod 600 .env
	@sh governance/create_secrets.sh

rotate-deid-key: ## SEC-1: new de-identification key, then rebuild everything keyed by it (CONFIRM=yes; every pseudonym and date shift changes, see docs/runbook.md)
	@test "$(CONFIRM)" = yes || (echo "every pseudonym, record key and date shift will change: run with CONFIRM=yes" && exit 1)
	$(MAKE) rotate-secret NAME=DEID_HMAC_KEY
	@if [ -n "$$($(COMPOSE) ps -q airflow-scheduler 2>/dev/null)" ]; then $(COMPOSE) up -d --force-recreate --wait $(AIRFLOW_SERVICES); fi
	$(MAKE) deid-build deid-notes deid-scan cdm-build cdm-gate

portal: ## Build the platform portal from the warehouse (data/portal/index.html) and open it: zones, gates, tools
	uv run python -m portal.build

demo: up fhir-up ## A 200-patient platform from empty: sources, ingest, matching, de-id, CDM, census replay, dashboards, then the portal (about 40 min)
	uv run python -m portal.demo check-empty
	$(MAKE) hospital-a SYNTHEA_POPULATION=$(DEMO_POPULATION)
	$(MAKE) clinic-b SYNTHEA_POPULATION=$(DEMO_POPULATION)
	$(MAKE) fhir-export fhir-flatten clinic-b-land clinic-b-load
	-$(MAKE) fhir-validate
	$(MAKE) mpi-standardise mpi-match mpi-score
	if uv run python -m portal.demo vocab-empty; then uv run python -m ohdsi.vocab.fixture tests/golden/vocabulary.json tests/pipeline/vocabulary.json; fi
	$(MAKE) deid-build deid-notes
	uv run python -m deid.scan --gate --schemas deid
	$(MAKE) cdm-build deid-scan
	$(MAKE) adt-generate ADT_DAYS=$(DEMO_ADT_DAYS)
	$(MAKE) adt-up
	$(MAKE) adt-replay ADT_SPEED=$(DEMO_ADT_SPEED)
	sleep 10
	-$(MAKE) adt-score
	$(MAKE) metabase-up
	$(MAKE) portal

check: lint typecheck test ## Run all checks (same as CI)
