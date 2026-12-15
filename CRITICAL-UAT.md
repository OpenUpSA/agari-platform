# AGARI Critical UAT — backend run

This maps the **15 Critical records** of the *AGARI Critical User Acceptance
Testing Guide* to the automated tests that cover them, so a client sign-off
run can be executed and recorded on demand. It is the companion to the
frontend `website/tests/uat/CRITICAL-UAT.md` (Playwright) in `agari-frontend`.

Each Critical record is checked from two sides:

- **Backend (this repo)** — `pytest -m critical`: the API/permission/validation
  guarantees, run against the normal unit stack (SQLite, mocked search/store).
- **Frontend (agari-frontend)** — `yarn test:uat:critical`: the same records
  walked through the UI against a live stack.

These are also the records the test lead works through **manually** (the Guide's
Record / Evidence rows), so the IDs below line up one-to-one with that document.

## Run just the Critical backend checks

```bash
source .venv/bin/activate
pytest -m critical
```

93 node-ids (78 test functions, some parametrised). No cluster required — the
`critical` selection runs entirely in the unit suite. For evidence capture:

```bash
pytest -m critical -v --junitxml=critical-backend.xml
```

The marker is registered in `pyproject.toml` (`[tool.pytest.ini_options]
markers`), so `--strict-markers` accepts it and a typo is rejected.

## Dependencies and prerequisites

- **No inter-test ordering.** Every marked test is independent and self-seeds
  through fixtures (`conftest.py`); they pass in any order and in isolation.
- **No live services.** Tests that exercise search or object storage use the
  mocked `search` / `object_store` / `writes` fixtures in unit mode. The *real*
  Elasticsearch/MinIO/worker versions live under `tests/integration/` and are
  **not** part of `-m critical` (they need the integration harness).
- The backend has no notion of the Guide's persona accounts (TE-OWNER …); it
  builds roles per-test with `user_factory` / role fixtures. The persona
  accounts matter only for the **frontend** and **manual** runs — see the
  frontend doc and the Guide's "Accounts to prepare".

## Record → backend tests

Priority of all rows below: **Critical**. Files are under `tests/`.

### AUTH — Authentication and onboarding

| Record | What it proves | Backend tests |
|---|---|---|
| **AUTH-01** Returning user sign-in | A mailed magic link signs the right account in, once; unknown and disabled addresses get nothing; one inbox can't be flooded. | `test_sign_in_links.py::{test_the_login_screen_gets_a_link_by_email_only, test_the_mailed_link_signs_its_owner_in, test_the_link_ignores_a_caller_supplied_redirect, test_an_unknown_address_gets_no_account_and_no_mail, test_a_disabled_account_gets_no_link, test_one_inbox_cannot_be_flooded}`, `test_sign_in_link_command.py::{test_app_links_work_for_any_active_account, test_the_link_works_once}` |
| **AUTH-02** First invitation and account setup | An invitation can be issued, accepted and revoked; accepting keeps existing roles and retires the invitee's other links. | `test_invite_edges.py::{test_organisation_invites_are_listed_and_revoked, test_accepting_a_project_invite_keeps_an_existing_organisation_role, test_accepting_an_ownership_transfer_keeps_the_old_owner_as_admin, test_accepting_revokes_the_invitees_other_links}` |

### RBAC — Roles and sharing controls

| Record | What it proves | Backend tests |
|---|---|---|
| **RBAC-01** Contributor boundaries | A contributor sees only their own drafts and every published sample, can publish/unpublish their own, and can't touch a colleague's draft — in the API and the search index. | `test_submissions_rbac.py::{test_a_contributor_sees_only_their_own_drafts, test_a_contributor_cannot_touch_someone_elses_draft, test_a_contributor_can_unpublish_their_submission, test_a_contributor_cannot_unpublish_a_colleagues_submission, test_a_contributor_can_delete_their_own_draft, test_a_contributor_cannot_delete_a_colleagues_draft}`, `test_search_access.py::test_a_contributor_searches_their_own_drafts_only` |
| **RBAC-02** Viewer confidentiality | A viewer reads published data only: no drafts in the API or index, no unpublish/delete, published isolates only. | `test_submissions_rbac.py::{test_a_viewer_sees_no_drafts, test_a_viewer_sees_published_submissions, test_a_viewer_cannot_unpublish, test_a_viewer_cannot_delete_a_draft}`, `test_search_access.py::test_a_viewer_gets_no_draft_clause`, `test_submission_services.py::test_readers_who_cannot_edit_see_published_isolates_only` |
| **RBAC-04** Organisation-level roles | Org roles grant the right powers, only inside their own org, and soft-deleted membership grants nothing; org managers/contributors see the correct submissions. | `test_rbac.py::{test_org_role_grants, test_org_role_only_counts_inside_its_own_organisation, test_soft_deleted_org_membership_grants_nothing, test_project_membership_grants}`, `test_submissions_rbac.py::{test_an_org_manager_sees_drafts_of_an_org_project, test_an_org_contributor_lists_their_own_submissions}` |
| **RBAC-05** No project access & disabled account | A role-less active user sees public only (app + API); a disabled account can't sign in, refresh or hold a password. | `test_rbac.py::{test_any_authenticated_user_can_view_public_project_submissions, test_private_project_hides_submissions_from_strangers, test_roles_for_is_empty_for_a_stranger, test_accessible_project_ids_is_empty_for_a_stranger}`, `test_account_edges.py::{test_a_disabled_account_cannot_refresh_over_oidc, test_the_legacy_refresh_refuses_a_disabled_account, test_no_password_can_be_set_or_used}`, `test_sign_in_links.py::test_a_disabled_account_gets_no_link` |
| **RBAC-06** Private / semi-private / public sharing | Private data stays with members, semi-private is members-only but counts in aggregates for everyone, public is readable by any signed-in user — enforced on download and in search. | `test_data_access.py::{test_a_stranger_cannot_download_a_private_projects_isolates, test_a_partial_member_cannot_download_another_private_project, test_a_member_downloads_their_projects_isolates, test_anyone_signed_in_downloads_a_public_projects_isolates, test_a_mixed_request_returns_only_what_the_caller_may_read}`, `test_submissions_rbac.py::{test_a_semi_private_project_hides_submissions_from_strangers, test_members_use_a_semi_private_project_exactly_like_a_private_one, test_a_semi_private_project_is_for_members_only}`, `test_search_access.py::{test_a_strangers_search_excludes_private_projects, test_semi_private_records_stay_with_members_but_count_for_everyone, test_a_project_member_searches_their_private_project, test_an_org_manager_searches_the_projects_of_their_org}` |
| **RBAC-07** Access revoked mid-session | Removing a role (soft-delete) or disabling an account ends access on the next protected action. | `test_rbac.py::{test_soft_deleted_project_membership_grants_nothing, test_soft_deleted_org_membership_grants_nothing}`, `test_data_access.py::{test_a_removed_member_loses_the_organisations_private_projects, test_a_partial_member_sees_only_the_projects_they_were_invited_to}`, `test_account_edges.py::test_a_disabled_account_cannot_refresh_over_oidc` |

