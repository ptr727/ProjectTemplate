# Audit: homeassistant-purpleair

- **Audited branch:** main (`5e41ea4`)
- **Run stamp:** `audit run 2026-12-24T22:19:24Z | hub 309485c4 | main 438acec4`
- **Types:** python, homeassistant (from registry), release workflow model
- **Verdict:** operational
- **Date:** 2026-12-24

Re-audit after the fleet resync to hub release 2.0.1940. The measuring hub checkout is `develop` at `309485c4`. Canonicals are read from `main` at `438acec4`, the release commit. The dimensions were judged by hand from a clone of the audited branch, and a hub file a caller pins was read at `438acec4`. CI pyright now runs strict and the `hassfest` pin names its release tag, so both defects the 2.0.1930 report recorded are closed. This report was later corrected against the same audited commit, per ptr727/ProjectTemplate#5272.

The mechanical run:

```text
audit run 2026-12-24T22:19:24Z | hub 309485c4 | main 438acec4

== homeassistant-purpleair (python, homeassistant; release) @ main@5e41ea4 ==
  DRIFT  intent: WORKFLOW.md last changed 2026-12-24T15:54:58Z on main, and the intent canonical WORKFLOW.md changed later at 2026-12-24T07:58:16-08:00 (de9ba7c) - the copy possibly trails the hub, verify intent per AUDIT.md section 7

1 repo(s) audited; 0 defect/letter/error finding(s).
```

- `repo-config/configure.sh check` (release) reports one mismatch, the `blocked` label description, which is owed fleet-wide per ptr727/ProjectTemplate#5198. Every other checked setting matches.
- The mechanical `intent` line on `WORKFLOW.md` compares last-change dates. The hub change it names, `de9ba7c`, adds the D1.1 rule that a file shipped in a target is that target's input. This repository's adapted copy does not state it. Its one zip holds `custom_components/purpleair` alone (`.github/actions/build-release-asset/action.yml:47`), which the pull request filter lists, so the rule changes nothing the pipeline owes. It is not graded as drift.
- The host gate passed over 10 declared tools, 0 of them layered from the repository's own `host-tools.json`.
- Dependabot: github-actions and devcontainers present. The repository is public, so the self-hosted runner check is N/A.
- The whole-tree prose gate reports 726 violations across 38 files. The fleet rule fixes each as its file is next edited, so the count is not a finding.

## Develop Drift

`develop` vs `main`: ahead 0, behind 424. The two trees are identical, so this is not a drift finding.

## Dimensions

Judged at `main@5e41ea4`.

| Dimension | Letter | Intent | Verdict | Evidence (file:line) |
| --- | --- | --- | --- | --- |
| csharp | N/A | N/A | N/A | No C# project |
| nuget | N/A | N/A | N/A | No NuGet package |
| pypi | N/A | N/A | N/A | No PyPI publish |
| python | miss | pass | operational | Build profile (pip). ruff .ruff.toml:5, coverage pyproject.toml:6. mypy strict over the integration (pyproject.toml:10-14). pyright strict over the integration and tests with stale ignores failing (pyrightconfig.json:2,5-7), run at .github/actions/validate/action.yml:40-45. Letter miss python.pyright.config: mypy `files` leaves out the tests (pyproject.toml:11), which pyright covers. Letter miss python.version.consistent: mypy and pyright set no python_version or pythonVersion although there is no [project] |
| dotnet-publish | N/A | N/A | N/A | No .NET publish |
| hugo | N/A | N/A | N/A | No site |
| docker | N/A | N/A | N/A | No image |
| branch-model | pass | pass | operational | Config check reports no ruleset mismatch. Aggregator .github/workflows/test-pull-request.yml:105. Trees identical (ahead 0) |
| carried-scope | pass | pass | operational | Mechanical audit clean |
| repo-setup | pass | pass | operational | Audit clean. Known label FAIL only (hub issue 5198). .github/dependabot.yml:15-73 dual-targets devcontainers, github-actions and pip |
| runtime-secrets | N/A | N/A | N/A | No secrets or env files in the tree |
| file-naming | pass | pass | operational | scripts/develop, fix, init-config, lint, setup |
| verbatim-tree | pass | pass | operational | Audit against hub main clean |
| linter-parity | pass | pass | operational | .pre-commit-config.yaml:8-49 runs ruff, mypy, pyright, prose and eol gates matching the catalog calls |
| recurring-violations | miss | pass | operational | Known prose backlog (726 findings in 38 files), for example pyproject.toml:20,22 and custom_components/purpleair/sensor.py:91,93 |
| readme-structure | miss | pass | operational | The Releases sub-section holds shields only and no sentence saying when a release happens (README.md:21-26). spec/readme-structure.md item 2 requires one (dispatch-only: on demand) |
| workflow (WORKFLOW.md 5A/5B) | miss | pass | operational | The applicable D-guarantees and the S traces hold, see below. Letter misses are the concurrency-comment drift findings |
| homeassistant | pass | pass | operational | Release-only distribution: .github/workflows/publish-release.yml:87-102. Pip plus requirements*.txt and standalone configs. Mypy strict run by the hub validator from the venv (pyproject.toml:12). hacs.json:3 matches .github/ha-test-versions.json:4 |

