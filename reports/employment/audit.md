# Audit: Employment

- **Audited branch:** main (`a067a32`)
- **Run stamp:** `audit run 2026-12-24T04:17:13Z | hub 1753ab2d | main 274ca2fd`
- **Types:** source-only, python (from registry), operational workflow model
- **Verdict:** operational
- **Date:** 2026-12-23

Re-audit after the fleet resync to hub release 2.0.1930. The measuring hub checkout is `develop` at `1753ab2d`. That commit holds the registry corrections and the review gate fix. Canonicals are read from `main` at `274ca2fd`. The dimensions were judged by hand from a clone of the audited branch. This report was later corrected against the same audited commit, per ptr727/ProjectTemplate#5250.

The mechanical run:

```text
audit run 2026-12-24T04:17:13Z | hub 1753ab2d | main 274ca2fd

== Employment (source-only, python; operational) @ main@a067a32 ==
  DRIFT  python-directories: 1 tracked .py file(s) sit outside every expected directory (scripts): [path elided]

1 repo(s) audited; 0 defect/letter/error finding(s).
```

- `repo-config/configure.sh check` (operational) reports one mismatch, the `blocked` label description, which is owed fleet-wide per ptr727/ProjectTemplate#5198. Every other checked setting matches.
- The host gate passed over 10 declared tools, 0 of them layered from the repository's own `host-tools.json`.
- Dependabot: github-actions present. The newest Dependabot run succeeded on a GitHub-hosted runner.
- The whole-tree prose gate reports 119 violations across 12 files. The fleet rule fixes each as its file is next edited, so the count is not a finding.

## Develop Drift

`develop` vs `main`: ahead 0, behind 60. The two trees are identical, so this is not a drift finding.

## Dimensions

Judged at `main@a067a32`.

