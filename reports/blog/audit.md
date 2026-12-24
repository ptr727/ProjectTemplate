# Audit: Blog

- **Audited branch:** main (`2c9d958`)
- **Run stamp:** `audit run 2026-12-24T04:17:13Z | hub 1753ab2d | main 274ca2fd`
- **Types:** hugo, source-only, python, host-secrets (from registry), release workflow model
- **Verdict:** not operational
- **Date:** 2026-12-23

Re-audit after the fleet resync to hub release 2.0.1930. The measuring hub checkout is `develop` at `1753ab2d`. That commit holds the registry corrections and the review gate fix. Canonicals are read from `main` at `274ca2fd`. The dimensions were judged by hand from a clone of the audited branch. This report was later corrected against the same audited commit, per ptr727/ProjectTemplate#5250.

The mechanical run:

```text
audit run 2026-12-24T04:17:13Z | hub 1753ab2d | main 274ca2fd

== Blog (hugo, source-only, python, host-secrets; release) @ main@2c9d958 ==
  DRIFT  python-directories: 7 tracked .py file(s) sit outside every expected directory (checks, scripts): capture/build_golden.py, capture/build_redirects.py, capture/classify.py, capture/clean_content.py, capture/enumerate_media.py and 2 more

1 repo(s) audited; 0 defect/letter/error finding(s).
```

- `repo-config/configure.sh check` (release) reports one mismatch, the `blocked` label description, which is owed fleet-wide per ptr727/ProjectTemplate#5198. Every other checked setting matches.
- The host gate passed over 11 declared tools, 1 of them layered from the repository's own `host-tools.json`.
- The hub `sha-pin` gate run without the repository's exclusion reports 5 issues, all in workflows under the vendored `themes/PaperMod/.github/`. The repository's callers exclude `themes/*/**` (`.github/workflows/test-pull-request.yml:28-29`), and GitHub runs no nested workflow, so this is not a finding.
- Dependabot: github-actions present. The repository is public, so the self-hosted runner check is N/A.
- The whole-tree prose gate reports 1684 violations across 73 files. The fleet rule fixes each as its file is next edited, so the count is not a finding.

## Develop Drift

`develop` vs `main`: ahead 0, behind 61. The two trees are identical, so this is not a drift finding.

## Dimensions

Judged at `main@2c9d958`.

| Dimension | Letter | Intent | Verdict | Evidence (file:line) |
| --- | --- | --- | --- | --- |
| csharp | N/A | N/A | N/A | Not a declared type. |
| nuget | N/A | N/A | N/A | Not a declared type. |
| pypi | N/A | N/A | N/A | Not a declared type. |
| python | miss | miss | not-operational | `scripts/pyproject.toml` with `scripts/requirements.txt` is build profile by python.profile.detect, yet `[tool.mypy]` sets no `strict` (`scripts/pyproject.toml`, mypy table) and pyright is `standard`. python.pyright.config requires the CI checker to run strict. Otherwise pass: ruff, versions 3.14 in `checks/pyproject.toml:4,10,15` and `scripts/pyproject.toml`, platform named, coverage. |
| dotnet-publish | N/A | N/A | N/A | Not a declared type. |
| hugo | pass | pass | operational | All nine checks: strict build `deploy/make-release.sh:299`, same script in `validate/action.yml:82` and `deploy/action.yml:83`. URL floors `checks/url_parity_gate.py:19,55`. Output ignored `.gitignore:5-6`. Pin and checksum `install-hugo/action.yml:26-33`. Theme ref `themes/README.md:12`. Environment `ptr727/ProjectTemplate@aae843c9` `deploy-site-task.yml:75,101`. Atomic `deploy/make-release.sh:350-369,451-454`. Verify `checks/check-live-urls.sh:647-681`. Retention `OPERATIONS.md:170-178` with no-op prune `deploy/action.yml:89-92`. |
| docker | N/A | N/A | N/A | Not a declared type. |
| branch-model | pass | pass | operational | Config check (live rulesets against composed payloads): the only FAIL is the fleet-wide `blocked` label (hub 5198). |
| carried-scope | pass | pass | operational | Mechanical audit: no hub-only or retired file. |
| repo-setup | pass | pass | operational | Mechanical audit and config check: required secrets present, none forbidden. |
| runtime-secrets | pass | pass | operational | `.gitignore:38-40`, `.secrets/README.md`. Real env files are host-side with one shared tracked template. |
| file-naming | pass | pass | operational | Mechanical audit reports no name break. |
| verbatim-tree | pass | pass | operational | Mechanical audit clean against hub main (the gate note against develop is expected). |
| linter-parity | pass | pass | operational | `cspell.json:3`, root `.markdownlint-cli2.jsonc`, `.editorconfig:21`. CI reaches them through hub validate-task. Hook calls match the fleet form at `.pre-commit-config.yaml:35,40`. |
| recurring-violations | miss | pass | operational | `.editorconfig:21,51`, `.gitattributes:5,8-9`, `cspell.json:3` (en-US). Whole-tree prose backlog remains (accepted, fixed as files are edited). |
| readme-structure | miss | pass | operational | `README.md:18-21`: no sentence saying when a release happens (spec item 2). `README.md:215`: 3rd Party Tools omits rsync, which `deploy/make-release.sh:389` runs and `deploy/README.md:12` lists as required. |
| workflow (WORKFLOW.md 5A/5B) | miss | pass | operational | See 5A and 5B below. |
| source-only | pass | pass | operational | Release is tag plus source: `publish-release.yml:55-76` (`expect_release_assets: false`). `version.json` retained. |
| host-secrets | pass | pass | operational | `deploy/make-release.sh:80-81` sources the carried `lib/fleet/sh/secrets.sh`. Carried copy passes the carried-trees gate. |

