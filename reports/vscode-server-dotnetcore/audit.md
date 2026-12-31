# Audit: VSCode-Server-DotNetCore

- **Audited branch:** main (`fe59a22`)
- **Run stamp:** `audit run 2026-12-31T18:27:44Z | hub 7454f11d`
- **Types:** docker (from registry), release workflow model
- **Verdict:** conformant
- **Date:** 2026-12-31

A re-audit after the fleet resync to hub release 2.0.2048, measuring `main` at `fe59a22`. The dimensions were judged by hand, and a hub file a caller pins was read at `7454f11d`.

The mechanical run:

```text
audit run 2026-12-31T18:27:44Z | hub 7454f11d

== VSCode-Server-DotNetCore (docker; release) @ main@fe59a22 ==
  clean (deterministic checks only; no project-type check in spec/project-types.json runs here, and the cross-cutting ones are covered only in part - AUDIT.md section 4)

1 repo(s) audited; 0 defect/letter/error finding(s).
```

- `repo-config/configure.sh check` (release), run on 2026-12-31 from a hub `develop` worktree, reports that the configuration matches.
- Dependabot: github-actions present. The repository is public, so the self-hosted runner check is N/A.

## Develop Drift

`develop` vs `main`: ahead 0, behind 153. The two trees are identical, so this is not a drift finding.

## Dimensions

Judged at `main@fe59a22`.

| Dimension | Letter | Intent | Verdict | Evidence (file:line) |
| --- | --- | --- | --- | --- |
| csharp | N/A | N/A | N/A | no .NET project tracked |
| nuget | N/A | N/A | N/A | publish-release.yml:58 `enable_nuget: false` |
| pypi | N/A | N/A | N/A | publish-release.yml:59 |
| python | N/A | N/A | N/A | only the carried `hub_fetch_run.py` |
| dotnet-publish | N/A | N/A | N/A | publish-release.yml:57 |
| hugo | N/A | N/A | N/A | no site config |
| docker | pass | pass | conformant | cache: hub@7454f11d:build-docker-task.yml:297-300. Docker/README.md:1-16, pushed by publish-release.yml:64-77. Re-push: publish-release.yml:55 and hub build-release-task.yml:451, independent of the release-exists check at :507 |
| branch-model | pass | pass | conformant | config check: no ruleset failure. test-pull-request.yml:81 carries the ruleset check name |
| carried-scope | pass | pass | conformant | mechanical audit clean |
| repo-setup | pass | pass | conformant | `configure.sh check` on 2026-12-31 reports the configuration matches, secrets included |
| runtime-secrets | N/A | N/A | N/A | no secrets directory or env file tracked |
| file-naming | pass | pass | conformant | the one script is `hub_fetch_run.py` |
| verbatim-tree | pass | pass | conformant | mechanical audit clean |
| linter-parity | pass | pass | conformant | .pre-commit-config.yaml:9-18 (prose `--diff-commit`, eol). .vscode/tasks.json:14-115. test-pull-request.yml:42-47 |
| recurring-violations | miss | pass | conformant | Drift: Docker/Dockerfile:50 comment says Ubuntu Jammy 22.04, while :59 installs `libicu74`, a Noble (24.04) package |
| readme-structure | miss | pass | conformant | Drift: README.md:66-84 omits pre-commit and uv, both used by .pre-commit-config.yaml:3,11,16. README.md:18-23 has no release-timing sentence |
| workflow (WORKFLOW.md 5A/5B) | miss | pass | conformant | see below |
| dependabot | pass | pass | conformant | .github/dependabot.yml:6-25 github-actions on main and develop. Docker/Dockerfile:26 floats on `latest` |

**5A.** D1: test-pull-request.yml:36-40 inclusion filter (`Docker/Dockerfile`, `version.json`. No workflow paths, D1.4), :42-47 validate always runs, :50-73 smoke with `smoke: true` and no push, :80-100 `always()` aggregator requiring changes and validate to succeed. D2: hub build-release-task.yml:142-175. Hub publish-plan-task.yml:67-77. D2.4: the readme caller passes `repositories` alone (publish-release.yml:77), and the hub task fails a conflicting mix (`ptr727/ProjectTemplate@7454f11d:.github/workflows/publish-docker-readme-task.yml:74-77`). D3: version.json:3-6. D4: publish-release.yml:6-9 (dispatch and weekly schedule, no push), :21-27 plan, :39-61, `expect_release_assets: false` at :60. D5.1 to D5.3 and D5.5: the hub release task holds the `release-asset-*` delete (`ptr727/ProjectTemplate@7454f11d:.github/workflows/build-release-task.yml:629-655`). It is gated on `expect_release_assets` and the release create condition (:635), so it is skipped on this caller. It is best-effort (:639, :646-654) and deletes by the branch-scoped name prefix alone (:647). D5.4: each `upload-artifact` in the task and its default leaves sets `retention-days: 1`. D5.6: N/A, no deploy destination. D6.1: the download is by `pattern:` with `merge-multiple:` (:496-501). D6.2 to D6.4: the callers pass `branch`, and both disable the same file targets. D7.1: publish-release.yml:11-13. Permissions deny by default at :16. D8: merge-bot-pull-request.yml:6-29. dependabot.yml dual target. D9: SHA pins at test-pull-request.yml:30,35.

**5B.** PR on Dockerfile: validate and amd64 smoke build, nothing published. Docs-only PR (S2) or workflow-only PR (S3): the filter marks nothing (:39-40), so smoke is skipped and the aggregator passes (test-pull-request.yml:97). Dispatch on main, or a schedule at a version not yet released: stable release, multi-arch `latest` (hub build-docker-task.yml:85), readme push. S9 (weekly schedule at an unchanged version): the image and the readme are pushed again, and the release create is skipped (`ptr727/ProjectTemplate@7454f11d:.github/workflows/build-release-task.yml:615`). This caller uploads no release asset, so there is none to delete. Matches. S5 and S6 are N/A, since the publisher has no push trigger (publish-release.yml:6-9). Develop dispatch: multi-arch prerelease (hub build-docker-task.yml:85), readme task skips (hub publish-docker-readme-task.yml:56). Dispatch from another ref: plan fails (hub publish-plan-task.yml:67-71). S4 (PR into main): the smoke build exits the validate-release check early (D2.2). S10: the pinned hub validate-release job fails. S14: handled inside the pinned hub release task. S11 to S13, S15 and S16 are N/A: no upstream tracker, no deploy workflow, and no NuGet or PyPI job. S17 N/A, no main-only validator job.

## Defects (most severe first)

None.

## Drift Findings

1. README.md:66-84: "3rd Party Tools" omits pre-commit and uv.
2. Docker/Dockerfile:50: stale base-distribution comment (Jammy 22.04 against `libicu74` at :59).

- `.github/workflows/merge-bot-pull-request.yml:11`: the concurrency comment does not cite GOVERNANCE.md "Workflow YAML Conventions" exception (1) by number.

- readme-structure: the README `Releases` sub-section (README.md:18-23) holds shields with no sentence saying when a release happens (spec/readme-structure.md item 2). README.md:56 says so elsewhere.
- `.github/workflows/publish-release.yml:11`: the `concurrency:` key has no comment above it, so nothing cites GOVERNANCE.md "Workflow YAML Conventions" exception (2).

## Pending Adoption

None.

## Proposed Registry / Spec Updates

None.
