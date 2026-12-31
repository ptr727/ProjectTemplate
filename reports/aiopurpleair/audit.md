# Audit: aiopurpleair

- **Audited branch:** main (`92eaa7e`)
- **Run stamp:** `audit run 2026-12-31T18:27:05Z | hub b1babb7c-dirty | main 7454f11d`
- **Types:** python, pypi (from registry), release workflow model
- **Verdict:** conformant
- **Date:** 2026-12-31

Re-audit after the fleet resync to hub release 2.0.2048. It measured `main` at `92eaa7e`, and read pinned hub files at `7454f11d`. The run stamp reads `-dirty` because the run came from a hub worktree holding an uncommitted registry edit.

The mechanical run:

```text
audit run 2026-12-31T18:27:05Z | hub b1babb7c-dirty | main 7454f11d

== aiopurpleair (python, pypi; release) @ main@92eaa7e ==
  clean (deterministic checks only; no project-type check in spec/project-types.json runs here, and the cross-cutting ones are covered only in part - AUDIT.md section 4)

1 repo(s) audited; 0 defect/letter/error finding(s).
```

- `repo-config/configure.sh check` (release), run 2026-12-31, reports that the configuration matches.
- The hub `repo_gate.py`, run on 2026-12-31 on a clone of the measured commit, reports 0 issues on every check. Its `sha-pin` check read pin shape only there.
- The whole-tree prose gate, run on 2026-12-31, reports 186 violations across 24 files. The fleet rule fixes each as its file is next edited, so the count is not a finding.

## Develop Drift

`develop` vs `main`: ahead 1, behind 284, against the measured commit. The one commit changes 4 files that `main` does not yet hold. `main` carries no content `develop` lacks, so this is not a drift finding.

## Dimensions

Judged at `main@92eaa7e`.

| Dimension | Letter | Intent | Verdict | Evidence (file:line) |
| --- | --- | --- | --- | --- |
| csharp | N/A | N/A | N/A | No C# project |
| nuget | N/A | N/A | N/A | No NuGet package |
| pypi | pass | pass | conformant | OIDC push from the caller's own job, no token: .github/workflows/publish-release.yml:97-146 (environment pypi :101-102, id-token write :106, skip-existing :124). Default hub leaf keeps expect_release_assets at its default: .github/workflows/publish-release.yml:72-91 |
| python | miss | pass | conformant | Build profile. ruff, strict mypy and strict pyright over src, tests and scripts, stale ignores failing: pyproject.toml:71-107. Pyright runs in CI through .github/actions/validate/action.yml:23-25. Coverage addopts pyproject.toml:122, floor 100 :131. Letter miss python.version.consistent: with a [project] table (requires-python pyproject.toml:11, matching .python-version:1) it still sets ruff target-version :73, mypy python_version :95 and pyright pythonVersion :103. All three say 3.13, so intent holds |
| dotnet-publish | N/A | N/A | N/A | No .NET publish |
| hugo | N/A | N/A | N/A | No site |
| docker | N/A | N/A | N/A | No image |
| branch-model | pass | pass | conformant | Config check reports no ruleset mismatch. Aggregator name .github/workflows/test-pull-request.yml:106. `main` carries no content `develop` lacks |
| carried-scope | pass | pass | conformant | Mechanical audit clean |
| repo-setup | pass | pass | conformant | Audit clean on secrets and environment. The config check matches. Dependabot dual-targets uv and github-actions: .github/dependabot.yml:17-63 |
| runtime-secrets | pass | pass | conformant | No in-repo secrets directory. Host-scoped live-test env file follows the naming form (tests/test_live_env.py:36). Tracked template .env.test.example. .gitignore:29-30 |
| file-naming | pass | pass | conformant | scripts/generate_openapi.py |
| verbatim-tree | pass | pass | conformant | Audit against hub main clean, carried-trees gate 0 issues |
| linter-parity | pass | pass | conformant | Hooks run ruff, mypy, pyright, then the prose and eol gates matching the catalog calls: .pre-commit-config.yaml:8-63. CI runs pyright via the validate hook |
| recurring-violations | pass | pass | conformant | Whole-tree prose backlog (186 violations in 24 files), and typographic quotes in the generated spec docs/purpleair-openapi.yaml:143,156. Known backlog, not graded |
| readme-structure | miss | pass | conformant | Release sentence matches bot-push (README.md:19). Section order and closing License hold (README.md:5,48,78,98,341,348,360,399,406). Letter miss: `3rd Party Tools` (README.md:360) omits `dorny/paths-filter`, which `.github/workflows/test-pull-request.yml:47` runs. Inline links remain (README.md:46,322,354,404) |
| workflow (WORKFLOW.md 5A/5B) | miss | pass | conformant | See 5A and 5B. The letter miss is the merge-bot concurrency comment below |

