# Audit: homeassistant-vantage-diagnostics

- **Audited branch:** main (`bdb439a`)
- **Run stamp:** `audit run 2026-12-24T22:19:24Z | hub 309485c4 | main 438acec4`
- **Types:** python, homeassistant (from registry), release workflow model
- **Verdict:** operational
- **Date:** 2026-12-24

Re-audit after the fleet resync to hub release 2.0.1940. The measuring hub checkout is `develop` at `309485c4`. Canonicals are read from `main` at `438acec4`, the release commit. The dimensions were judged by hand from a clone of the audited branch, and a hub file a caller pins was read at `438acec4`. CI pyright now runs strict and the `hassfest` pin names its release tag, so both defects the 2.0.1930 report recorded are closed. This report was later corrected against the same audited commit, per ptr727/ProjectTemplate#5272.

The mechanical run:

```text
audit run 2026-12-24T22:19:24Z | hub 309485c4 | main 438acec4

== homeassistant-vantage-diagnostics (python, homeassistant; release) @ main@bdb439a ==
  clean (deterministic checks only; no project-type check in spec/project-types.json runs here, and the cross-cutting ones are covered only in part - AUDIT.md section 4)

1 repo(s) audited; 0 defect/letter/error finding(s).
```

- `repo-config/configure.sh check` (release) reports one mismatch, the `blocked` label description, which is owed fleet-wide per ptr727/ProjectTemplate#5198. Every other checked setting matches.
- The host gate passed over 10 declared tools, 0 of them layered from the repository's own `host-tools.json`.
- Dependabot: github-actions and devcontainers present. The repository is public, so the self-hosted runner check is N/A.
- The whole-tree prose gate reports 0 violations across 0 files. The fleet rule fixes each as its file is next edited, so the count is not a finding.

## Develop Drift

`develop` vs `main`: ahead 0, behind 51. The two trees are identical, so this is not a drift finding.

## Dimensions

Judged at `main@bdb439a`.

| Dimension | Letter | Intent | Verdict | Evidence (file:line) |
| --- | --- | --- | --- | --- |
| csharp | N/A | N/A | N/A | No C# project |
| nuget | N/A | N/A | N/A | No NuGet package |
| pypi | N/A | N/A | N/A | No PyPI publish |
| python | miss | pass | operational | Build profile (pip), all config in pyproject.toml: coverage :6, mypy strict over the integration and tests :9-14, pyright strict over both with stale ignores failing :21-30, ruff :37-39. CI runs pyright at .github/actions/validate/action.yml:40-45. Letter miss python.version.consistent: no mypy python_version or pyright pythonVersion without a [project] table |
| dotnet-publish | N/A | N/A | N/A | No .NET publish |
| hugo | N/A | N/A | N/A | No site |
| docker | N/A | N/A | N/A | No image |
| branch-model | pass | pass | operational | Config check reports no ruleset mismatch. Aggregator .github/workflows/test-pull-request.yml:103. Trees identical (ahead 0) |
| carried-scope | pass | pass | operational | Mechanical audit clean |
| repo-setup | pass | pass | operational | Audit clean. Known label FAIL only (hub issue 5198). .github/dependabot.yml:16-97 dual-targets devcontainers, github-actions and pip |
| runtime-secrets | N/A | N/A | N/A | No secrets or env files in the tree |
| file-naming | pass | pass | operational | scripts/develop, fix, init-config, lint, setup |
| verbatim-tree | pass | pass | operational | Audit against hub main clean |
| linter-parity | pass | pass | operational | .pre-commit-config.yaml:8-49 runs ruff, mypy, pyright, prose and eol gates matching the catalog calls |
| recurring-violations | pass | pass | operational | Whole-tree prose gate: 0 violations |
| readme-structure | miss | pass | operational | No release-timing sentence under Releases (README.md:21-25). README.md:311 cites 'AUDIT.md section 4', and the carried AUDIT.md has unnumbered sections, settings being under 'General Settings and Rulesets' (AUDIT.md:11) |
| workflow (WORKFLOW.md 5A/5B) | miss | pass | operational | The applicable D-guarantees and the S traces hold, see below. Letter misses are the concurrency-comment drift findings |
| homeassistant | pass | pass | operational | Release-only: .github/workflows/publish-release.yml:87-102. Pip plus requirements*.txt, custom_components layout. Mypy strict (pyproject.toml:12). hacs.json:3 matches .github/ha-test-versions.json:4 |

