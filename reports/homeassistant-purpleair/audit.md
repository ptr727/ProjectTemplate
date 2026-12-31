# Audit: homeassistant-purpleair

- **Audited branch:** main (`bf751b6`)
- **Run stamp:** `audit run 2026-12-31T18:27:05Z | hub b1babb7c-dirty | main 7454f11d`
- **Types:** python, homeassistant (from registry), release workflow model
- **Verdict:** conformant
- **Date:** 2026-12-31

Re-audit after the fleet resync to hub release 2.0.2048. It measured `main` at `bf751b6`, and read pinned hub files at `7454f11d`. The run stamp reads `-dirty` because the run came from a hub worktree holding an uncommitted registry edit.

The mechanical run:

```text
audit run 2026-12-31T18:27:05Z | hub b1babb7c-dirty | main 7454f11d

== homeassistant-purpleair (python, homeassistant; release) @ main@bf751b6 ==
  clean (deterministic checks only; no project-type check in spec/project-types.json runs here, and the cross-cutting ones are covered only in part - AUDIT.md section 4)

1 repo(s) audited; 0 defect/letter/error finding(s).
```

- `repo-config/configure.sh check` (release), run 2026-12-31, reports that the configuration matches.
- The hub `repo_gate.py`, run on 2026-12-31 on a clone of the measured commit, reports 0 issues on every check. Its `sha-pin` check read pin shape only there.
- The whole-tree prose gate, run on 2026-12-31, reports 535 violations across 32 files. The fleet rule fixes each as its file is next edited, so the count is not a finding.

## Develop Drift

`develop` vs `main`: ahead 2, behind 438. The two commits change 7 files that `main` does not yet hold. `main` carries no content `develop` lacks, so this is not a drift finding.

## Dimensions

Judged at `main@bf751b6`.

| Dimension | Letter | Intent | Verdict | Evidence (file:line) |
| --- | --- | --- | --- | --- |
| csharp | N/A | N/A | N/A | No C# project |
| nuget | N/A | N/A | N/A | No NuGet package |
| pypi | N/A | N/A | N/A | No PyPI publish |
| python | miss | pass | conformant | Build profile (pip). ruff .ruff.toml:5, coverage pyproject.toml:8. mypy strict over the integration and tests (pyproject.toml:12-17). pyright strict over the same with stale ignores failing (pyrightconfig.json:2,5-7), run at .github/actions/validate/action.yml:40-45. Both name Linux (pyproject.toml:17, pyrightconfig.json:4). Letter miss python.version.consistent: mypy and pyright set no python_version or pythonVersion although there is no [project] |
| dotnet-publish | N/A | N/A | N/A | No .NET publish |
| hugo | N/A | N/A | N/A | No site |
| docker | N/A | N/A | N/A | No image |
| branch-model | pass | pass | conformant | Config check reports no ruleset mismatch. Aggregator .github/workflows/test-pull-request.yml:105. `main` carries no content `develop` lacks |
| carried-scope | pass | pass | conformant | Mechanical audit clean |
| repo-setup | pass | pass | conformant | Audit clean. The config check matches. .github/dependabot.yml:15-65 dual-targets devcontainers, github-actions and pip |
| runtime-secrets | N/A | N/A | N/A | No secrets or env files in the tree |
| file-naming | pass | pass | conformant | scripts/develop, fix, init-config, lint, setup |
| verbatim-tree | pass | pass | conformant | Audit against hub main clean, carried-trees gate 0 issues |
| linter-parity | pass | pass | conformant | .pre-commit-config.yaml:8-49 runs ruff, mypy, pyright, prose and eol gates matching the catalog calls |
| recurring-violations | pass | pass | conformant | Known prose backlog, not graded (535 violations in 32 files), for example pyproject.toml:27,29 and custom_components/ptr727_purpleair/sensor.py:91,93 |
| readme-structure | miss | pass | conformant | The release sentence matches dispatch-only (README.md:49). Letter miss: `3rd Party Tools` (README.md:410) omits `ptr727-aiopurpleair`, the runtime library the integration requires (custom_components/ptr727_purpleair/manifest.json:25) |
| workflow (WORKFLOW.md 5A/5B) | miss | pass | conformant | The applicable D-guarantees and the S traces hold, see below. Letter misses are the concurrency-comment drift findings |
| homeassistant | pass | pass | conformant | Release-only distribution: .github/workflows/publish-release.yml:78-100. Pip plus requirements*.txt and standalone configs. Mypy strict runs from the venv (pyproject.toml:15). hacs.json:3 matches .github/ha-test-versions.json:3 |

