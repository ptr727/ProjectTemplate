# Audit: aiopurpleair

- **Audited branch:** main (`40d88f5`)
- **Run stamp:** `audit run 2026-12-24T04:15:58Z | hub 1753ab2d | main 274ca2fd`
- **Types:** python, pypi (from registry), release workflow model
- **Verdict:** not operational
- **Date:** 2026-12-23

Re-audit after the fleet resync to hub release 2.0.1930. The measuring hub checkout is `develop` at `1753ab2d`. That commit holds the registry corrections and the review gate fix. Canonicals are read from `main` at `274ca2fd`. The dimensions were judged by hand from a clone of the audited branch. This report was later corrected against the same audited commit, per ptr727/ProjectTemplate#5250.

The mechanical run:

```text
audit run 2026-12-24T04:15:58Z | hub 1753ab2d | main 274ca2fd

== aiopurpleair (python, pypi; release) @ main@40d88f5 ==
  clean (deterministic checks only; no project-type check in spec/project-types.json runs here, and the cross-cutting ones are covered only in part - AUDIT.md section 4)

1 repo(s) audited; 0 defect/letter/error finding(s).
```

- `repo-config/configure.sh check` (release) reports one mismatch, the `blocked` label description, which is owed fleet-wide per ptr727/ProjectTemplate#5198. Every other checked setting matches.
- The host gate passed over 10 declared tools, 0 of them layered from the repository's own `host-tools.json`.
- Dependabot: github-actions present. The repository is public, so the self-hosted runner check is N/A.
- The whole-tree prose gate reports 238 violations across 29 files. The fleet rule fixes each as its file is next edited, so the count is not a finding.

## Develop Drift

`develop` vs `main`: ahead 0, behind 266. The two trees are identical, so this is not a drift finding.

## Dimensions

Judged at `main@40d88f5`.

| Dimension | Letter | Intent | Verdict | Evidence (file:line) |
| --- | --- | --- | --- | --- |
| csharp | N/A | N/A | N/A | No C# project |
| nuget | N/A | N/A | N/A | No NuGet package |
| pypi | pass | pass | operational | OIDC push from the caller's own job, no token: .github/workflows/publish-release.yml:92-119 (environment pypi :96-97, id-token write :101, skip-existing :119). Default hub leaf keeps expect_release_assets at its default: .github/workflows/publish-release.yml:71-86 |
| python | miss | pass | operational | Build profile, ruff and strict mypy (src) plus strict-on-src pyright: pyproject.toml:67-103. Pyright runs in CI through .github/actions/validate/action.yml:24-26. Coverage addopts pyproject.toml:113, floor 100 :126. Letter miss python.version.consistent: with a [project] table (requires-python pyproject.toml:11, matching .python-version:1) it still sets ruff target-version :69, mypy python_version :91 and pyright pythonVersion :99. All three say 3.13, so intent holds |
| dotnet-publish | N/A | N/A | N/A | No .NET publish |
| hugo | N/A | N/A | N/A | No site |
| docker | N/A | N/A | N/A | No image |
| branch-model | pass | pass | operational | Config check reports no ruleset mismatch. Aggregator name .github/workflows/test-pull-request.yml:73. main and develop trees are identical (ahead 0) |
| carried-scope | pass | pass | operational | Mechanical audit clean |
| repo-setup | pass | pass | operational | Audit clean on secrets and environment. The config check's one FAIL is the known label item (hub issue 5198). Dependabot dual-targets uv and github-actions: .github/dependabot.yml:17-54 |
| runtime-secrets | pass | pass | operational | No in-repo secrets directory. Host-scoped live-test env file follows the naming form (tests/test_live_env.py:36). Tracked template .env.test.example. .gitignore:29-30 |
| file-naming | pass | pass | operational | scripts/generate_openapi.py |
| verbatim-tree | pass | pass | operational | Audit against hub main clean |
| linter-parity | pass | pass | operational | Hooks run ruff, mypy, pyright, then the prose and eol gates matching the catalog calls: .pre-commit-config.yaml:8-63. CI runs pyright via the validate hook |
| recurring-violations | miss | pass | operational | Whole-tree prose backlog only (238 findings in 29 files), and typographic apostrophes in the generated spec docs/purpleair-openapi.yaml:143,156. Known backlog, not a new defect |
| readme-structure | miss | pass | operational | Release sentence matches bot-push (README.md:19). Section order and closing License hold (README.md:5,42,72,92,333,341,353,392,399) |
| workflow (WORKFLOW.md 5A/5B) | miss | miss | not-operational | D1.1, D1.4, D1.5: the PR workflow has no changes paths-filter. Its smoke-build runs on every pull request: .github/workflows/test-pull-request.yml:46-48 (no needs or if), aggregator :75. D4.1: the push paths omit files the package ships (publish-release.yml:21-25) |