| Dimension | Letter | Intent | Verdict | Evidence (file:line) |
| --- | --- | --- | --- | --- |
| csharp | N/A | N/A | N/A | type not declared, no C# tracked |
| nuget | N/A | N/A | N/A | type not declared. .github/workflows/publish-release.yml passes enable_nuget: false |
| pypi | N/A | N/A | N/A | type not declared. .github/workflows/publish-release.yml passes enable_pypi: false |
| python | miss | pass | operational | one archived .py under an Archive directory sits outside the declared `scripts` (python.directories.declared). The registry driftNote explains it as verbatim source material. scripts/pyproject.toml: ruff and strict mypy, build profile with uv.lock, requires-python matching .python-version (3.13). .github/workflows/test-pull-request.yml:27-33 declares scripts and passes CODECOV_TOKEN. Latest PR run: 200 tests passed, ruff and mypy clean |
| dotnet-publish | N/A | N/A | N/A | type not declared. .github/workflows/publish-release.yml passes enable_dotnet_publish: false |
| hugo | N/A | N/A | N/A | type not declared, no Hugo config tracked |
| docker | N/A | N/A | N/A | type not declared, no image built or published |
| branch-model | pass | pass | operational | main and develop exist. Rulesets match in the config check. .github/workflows/test-pull-request.yml:7-11 triggers on unfiltered pull_request, push to develop and dispatch. .github/workflows/test-pull-request.yml:39-51 aggregator posts the required check. develop trails main only by history (operational promotion model) |
| carried-scope | pass | pass | operational | mechanical audit clean at the audited ref. No spec/ or hub-hosted script tracked beyond the carried hub_fetch_run.py |
| repo-setup | pass | pass | operational | mechanical audit clean for secrets and Dependabot. .github/dependabot.yml dual-targets main and develop. Config check's one FAIL is the known `blocked` label |
| runtime-secrets | N/A | N/A | N/A | no repo-scoped secrets directory or env file named |
| file-naming | pass | pass | operational | scripts/*.py are snake_case. No shell script tracked |
| verbatim-tree | pass | pass | operational | carried-trees gate 0 issues (.github/skills differs from hub develop only, known) |
| linter-parity | pass | pass | operational | .pre-commit-config.yaml:37-46 prose and eol gates match the catalog call. :12-31 ruff and mypy per platform. Nested .markdownlint-cli2.jsonc files do not count as a second root config |
| recurring-violations | pass | pass | operational | eol and eol-coverage gates 0 issues. US spelling set in cspell.json:3 and the validation run on the audited line passed. .editorconfig:19-21 and .gitattributes:5 pair LF. Carried AUDIT.md, CODESTYLE.md, WORKFLOW.md name no hub or sibling repo. Whole-tree prose violations are the known backlog, not graded. .github/prose-gate-excludes leaves out archived material |
| readme-structure | miss | pass | operational | README.md:18-21: Releases has shields only, without the sentence saying when a release happens (spec/readme-structure.md:12). Shields, sections and order mechanical clean |
| workflow (WORKFLOW.md 5A/5B) | miss | pass | operational | .github/workflows/test-pull-request.yml:21-51. .github/workflows/publish-release.yml:21-64. .github/workflows/merge-bot-pull-request.yml:5-24 |
| source-only | pass | pass | operational | .github/workflows/publish-release.yml:50-64 tag-only release shape. version.json retained |

**5A.** D1.2: `validate` has no `if:` (.github/workflows/test-pull-request.yml:21-33). D1.5: one `always()` aggregator needs it (.github/workflows/test-pull-request.yml:39-51). D1.1/D1.3/D1.4/D1.7-D1.9: N/A, no build target or smoke build. D2.1/D2.3: `plan` runs first and the hub plan task refuses a ref other than main or develop (.github/workflows/publish-release.yml:21-27). Validation gates the publish (.github/workflows/publish-release.yml:30-43). D2.2/D2.5: in the pinned hub release task. D2.4: N/A. D3.1-D3.3: dispatch versions `github.ref_name` (.github/workflows/publish-release.yml:46-64). version.json:3-6 sets the floor and names main. D3.4/D3.5: N/A. D4.1: only `workflow_dispatch` publishes (.github/workflows/publish-release.yml:8-9). D4.2-D4.4/D4.7: pinned hub task (target_commitish is GitCommitId). Caller passes github: true, all enable_* false or default-off, expect_release_assets: false (.github/workflows/publish-release.yml:46-64). D4.5/D4.6: N/A. D5: N/A, no transfer artifact. D6.1-D6.3: hub task, `branch` passed (.github/workflows/publish-release.yml:46-64). D6.4: consistent. D7.1: ref-scoped group, cancel-in-progress false (.github/workflows/publish-release.yml:11-13). D7.2: publish grants contents and actions write (.github/workflows/publish-release.yml:46-64). D7.3: N/A. D7.4: `needs.validate.result == 'success'` (.github/workflows/publish-release.yml:46-64). D8.1: merge-bot caller on pull_request_target with per-PR group and both App secrets (.github/workflows/merge-bot-pull-request.yml:5-24). D8.2: Dependabot targets both branches. D8.3: N/A. D8.4: allowlist warning lives in the hub plan task. D9.1: every `uses:` SHA-pinned with tag comment (sha-pin gate 0 issues). D9.2: names carry the action/job/step suffixes. D9.3: multi-line run blocks start `set -Eeuo pipefail` (.github/workflows/test-pull-request.yml:39-51). D9.4: N/A. D9.5: eol gate 0 issues.

**5B.** S1, S4-S6, S9, S11-S13, S15, S16: N/A (no build target, push trigger, wrapper, deploy or package). S2/S3 (docs-only or workflow-only PR): validation runs, aggregator succeeds. S7 (dispatch): from main, plan publish=true, validate, tag X.Y.Z, prerelease false. From develop, `X.Y.Z-g<sha>`, prerelease true. S8 (other ref): the plan task exits 1. S10 (classification mismatch): the pinned hub validate-release job fails. A re-dispatch at the same version refreshes the release per D4.4. S14: handled inside the pinned hub release task.

## Defects (most severe first)

None.

## Drift Findings

- `.github/workflows/publish-release.yml:11`: the `concurrency:` key has no comment at all, so nothing cites GOVERNANCE.md "Workflow YAML Conventions" exception (2).
- readme.sections: README.md:18-21 lacks the Releases sentence. Judged drift because the dimension's intent (structure and order) holds. The sentence itself is stated nowhere else in the README.
- python.directories.declared: the mechanical DRIFT on the one archived .py file stands, and is expected per the registry driftNote.
- The mechanical run's `python-directories` finding, quoted above, which the registry driftNote expects.

## Pending Adoption

None.

## Proposed Registry / Spec Updates

- None required. spec/audit.py has no driftNote suppression for the python-directories coverage finding, so the accepted drift recurs on every run (hub-side consideration).
