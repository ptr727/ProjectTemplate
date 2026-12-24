# Audit: Vantage-Config

- **Audited branch:** main (`c8cb321`)
- **Run stamp:** `audit run 2026-12-24T22:19:24Z | hub 309485c4 | main 438acec4`
- **Types:** source-only, python (from registry), operational workflow model
- **Verdict:** operational
- **Date:** 2026-12-24

Re-audit after the fleet resync to hub release 2.0.1940. The measuring hub checkout is `develop` at `309485c4`. Canonicals are read from `main` at `438acec4`, the release commit. The dimensions were judged by hand from a clone of the audited branch, and a hub file a caller pins was read at `438acec4`. The local mypy commands now use `uv run`.

The mechanical run:

```text
audit run 2026-12-24T22:19:24Z | hub 309485c4 | main 438acec4

== Vantage-Config (source-only, python; operational) @ main@c8cb321 ==
  clean (deterministic checks only; no project-type check in spec/project-types.json runs here, and the cross-cutting ones are covered only in part - AUDIT.md section 4)

1 repo(s) audited; 0 defect/letter/error finding(s).
```

- `repo-config/configure.sh check` (operational) reports one mismatch, the `blocked` label description, which is owed fleet-wide per ptr727/ProjectTemplate#5198. Every other checked setting matches.
- The host gate passed over 10 declared tools, 0 of them layered from the repository's own `host-tools.json`.
- Dependabot: github-actions present. The newest Dependabot run succeeded on a GitHub-hosted runner.
- The whole-tree prose gate reports 38 violations across 8 files. The fleet rule fixes each as its file is next edited, so the count is not a finding.

## Develop Drift

`develop` vs `main`: ahead 0, behind 122. The two trees are identical, so this is not a drift finding.

## Dimensions

Judged at `main@c8cb321`.

| Dimension | Letter | Intent | Verdict | Evidence (file:line) |
| --- | --- | --- | --- | --- |
| csharp | N/A | N/A | N/A | type not declared. The one reference-only C# tool is a maintainer-accepted exception in the registry driftNote. CI still style-checks it through Vantage-Config.slnx |
| nuget | N/A | N/A | N/A | type not declared. .github/workflows/publish-release.yml passes enable_nuget: false |
| pypi | N/A | N/A | N/A | type not declared. .github/workflows/publish-release.yml passes enable_pypi: false |
| python | pass | pass | operational | .pre-commit-config.yaml:26,31 and .vscode/tasks.json:67-68 run mypy as `uv run --no-project --isolated --with mypy mypy`, as python.scripts.uvx asks. mypy is strict over `dc_rename.py` and `tests` (`scripts/pyproject.toml:9,11`). .github/workflows/test-pull-request.yml:28-32 declares scripts and passes CODECOV_TOKEN. The pull request run on the promotion head `fa84c32` succeeded. .python-version (3.13) matches scripts/pyproject.toml |
| dotnet-publish | N/A | N/A | N/A | type not declared. .github/workflows/publish-release.yml passes enable_dotnet_publish: false |
| hugo | N/A | N/A | N/A | type not declared, no Hugo config tracked |
| docker | N/A | N/A | N/A | type not declared, no image built or published |
| branch-model | pass | pass | operational | main and develop exist. Rulesets match in the config check. .github/workflows/test-pull-request.yml:7-11 triggers on unfiltered pull_request, push to develop and dispatch. .github/workflows/test-pull-request.yml:38-50 aggregator posts the required check. develop trails main only by history (operational promotion model) |
| carried-scope | pass | pass | operational | mechanical audit clean at the audited ref. No spec/ or hub-hosted script tracked beyond the carried hub_fetch_run.py |
| repo-setup | pass | pass | operational | mechanical audit clean for secrets and Dependabot. .github/dependabot.yml dual-targets main and develop. Config check's one FAIL is the known `blocked` label |
| runtime-secrets | N/A | N/A | N/A | no repo-scoped secrets directory or env file named |
| file-naming | pass | pass | operational | scripts/dc_rename.py is snake_case. No shell script tracked |
| verbatim-tree | pass | pass | operational | carried-trees gate 0 issues |
| linter-parity | pass | pass | operational | .pre-commit-config.yaml:34-43 prose and eol gates match the catalog call. :14-33 ruff and mypy on both platforms. One root .markdownlint-cli2.jsonc |
| recurring-violations | pass | pass | operational | eol and eol-coverage gates 0 issues. US spelling set in cspell.json:3 and the validation run on the audited line passed. .editorconfig:19-21 and .gitattributes:5 pair LF. Carried AUDIT.md, CODESTYLE.md, WORKFLOW.md name no hub or sibling repo. Whole-tree prose violations are the known backlog, not graded. `.editorconfig:48-49` and `.gitattributes:12` carry the registry-recorded CRLF pin |
| readme-structure | miss | pass | operational | README.md:160 coverage shield reads the develop branch and README.md:186 links develop. spec/readme-structure.md:39 asks for the default branch. README.md:16 states the release trigger |
| workflow (WORKFLOW.md 5A/5B) | pass | pass | operational | .github/workflows/test-pull-request.yml:22-50. .github/workflows/publish-release.yml:21-62. .github/workflows/merge-bot-pull-request.yml:5-24 |
| source-only | pass | pass | operational | .github/workflows/publish-release.yml:49-62 tag-only release shape. version.json retained |

