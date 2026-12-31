# Audit: Vantage-Config

- **Audited branch:** main (`1b75d69`)
- **Run stamp:** `audit run 2026-12-31T18:26:51Z | hub 7454f11d`
- **Types:** source-only, python (from registry), operational workflow model
- **Verdict:** conformant
- **Date:** 2026-12-31

Re-audit after the fleet resync to hub release 2.0.2048. It measured `main` at `1b75d69`, and read pinned hub files at `7454f11d`.

The mechanical run:

```text
audit run 2026-12-31T18:26:51Z | hub 7454f11d

== Vantage-Config (source-only, python; operational) @ main@1b75d69 ==
  clean (deterministic checks only; no project-type check in spec/project-types.json runs here, and the cross-cutting ones are covered only in part - AUDIT.md section 4)

1 repo(s) audited; 0 defect/letter/error finding(s).
```

- `repo-config/configure.sh check` (operational), run 2026-12-31, reports that the configuration matches.
- The hub `repo_gate.py`, run on 2026-12-31 on a clone of the measured commit, reports 0 issues on every check. Its `sha-pin` check read pin shape only there.
- The whole-tree prose gate, run on 2026-12-31, reports 36 violations across 8 files. The fleet rule fixes each as its file is next edited, so the count is not a finding.

## Develop Drift

`develop` vs `main`: ahead 0, behind 127. The two trees are identical, so this is not a drift finding.

## Dimensions

Judged at `main@1b75d69`.

| Dimension | Letter | Intent | Verdict | Evidence (file:line) |
| --- | --- | --- | --- | --- |
| csharp | N/A | N/A | N/A | type not declared. The one reference-only C# tool is a maintainer-accepted exception in the registry driftNote. CI still style-checks it through Vantage-Config.slnx |
| nuget | N/A | N/A | N/A | type not declared. .github/workflows/publish-release.yml passes enable_nuget: false |
| pypi | N/A | N/A | N/A | type not declared. .github/workflows/publish-release.yml passes enable_pypi: false |
| python | pass | pass | conformant | .pre-commit-config.yaml:26,31 and .vscode/tasks.json:67-68 run mypy as `uv run --no-project --isolated --with mypy mypy`, as python.scripts.uvx asks. mypy is strict over `dc_rename.py` and `tests` (`scripts/pyproject.toml:9,11`). .github/workflows/test-pull-request.yml:28-32 declares scripts and passes CODECOV_TOKEN. The pull request run on the promotion head `e3c7f78` succeeded. .python-version (3.13) matches scripts/pyproject.toml:2,10,15 |
| dotnet-publish | N/A | N/A | N/A | type not declared. .github/workflows/publish-release.yml passes enable_dotnet_publish: false |
| hugo | N/A | N/A | N/A | type not declared, no Hugo config tracked |
| docker | N/A | N/A | N/A | type not declared, no image built or published |
| branch-model | pass | pass | conformant | main and develop exist. Rulesets match in the config check. .github/workflows/test-pull-request.yml:7-11 triggers on unfiltered pull_request, push to develop and dispatch. .github/workflows/test-pull-request.yml:38-50 aggregator posts the required check. develop trails main only by history (operational promotion model) |
| carried-scope | pass | pass | conformant | mechanical audit clean at the audited ref. No spec/ or hub-hosted script tracked beyond the carried hub_fetch_run.py |
| repo-setup | pass | pass | conformant | mechanical audit clean for secrets and Dependabot. .github/dependabot.yml:10-28 dual-targets main and develop. The config check matches |
| runtime-secrets | N/A | N/A | N/A | no repo-scoped secrets directory or env file named |
| file-naming | pass | pass | conformant | scripts/dc_rename.py is snake_case. No shell script tracked |
| verbatim-tree | pass | pass | conformant | carried-trees gate 0 issues |
| linter-parity | pass | pass | conformant | .pre-commit-config.yaml:34-43 prose and eol gates match the catalog call. :14-33 ruff and mypy on both platforms. One root .markdownlint-cli2.jsonc |
| recurring-violations | pass | pass | conformant | eol and eol-coverage gates 0 issues. US spelling is set in cspell.json:3, and the pull request run on `e3c7f78` succeeded. .editorconfig:19-21 and .gitattributes:5 pair LF. Whole-tree prose violations are the known backlog, not graded. `.editorconfig:48-49` and `.gitattributes:12` carry the registry-recorded CRLF pin |
| readme-structure | miss | pass | conformant | README.md:158 coverage shield reads the develop branch and README.md:184 links develop. spec/readme-structure.md:39 asks for the default branch. README.md:12,18 put a group's badges on one line. README.md:16 states the release trigger |
| workflow (WORKFLOW.md 5A/5B) | pass | pass | conformant | .github/workflows/test-pull-request.yml:22-50. .github/workflows/publish-release.yml:21-62. .github/workflows/merge-bot-pull-request.yml:5-24 |
| source-only | pass | pass | conformant | .github/workflows/publish-release.yml:49-62 tag-only release shape. version.json retained |