**5A.** D1.1/D1.4: the filter lists the zip inputs (`.github/workflows/test-pull-request.yml:38-42`), and the smoke build is gated on it (`:86`). The zip holds the integration directory alone (`.github/actions/build-release-asset/action.yml:47`). D1.2: validate has no `if:` (`:66-79`), with the repo hook. D1.3: smoke true (`:91`), upload gated in the hub task. D1.5: the aggregator needs all four (`:107`). D1.6: `.codecov.yml:10,13`, token mapped (publish-release.yml:67-68). D1.9: test-matrix from `.github/actions/ha-test-matrix`. D2.1: the plan runs first and the release job gates on it (publish-release.yml:31-37,81-84). The hub validate-release job gates the build. D2.2 and D2.5: `ptr727/ProjectTemplate@7454f11d:.github/workflows/build-release-task.yml:142-175`. D2.3: `ptr727/ProjectTemplate@7454f11d:.github/workflows/publish-plan-task.yml:67-72`. D2.4: the callers pass `test-matrix` alone. The hub fails a run given `test-matrix-file` as well (`ptr727/ProjectTemplate@7454f11d:.github/workflows/validate-task.yml:161-163`). D3.1: one branch per run (publish-release.yml:91-93). D3.2 and D3.3: version.json:3-6. D3.4 and D3.5: N/A, no registry target and no wrapped upstream. D4.1: dispatch term on the release job (publish-release.yml:81-84). The weekly schedule validates only (`:13-14`). D5.1 to D5.3 and D5.5: the hub release task holds the `release-asset-*` delete (`ptr727/ProjectTemplate@7454f11d:.github/workflows/build-release-task.yml:634-655`). It is gated on `expect_release_assets` and the release create condition (:635). It follows the download and the release create. It is best-effort (:639-655) and deletes by the branch-scoped name prefix alone (:647). D5.4: each `upload-artifact` in the task and its default leaves sets `retention-days: 1`. D5.6: N/A, no deploy destination. D6.1: build-release-asset hook (publish-release.yml:96), and the download is by `pattern:` with `merge-multiple:` (:496-502). D7.1: ref group with a per-run schedule suffix (`publish-release.yml:20-22`). D8.1: merge-bot-pull-request.yml:5-30. D8.2: each ecosystem targets main and develop (`.github/dependabot.yml:15-65`). Codegen is N/A. D8.3: tracker branch `ha-version-bump/matrix` with base develop (check-ha-version.yml:260-261) matches the merge-bot rule (merge-bot-pull-request.yml:27). D8.4: N/A, the publisher starts only on a dispatch or the weekly schedule (publish-release.yml:5-14). D9.1: every `uses:` is SHA-pinned. The `hassfest` comment names release tag `2026.11.0`, which is the pinned commit (`.github/actions/validate/action.yml:13`). NuGet, PyPI, Docker and deploy items are N/A.

**5B.** S1 to S4 match (S2 and S3 skip smoke-build). S7, S8, S10 and S14 match through the hub tasks at `7454f11d`. S9 schedule validates only, matching the dispatch-only model. S11 matches. S5, S6, S12, S13 and S15 to S17 are N/A.

## Defects (most severe first)

None.

## Drift Findings

- No python_version under `[tool.mypy]` (`pyproject.toml:12-17`) and no pythonVersion (`pyrightconfig.json:1-10`). Judgment note: this reads "sets each of the three it configures" as each configured tool's setting.
- `.github/workflows/check-ha-version.yml:21-23` grants GITHUB_TOKEN contents and pull-requests write although its writes use the App token. Not a named D-guarantee.
- `.github/workflows/publish-release.yml:16-21`: the concurrency comment does not cite GOVERNANCE.md "Workflow YAML Conventions" exception (2) by number.
- `.github/workflows/check-ha-version.yml:10` has no comment on its `concurrency:` key, so nothing cites exception (5).
- `.github/workflows/merge-bot-pull-request.yml:9-11`: the concurrency comment does not cite exception (1) by number.
- readme-structure: the `3rd Party Tools` list (README.md:410) omits `ptr727-aiopurpleair`, the integration's runtime library.

## Pending Adoption

None.

## Proposed Registry / Spec Updates

None.
