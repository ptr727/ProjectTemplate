# Audit: aiopurpleair

- **Audited branch:** main (`f31c2f2`)
- **Run stamp:** `audit run 2026-12-24T22:19:24Z | hub 309485c4 | main 438acec4`
- **Types:** python, pypi (from registry), release workflow model
- **Verdict:** operational
- **Date:** 2026-12-24

Re-audit after the fleet resync to hub release 2.0.1940. The measuring hub checkout is `develop` at `309485c4`. Canonicals are read from `main` at `438acec4`, the release commit. The dimensions were judged by hand from a clone of the audited branch, and a hub file a caller pins was read at `438acec4`. The pull request workflow gained its `changes` filter, the push paths list every shipped file, and the sdist no longer ships `tests`. Both defects the 2.0.1930 report recorded are closed. This report was later corrected against the same audited commit, per ptr727/ProjectTemplate#5272.

The mechanical run:

```text
audit run 2026-12-24T22:19:24Z | hub 309485c4 | main 438acec4

== aiopurpleair (python, pypi; release) @ main@f31c2f2 ==
  clean (deterministic checks only; no project-type check in spec/project-types.json runs here, and the cross-cutting ones are covered only in part - AUDIT.md section 4)

1 repo(s) audited; 0 defect/letter/error finding(s).
```

- `repo-config/configure.sh check` (release) reports one mismatch, the `blocked` label description, which is owed fleet-wide per ptr727/ProjectTemplate#5198. Every other checked setting matches.
- The host gate passed over 10 declared tools, 0 of them layered from the repository's own `host-tools.json`.
- Dependabot: github-actions present. The repository is public, so the self-hosted runner check is N/A.
- The whole-tree prose gate reports 208 violations across 26 files. The fleet rule fixes each as its file is next edited, so the count is not a finding.

## Develop Drift

`develop` vs `main`: ahead 0, behind 267. The two trees are identical, so this is not a drift finding.

## Dimensions

Judged at `main@f31c2f2`.

| Dimension | Letter | Intent | Verdict | Evidence (file:line) |
| --- | --- | --- | --- | --- |
| csharp | N/A | N/A | N/A | No C# project |
| nuget | N/A | N/A | N/A | No NuGet package |
| pypi | pass | pass | operational | OIDC push from the caller's own job, no token: .github/workflows/publish-release.yml:97-146 (environment pypi :101-102, id-token write :106, skip-existing :124). Default hub leaf keeps expect_release_assets at its default: .github/workflows/publish-release.yml:72-91 |
| python | miss | pass | operational | Build profile. ruff, strict mypy and strict pyright over src, tests and scripts, stale ignores failing: pyproject.toml:71-107. Pyright runs in CI through .github/actions/validate/action.yml:23-25. Coverage addopts pyproject.toml:117, floor 100 :130. Letter miss python.version.consistent: with a [project] table (requires-python pyproject.toml:11, matching .python-version:1) it still sets ruff target-version :73, mypy python_version :95 and pyright pythonVersion :103. All three say 3.13, so intent holds |
| dotnet-publish | N/A | N/A | N/A | No .NET publish |
| hugo | N/A | N/A | N/A | No site |
| docker | N/A | N/A | N/A | No image |
| branch-model | pass | pass | operational | Config check reports no ruleset mismatch. Aggregator name .github/workflows/test-pull-request.yml:106. main and develop trees are identical (ahead 0) |
| carried-scope | pass | pass | operational | Mechanical audit clean |
| repo-setup | pass | pass | operational | Audit clean on secrets and environment. The config check's one FAIL is the known label item (hub issue 5198). Dependabot dual-targets uv and github-actions: .github/dependabot.yml:17-54 |
| runtime-secrets | pass | pass | operational | No in-repo secrets directory. Host-scoped live-test env file follows the naming form (tests/test_live_env.py:36). Tracked template .env.test.example. .gitignore:29-30 |
| file-naming | pass | pass | operational | scripts/generate_openapi.py |
| verbatim-tree | pass | pass | operational | Audit against hub main clean |
| linter-parity | pass | pass | operational | Hooks run ruff, mypy, pyright, then the prose and eol gates matching the catalog calls: .pre-commit-config.yaml:8-63. CI runs pyright via the validate hook |
| recurring-violations | miss | pass | operational | Whole-tree prose backlog only (208 findings in 26 files), and typographic apostrophes in the generated spec docs/purpleair-openapi.yaml:143,156. Known backlog, not a new defect |
| readme-structure | miss | pass | operational | Release sentence matches bot-push (README.md:19). Section order and closing License hold (README.md:5,42,72,92,333,341,353,392,399). Letter miss: `3rd Party Tools` (README.md:353) omits `dorny/paths-filter`, which `.github/workflows/test-pull-request.yml:47` runs |
| workflow (WORKFLOW.md 5A/5B) | miss | pass | operational | See 5A and 5B. The letter miss is the merge-bot concurrency comment below |

