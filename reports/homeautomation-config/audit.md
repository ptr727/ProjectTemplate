# Audit: HomeAutomation-Config

- **Audited branch:** main (`0cf7043`)
- **Run stamp:** `audit run 2026-12-25T06:49:00Z | hub 5ccc1d76 | main 438acec4`
- **Types:** source-only, python, host-secrets (from registry), release workflow model
- **Verdict:** not operational
- **Date:** 2026-12-24

Re-audit after the fleet resync to hub release 2.0.1940. The measuring hub checkout is `5ccc1d76`, the branch that carries this report, on top of `develop` at `39b0bd74`. It holds the registry correction that adds `PhotoCleaner`. Canonicals are read from `main` at `438acec4`, the release commit. The dimensions were judged by hand from a clone of the audited branch, and a hub file a caller pins was read at `438acec4`. The release requires strict type checking of all live first-party code, tests included, which changes the verdict.

The mechanical run:

```text
audit run 2026-12-25T06:49:00Z | hub 5ccc1d76 | main 438acec4

== HomeAutomation-Config (source-only, python, host-secrets; release) @ main@0cf7043 ==
  DRIFT  readme: the `Repo` group is not sorted by reference name (spec/readme-structure.md)

1 repo(s) audited; 0 defect/letter/error finding(s).
```

- `repo-config/configure.sh check` (release) reports one mismatch, the `blocked` label description, which is owed fleet-wide per ptr727/ProjectTemplate#5198. Every other checked setting matches.
- The host gate passed over 16 declared tools, 6 of them layered from the repository's own `host-tools.json`.
- Dependabot: github-actions, uv and pip present. The newest Dependabot run succeeded on a GitHub-hosted runner.
- The whole-tree prose gate reports 3571 violations across 185 files. The fleet rule fixes each as its file is next edited, so the count is not a finding.

## Develop Drift

`develop` vs `main`: ahead 0, behind 431. The two trees are identical, so this is not a drift finding.

## Dimensions

Judged at `main@0cf7043`.

| Dimension | Letter | Intent | Verdict | Evidence (file:line) |
| --- | --- | --- | --- | --- |
| csharp | N/A | N/A | N/A | Not a declared type. |
| nuget | N/A | N/A | N/A | Not a declared type. |
| pypi | N/A | N/A | N/A | Not a declared type. |
| python | miss | miss | not-operational | python.pyright.config: CI type-checks `VPS` with mypy without `strict` (`VPS/pyproject.toml:19-30`), and type-checks the `CloudInit` and `USBDev` tests in pyright's standard mode (`CloudInit/pyproject.toml:29-31`, `USBDev/pyproject.toml:33-35`). Neither pyright table sets `reportUnnecessaryTypeIgnoreComment`. ptr727/HomeAutomation-Config#2441, open, tracks the strict half. python.version.consistent is a letter miss, per Drift Findings. Otherwise pass: ruff, profiles, strict mypy in the other mypy directories, coverage. Every `.py` file and Python shebang script sits under a declared directory, apart from the exempt `hub_fetch_run.py`. |
| dotnet-publish | N/A | N/A | N/A | Not a declared type. |
| hugo | N/A | N/A | N/A | Not a declared type. |
| docker | N/A | N/A | N/A | Not a declared type. |
| branch-model | pass | pass | operational | Config check (live rulesets against composed payloads): the only FAIL is the fleet-wide `blocked` label (hub 5198). |
| carried-scope | pass | pass | operational | Mechanical audit: no hub-only or retired file. |
| repo-setup | pass | pass | operational | Mechanical audit and config check: required secrets present, none forbidden. |
| runtime-secrets | pass | pass | operational | `.secrets/` holds only `.example` files and `README.md`, every example named in the catalog. |
| file-naming | pass | pass | operational | Mechanical audit reports no name break. |
| verbatim-tree | pass | pass | operational | Mechanical audit clean against hub main (the gate note against develop is expected). |
| linter-parity | pass | pass | operational | `cspell.json:3`, root `.markdownlint-cli2.jsonc`, `.editorconfig:21`. CI reaches them through hub validate-task. Hook calls match the fleet form at `.pre-commit-config.yaml:262,267`. |
| recurring-violations | miss | pass | operational | `.editorconfig:21,49`, `.gitattributes:5,8-9`, `cspell.json:3` (en-US). Whole-tree prose backlog remains (accepted, fixed as files are edited). |
| readme-structure | miss | pass | operational | `README.md:1591-1636`: 3rd Party Tools omits Pester (run at `.github/actions/validate/action.yml:21`), GoAccess (`VPS/vps-traffic-report:34`) and rsync (`host-install/services/test-install-guards.sh:162`). Release-cadence sentence present (`:16-18`). The `Repo` link group is unsorted, per the mechanical run, tracked at ptr727/HomeAutomation-Config#2091. |
| workflow (WORKFLOW.md 5A/5B) | miss | pass | operational | See 5A and 5B below. |
| source-only | pass | pass | operational | `publish-release.yml:58-76` (`expect_release_assets: false`). `version.json` retained. |
| host-secrets | pass | pass | operational | Carried library sourced through `scripts/paths.sh:16-21`. Single reads go through `require_secret` (`scripts/paths.sh:134-137`). |

