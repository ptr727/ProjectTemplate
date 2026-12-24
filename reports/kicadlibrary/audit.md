# Audit: KiCadLibrary

- **Audited branch:** main (`37a435f`)
- **Run stamp:** `audit run 2026-12-24T04:14:30Z | hub 1753ab2d | main 274ca2fd`
- **Types:** eda, python (from registry), release workflow model
- **Verdict:** not operational
- **Date:** 2026-12-23

Re-audit after the fleet resync to hub release 2.0.1930. The measuring hub checkout is `develop` at `1753ab2d`. That commit holds the registry corrections and the review gate fix. Canonicals are read from `main` at `274ca2fd`. The dimensions were judged by hand from a clone of the audited branch. This report was later corrected against the same audited commit, per ptr727/ProjectTemplate#5250.

The mechanical run:

```text
audit run 2026-12-24T04:14:30Z | hub 1753ab2d | main 274ca2fd

== KiCadLibrary (eda, python; release) @ main@37a435f ==
  clean (deterministic checks only; no project-type check in spec/project-types.json runs here, and the cross-cutting ones are covered only in part - AUDIT.md section 4)

1 repo(s) audited; 0 defect/letter/error finding(s).
```

- `repo-config/configure.sh check` (release) reports one mismatch, the `blocked` label description, which is owed fleet-wide per ptr727/ProjectTemplate#5198. Every other checked setting matches.
- The host gate passed over 10 declared tools, 0 of them layered from the repository's own `host-tools.json`.
- Dependabot: github-actions present. The newest Dependabot run succeeded on a GitHub-hosted runner.
- The whole-tree prose gate reports 253 violations across 24 files. The fleet rule fixes each as its file is next edited, so the count is not a finding.

## Develop Drift

`develop` vs `main`: ahead 0, behind 123. The two trees are identical, so this is not a drift finding.

## Dimensions

Judged at `main@37a435f`.

| Dimension | Letter | Intent | Verdict | Evidence (file:line) |
| --- | --- | --- | --- | --- |
| csharp | N/A | N/A | N/A | Not a declared type. |
| nuget | N/A | N/A | N/A | Not a declared type. |
| pypi | N/A | N/A | N/A | Not a declared type. |
| python | pass | pass | operational | `pyproject.toml:3-4,12-17,20-23` (ruff, mypy strict, versions match `.python-version` 3.13, platform named), `:29-33` coverage with `requirements-dev.txt` declaring pytest-cov. Hub validator runs the root (`test-pull-request.yml` python-directories). |
| dotnet-publish | N/A | N/A | N/A | Not a declared type. |
| hugo | N/A | N/A | N/A | Not a declared type. |
| docker | N/A | N/A | N/A | Not a declared type. |
| branch-model | pass | pass | operational | Config check (live rulesets against composed payloads): the only FAIL is the fleet-wide `blocked` label (hub 5198). |
| carried-scope | pass | pass | operational | Mechanical audit: no hub-only or retired file. |
| repo-setup | pass | pass | operational | Mechanical audit and config check: required secrets present, none forbidden. |
| runtime-secrets | N/A | N/A | N/A | No `.secrets/` directory and no script reading a credential. |
| file-naming | pass | pass | operational | Mechanical audit reports no name break. |
| verbatim-tree | pass | pass | operational | Mechanical audit clean against hub main (the gate note against develop is expected). |
| linter-parity | pass | pass | operational | `cspell.json:3`, root `.markdownlint-cli2.jsonc`, `.editorconfig:21`. CI reaches them through hub validate-task. Hook calls match the fleet form at `.pre-commit-config.yaml:29,34`. |
| recurring-violations | miss | pass | operational | `.editorconfig:21,45`, `.gitattributes:5,8-9`, `cspell.json:3` (en-US). Whole-tree prose backlog remains (accepted, fixed as files are edited). |
| readme-structure | miss | pass | operational | `README.md:16-19`: Releases sub-section has no sentence saying when a release happens (spec/readme-structure.md item 2. Registry releaseTrigger bot-push). Other sections present and ordered (`:5,10,21,39,50,79,480,510`). |
| workflow (WORKFLOW.md 5A/5B) | miss | miss | not-operational | D1.1 and D4.1: the shipped `README.md` and `LICENSE` are in neither filter (test-pull-request.yml:35-46, publish-release.yml:12-22). See 5A and 5B |
| eda | pass | pass | operational | eda.release.zip: `.github/actions/build-release-asset/action.yml:33-48`. eda.validation: `.github/actions/validate/action.yml:20` (library check), `:33-48` (format drift), `:55-66` (freshness, ERC, DRC). eda.build.deterministic: zip contents come from committed files plus the computed version (`build-release-asset/action.yml:33-48`). |

