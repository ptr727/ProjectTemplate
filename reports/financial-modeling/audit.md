# Audit: Financial-Modeling

- **Audited branch:** main (`b01d120`)
- **Run stamp:** `audit run 2026-12-24T04:17:13Z | hub 1753ab2d | main 274ca2fd`
- **Types:** python, source-only (from registry), release workflow model
- **Verdict:** not operational
- **Date:** 2026-12-23

Re-audit after the fleet resync to hub release 2.0.1930. The measuring hub checkout is `develop` at `1753ab2d`. That commit holds the registry corrections and the review gate fix. Canonicals are read from `main` at `274ca2fd`. The dimensions were judged by hand from a clone of the audited branch. This report was later corrected against the same audited commit, per ptr727/ProjectTemplate#5250. It was corrected again against the same audited commit, per ptr727/ProjectTemplate#5261. This report was later corrected against the same audited commit, per ptr727/ProjectTemplate#5272.

The mechanical run:

```text
audit run 2026-12-24T04:17:13Z | hub 1753ab2d | main 274ca2fd

== Financial-Modeling (python, source-only; release) @ main@b01d120 ==
  DRIFT  section: '.NET' not found as a heading in CODESTYLE.md on main (renamed or missing; verify intent per AUDIT.md section 7)
  DRIFT  section: 'PowerShell' not found as a heading in CODESTYLE.md on main (renamed or missing; verify intent per AUDIT.md section 7)
  DRIFT  section: 'Shell' not found as a heading in CODESTYLE.md on main (renamed or missing; verify intent per AUDIT.md section 7)
  DRIFT  intent: WORKFLOW.md last changed 2026-12-19T12:20:57Z on main, and the intent canonical WORKFLOW.md changed later at 2026-12-20T12:47:48-08:00 (440a539) - the copy possibly trails the hub, verify intent per AUDIT.md section 7

1 repo(s) audited; 0 defect/letter/error finding(s).
```

- `repo-config/configure.sh check` (release) reports one mismatch, the `blocked` label description, which is owed fleet-wide per ptr727/ProjectTemplate#5198. Every other checked setting matches.
- The host gate passed over 19 declared tools, 9 of them layered from the repository's own `host-tools.json`.
- Dependabot: github-actions present. The newest Dependabot run succeeded on a GitHub-hosted runner.
- The whole-tree prose gate reports 17811 violations across 350 files. The fleet rule fixes each as its file is next edited, so the count is not a finding.

## Develop Drift

`develop` vs `main`: ahead 0, behind 329. The two trees are identical, so this is not a drift finding.

## Dimensions

Judged at `main@b01d120`.

| Dimension | Letter | Intent | Verdict | Evidence (file:line) |
| --- | --- | --- | --- | --- |
| csharp | N/A | N/A | N/A | Not a declared type. |
| nuget | N/A | N/A | N/A | Not a declared type. |
| pypi | N/A | N/A | N/A | Not a declared type. |
| python | miss | miss | not-operational | python.pyright.config: `pyproject.toml:85-95` configures mypy without `strict`, and pyright is editor-only `standard` (`:136`). The build profile requires a strict CI checker. `CODESTYLE.md:37` records mypy instead of pyright-strict, which does not accept non-strict mypy. python.version.consistent: `[project]` with `requires-python` (`:6`) also sets `target-version` (`:61`) and `python_version` (`:86`). Ruff, placement, coverage and platform pass. |
| dotnet-publish | N/A | N/A | N/A | Not a declared type. |
| hugo | N/A | N/A | N/A | Not a declared type. |
| docker | N/A | N/A | N/A | Not a declared type. |
| branch-model | pass | pass | operational | Config check (live rulesets against composed payloads): the only FAIL is the fleet-wide `blocked` label (hub 5198). |
| carried-scope | pass | pass | operational | Mechanical audit: no hub-only or retired file. |
| repo-setup | pass | pass | operational | Mechanical audit and config check: required secrets present, none forbidden. |
| runtime-secrets | pass | pass | operational | `.secrets/` holds two `.json.example` templates and `README.md`, both cataloged. |
| file-naming | pass | pass | operational | Mechanical audit reports no name break. |
| verbatim-tree | pass | pass | operational | Mechanical audit clean against hub main (the gate note against develop is expected). |
| linter-parity | pass | pass | operational | `cspell.json:3`, root `.markdownlint-cli2.jsonc`, `.editorconfig:21`. CI reaches them through hub validate-task. Hook calls match the fleet form at `.pre-commit-config.yaml:23,28`. |
| recurring-violations | miss | pass | operational | `.editorconfig:21,45`, `.gitattributes:5,8-9`, `cspell.json:3` (en-US). Whole-tree prose backlog remains (accepted, fixed as files are edited). |
| readme-structure | miss | pass | operational | `README.md:18-21`: no sentence saying when a release happens. `README.md:424-473`: 3rd Party Tools omits direct dependencies fonttools (`pyproject.toml:22`) and onnxruntime (`:29`), and the required host tools Tesseract (`host-tools.json:171`) and jpegtran (`:241`). |
| workflow (WORKFLOW.md 5A/5B) | miss | pass | operational | See 5A and 5B below. |
| source-only | pass | pass | operational | `publish-release.yml:65-82` (`expect_release_assets: false`). `version.json` retained. |