**5A.** D1.2/D1.5 `test-pull-request.yml:22-24,49-53`. D2.3 and D3 via hub tasks (`publish-release.yml:20-27`). D4.1 dispatch only (`publish-release.yml:5-6`), publish gated on plan and validate success (`:58-61`). D4.3 `:76`. D5.1 to D5.3 and D5.5: the hub release task holds the `release-asset-*` delete (`ptr727/ProjectTemplate@438acec4:.github/workflows/build-release-task.yml:627-653`). It is gated on `expect_release_assets` and the create condition (:633), so it is skipped here. It is best-effort (:637-652) and deletes by the branch-scoped name prefix alone (:645). D5.4: each `upload-artifact` in the task and its default leaves sets `retention-days: 1`. D5.6: N/A, no deploy destination. D6.1: the download is by `pattern:` with `merge-multiple:` (:496-501). D6.2 and D6.3: the task takes `branch` and names its artifacts with it. D6.4: the publisher disables every target. D7.1 `publish-release.yml:9-11`. D7.2 `:14,63-65`. D8.1 `merge-bot-pull-request.yml:5-22` (pull_request_target, PR-number group, `permissions: {}`, hub task SHA-pinned with release comment). D8.2 `.github/dependabot.yml`: github-actions, uv and pip, each declared for main and develop (entries at lines 10-86). D9 pins carry tags, names follow suffix rules. Repo-owned `test-homelab-runner.yml:3-4,14-19,25` is dispatch only, read-only, actor gated, no D-guarantee affected.

**5B.** S1 N/A. S2/S3: validation runs, aggregator success. S4: success, nothing published. S7: main stable, develop prerelease, no assets. S8: hub plan fails. S10: validate-release fails. S14 hub path. S5, S6, S9, S11-S13, S15, S16 N/A.

## Defects (most severe first)

1. python.pyright.config: CI type-checks `VPS` with non-strict mypy (`VPS/pyproject.toml:19-30`). It checks the `CloudInit` and `USBDev` tests in pyright's standard mode, since each sets `strict = ["src"]` (`CloudInit/pyproject.toml:31`, `USBDev/pyproject.toml:35`). Expected: each CI checker runs strict over all live first-party code, tests included. Tracked at ptr727/HomeAutomation-Config#2441.
2. python.pyright.config: neither pyright table sets `reportUnnecessaryTypeIgnoreComment` (`CloudInit/pyproject.toml:29-37`, `USBDev/pyproject.toml:33-38`), so a stale ignore passes. Expected: a stale ignore fails the check. ptr727/HomeAutomation-Config#2441 does not name this.

## Drift Findings

- python.pyright.config: some ignore comments carry no reason on the line, such as `CloudInit/tests/test_windows_answerfile.py:24`.
- python.version.consistent: VPS targets 3.12 (deliberate, system interpreter) with no registry record (`VPS/pyproject.toml:7,27`).
- python.version.consistent: the CloudInit and USBDev `[project]` pyprojects set target and checker versions (`CloudInit/pyproject.toml:24,34`, `USBDev/pyproject.toml:28,36`). The values agree with each `requires-python`. A registry driftNote records the Notify case.
- readme-structure: Pester, GoAccess and rsync (`host-install/services/test-install-guards.sh:162`) absent from 3rd Party Tools.
- readme-structure: the `Repo` link group is not sorted by reference name, the mechanical run's finding (ptr727/HomeAutomation-Config#2091).
- recurring-violations: letter miss from the accepted whole-tree prose backlog only. No action beyond fixing files as edited.
- `.github/workflows/merge-bot-pull-request.yml:11`: the concurrency comment does not cite GOVERNANCE.md "Workflow YAML Conventions" exception (1) by number.
- `.github/workflows/merge-bot-pull-request.yml:7` lacks the `closed` type the catalog caller lists. Inert, since no `delete-branch` input is set.

## Pending Adoption

None.

## Proposed Registry / Spec Updates

- Extend the Python-line driftNote to cover `VPS` on 3.12, or have the repo move it to the root line.