**5A.** D1.1 and D1.4 fail: `.github/workflows/test-pull-request.yml:46-66` calls build-release-task with no `changes` job and no `if:`. D1.5 fails on the same point, since the aggregator needs only `validate` and `smoke-build` (`:75`). These pass: D1.2, D1.3 (smoke: true), D1.6, D1.8 (python-versions equal at test-pull-request.yml and publish-release.yml:59,86) and D2 (hub plan and release tasks). D4.1's trigger and plan gate hold (publish-release.yml:19-25,41-47), and its push path list fails as stated next. Also passing are D5.1/D5.2/D5.3 (publish-release.yml:107-141), D5.4 (hub pypi-build-default sets retention-days 1), D7.1 (:28-32), D8.1 and D9. Docker items are N/A. D4.1 fails, per the maintainer's decision of 2026-12-23: the built package ships `README.md`, `LICENSE` and `NOTICE`, and the push paths list none of them. `pyproject.toml:8` names the README, the build backend includes the license files, and `pyproject.toml:62` puts all three in the sdist. That line also ships `tests`, which the push paths omit too. `WORKFLOW.md` D1.1 states the decision: a file a target ships is an input of that target.

**5B.** S1 and S4 match. S2 (docs no target ships) and S3 (workflows only): predicted smoke-build runs, expected skipped. MISMATCH. S5 to S10, S14 and S16 match by trace of the caller and the hub tasks at the pinned sha. S6 matches for a bot push on a listed path alone. S11 to S13 and S15 are N/A.

## Defects (most severe first)

1. D1.1, D1.4 and D1.5: the pull request workflow has a smoke build and no `changes` paths-filter. Input: a pull request changing only docs the package does not ship, or only workflows (S2, S3). Expected: smoke-build skipped. The filter it owes lists every file the package ships, those of defect 2 included. Observed: it runs, at `.github/workflows/test-pull-request.yml:46-48`.
2. D4.1: the push paths omit files the package ships, per the maintainer's decision of 2026-12-23. Input: a bot push to `main` changing only `README.md`, `LICENSE`, `NOTICE` or `tests/**`. Expected: a release. Observed: `.github/workflows/publish-release.yml:21-25` starts no run.

The first ships nothing wrongly, since the run only over-builds. The 2026-07-05 report of this repository graded the same fact as drift. It is graded a defect here because WORKFLOW.md sections 1 and 5 make any applicable scenario mismatch not operational.

## Drift Findings

- `pyproject.toml:69,91,99` set the three Python line settings that python.version.consistent says a [project] directory leaves unset.
- `.github/workflows/merge-bot-pull-request.yml:11`: the concurrency comment does not cite GOVERNANCE.md "Workflow YAML Conventions" exception (1) by number.
- recurring-violations: letter miss from the whole-tree prose backlog, fixed as files are edited.
- readme-structure: the README holds inline links where spec/readme-structure.md allows reference-style links only, `./HISTORY.md` among them.

## Pending Adoption

None.

## Proposed Registry / Spec Updates

None.
