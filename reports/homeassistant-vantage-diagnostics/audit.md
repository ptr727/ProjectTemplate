# Audit: homeassistant-vantage-diagnostics

- **Audited branch:** main (`7bc80c9`)
- **Run stamp:** `audit run 2026-12-24T04:15:58Z | hub 1753ab2d | main 274ca2fd`
- **Types:** python, homeassistant (from registry), release workflow model
- **Verdict:** not operational
- **Date:** 2026-12-23

Re-audit after the fleet resync to hub release 2.0.1930. The measuring hub checkout is `develop` at `1753ab2d`. That commit holds the registry corrections and the review gate fix. Canonicals are read from `main` at `274ca2fd`. The dimensions were judged by hand from a clone of the audited branch. This report was later corrected against the same audited commit, per ptr727/ProjectTemplate#5250.

The mechanical run:

```text
audit run 2026-12-24T04:15:58Z | hub 1753ab2d | main 274ca2fd

== homeassistant-vantage-diagnostics (python, homeassistant; release) @ main@7bc80c9 ==
  clean (deterministic checks only; no project-type check in spec/project-types.json runs here, and the cross-cutting ones are covered only in part - AUDIT.md section 4)

1 repo(s) audited; 0 defect/letter/error finding(s).
```

- `repo-config/configure.sh check` (release) reports one mismatch, the `blocked` label description, which is owed fleet-wide per ptr727/ProjectTemplate#5198. Every other checked setting matches.
- The host gate passed over 10 declared tools, 0 of them layered from the repository's own `host-tools.json`.
- Dependabot: github-actions and devcontainers present. The repository is public, so the self-hosted runner check is N/A.
- The whole-tree prose gate reports 0 violations across 0 files. The fleet rule fixes each as its file is next edited, so the count is not a finding.

## Develop Drift

`develop` vs `main`: ahead 0, behind 50. The two trees are identical, so this is not a drift finding.

## Dimensions

Judged at `main@7bc80c9`.

| Dimension | Letter | Intent | Verdict | Evidence (file:line) |
| --- | --- | --- | --- | --- |
| csharp | N/A | N/A | N/A | No C# project |
| nuget | N/A | N/A | N/A | No NuGet package |
| pypi | N/A | N/A | N/A | No PyPI publish |
| python | miss | miss | not-operational | Build profile (pip), all config in pyproject.toml: mypy strict :9-13, pyright :16-22, ruff :27-29, coverage :6. Misses: CI pyright runs basic (pyproject.toml:19, run at .github/actions/validate/action.yml:45). No mypy python_version or pyright pythonVersion without a [project] table |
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
| workflow (WORKFLOW.md 5A/5B) | miss | miss | not-operational | D9.1 misses, see Defects. The other applicable D-guarantees and the S traces hold, see below |
| homeassistant | pass | pass | operational | Release-only: .github/workflows/publish-release.yml:87-102. Pip plus requirements*.txt, custom_components layout. Mypy strict (pyproject.toml:11). hacs.json:3 matches .github/ha-test-versions.json:4 |

**5A.** D1.1/D1.4: `.github/workflows/test-pull-request.yml:38-43` lists integration, hacs.json, version.json and actions. Smoke gated at `:86`. D1.2: validate unconditional (`:66-79`). D1.3: smoke true (`:91`). D1.5: `:105-107`, results read through env. D4.1: dispatch term on the release job (publish-release.yml:83-86), schedule validates only (`:15-16`). D6.1: hook asset (`:98`). D7.1: `:22-24`. D7 and least privilege: check-ha-version.yml:15,22 grant nothing to GITHUB_TOKEN. D9.1 passes the sha-pin gate. NuGet, PyPI, Docker and deploy items are N/A. D9.1 misses for the `hassfest` pin, which the sha-pin gate reads for shape only. See Defects.

**5B.** S1 to S4 match. S7, S8, S10, S14 match through the hub tasks at aae843c. S9 schedule validates only. S11 matches (merge-bot rule at merge-bot-pull-request.yml:26). S5, S6, S12, S13, S15, S16 are N/A.

## Defects (most severe first)

- python.pyright.config: CI runs pyright in basic mode over the integration package (`pyproject.toml:19`, run by `.github/actions/validate/action.yml:40-45`). Expected: each CI checker runs strict. Strict mypy also gates the package, and the mode follows the home-assistant/core convention. The check carries no exception for that convention, so the maintainer may want to rule on it.
- D9.1: `home-assistant/actions/hassfest` is pinned with the comment `# master` (`.github/actions/validate/action.yml:13`). Expected: the comment names the release tag at the pinned SHA. The pinned SHA is release tag `2026.11.0`.

## Drift Findings

- No python_version (`pyproject.toml:9-13`) or pythonVersion (`:16-22`), same judgment note.
- Concurrency comments do not cite a GOVERNANCE.md exception by number: publish-release.yml:22 (2). `check-ha-version.yml:11` has no comment on its `concurrency:` key at all, so nothing cites exception (5).
- README: no release-timing sentence (`README.md:21-25`). Stale "AUDIT.md section 4" pointer (`README.md:311`).

## Pending Adoption

None.

## Proposed Registry / Spec Updates

None for the registry. Spec: same Home Assistant pyright question as homeassistant-purpleair.