**5A.** D1.1 and D1.4: the `changes` job lists every file the wheel and the source package ship (`.github/workflows/test-pull-request.yml:31-58`, `pyproject.toml` hatch targets). The smoke build is gated on it (`:77-80`). D1.5: the aggregator needs `changes`, `validate` and `smoke-build`, and accepts a skipped smoke build alone (`:105-125`). D1.2, D1.3 (smoke: true), D1.6, D1.8 and D1.9 pass. The python-versions input is equal in both workflows (test-pull-request.yml:69,96, publish-release.yml:64,91). D2 runs in the hub plan and release tasks. D3.1: one branch per run (publish-release.yml:82-83). D3.2 and D3.3: version.json:3-6. D3.4: the hub PyPI leaf builds the `X.Y.Z` core and appends `.dev0` on develop alone (`ptr727/ProjectTemplate@438acec4:.github/actions/pypi-build-default/action.yml:79-97`). D3.5: N/A, no wrapped upstream. D4.1: the push paths match the pull request filter (`publish-release.yml:19-30`), with the plan gate at :46-52. D5.1 to D5.3: the PyPI artifact is deleted after its download (publish-release.yml:112-146). D5.1 to D5.3 and D5.5: the hub release task holds the `release-asset-*` delete (`ptr727/ProjectTemplate@438acec4:.github/workflows/build-release-task.yml:627-653`). It is gated on `expect_release_assets` and the release create condition (:633), and it follows the download and the release create. It is best-effort (:637-652) and deletes by the branch-scoped name prefix alone (:645). D5.4: each `upload-artifact` in the task and its default leaves sets `retention-days: 1`. D5.6: N/A, no deploy destination. D6.1: the download is by `pattern:` with `merge-multiple:` (:496-501). D7.1 (publish-release.yml:33-37), D8.1 and D9 pass. D8.4: the plan warns on an unrecognized actor pushing to main (`ptr727/ProjectTemplate@438acec4:.github/workflows/publish-plan-task.yml:85-91`). Docker items are N/A.

**5B.** S1 and S4 match. S2 (docs no target ships) and S3 (workflows only): smoke-build skipped, aggregator success. A README-only pull request is a shipped-input change and runs the smoke build. S5 to S10, S14 and S16 match by trace of the caller and the hub tasks at the pinned sha. S11 to S13 and S15 are N/A.

## Defects (most severe first)

None.

## Drift Findings

- `pyproject.toml:73,95,103` set the three Python line settings that python.version.consistent says a [project] directory leaves unset.
- `.github/workflows/merge-bot-pull-request.yml:11`: the concurrency comment does not cite GOVERNANCE.md "Workflow YAML Conventions" exception (1) by number.
- recurring-violations: letter miss from the whole-tree prose backlog, fixed as files are edited.
- readme-structure: the README holds inline links where spec/readme-structure.md allows reference-style links only, `./HISTORY.md` among them.
- readme-structure: the `3rd Party Tools` list omits `dorny/paths-filter`, which the `changes` job runs.

## Pending Adoption

None.

## Proposed Registry / Spec Updates

None.