**5A.** D1.1/D1.4: `.github/workflows/test-pull-request.yml:38-43` lists integration, hacs.json, version.json and actions. Smoke gated at `:86`. D1.2: validate unconditional (`:66-79`). D1.3: smoke true (`:91`). D1.5: `:105-107`, results read through env. D1.6: the token is mapped (test-pull-request.yml:73-74) and the statuses are informational (`.codecov.yml:10,13`). D1.9: the test matrix comes from the `ha-test-matrix` action (test-pull-request.yml:61,79). D2.1: the plan runs first and the release job gates on it (publish-release.yml:33-39,83-86). The hub validate-release job gates the build. D2.2 and D2.5: `ptr727/ProjectTemplate@438acec4:.github/workflows/build-release-task.yml:142-175`. D2.3: `ptr727/ProjectTemplate@438acec4:.github/workflows/publish-plan-task.yml:67-73`. D2.4: the callers pass `test-matrix` alone, and the hub fails a run given `test-matrix-file` as well (`ptr727/ProjectTemplate@438acec4:.github/workflows/validate-task.yml:162-164`). D3.1: one branch per run (publish-release.yml:93,95). D3.2 and D3.3: version.json:2-5. D3.4 and D3.5: N/A, no registry target and no wrapped upstream. D4.1: dispatch term on the release job (publish-release.yml:83-86), schedule validates only (`:15-16`). D6.1: hook asset (`:98`). D5.1 to D5.3 and D5.5: the hub release task holds the `release-asset-*` delete (`ptr727/ProjectTemplate@438acec4:.github/workflows/build-release-task.yml:627-653`). It is gated on `expect_release_assets` and the release create condition (:633). It follows the download and the release create. It is best-effort (:637-652) and deletes by the branch-scoped name prefix alone (:645). D5.4: each `upload-artifact` in the task and its default leaves sets `retention-days: 1`. D5.6: N/A, no deploy destination. D6.1: the download is by `pattern:` with `merge-multiple:` (:496-501). D7.1: `publish-release.yml:22-24`. D7 and least privilege: check-ha-version.yml:15,22 grant nothing to GITHUB_TOKEN. D8.1: merge-bot-pull-request.yml:5-29. D8.2: Each ecosystem targets main and develop (`.github/dependabot.yml:16-97`). Codegen is N/A. D8.3: the tracker branch `ha-version-bump/matrix` on develop (check-ha-version.yml:276-277) matches the merge-bot rule (merge-bot-pull-request.yml:26). D8.4: the publisher's actor gate is N/A, since it starts only on a dispatch or the weekly schedule (publish-release.yml:10,15-16). D9.1 passes the sha-pin gate, and the `hassfest` comment names release tag `2026.11.0`, which is the pinned commit (`.github/actions/validate/action.yml:13`). NuGet, PyPI, Docker and deploy items are N/A.

**5B.** S1 to S4 match. S7, S8, S10, S14 match through the hub tasks at 438acec4. S9 schedule validates only. S11 matches (merge-bot rule at merge-bot-pull-request.yml:26). S5, S6, S12, S13, S15, S16 are N/A.

## Defects (most severe first)

None.

## Drift Findings

- No python_version (`pyproject.toml:9-14`) or pythonVersion (`:21-30`), same judgment note.
- Concurrency comments do not cite a GOVERNANCE.md exception by number: publish-release.yml:22 (2). `check-ha-version.yml:11` has no comment on its `concurrency:` key at all, so nothing cites exception (5).
- README: no release-timing sentence (`README.md:21-25`). Stale "AUDIT.md section 4" pointer (`README.md:311`).

## Pending Adoption

None.

## Proposed Registry / Spec Updates

None.