**5A.** D1.1/D1.4: filter lists shipped inputs only (`.github/workflows/test-pull-request.yml:38-42`), smoke gated at `:86`. D1.2: validate unconditional (`:66-79`), with the repo hook. D1.3: smoke true (`:91`), upload gated in the hub task. D1.5: aggregator needs all four (`:107-108`). D1.6: `.codecov.yml:10,13`, token mapped (publish-release.yml:70). D1.9: test-matrix from `.github/actions/ha-test-matrix`. D2.1: the plan runs first and the release job gates on it (publish-release.yml:33-39,83-86). The hub validate-release job gates the build. D2.2 and D2.5: `ptr727/ProjectTemplate@438acec4:.github/workflows/build-release-task.yml:142-175`. D2.3: `ptr727/ProjectTemplate@438acec4:.github/workflows/publish-plan-task.yml:67-73`. D2.4: the callers pass `test-matrix` alone, and the hub fails a run given `test-matrix-file` as well (`ptr727/ProjectTemplate@438acec4:.github/workflows/validate-task.yml:162-164`). D3.1: one branch per run (publish-release.yml:93,95). D3.2 and D3.3: version.json:3-6. D3.4 and D3.5: N/A, no registry target and no wrapped upstream. D4.1: dispatch term on the release job (publish-release.yml:83-86). Weekly schedule validates only (`:15-16`). D6.1: build-release-asset hook (publish-release.yml:98). D5.1 to D5.3 and D5.5: the hub release task holds the `release-asset-*` delete (`ptr727/ProjectTemplate@438acec4:.github/workflows/build-release-task.yml:627-653`). It is gated on `expect_release_assets` and the release create condition (:633). It follows the download and the release create. It is best-effort (:637-652) and deletes by the branch-scoped name prefix alone (:645). D5.4: each `upload-artifact` in the task and its default leaves sets `retention-days: 1`. D5.6: N/A, no deploy destination. D6.1: the download is by `pattern:` with `merge-multiple:` (:496-501). D7.1: ref group with a per-run schedule suffix (`publish-release.yml:22-24`). D8.1: merge-bot-pull-request.yml:5-30. D8.2: Each ecosystem targets main and develop (`.github/dependabot.yml:15-73`). Codegen is N/A. D8.4: the publisher's actor gate is N/A, since it starts only on a dispatch or the weekly schedule (publish-release.yml:10,15-16). D8.3: tracker branch `ha-version-bump/matrix` base develop (check-ha-version.yml:310-311) matches the merge-bot rule. D9.1 passes the sha-pin gate, and the `hassfest` comment names release tag `2026.11.0`, which is the pinned commit (`.github/actions/validate/action.yml:13`). NuGet, PyPI, Docker and deploy items are N/A.

**5B.** S1 to S4 match (S2 and S3 skip smoke-build). S7, S8, S10, S14 match through the hub tasks at 438acec4. S9 schedule validates only, matching the dispatch-only model. S11 matches. S5, S6, S12, S13, S15, S16 are N/A.

## Defects (most severe first)

None.

## Drift Findings

- python.pyright.config: CI mypy covers `custom_components/purpleair` alone (`pyproject.toml:11`), while each CI checker is to be strict over all first-party code, tests included. Judged drift because CI pyright is strict over the tests.
- No python_version under `[tool.mypy]` (`pyproject.toml:10-14`) and no pythonVersion (`pyrightconfig.json:1-10`). Judgment note: this reads "sets each of the three it configures" as each configured tool's setting.
- `.github/workflows/check-ha-version.yml:17-26` grants GITHUB_TOKEN contents and pull-requests write although its writes use the App token. The sibling vantage-diagnostics copy grants none. Not a named D-guarantee.
- Concurrency comments do not cite a GOVERNANCE.md exception by number: publish-release.yml:22 (2). `check-ha-version.yml:13` has no comment on its `concurrency:` key at all, so nothing cites exception (5).
- README release sentence missing (`README.md:21-26`).
- `.github/workflows/merge-bot-pull-request.yml:11`: the concurrency comment does not cite GOVERNANCE.md "Workflow YAML Conventions" exception (1) by number.
- recurring-violations: letter miss from the whole-tree prose backlog, fixed as files are edited.

## Pending Adoption

None.

## Proposed Registry / Spec Updates

- Delete the registry driftNote "ruff/pyright in standalone .ruff.toml + pyrightconfig.json instead of pyproject.toml (canonicalize)". ha.python.conventions and python.config.placement say this is expected for Home Assistant, not drift. ptr727/ProjectTemplate#5262 tracks this.
- Add a `(files.intent)` driftNote naming `WORKFLOW.md@de9ba7c`, once the maintainer accepts the reading above.