**5A.** D1.1 and D1.4: the `changes` job lists every file the wheel and the source package ship (`.github/workflows/test-pull-request.yml:31-58`, `pyproject.toml` hatch targets). The smoke build is gated on it (`:77-80`). D1.5: the aggregator needs `changes`, `validate` and `smoke-build`, and accepts a skipped smoke build alone (`:105-125`). D1.2, D1.3 (smoke: true), D1.6, D1.8 and D1.9 pass. The python-versions input is equal in both workflows (test-pull-request.yml:69,96, publish-release.yml:64,91). D2 runs in the hub plan and release tasks. D3.1: one branch per run (publish-release.yml:82-83). D3.2 and D3.3: version.json:3-6. D3.4: the hub PyPI leaf builds the `X.Y.Z` core and appends `.dev0` on develop alone (`ptr727/ProjectTemplate@7454f11d:.github/actions/pypi-build-default/action.yml:79-102`). D3.5: N/A, no wrapped upstream. D4.1: the push paths match the pull request filter (`publish-release.yml:19-30`), with the plan gate at :46-52. D5.1 to D5.3: the PyPI artifact is deleted after its download (publish-release.yml:112-146, gated at :129). D5.1 to D5.3 and D5.5: the hub release task holds the `release-asset-*` delete (`ptr727/ProjectTemplate@7454f11d:.github/workflows/build-release-task.yml:634-655`). It is gated on `expect_release_assets` and the release create condition (:635), and it follows the download and the release create. It is best-effort (:639-655) and deletes by the branch-scoped name prefix alone (:647). D5.4: each `upload-artifact` in the task and its default leaves sets `retention-days: 1`. D5.6: N/A, no deploy destination. D6.1: the download is by `pattern:` with `merge-multiple:` (:496-502). D7.1 (publish-release.yml:33-37), D8.1 and D9 pass. D8.4: the plan warns on an unrecognized actor pushing to main (`ptr727/ProjectTemplate@7454f11d:.github/workflows/publish-plan-task.yml:85-90`). Docker items are N/A.

**5B.** S1 and S4 match. S2 (docs no target ships) and S3 (workflows only): smoke-build skipped, aggregator success. A README-only pull request is a shipped-input change and runs the smoke build. S5 to S10, S14 and S16 match by trace of the caller and the hub tasks at the pinned sha. S11 to S13, S15 and S17 are N/A.

## Defects (most severe first)

None.

## Drift Findings

- `pyproject.toml:73,95,103` set the three Python line settings that python.version.consistent says a [project] directory leaves unset.
- `.github/workflows/merge-bot-pull-request.yml:9-11`: the concurrency comment does not cite GOVERNANCE.md "Workflow YAML Conventions" exception (1) by number.
- readme-structure: the README holds inline links where spec/readme-structure.md allows reference-style links only, `./HISTORY.md` at README.md:46 among them.
- readme-structure: the `3rd Party Tools` list (README.md:360) omits `dorny/paths-filter`, which the `changes` job runs.

## Pending Adoption

None.

## Proposed Registry / Spec Updates

None.