**5A.** D1.2: `validate` has no `if:` (.github/workflows/test-pull-request.yml:22-32). D1.5: one `always()` aggregator needs it (.github/workflows/test-pull-request.yml:38-50). D1.1/D1.3/D1.4/D1.7-D1.9: N/A, no build target or smoke build. D2.1/D2.3: `plan` runs first and the hub plan task refuses a ref other than main or develop (.github/workflows/publish-release.yml:21-27). Validation gates the publish (.github/workflows/publish-release.yml:30-42). D2.2/D2.5: in the pinned hub release task. D2.4: N/A. D3.1-D3.3: dispatch versions `github.ref_name` (.github/workflows/publish-release.yml:45-62). version.json:3-6 sets the floor and names main. D3.4/D3.5: N/A. D4.1: only `workflow_dispatch` publishes (.github/workflows/publish-release.yml:6-7). D4.2-D4.4/D4.7: pinned hub task (target_commitish is GitCommitId). Caller passes github: true. Every enable_* input is false or default-off, with expect_release_assets: false (.github/workflows/publish-release.yml:45-62). D4.5/D4.6: N/A. D5.1 to D5.3 and D5.5: the hub release task holds the `release-asset-*` delete (`ptr727/ProjectTemplate@7454f11d:.github/workflows/build-release-task.yml:634-655`), gated on `expect_release_assets` and the release create condition (:635). It is therefore skipped on this caller. It is best-effort (:639-655) and deletes by the branch-scoped name prefix alone (:647). D5.4: each `upload-artifact` in the task and its default leaves sets `retention-days: 1`. D5.6: N/A, no deploy destination. D6.1: the download is by `pattern:` with `merge-multiple:` (:496-502). D6.1-D6.3: hub task, `branch` passed (.github/workflows/publish-release.yml:45-62). D6.4: consistent. D7.1: ref-scoped group, cancel-in-progress false (.github/workflows/publish-release.yml:11-13). D7.2: publish grants contents and actions write (.github/workflows/publish-release.yml:45-62). D7.3: N/A. D7.4: `needs.validate.result == 'success'` (.github/workflows/publish-release.yml:45-62). D8.1: merge-bot caller on pull_request_target with per-PR group and both App secrets (.github/workflows/merge-bot-pull-request.yml:5-24). D8.2: Dependabot targets both branches. D8.3: N/A. D8.4: allowlist warning lives in the hub plan task. D9.1: every `uses:` SHA-pinned with tag comment (sha-pin gate 0 issues). D9.2: names carry the action/job/step suffixes. D9.3: multi-line run blocks start `set -Eeuo pipefail` (.github/workflows/test-pull-request.yml:38-50). D9.4: N/A. D9.5: eol gate 0 issues.

**5B.** S1, S4-S6, S9, S11-S13, S15-S17: N/A (no build target, push trigger, wrapper, deploy, package or main-only validator job). S2/S3 (docs-only or workflow-only PR): validation runs, aggregator succeeds. S7 (dispatch): from main, plan publish=true, validate, tag X.Y.Z, prerelease false. From develop, `X.Y.Z-g<sha>`, prerelease true. S8 (other ref): the plan task exits 1. S10 (classification mismatch): the pinned hub validate-release job fails. A re-dispatch at the same version refreshes the release per D4.4. S14: handled inside the pinned hub release task.

## Defects (most severe first)

None.

## Drift Findings

- readme.shields: the README.md:158 coverage shield, and its README.md:184 link, name develop rather than the default branch. Possibly deliberate. Codecov was not checked.
- readme.shields: README.md:12 and README.md:18 each hold a group's badges on one line. `spec/readme-structure.md:29` asks for one badge a line, each but the last ending in a backslash.

## Pending Adoption

None.

## Proposed Registry / Spec Updates

None.
