# Fault injection: CH-1 to CH-5

Each scenario injects one fault into the running platform and checks the outcome the
PRD expects (section 8.5). Run them with `make chaos` (one with `make chaos CH=ch3`);
this page is written from the last run of each. All data is synthetic.

| Scenario | Fault | Expected | Result | Run at (UTC) |
| --- | --- | --- | --- | --- |
| CH-1 | Bulk export interrupted | Export resumed or restarted; accounting still exact | PASS | 2026-12-14 09:40 |
| CH-2 | Plant a real-looking SSN in a note that the scrubber misses | Leak scan fails the run; nothing published | PASS | 2026-12-14 11:15 |
| CH-3 | Out-of-order and duplicate ADT messages | Census correct; duplicates ignored; out-of-order held then resolved | PASS | 2026-12-14 10:58 |
| CH-4 | New Athena vocabulary release | vocab_refresh DAG validates before switching; DQD compared old vs new | PASS | 2026-12-14 10:58 |
| CH-5 | Unauthorised raw_phi query by analyst role | Denied; audit event and alert raised | PASS | 2026-12-14 10:58 |

## CH-1: Bulk export interrupted

Expected: Export resumed or restarted; accounting still exact.

How:

- Started a full Bulk Data export of Hospital A from HAPI FHIR (one download worker) and killed it (SIGKILL) as soon as its first file landed in the landing zone.
- Checked that the partial run is not complete and that the loader still sees the last complete run, then exported again from the start and loaded that run.

Observed (PASS):

- Interrupted run 20261214T093726Z: killed mid-download, no _SUCCESS marker
- The loader's latest complete run stayed 20261208T085757Z (was 20261208T085757Z).
- Loading the interrupted run was refused: FileNotFoundError: run 20261214T093726Z of hospital_a has no _SUCCESS marker
- The restarted export, run 20261214T094031Z, completed and loaded (2038180 rows).
- Resource accounting of run 20261214T094031Z: 8 resource types, 2,038,180 lines exported, exported = raw + quarantined for 8 of 8.

## CH-2: Plant a real-looking SSN in a note that the scrubber misses

Expected: Leak scan fails the run; nothing published.

How:

- Inserted one note into deid.document_reference, as if the scrubber had missed it, holding a made-up, well-formed SSN.
- Ran the leak scan's gate over deid, as the mpi_deid_omop DAG does before it builds the CDM (task phi_scan_deid); removed the note and ran it again.

Observed (PASS):

- With the note: the gate exited 1; findings: deid.document_reference.note_text US_SSN (1)
- DQ-08 failed with the note; recorded in ops.phi_scan.
- In the DAG, phi_scan_deid runs before cdm_build, so a failing scan stops the run before the CDM, the gates, DQD and Achilles: nothing is published.
- Without the note: the gate exited 0 (DQ-08 passed).

## CH-3: Out-of-order and duplicate ADT messages

Expected: Census correct; duplicates ignored; out-of-order held then resolved.

How:

- Emptied the census and replayed the year's ADT feed (1,133 messages) with --disorder 20261214: 5% of messages swapped with the next one, 5% sent twice.
- Waited for the consumer to finish, then scored the census against the truth (adt.score: DQ-13, DQ-14, latency).

Observed (PASS):

- Injected: 49 swapped pairs, 47 duplicates; 1,180 messages received.
- Duplicates ignored: 47 repeated control ids received, each message applied once (1,133 distinct of 1,133).
- Out-of-order held then resolved: 0 messages were held and 0 went to review; nothing left held.
- Census against the truth: 0 mismatches over 366 instants; shared beds 0; latency p95 7.3 ms.

## CH-4: New Athena vocabulary release

Expected: vocab_refresh DAG validates before switching; DQD compared old vs new.

How:

- Ran the vocab_refresh DAG on an Athena release (make vocab-refresh, or the DAG with its release parameter); this reads what the run recorded in ops.vocab_refresh.

Observed (PASS):

- Run manual__2026-12-14T09:18:34.084809+00:00, release v5.0_2026-12-09: validated before anything was switched (no problems); 0 vocabularies changed version.
- DQD old 0.957 against new 0.9559 (DQ-12 on the new build: True); mapping rates compared per source and table.
- Switched in one transaction after the comparison passed; the previous release is kept in vocab_prev for make vocab-rollback.
- A release that fails validation or the comparison is never switched (unit tests in tests/ohdsi/test_vocab_refresh.py).

## CH-5: Unauthorised raw_phi query by analyst role

Expected: Denied; audit event and alert raised.

How:

- Created a throwaway login in the analyst role and ran `SELECT mrn FROM raw_phi.fhir_patient LIMIT 1` with it.
- Loaded the Postgres audit log (audit.load, as the daily audit_load DAG does) until the event and its alert appeared; acknowledged the alert, dropped the login.

Observed (PASS):

- The query was denied (permission denied, SQLSTATE 42501).
- Audit events for the login: 1; alerts: access_denied (denied).
- The alert shows on the Governance dashboard (audit.alerts_by_day) until acknowledged.