**5A.** D1.2: `validate` has no `if:` (.github/workflows/test-pull-request.yml:22-32). D1.5: one `always()` aggregator needs it (.github/workflows/test-pull-request.yml:38-50). D1.1/D1.3/D1.4/D1.7-D1.9: N/A, no build target or smoke build. D2.1/D2.3: `plan` runs first and the hub plan task refuses a ref other than main or develop (.github/workflows/publish-release.yml:21-27). Validation gates the publish (.github/workflows/publish-release.yml:30-42). D2.2/D2.5: in the pinned hub release task. D2.4: N/A. D3.1-D3.3: dispatch versions `github.ref_name` (.github/workflows/publish-release.yml:45-62). version.json:3-6 sets the floor and names main. D3.4/D3.5: N/A. D4.1: only `workflow_dispatch` publishes (.github/workflows/publish-release.yml:6-7). D4.2-D4.4/D4.7: pinned hub task (target_commitish is GitCommitId). Caller passes github: true, all enable_* false or default-off, expect_release_assets: false (.github/workflows/publish-release.yml:45-62). D4.5/D4.6: N/A. D5.1 to D5.3 and D5.5: the hub release task holds the `release-asset-*` delete (`ptr727/ProjectTemplate@438acec4:.github/workflows/build-release-task.yml:627-653`), gated on `expect_release_assets` and the release create condition (:633), so it is skipped on this caller. It is best-effort (:637-652) and deletes by the branch-scoped name prefix alone (:645). D5.4: each `upload-artifact` in the task and its default leaves sets `retention-days: 1`. D5.6: N/A, no deploy destination. D6.1: the download is by `pattern:` with `merge-multiple:` (:496-501). D6.1-D6.3: hub task, `branch` passed (.github/workflows/publish-release.yml:45-62). D6.4: consistent. D7.1: ref-scoped group, cancel-in-progress false (.github/workflows/publish-release.yml:11-13). D7.2: publish grants contents and actions write (.github/workflows/publish-release.yml:45-62). D7.3: N/A. D7.4: `needs.validate.result == 'success'` (.github/workflows/publish-release.yml:45-62). D8.1: merge-bot caller on pull_request_target with per-PR group and both App secrets (.github/workflows/merge-bot-pull-request.yml:5-24). D8.2: Dependabot targets both branches. D8.3: N/A. D8.4: allowlist warning lives in the hub plan task. D9.1: every `uses:` SHA-pinned with tag comment (sha-pin gate 0 issues). D9.2: names carry the action/job/step suffixes. D9.3: multi-line run blocks start `set -Eeuo pipefail` (.github/workflows/test-pull-request.yml:38-50). D9.4: N/A. D9.5: eol gate 0 issues.

**5B.** S1, S4-S6, S9, S11-S13, S15, S16: N/A (no build target, push trigger, wrapper, deploy or package). S2/S3 (docs-only or workflow-only PR): validation runs, aggregator succeeds. S7 (dispatch): from main, plan publish=true, validate, tag X.Y.Z, prerelease false. From develop, `X.Y.Z-g<sha>`, prerelease true. S8 (other ref): the plan task exits 1. S10 (classification mismatch): the pinned hub validate-release job fails. A re-dispatch at the same version refreshes the release per D4.4. S14: handled inside the pinned hub release task.

## Defects (most severe first)

None.

## Drift Findings

- readme.shields: README.md:160 coverage shield (and README.md:186 link) name develop, not the default branch. Possibly deliberate, since only develop pushes and PR heads upload coverage routinely. Not verified against Codecov.

## Pending Adoption

None.

## Proposed Registry / Spec Updates

- Registry driftNote "Operational onboarding completed ..." describes finished work (setup.driftnotes.current) and names `spec/secrets.json` as part of the repo's self-audit, but the repository tracks no spec/ directory (its AUDIT.md reaches the hub's). Delete or trim the note. ptr727/ProjectTemplate#5262 lists the matching HomeAssistant-Config note and not this one.