### SUBM — Submissions and uploads

| Record | What it proves | Backend tests |
|---|---|---|
| **SUBM-01** Submission entry & role control | Contributors/admins can start a submission; viewers and anonymous callers get no upload path. | `test_submission_services.py::test_anonymous_callers_see_no_drafts_and_may_not_upload`, `test_submissions_workflow.py::{test_a_stranger_cannot_open_a_submission, test_anonymous_callers_are_rejected}`, `test_submissions_rbac.py::test_a_viewer_sees_no_drafts` |
| **SUBM-02** Draft with one FASTA | A draft is created from a TSV + FASTA, validated and the sequence job runs end-to-end; a name is required. | `test_submissions_workflow.py::{test_create_submission, test_create_submission_requires_a_name, test_upload_tsv_and_fasta, test_validate_and_worker_run_end_to_end}` |
| **SUBM-03** Draft with multiple FASTA files | Multiple sequence files bind to their isolates and validate end-to-end. | `test_submissions_workflow.py::{test_upload_tsv_and_fasta, test_validate_and_worker_run_end_to_end}` |
| **SUBM-05** Server-side validation errors | A bad TSV becomes a *draft*, not a published submission; duplicate ID, blank field and bad header are recorded and surfaced as JSON; viewers can't read status. | `test_submissions_workflow.py::{test_validate_records_schema_errors_instead_of_failing, test_validate_flags_a_duplicate_isolate_id_within_the_tsv, test_validate_reports_a_missing_fasta_header, test_validation_status_surfaces_stored_errors_as_json, test_validation_status_is_denied_for_viewers}`, `test_submission_services.py::test_parse_tsv_reports_a_pathogen_without_a_schema` |
| **SUBM-07** Publish eligible samples | Publish is refused for unvalidated/failed drafts; a Project Admin can publish a contributor's valid draft; non-members then see only the published isolates. | `test_submissions_workflow.py::{test_publish_refuses_an_unvalidated_submission, test_publish_is_refused_when_one_isolate_failed}`, `test_submissions_rbac.py::{test_a_project_admin_sees_and_publishes_any_draft, test_a_contributor_can_unpublish_their_submission}`, `test_data_access.py::test_a_non_member_sees_only_the_published_isolates_of_a_published_submission` |

### DATA — Isolate retrieval and downloads

| Record | What it proves | Backend tests |
|---|---|---|
| **DATA-03** Select & download samples | Download returns only selected, authorised, **published** rows; it needs IDs, needs auth, and reads the search index. | `test_submissions_workflow.py::{test_download_isolates_only_returns_published_rows, test_download_isolates_requires_ids, test_download_isolates_requires_authentication, test_download_query_uses_the_search_index}`, `test_data_access.py::{test_a_member_downloads_their_projects_isolates, test_a_mixed_request_returns_only_what_the_caller_may_read}` |

### DASH — Pathogen dashboard

| Record | What it proves | Backend tests |
|---|---|---|
| **DASH-02** Map aggregation & interaction | The dashboard is fed by aggregate, access-filtered search — no individual record reaches an outsider, though semi-private records still count. | `test_search_access.py::{test_semi_private_records_stay_with_members_but_count_for_everyone, test_a_strangers_search_excludes_private_projects}`, `test_data_access.py::test_search_admits_only_published_documents_to_outsiders` |

## Notes for the recorded run

- A test appears under more than one record where one guarantee serves both
  (e.g. semi-private search covers RBAC-06 and DASH-02). That is intentional —
  the Guide's records overlap, and the mapping shows every record fully covered.
- Map interaction, timeframe controls and the visual dashboard themselves are
  **frontend** concerns (DASH-02 in Playwright). The backend's job for DASH-02
  is the aggregation/access boundary, which is what the tests above assert.
- To keep this map honest when tests move, the function names are the contract.
  If `pytest -m critical` collects fewer than the 15 records' worth of tests,
  a marked test was renamed or deleted — re-check against this file.
