# ADR-015: Row-level security by source, and masking views for the de-identified person

- Status: Accepted
- Date: 2026-12-13
- Relates to: GOV-2, GOV-3, ADR-002

## Context

GOV-2 asks for row-level security by care site on the deid zone and the CDM, "where
configured", for multi-provider separation. GOV-3 asks that sensitive columns return NULL or
a masked value unless the role is steward.

In this platform each source is one provider: Hospital A and MIMIC each map to their care
sites in the CDM, and every deid table but the person carries its source. Care site ids are
renumbered on every CDM build, so a rule keyed on them would not survive a rebuild.

## Decision

- **Configuration**: `ops.row_access(role_name, source)` lists the roles that are restricted
  and the sources each may see. A role not listed, and not a member of a listed role, is not
  restricted. `ops.visible_sources(role)` returns the sources, or NULL when unrestricted; the
  policies call it in a subquery, so it runs once per query, not once per row.
- **Policies** (`source_rows`, SELECT): deid tables by their `source`, the deid person by
  the sources it has records in; CDM care sites by source, visits and visit details by care
  site, clinical records by visit, person-level tables by persons with a visible visit. A
  record with no visit is hidden from a restricted role: deny when the provider is unknown.
- **Example role**: `analyst_hospital_a`, an analyst restricted to Hospital A.
- **Masking**: the analyst no longer reads `deid.person` and `deid.document_reference`
  directly but through `deid.person_masked` (ZIP prefix withheld, birth date to the year,
  death date to the month) and `deid.document_reference_masked` (scrubbed note text
  withheld). The steward sees the same views unmasked. The views apply the row policy
  themselves, because a view reads its tables as its owner, whom policies do not restrict.

## Consequences

- The engineer owns the tables and is not subject to the policies, so dbt, DQD and Achilles
  read everything; so does the admin login. A restricted login must be a separate role.
- The marts aggregate across sources and are not row-restricted; a restricted analyst should
  be given marts filtered to its care sites if that is ever needed.
- The analyst and the steward enter the ops schema only to call `ops.visible_sources`; the
  permission matrix asserts they can read no ops table.
