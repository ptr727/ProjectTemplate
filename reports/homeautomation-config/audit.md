# Audit: HomeAutomation-Config

- **Audited branch:** main (`fe7b66d`)
- **Run stamp:** `audit run 2026-12-24T04:17:13Z | hub 1753ab2d | main 274ca2fd`
- **Types:** source-only, python, host-secrets (from registry), release workflow model
- **Verdict:** operational
- **Date:** 2026-12-23

Re-audit after the fleet resync to hub release 2.0.1930. The measuring hub checkout is `develop` at `1753ab2d`. That commit holds the registry corrections and the review gate fix. Canonicals are read from `main` at `274ca2fd`. The dimensions were judged by hand from a clone of the audited branch. This report was later corrected against the same audited commit, per ptr727/ProjectTemplate#5250. It was corrected again against the same audited commit, per ptr727/ProjectTemplate#5261.

The mechanical run:

```text
audit run 2026-12-24T04:17:13Z | hub 1753ab2d | main 274ca2fd

== HomeAutomation-Config (source-only, python, host-secrets; release) @ main@fe7b66d ==
  DRIFT  python-directories: 14 tracked .py file(s) sit outside every expected directory (CloudInit, Cloudflare, Docker/stacks/immich/rotation, Docker/stacks/search/api, MutationSweep, Notify, PhotoCleaner/one-off-source, SourceReader, Trackers, USBDev, VPS, scripts): PhotoCleaner/photo_cleaner.py, PhotoCleaner/tests/__init__.py, PhotoCleaner/tests/support.py, PhotoCleaner/tests/test_photo_cleaner.py, PhotoCleaner/tests/test_wrapper_archive.py and 9 more
  DRIFT  python-directories: .github/workflows/test-pull-request.yml validate job passes ['CloudInit', 'Cloudflare', 'Docker/stacks/immich/rotation', 'Docker/stacks/search/api', 'MutationSweep', 'Notify', 'PhotoCleaner', 'PhotoCleaner/one-off-source', 'SourceReader', 'Trackers', 'USBDev', 'VPS', 'scripts'], registry declares ['CloudInit', 'Cloudflare', 'Docker/stacks/immich/rotation', 'Docker/stacks/search/api', 'MutationSweep', 'Notify', 'PhotoCleaner/one-off-source', 'SourceReader', 'Trackers', 'USBDev', 'VPS', 'scripts']
  DRIFT  python-directories: .github/workflows/publish-release.yml validate job passes ['CloudInit', 'Cloudflare', 'Docker/stacks/immich/rotation', 'Docker/stacks/search/api', 'MutationSweep', 'Notify', 'PhotoCleaner', 'PhotoCleaner/one-off-source', 'SourceReader', 'Trackers', 'USBDev', 'VPS', 'scripts'], registry declares ['CloudInit', 'Cloudflare', 'Docker/stacks/immich/rotation', 'Docker/stacks/search/api', 'MutationSweep', 'Notify', 'PhotoCleaner/one-off-source', 'SourceReader', 'Trackers', 'USBDev', 'VPS', 'scripts']

1 repo(s) audited; 0 defect/letter/error finding(s).
```

- `repo-config/configure.sh check` (release) reports one mismatch, the `blocked` label description, which is owed fleet-wide per ptr727/ProjectTemplate#5198. Every other checked setting matches.
- The host gate passed over 16 declared tools, 6 of them layered from the repository's own `host-tools.json`.
- Dependabot: github-actions present. The newest Dependabot run succeeded on a GitHub-hosted runner.
- The whole-tree prose gate reports 3582 violations across 186 files. The fleet rule fixes each as its file is next edited, so the count is not a finding.

## Develop Drift

`develop` vs `main`: ahead 1, behind 429. `develop` carries unpromoted work in `Docker/stacks/media/compose.yml`. That is work awaiting promotion rather than a drift finding.

## Dimensions

Judged at `main@fe7b66d`.

