# Audit: Blog

- **Audited branch:** main (`254baf0`)
- **Run stamp:** `audit run 2026-12-31T18:22:40Z | hub 7454f11d`
- **Types:** hugo, source-only, python, host-secrets (from registry), release workflow model
- **Verdict:** not conformant
- **Date:** 2026-12-31

Re-audit after the fleet resync to hub release 2.0.2048. It measured `main` at `254baf0`.

The mechanical run:

```text
audit run 2026-12-31T18:22:40Z | hub 7454f11d

== Blog (hugo, source-only, python, host-secrets; release) @ main@254baf0 ==
  clean (deterministic checks only; no project-type check in spec/project-types.json runs here, and the cross-cutting ones are covered only in part - AUDIT.md section 4)

1 repo(s) audited; 0 defect/letter/error finding(s).
```

- `repo-config/configure.sh check` (release), run 2026-12-31, reports that the configuration matches.
- The host gate passed over 11 declared tools, 1 of them layered from the repository's own `host-tools.json`.
- The hub `sha-pin` gate run without the repository's exclusion reports 5 issues, all in workflows under the vendored `themes/PaperMod/.github/`. The repository's callers exclude `themes/*/**` (`.github/workflows/test-pull-request.yml:28-29`), and GitHub runs no nested workflow, so this is not a finding.
- Dependabot: github-actions present. The repository is public, so the self-hosted runner check is N/A.
- The whole-tree prose gate reports 1680 violations across 73 files. The fleet rule fixes each as its file is next edited, so the count is not a finding.

## Develop Drift

`develop` vs `main`: ahead 0, behind 69. The two trees are identical, so this is not a drift finding.

## Dimensions

Judged at `main@254baf0`.

| Dimension | Letter | Intent | Verdict | Evidence (file:line) |
| --- | --- | --- | --- | --- |
| csharp | N/A | N/A | N/A | Not a declared type. |
| nuget | N/A | N/A | N/A | Not a declared type. |
| pypi | N/A | N/A | N/A | Not a declared type. |
| python | miss | miss | not-conformant | python.pyright.config: `checks/` is lint-only and its `[tool.mypy]` sets no `strict` (`checks/pyproject.toml:9-12`), while CI type-checks it with mypy. It also ignores the missing imports of the first-party `normalize_media` module (`checks/pyproject.toml:28-30`). `scripts/` sets `strict = true` (`scripts/pyproject.toml:14`). Otherwise pass: ruff, versions 3.14 (`checks/pyproject.toml:4,10,15`, `scripts/pyproject.toml:4,10,19`), platform named, coverage. A registry driftNote keeps the retired `capture/` scripts outside the declared directories. |
| dotnet-publish | N/A | N/A | N/A | Not a declared type. |
| hugo | pass | pass | conformant | All nine checks: strict build `deploy/make-release.sh:299`, same script in `validate/action.yml:82` and `deploy/action.yml:83`. URL floors `checks/url_parity_gate.py:19,55`. Output ignored `.gitignore:5-6`. Pin and checksum `install-hugo/action.yml:26-33`. Theme ref `themes/README.md:12`. Environment bound at `ptr727/ProjectTemplate@7454f11d:.github/workflows/deploy-site-task.yml:96-101`. Atomic `deploy/make-release.sh:350-369,447-455`. Verify `checks/check-live-urls.sh:649-699`. Retention `OPERATIONS.md:170-178` with no-op prune `deploy/action.yml:88-92`. |
| docker | N/A | N/A | N/A | Not a declared type. |
| branch-model | pass | pass | conformant | Config check of 2026-12-31 (live rulesets against composed payloads) reports a match. |
| carried-scope | pass | pass | conformant | Mechanical audit: no hub-only or retired file. |
| repo-setup | pass | pass | conformant | Mechanical audit and config check: required secrets present, none forbidden. |
| runtime-secrets | pass | pass | conformant | `.gitignore:38-40`, `.secrets/README.md`. Real env files are host-side with one shared tracked template. |
| file-naming | pass | pass | conformant | Mechanical audit reports no name break. |
| verbatim-tree | pass | pass | conformant | Mechanical audit clean, and the carried-trees gate reports 0 issues. |
| linter-parity | pass | pass | conformant | `cspell.json:3`, root `.markdownlint-cli2.jsonc`, `.editorconfig:21`. CI reaches them through hub validate-task. Hook calls match the fleet form at `.pre-commit-config.yaml:33,38`. |
| recurring-violations | pass | pass | conformant | `.editorconfig:21,51`, `.gitattributes:5,8-9`, `cspell.json:3` (en-US). Whole-tree prose violations are the known backlog, not graded. |
| readme-structure | miss | pass | conformant | `README.md:18-21`: no sentence saying when a release happens (spec item 2). `README.md:215`: 3rd Party Tools omits rsync, which `deploy/make-release.sh:389` runs and `deploy/README.md:12` lists as required. |
| workflow (WORKFLOW.md 5A/5B) | miss | pass | conformant | See 5A and 5B below. The letter miss is the merge-bot `types` list (`.github/workflows/merge-bot-pull-request.yml:7`). |
| source-only | pass | pass | conformant | Release is tag plus source: `publish-release.yml:55-76` (`expect_release_assets: false`). `version.json` retained. |
| host-secrets | pass | pass | conformant | `deploy/make-release.sh:80-81` sources the carried `lib/fleet/sh/secrets.sh`. Carried copy passes the carried-trees gate. |