**5A.** D1.2/D1.5 `test-pull-request.yml:19-21,43-47`. D2.1 (deploy) `deploy-site.yml:27-40` ref gate first. D2.3 `publish-release.yml:20-30` via hub plan. D4.1 dispatch only (`publish-release.yml:6-7`), publish gated on plan and validate (`:55-60`). D4.3 `:76`. D4.6 `deploy/action.yml:98-111`. D5.6 `OPERATIONS.md:170-178`. D7.1 `publish-release.yml:10-12`, deploy group per environment `deploy-site.yml:14-17`. D7.2 `publish-release.yml:14,62-64`, `deploy-site.yml:19,31`. D8.1 `merge-bot-pull-request.yml:5-22` (pull_request_target, PR-number group, `permissions: {}`, hub task SHA-pinned with release comment). D8.2 `.github/dependabot.yml:9-73`: github-actions (including composite actions), pip and docker, each on main and develop. D9 pins carry tags. Names follow suffix rules. multi-line bash opens with `set -Eeuo pipefail`.

**5B.** S1 N/A (no build-release target). S2/S3: validation runs, aggregator success. S4: success, nothing published. S7: dispatch from main gives a stable release, develop a prerelease. S8: hub plan fails. S10: validate-release fails. S12: ref gate, validate, hub deploy installs, flips, verifies. No tag. S13: production from another ref fails at `deploy-site.yml:36-39`, validate and deploy skipped. S14 hub path. S5, S6, S9, S11, S15, S16 N/A.

## Defects (most severe first)

- python.pyright.config: observed `scripts/` (build profile) type-checked by non-strict mypy in CI. Expected strict. Fix: `strict = true` under `[tool.mypy]` in `scripts/pyproject.toml`, or change the directory's profile. Caveat: the file calls itself tool configuration only, and it is build profile just because `requirements.txt` sits beside it.

## Drift Findings

- readme-structure: `README.md:18-21` missing cadence sentence.
- readme-structure: rsync absent from 3rd Party Tools (`README.md:215`).
- recurring-violations: letter miss from the accepted whole-tree prose backlog only. No action beyond fixing files as edited.
- The mechanical run's `python-directories` finding, quoted above. A registry driftNote covers the `capture/` tree.
- `.github/workflows/merge-bot-pull-request.yml:7` lacks the `closed` type the catalog caller lists. Inert, since no `delete-branch` input is set.

## Pending Adoption

None.

## Proposed Registry / Spec Updates

None. The `capture/` python-directories drift is covered by the existing driftNote.