| Dimension | Letter | Intent | Verdict | Evidence (file:line) |
| --- | --- | --- | --- | --- |
| csharp | N/A | N/A | N/A | Not a declared type. |
| nuget | N/A | N/A | N/A | Not a declared type. |
| pypi | N/A | N/A | N/A | Not a declared type. |
| python | miss | pass | operational | python.version.consistent: `.python-version` is 3.13, but `VPS/pyproject.toml:8,28` target 3.12 (documented in the file header, not in a registry note. Only Notify is recorded). `[project]` directories also set versions the rule says to omit: `CloudInit/pyproject.toml:24,34`, `USBDev/pyproject.toml:28,36`, `Notify/pyproject.toml:19,26`. Profiles, ruff, strict checkers in build directories and coverage hold. |
| dotnet-publish | N/A | N/A | N/A | Not a declared type. |
| hugo | N/A | N/A | N/A | Not a declared type. |
| docker | N/A | N/A | N/A | Not a declared type. |
| branch-model | pass | pass | operational | Config check (live rulesets against composed payloads): the only FAIL is the fleet-wide `blocked` label (hub 5198). |
| carried-scope | pass | pass | operational | Mechanical audit: no hub-only or retired file. |
| repo-setup | pass | pass | operational | Mechanical audit and config check: required secrets present, none forbidden. |
| runtime-secrets | pass | pass | operational | `.secrets/` holds only `.example` files and `README.md`, every example named in the catalog. |
| file-naming | pass | pass | operational | Mechanical audit reports no name break. |
| verbatim-tree | pass | pass | operational | Mechanical audit clean against hub main (the gate note against develop is expected). |
| linter-parity | pass | pass | operational | `cspell.json:3`, root `.markdownlint-cli2.jsonc`, `.editorconfig:21`. CI reaches them through hub validate-task. Hook calls match the fleet form at `.pre-commit-config.yaml:263,268`. |
| recurring-violations | miss | pass | operational | `.editorconfig:21,49`, `.gitattributes:5,8-9`, `cspell.json:3` (en-US). Whole-tree prose backlog remains (accepted, fixed as files are edited). |
| readme-structure | miss | pass | operational | `README.md:1590-1634`: 3rd Party Tools omits Pester (run at `.github/actions/validate/action.yml:21`), GoAccess (`VPS/vps-traffic-report:34`) and rsync (`host-install/services/test-install-guards.sh:162`). Release-cadence sentence present (`:16-18`). |
| workflow (WORKFLOW.md 5A/5B) | miss | pass | operational | See 5A and 5B below. |
| source-only | pass | pass | operational | `publish-release.yml:58-76` (`expect_release_assets: false`). `version.json` retained. |
| host-secrets | pass | pass | operational | Carried library sourced through `scripts/paths.sh:16-21`. Single reads go through `require_secret` (`scripts/paths.sh:134-137`). |

**5A.** D1.2/D1.5 `test-pull-request.yml:22-24,49-53`. D2.3 and D3 via hub tasks (`publish-release.yml:20-27`). D4.1 dispatch only (`publish-release.yml:5-6`), publish gated on plan and validate success (`:58-61`). D4.3 `:76`. D5.1 to D5.3 and D5.5: the hub release task holds the `release-asset-*` delete (`ptr727/ProjectTemplate@aae843c:.github/workflows/build-release-task.yml:627-653`), gated on `expect_release_assets` and the release create condition (:633), so it is skipped on this caller. It is best-effort (:637-652) and deletes by the branch-scoped name prefix alone (:645). D5.4: each `upload-artifact` in the task and its default leaves sets `retention-days: 1`. D5.6: N/A, no deploy destination. D6.1: the download is by `pattern:` with `merge-multiple:` (:496-501). D6.2 and D6.3: the task takes `branch` and names its artifacts with it. D6.4: the publisher disables every target. D7.1 `publish-release.yml:9-11`. D7.2 `:14,63-65`. D8.1 `merge-bot-pull-request.yml:5-22` (pull_request_target, PR-number group, `permissions: {}`, hub task SHA-pinned with release comment). D8.2 `.github/dependabot.yml`: github-actions, uv and pip, each declared for main and develop (entries at lines 10-86). D9 pins carry tags, names follow suffix rules. Repo-owned `test-homelab-runner.yml:3-4,14-19,25` is dispatch only, read-only, actor gated, no D-guarantee affected.

**5B.** S1 N/A. S2/S3: validation runs, aggregator success. S4: success, nothing published. S7: main stable, develop prerelease, no assets. S8: hub plan fails. S10: validate-release fails. S14 hub path. S5, S6, S9, S11-S13, S15, S16 N/A.

## Defects (most severe first)

None.

## Drift Findings

- python.version.consistent: VPS targets 3.12 (deliberate, system interpreter) with no registry record.
- python.version.consistent: CloudInit, USBDev and Notify `[project]` pyprojects set target/checker versions. Values agree with each `requires-python`.
- readme-structure: Pester, GoAccess and rsync (`host-install/services/test-install-guards.sh:162`) absent from 3rd Party Tools.
- python-directories: `PhotoCleaner` listed by both callers but not the registry (known, hub 5241).
- recurring-violations: letter miss from the accepted whole-tree prose backlog only. No action beyond fixing files as edited.
- The mechanical run's three `python-directories` findings, quoted above. The `PhotoCleaner` half is tracked at ptr727/ProjectTemplate#5241.
- `.github/workflows/merge-bot-pull-request.yml:11`: the concurrency comment does not cite GOVERNANCE.md "Workflow YAML Conventions" exception (1) by number.
- `.github/workflows/merge-bot-pull-request.yml:7` lacks the `closed` type the catalog caller lists. Inert, since no `delete-branch` input is set.

## Pending Adoption

None.

## Proposed Registry / Spec Updates

- Add `PhotoCleaner` to `pythonDirectories` (hub 5241 already tracks it).
- Extend the Python-line driftNote to cover `VPS` on 3.12, or have the repo move it to the root line.
- `develop` is one unpromoted commit ahead of `main` (a compose file), which is not drift.