**5A.** D1.2/D1.5 `test-pull-request.yml:19-21,43-47`. D2.1 (deploy) `deploy-site.yml:27-40` ref gate first. D2.3 `publish-release.yml:20-26` via hub plan. D4.1 dispatch only (`publish-release.yml:6-7`), publish gated on plan and validate (`:55-60`). D4.3 `:76`. D4.6 `deploy/action.yml:98-111`. D5.1 to D5.3 and D5.5: the hub release task holds the `release-asset-*` delete (`ptr727/ProjectTemplate@7454f11d:.github/workflows/build-release-task.yml:634-655`). It is gated on `expect_release_assets` and the release create condition (:635), so it is skipped on this caller. It is best-effort (:638-655) and deletes by the branch-scoped name prefix alone (:647). D5.4: each `upload-artifact` in the task and its default leaves sets `retention-days: 1`. D5.6 `OPERATIONS.md:170-178`. D6.1: the download is by `pattern:` with `merge-multiple:` (`build-release-task.yml:495-501` in the hub). D7.1 `publish-release.yml:10-12`, deploy group per environment `deploy-site.yml:14-17`. D7.2 `publish-release.yml:14,62-64`, `deploy-site.yml:19,31`. D8.1 `merge-bot-pull-request.yml:5-24` (pull_request_target, PR-number group, `permissions: {}`, hub task SHA-pinned with release comment). D8.2 `.github/dependabot.yml:9-75`: github-actions (including composite actions), pip and docker, each on main and develop. D9 pins carry tags. Names follow suffix rules. Multi-line bash opens with `set -Eeuo pipefail`.

**5B.** S1 N/A (no build-release target). S2/S3: validation runs, aggregator success. S4: success, nothing published. S7: dispatch from main gives a stable release, develop a prerelease. S8: hub plan fails. S10: validate-release fails. S12: ref gate, validate, hub deploy installs, flips, verifies. No tag. S13: production from another ref fails at `deploy-site.yml:36-39`, validate and deploy skipped. S14 hub path. S5, S6, S9, S11, S15, S16 N/A. S17 N/A, no main-only validator job.

## Defects (most severe first)

- python.pyright.config: observed `checks/` type-checked in CI by non-strict mypy (`checks/pyproject.toml:9-12`), with `ignore_missing_imports` on `normalize_media`, which is `scripts/normalize_media.py` and is imported at `checks/tests/test_media_metadata_gate.py:21` (`checks/pyproject.toml:28-30`). Expected: each CI checker runs strict, in the lint-only profile as in the build profile, and first-party code is never excepted. Fix: `strict = true` under that table, a `mypy_path` entry naming `scripts/`, and then drop that override so mypy reads the module.

## Drift Findings

- readme-structure: `README.md:18-21` missing cadence sentence.
- readme-structure: rsync absent from 3rd Party Tools (`README.md:215`).
- `.github/workflows/merge-bot-pull-request.yml:7` lacks the `closed` type the catalog caller lists. Inert, since no `delete-branch` input is set.

## Pending Adoption

None.

## Proposed Registry / Spec Updates

None.
