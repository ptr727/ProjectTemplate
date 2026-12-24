# Audit: VSCode-Server-DotNetCore

- **Audited branch:** main (`cde7f0a`)
- **Run stamp:** `audit run 2026-12-24T04:14:30Z | hub 1753ab2d | main 274ca2fd`
- **Types:** docker (from registry), release workflow model
- **Verdict:** operational
- **Date:** 2026-12-23

Re-audit after the fleet resync to hub release 2.0.1930. The measuring hub checkout is `develop` at `1753ab2d`. That commit holds the registry corrections and the review gate fix. Canonicals are read from `main` at `274ca2fd`. The dimensions were judged by hand from a clone of the audited branch. This report was later corrected against the same audited commit, per ptr727/ProjectTemplate#5250.

The mechanical run:

```text
audit run 2026-12-24T04:14:30Z | hub 1753ab2d | main 274ca2fd

== VSCode-Server-DotNetCore (docker; release) @ main@cde7f0a ==
  clean (deterministic checks only; no project-type check in spec/project-types.json runs here, and the cross-cutting ones are covered only in part - AUDIT.md section 4)

1 repo(s) audited; 0 defect/letter/error finding(s).
```

- `repo-config/configure.sh check` (release) reports one mismatch, the `blocked` label description, which is owed fleet-wide per ptr727/ProjectTemplate#5198. Every other checked setting matches.
- The host gate passed over 10 declared tools, 0 of them layered from the repository's own `host-tools.json`.
- Dependabot: github-actions present. The repository is public, so the self-hosted runner check is N/A.
- The whole-tree prose gate reports 26 violations across 6 files. The fleet rule fixes each as its file is next edited, so the count is not a finding.

## Develop Drift

`develop` vs `main`: ahead 0, behind 147. The two trees are identical, so this is not a drift finding.

## Dimensions

Judged at `main@cde7f0a`.

| Dimension | Letter | Intent | Verdict | Evidence (file:line) |
| --- | --- | --- | --- | --- |
| csharp | N/A | N/A | N/A | no .NET project tracked |
| nuget | N/A | N/A | N/A | publish-release.yml:58 `enable_nuget: false` |
| pypi | N/A | N/A | N/A | publish-release.yml:59 |
| python | N/A | N/A | N/A | only the carried `hub_fetch_run.py` |
| dotnet-publish | N/A | N/A | N/A | publish-release.yml:57 |
| hugo | N/A | N/A | N/A | no site config |
| docker | pass | pass | operational | cache: hub@aae843c:build-docker-task.yml:297-300. Docker/README.md:1-14, pushed by publish-release.yml:64-77. Re-push: publish-release.yml:55 and hub build-release-task.yml:451, independent of the release-exists check at :507 |
| branch-model | pass | pass | operational | config check: no ruleset failure. test-pull-request.yml:81 carries the ruleset check name |
| carried-scope | pass | pass | operational | mechanical audit clean |
| repo-setup | pass | pass | operational | the config check reports these. The only FAIL is the known label  |
| runtime-secrets | N/A | N/A | N/A | no secrets directory or env file tracked |
| file-naming | pass | pass | operational | the one script is `hub_fetch_run.py` |
| verbatim-tree | pass | pass | operational | mechanical audit clean |
| linter-parity | pass | pass | operational | .pre-commit-config.yaml:9-18 (prose `--diff-commit`, eol). .vscode/tasks.json:14-115. test-pull-request.yml:42-47 |
| recurring-violations | miss | pass | operational | Drift: Docker/Dockerfile:50 comment says Ubuntu Jammy 22.04, while :59 installs `libicu74`, a Noble (24.04) package |
| readme-structure | miss | pass | operational | Drift: README.md:70-84 omits pre-commit and uv, both used by .pre-commit-config.yaml:3,11,14 |
| workflow (WORKFLOW.md 5A/5B) | miss | pass | operational | see below |
| dependabot | pass | pass | operational | .github/dependabot.yml:6-25 github-actions on main and develop. Docker/Dockerfile:26 floats on `latest` |

**5A.** D1: test-pull-request.yml:36-40 inclusion filter (`Docker/Dockerfile`, `version.json`. No workflow paths, D1.4), :42-47 validate always runs, :50-73 smoke with `smoke: true` and no push, :80-100 `always()` aggregator requiring changes and validate to succeed. D2: hub build-release-task.yml:142-175. Hub publish-plan-task.yml:67-76. D3: version.json:3-6. D4: publish-release.yml:6-9 (dispatch and weekly schedule, no push), :21-27 plan, :39-61, `expect_release_assets: false` at :60. D5: no upload in repo workflows. D6: N/A (no file target). D7.1: publish-release.yml:11-13. Permissions deny by default at :16. D8: merge-bot-pull-request.yml:6-29. dependabot.yml dual target. D9: SHA pins at test-pull-request.yml:30,35.

**5B.** PR on Dockerfile: validate and amd64 smoke build, nothing published. Workflow-only PR: smoke skipped, aggregator success (test-pull-request.yml:97). Dispatch or schedule on main: stable release, multi-arch `latest` (hub build-docker-task.yml:85), readme push. Develop dispatch: prerelease, amd64 only, readme task skips (hub publish-docker-readme-task.yml:56). Dispatch from another ref: plan fails (hub publish-plan-task.yml:67-71). S4 (PR into main): the smoke build exits the validate-release check early (D2.2). S10: the pinned hub validate-release job fails. S14: handled inside the pinned hub release task.

## Defects (most severe first)

None.

## Drift Findings

1. README.md:70-84: "3rd Party Tools" omits pre-commit and uv.
2. Docker/Dockerfile:50: stale base-distribution comment (Jammy 22.04 against `libicu74` at :59).
3. OPERATIONS.md:36-48: "Backup and Recovery", "Logs and Debugging" and "Tool Usage" are empty headings, and "Configuration Layout" holds CI, hub-pin and Dependabot prose instead of a file layout.

- `.github/workflows/merge-bot-pull-request.yml:11`: the concurrency comment does not cite GOVERNANCE.md "Workflow YAML Conventions" exception (1) by number.

- readme-structure: the README `Releases` sub-section holds shields with no sentence saying when a release happens (spec/readme-structure.md item 2). The README says so elsewhere.
- `.github/workflows/publish-release.yml:11`: the `concurrency:` key has no comment at all, so nothing cites GOVERNANCE.md "Workflow YAML Conventions" exception (2).

## Pending Adoption

None.

## Proposed Registry / Spec Updates

None.
