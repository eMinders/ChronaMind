# PR #345 recovery audit closure

## Scope

This report closes the audit of PR #345 (`baad325d9987a64a28394577a5d500df33dc1c3e`) and the remediation commit `b1ff4c2e0251e529ba23b9c7a8bad4c40ab6aeaa`. W5 runtime implementation was not started or modified.

## Remote verification for `b1ff4c2`

GitHub Actions completed successfully for the exact commit `b1ff4c2e0251e529ba23b9c7a8bad4c40ab6aeaa` on `main`.

- Workflow run `46500989237` completed with conclusion `success` and contained `changes`, `static`, `verify`, `default-install`, `dual-profile`, and `deploy-smoke` jobs.
- Workflow run `46500989241` completed with conclusion `success` and contained `checks`, `workflows`, and `app-engine-boundary` jobs.
- Workflow run `46500989174` completed with conclusion `success` and contained `web`.
- The eight protected contexts all completed successfully. They were `changes`, `static`, `verify`, `default-install`, `checks`, `workflows`, `deploy-smoke`, and `app-engine-boundary`.
- The legacy commit-status endpoint reported `pending` with zero legacy statuses. This is expected for this repository because the results were published as GitHub Actions check runs. It was not treated as a successful legacy status result.

## Bypass cause

The push of `b1ff4c2` was accepted directly to `main` while branch protection reported `enforce_admins.enabled=false`. The authenticated actor was `elewashy`, repository user id `174610994`, with administrator and push permissions. Required status checks were configured and strict, but administrators were exempt from enforcement. The push therefore bypassed the required-check gate. The push output explicitly reported that eight required checks were expected.

No workflow failure caused the bypass. The push event subsequently ran the workflows and all protected check runs succeeded.

## Protection remediation

The `main` branch protection configuration was updated through the GitHub API after verification of the bypass.

- `enforce_admins.enabled=true`
- Required checks remain strict and unchanged. The eight contexts are listed above.
- `required_pull_request_reviews` remains unset because review requirements were not previously configured and this audit did not add an unsupported review policy.
- Force pushes remain disabled.
- Branch deletion remains disabled.
- No check was removed, renamed, suppressed, or converted to advisory status as part of this remediation.
- The restricted workflow remains manual-only and now requires the `restricted-benchmark-review` GitHub environment.

The protection API confirmed the resulting configuration after the update. A direct administrator push is no longer an authorized path through the configured protection boundary. Final code and report changes are being delivered through a pull request so the protected path is exercised.

## Code and methodology remediation

The remediation commit corrected the following PR #345 defects.

- Migration 035 rollback now restores the exact version-34 provenance function definition. A source regression test pins the rollback body to the migration-22 definition.
- Safe CI now runs a broader provider-free runtime subset covering lifecycle, deletion, tenant isolation, API wiring, and retrieval paths.
- Closure evidence references are a required static CI step.
- PDP-1 D-10 fit ratios now depend on candidate `k`.
- PDP-1 D-13 values derive from explicit synthetic control fields.
- PDP-1 local token accounting is explicitly identified as whitespace-delimited synthetic accounting.
- PDP-1 documentation was corrected to report the generated result `k=10` and the synthetic evidence boundary.

## Production memory-engine integrity

PR #345 and the remediation changed no production retrieval, ingestion, lifecycle, temporal, provenance, RLS, deletion, concurrency, or `Engine.call` implementation paths. The only production-adjacent schema change is PR #345 migration 035, which strengthens archived provenance enforcement. Its rollback identity is now covered by the added regression test.

Local verification after remediation passed 3,509 non-integration tests with 18 skips, 52 focused recovery and methodology tests, Ruff, formatting, Pyright, pre-W5 checks, review validation, statistics checks, plan-reference checks, status checks, and coverage checks. These local results support code readiness but do not substitute for the remote check results recorded above.

## Remaining limitations

- No new before/after production performance benchmark was introduced. Existing benchmark artifacts remain development measurements and do not establish a new scalability guarantee.
- PDP-1 remains synthetic development evidence. It does not establish LongMemEval, Graphiti, provider-backed cost, own_P eligibility, or confirmatory research results.
- The existing `own_P` split remains quarantined.
- The legacy commit-status endpoint is not a valid success signal for this repository's Actions-based checks. The authoritative remote evidence is the completed check-run set and the protected-context configuration.

## Final closure state

The bypass was identified and documented. Protection enforcement was restored before the closure report was merged.

The closure report was merged through PR #346 (`faf6c2a8159b1ef4f50ec8754b476c2a7b784b8d`). The exact post-merge `main` commit completed Actions run `46502874348` successfully. Its required contexts `changes`, `static`, `verify`, `default-install`, `checks`, `workflows`, `deploy-smoke`, and `app-engine-boundary` all completed with success. The same commit also passed `web` in run `46502874222` and `app-engine-boundary`, `checks`, and `workflows` in run `46502874134`.

The remote check-run set for `faf6c2a` was independently queried after completion and contained 10 completed successful check runs. Branch protection was queried after completion and confirmed strict required checks, `enforce_admins.enabled=true`, force pushes disabled, and branch deletion disabled.

The audit is closed for the authorized Pre-W5 scope. W5 runtime implementation was not started or modified.