**5A.** D1.2/D1.5 `test-pull-request.yml:49-51,87-105` validate always runs, always() aggregator with the expression name. D1.3 `:63-79` smoke true, contents: read. D2 and D3 are in the pinned hub tasks (`ptr727/ProjectTemplate@aae843c9` `build-release-task.yml:142-175`, `publish-plan-task.yml:69`). D4.1's trigger, plan gate, and validate gate hold at `publish-release.yml:9-23,37-49,63-66`. D4.2/D4.3 hub `build-release-task.yml:605-621`. D5/D6.1 file target via the hook (`publish-release.yml:80`), upload and delete in the hub task. D6.4 enable set matches in both callers (`publish-release.yml:76-80`, `test-pull-request.yml:75-79`). D7.1 `publish-release.yml:25-29`. D7.2 `:32,68-70`. D8.1 `merge-bot-pull-request.yml:5-22` (pull_request_target, PR-number group, `permissions: {}`, hub task SHA-pinned with release comment). D8.2 `.github/dependabot.yml:10-48` github-actions and pip, each on main and develop (the two composite actions use no third-party action). D9 pins carry tags, workflow and job names follow the suffix rules. D1.1 and D4.1 fail, per the maintainer's decision of 2026-12-23: the release zip ships `README.md` and `LICENSE` (`.github/actions/build-release-asset/action.yml:33-35`), and neither filter lists either. `WORKFLOW.md` D1.1 states the decision: a file a target ships is an input of that target.

**5B.** S1 library PR: filter true, validate and smoke-build run, nothing uploaded, github-release skipped, aggregator success. MISMATCH on a pull request changing only `README.md` or `LICENSE`, where the smoke build is skipped and S1 expects it to run. S2/S3 PR changing only docs no target ships, or only workflows: smoke-build skipped, aggregator success. S4 PR into main: smoke skips the version check, success. S5 Actions bump pushed to main: paths exclude it, nothing publishes. S6 bot push matching paths: plan publishes. A human merge does not. S7 dispatch: main stable, develop prerelease, asset consumed then deleted. S8 other ref: plan fails. S9 unchanged version on a push: release create and asset delete skipped. S10 classification mismatch: validate-release fails. S14 hub supersede path. S11-S13, S15, S16 N/A.

## Defects (most severe first)

1. D1.1, D4.1 and S1: the shipped `README.md` and `LICENSE` are in neither path filter, per the maintainer's decision of 2026-12-23. Input: a change to either file alone. Expected: a pull request smoke-builds the zip, and a bot push to `main` publishes it. Observed: `.github/workflows/test-pull-request.yml:35-46` marks no target, and `.github/workflows/publish-release.yml:12-22` starts no run.

## Drift Findings

- readme-structure: `README.md:16-19` lacks the release-cadence sentence. Graded drift rather than defect by judgment (one missing sentence, structure otherwise holds).
- recurring-violations: letter miss from the accepted whole-tree prose backlog only. No action beyond fixing files as edited.
- `.github/workflows/merge-bot-pull-request.yml:11`: the concurrency comment does not cite GOVERNANCE.md "Workflow YAML Conventions" exception (1) by number.
- `.github/workflows/merge-bot-pull-request.yml:7` lacks the `closed` type the catalog caller lists. Inert, since no `delete-branch` input is set.
- readme-structure: the `3rd Party Tools` list omits shellcheck and shfmt, which `.vscode/tasks.json` lint tasks run.

## Pending Adoption

None.

## Proposed Registry / Spec Updates

None.