**5A.** D1.2/D1.5 `test-pull-request.yml:17-19,31-35`. D1.6 the token is mapped (`:22-23`) and the statuses are informational (`.codecov.yml:10,13`). D1.9 one named leg, `all-extras` (`test-pull-request.yml:21`). D2.3 `publish-release.yml:24-37` plus hub plan. D2.4 the callers pass `test-matrix` alone, and the hub fails a run given `test-matrix-file` as well (`ptr727/ProjectTemplate@aae843c:.github/workflows/validate-task.yml:162-164`). D3.1 one branch per run (`publish-release.yml:74-75`). D3.2 and D3.3 `version.json:3-6`. D3.4 and D3.5: N/A, no registry target and no wrapped upstream. D4.1 dispatch only (`publish-release.yml:9-10`), publish gated on plan and validate success (`:65-68`). D4.3 `:82`. D5.1 to D5.3 and D5.5: the hub release task holds the `release-asset-*` delete (`ptr727/ProjectTemplate@aae843c:.github/workflows/build-release-task.yml:627-653`). It is gated on `expect_release_assets` and the release create condition (:633), so it is skipped on this caller. It is best-effort (:637-652) and deletes by the branch-scoped name prefix alone (:645). D5.4: each `upload-artifact` in the task and its default leaves sets `retention-days: 1`. D5.6: N/A, no deploy destination. D6.1: the download is by `pattern:` with `merge-multiple:` (:496-501). D6.2 and D6.3: the task takes `branch` and names its artifacts with it. D6.4: the publisher disables every target. D7.1 `publish-release.yml:17-19`. D7.2 `:14,70-72`. D8.1 `merge-bot-pull-request.yml:5-22` (pull_request_target, PR-number group, `permissions: {}`, hub task SHA-pinned with release comment). D8.2 `.github/dependabot.yml:9-46`: github-actions and uv, each on main and develop. D9.1 pins carry tags. Names follow suffix rules. multi-line bash opens with `set -Eeuo pipefail`. `WORKFLOW.md` is a source-only adaptation. The mechanical staleness advisory follows hub 440a539, which changes hub-task failure handling the adaptation need not restate.

**5B.** S1 N/A. S2/S3: validation runs, aggregator success. S4: success, nothing published. S7: main stable, develop prerelease, no assets. S8: fails at `publish-release.yml:24-37`. S10: validate-release fails. S14 hub path. S5, S6, S9, S11-S13, S15, S16 N/A.

## Defects (most severe first)

- python.pyright.config: observed CI type check is non-strict mypy (`pyproject.toml:85-95`). Expected strict. Needs a strict pass or a recorded maintainer acceptance. A registry driftNote records mypy as the CI type checker and says nothing on strictness.

## Drift Findings

- python.version.consistent: redundant `target-version` and `python_version` (`pyproject.toml:61,86`).
- readme-structure: cadence sentence missing. Fonttools, onnxruntime, Tesseract, jpegtran not listed.
- Dependabot: `.github/dependabot.yml:9-27` uses `directory: "/"`, which does not cover composite actions. The hub snippet adds `/.github/actions/*`. The effect is visible: `.github/actions/validate/action.yml:13` pins setup-uv v10.0.1 while other fleet repos audited here pin v10.4.2.
- recurring-violations: letter miss from the accepted whole-tree prose backlog only. No action beyond fixing files as edited.
- The mechanical run's three missing `CODESTYLE.md` headings, quoted above, which a registry driftNote records as the maintainer's decision. The `WORKFLOW.md` intent advisory stands until a registry note acknowledges it.
- `.github/workflows/merge-bot-pull-request.yml:11`: the concurrency comment does not cite GOVERNANCE.md "Workflow YAML Conventions" exception (1) by number.
- `.github/workflows/merge-bot-pull-request.yml:7` lacks the `closed` type the catalog caller lists. Inert, since no `delete-branch` input is set.

## Pending Adoption

None.

## Proposed Registry / Spec Updates

- Add a `(files.intent)` driftNote naming `WORKFLOW.md@440a539` (verified, nothing to adopt).
- If the maintainer keeps non-strict mypy, record that in the registry.
