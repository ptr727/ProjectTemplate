# Audit: homeassistant-purpleair

- **Audited branch:** main (`a9f8d54`)
- **Run stamp:** `audit run 2026-12-24T04:15:58Z | hub 1753ab2d | main 274ca2fd`
- **Types:** python, homeassistant (from registry), release workflow model
- **Verdict:** not operational
- **Date:** 2026-12-23

Re-audit after the fleet resync to hub release 2.0.1930. The measuring hub checkout is `develop` at `1753ab2d`. That commit holds the registry corrections and the review gate fix. Canonicals are read from `main` at `274ca2fd`. The dimensions were judged by hand from a clone of the audited branch. This report was later corrected against the same audited commit, per ptr727/ProjectTemplate#5250.

The mechanical run:

```text
audit run 2026-12-24T04:15:58Z | hub 1753ab2d | main 274ca2fd

== homeassistant-purpleair (python, homeassistant; release) @ main@a9f8d54 ==
  clean (deterministic checks only; no project-type check in spec/project-types.json runs here, and the cross-cutting ones are covered only in part - AUDIT.md section 4)

1 repo(s) audited; 0 defect/letter/error finding(s).
```

- `repo-config/configure.sh check` (release) reports one mismatch, the `blocked` label description, which is owed fleet-wide per ptr727/ProjectTemplate#5198. Every other checked setting matches.
- The host gate passed over 10 declared tools, 0 of them layered from the repository's own `host-tools.json`.
- Dependabot: github-actions and devcontainers present. The repository is public, so the self-hosted runner check is N/A.
- The whole-tree prose gate reports 748 violations across 38 files. The fleet rule fixes each as its file is next edited, so the count is not a finding.

## Develop Drift

`develop` vs `main`: ahead 0, behind 421. The two trees are identical, so this is not a drift finding.

## Dimensions

Judged at `main@a9f8d54`.

| Dimension | Letter | Intent | Verdict | Evidence (file:line) |
| --- | --- | --- | --- | --- |
| csharp | N/A | N/A | N/A | No C# project |
| nuget | N/A | N/A | N/A | No NuGet package |
| pypi | N/A | N/A | N/A | No PyPI publish |
| python | miss | miss | not-operational | Build profile (pip). ruff .ruff.toml:5, pyright pyrightconfig.json:1-7, mypy strict pyproject.toml:10-14, coverage pyproject.toml:6. Misses: CI pyright runs in basic mode (pyrightconfig.json:5, run at .github/actions/validate/action.yml:45) against python.pyright.config. Mypy and pyright set no python_version or pythonVersion although there is no [project] (python.version.consistent). mypy --strict holds the strong-typing intent |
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
| recurring-violations | miss | pass | operational | Known prose backlog (748 findings in 38 files), for example pyproject.toml:20,22 and custom_components/purpleair/sensor.py:87,89 |
| readme-structure | miss | pass | operational | The Releases sub-section holds shields only and no sentence saying when a release happens (README.md:21-26). spec/readme-structure.md item 2 requires one (dispatch-only: on demand) |
| workflow (WORKFLOW.md 5A/5B) | miss | miss | not-operational | D9.1 misses, see Defects. The other applicable D-guarantees and the S traces hold, see below |
| homeassistant | pass | pass | operational | Release-only distribution: .github/workflows/publish-release.yml:87-102. Pip plus requirements*.txt and standalone configs. Mypy strict run by the hub validator from the venv (pyproject.toml:12). hacs.json:3 matches .github/ha-test-versions.json:4 |

**5A.** D1.1/D1.4: filter lists shipped inputs only (`.github/workflows/test-pull-request.yml:38-42`), smoke gated at `:86`. D1.2: validate unconditional (`:66-79`), with the repo hook. D1.3: smoke true (`:91`), upload gated in the hub task. D1.5: aggregator needs all four (`:107-108`). D1.6: `.codecov.yml:10,13`, token mapped (publish-release.yml:70). D1.9: test-matrix from `.github/actions/ha-test-matrix`. D4.1: dispatch term on the release job (publish-release.yml:83-86). Weekly schedule validates only (`:15-16`). D6.1: build-release-asset hook (publish-release.yml:98). D7.1: ref group with a per-run schedule suffix (`:22-24`). D8.3: tracker branch `ha-version-bump/matrix` base develop (check-ha-version.yml:310-311) matches the merge-bot rule. D9.1 passes the sha-pin gate. NuGet, PyPI, Docker and deploy items are N/A. D9.1 misses for the `hassfest` pin, which the sha-pin gate reads for shape only. See Defects.

**5B.** S1 to S4 match (S2 and S3 skip smoke-build). S7, S8, S10, S14 match through the hub tasks at aae843c. S9 schedule validates only, matching the dispatch-only model. S11 matches. S5, S6, S12, S13, S15, S16 are N/A.

## Defects (most severe first)

- python.pyright.config: CI runs pyright in basic mode over the integration package (`pyrightconfig.json:5`, run by `.github/actions/validate/action.yml:40-45`). Expected: each CI checker runs strict. Strict mypy also gates the package, and the mode follows the home-assistant/core convention. The check carries no exception for that convention, so the maintainer may want to rule on it.
- D9.1: `home-assistant/actions/hassfest` is pinned with the comment `# master` (`.github/actions/validate/action.yml:13`). Expected: the comment names the release tag at the pinned SHA. The pinned SHA is one commit past the newest release tag, `2026.11.0`.

## Drift Findings

- No python_version under `[tool.mypy]` (`pyproject.toml:10-14`) and no pythonVersion (`pyrightconfig.json:1-7`). Judgment note: this reads "sets each of the three it configures" as each configured tool's setting.
- `.github/workflows/check-ha-version.yml:17-26` grants GITHUB_TOKEN contents and pull-requests write although its writes use the App token. The sibling vantage-diagnostics copy grants none. Not a named D-guarantee.
- Concurrency comments do not cite a GOVERNANCE.md exception by number: publish-release.yml:22 (2). `check-ha-version.yml:13` has no comment on its `concurrency:` key at all, so nothing cites exception (5).
- README release sentence missing (`README.md:21-26`).
- `.github/workflows/merge-bot-pull-request.yml:11`: the concurrency comment does not cite GOVERNANCE.md "Workflow YAML Conventions" exception (1) by number.
- recurring-violations: letter miss from the whole-tree prose backlog, fixed as files are edited.

## Pending Adoption

None.

## Proposed Registry / Spec Updates

- Delete the registry driftNote "ruff/pyright in standalone .ruff.toml + pyrightconfig.json instead of pyproject.toml (canonicalize)". ha.python.conventions and python.config.placement say this is expected for Home Assistant, not drift.
- Spec: state whether a Home Assistant integration owes strict CI pyright, since the verdict turns on it.
