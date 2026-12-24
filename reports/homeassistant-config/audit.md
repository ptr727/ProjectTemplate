# Audit: HomeAssistant-Config

- **Audited branch:** main (`8971515`)
- **Run stamp:** `audit run 2026-12-24T04:15:58Z | hub 1753ab2d | main 274ca2fd`
- **Types:** source-only (from registry), operational workflow model
- **Verdict:** operational
- **Date:** 2026-12-23

Re-audit after the fleet resync to hub release 2.0.1930. The measuring hub checkout is `develop` at `1753ab2d`. That commit holds the registry corrections and the review gate fix. Canonicals are read from `main` at `274ca2fd`. The dimensions were judged by hand from a clone of the audited branch.

The mechanical run:

```text
audit run 2026-12-24T04:15:58Z | hub 1753ab2d | main 274ca2fd

== HomeAssistant-Config (source-only; operational) @ main@8971515 ==
  clean (deterministic checks only; no project-type check in spec/project-types.json runs here, and the cross-cutting ones are covered only in part - AUDIT.md section 4)

1 repo(s) audited; 0 defect/letter/error finding(s).
```

- `repo-config/configure.sh check` (operational) reports one mismatch, the `blocked` label description, which is owed fleet-wide per ptr727/ProjectTemplate#5198. Every other checked setting matches.
- The host gate passed over 10 declared tools, 0 of them layered from the repository's own `host-tools.json`.
- Dependabot: github-actions present. The newest Dependabot run succeeded on a GitHub-hosted runner.
- The whole-tree prose gate reports 978 violations across 26 files. The fleet rule fixes each as its file is next edited, so the count is not a finding.

## Develop Drift

`develop` vs `main`: ahead 2, behind 80. `develop` carries unpromoted work in `OPERATIONS.md`, `automations.yaml`. That is work awaiting promotion rather than a drift finding.

## Dimensions

Judged at `main@8971515`.

| Dimension | Letter | Intent | Verdict | Evidence (file:line) |
| --- | --- | --- | --- | --- |
| csharp | N/A | N/A | N/A | type not declared, no C# tracked |
| nuget | N/A | N/A | N/A | type not declared. .github/workflows/publish-release.yml passes enable_nuget: false |
| pypi | N/A | N/A | N/A | type not declared. .github/workflows/publish-release.yml passes enable_pypi: false |
| python | N/A | N/A | N/A | type not declared. The two root helpers are covered by the registry driftNote naming (python.directories.declared) |
| dotnet-publish | N/A | N/A | N/A | type not declared. .github/workflows/publish-release.yml passes enable_dotnet_publish: false |
| hugo | N/A | N/A | N/A | type not declared, no Hugo config tracked |
| docker | N/A | N/A | N/A | type not declared, no image built or published |
| branch-model | pass | pass | operational | main and develop exist. Rulesets match in the config check. .github/workflows/test-pull-request.yml:8-12 triggers on unfiltered pull_request, push to develop and dispatch. .github/workflows/test-pull-request.yml:33-45 aggregator posts the required check. develop trails main only by history (operational promotion model). Develop is also 2 commits ahead (un-promoted work in automations.yaml and OPERATIONS.md) |
| carried-scope | pass | pass | operational | mechanical audit clean at the audited ref. No spec/ or hub-hosted script tracked beyond the carried hub_fetch_run.py |
| repo-setup | pass | pass | operational | mechanical audit clean for secrets and Dependabot. .github/dependabot.yml dual-targets main and develop. Config check's one FAIL is the known `blocked` label |
| runtime-secrets | N/A | N/A | N/A | no .secrets/ directory. The platform-fixed secrets.yaml is ignored (.gitignore:41) with a tracked template |
| file-naming | pass | pass | operational | resize_snapshot.py and rename_entities.py snake_case. run-psscriptanalyzer.ps1 lowercase-hyphenated |
| verbatim-tree | pass | pass | operational | carried-trees gate 0 issues (.github/skills differs from hub develop only, known) |
| linter-parity | pass | pass | operational | .pre-commit-config.yaml:18-27 prose and eol gates match the catalog call. One root .markdownlint-cli2.jsonc. run-psscriptanalyzer.ps1:16 pins 1.23.0, matching the pinned hub validator |
| recurring-violations | pass | pass | operational | eol and eol-coverage gates 0 issues. US spelling set in cspell.json:3 and the validation run on the audited line passed. .editorconfig:19-21 and .gitattributes:5 pair LF. Carried AUDIT.md, CODESTYLE.md, WORKFLOW.md name no hub or sibling repo. Whole-tree prose violations are the known backlog, not graded (this repository's backlog is the largest of the set, mostly OPERATIONS.md) |
| readme-structure | pass | pass | operational | README.md:15-17 states releases ship on demand. Reference groups sorted and suffixed. Section order mechanical clean |
| workflow (WORKFLOW.md 5A/5B) | pass | pass | operational | .github/workflows/test-pull-request.yml:22-45. .github/workflows/publish-release.yml:19-60. .github/workflows/merge-bot-pull-request.yml:5-24 |
| source-only | pass | pass | operational | .github/workflows/publish-release.yml:46-60 tag-only release shape. version.json retained |

**5A.** D1.2: `validate` has no `if:` (.github/workflows/test-pull-request.yml:22-29). D1.5: one `always()` aggregator needs it (.github/workflows/test-pull-request.yml:33-45). D1.1/D1.3/D1.4/D1.7-D1.9: N/A, no build target or smoke build. D2.1/D2.3: `plan` runs first and the hub plan task refuses a ref other than main or develop (.github/workflows/publish-release.yml:19-27). Validation gates the publish (.github/workflows/publish-release.yml:30-39). D2.2/D2.5: in the pinned hub release task. D2.4: N/A. D3.1-D3.3: dispatch versions `github.ref_name` (.github/workflows/publish-release.yml:42-60). version.json:3-6 sets the floor and names main. D3.4/D3.5: N/A. D4.1: only `workflow_dispatch` publishes (.github/workflows/publish-release.yml:6-7). D4.2-D4.4/D4.7: pinned hub task (target_commitish is GitCommitId). Caller passes github: true, all enable_* false or default-off, expect_release_assets: false (.github/workflows/publish-release.yml:42-60). D4.5/D4.6: N/A. D5: N/A, no transfer artifact. D6.1-D6.3: hub task, `branch` passed (.github/workflows/publish-release.yml:42-60). D6.4: consistent. D7.1: ref-scoped group, cancel-in-progress false (.github/workflows/publish-release.yml:10-12). D7.2: publish grants contents and actions write (.github/workflows/publish-release.yml:42-60). D7.3: N/A. D7.4: `needs.validate.result == 'success'` (.github/workflows/publish-release.yml:42-60). D8.1: merge-bot caller on pull_request_target with per-PR group and both App secrets (.github/workflows/merge-bot-pull-request.yml:5-24). D8.2: Dependabot targets both branches. D8.3: N/A. D8.4: allowlist warning lives in the hub plan task. D9.1: every `uses:` SHA-pinned with tag comment (sha-pin gate 0 issues). D9.2: names carry the action/job/step suffixes. D9.3: multi-line run blocks start `set -Eeuo pipefail` (.github/workflows/test-pull-request.yml:33-45). D9.4: N/A. D9.5: eol gate 0 issues.

**5B.** S1, S4-S6, S9, S11-S13, S15, S16: N/A (no build target, push trigger, wrapper, deploy or package). S2/S3 (docs-only or workflow-only PR): validation runs, aggregator succeeds. S7 (dispatch): from main, plan publish=true, validate, tag X.Y.Z, prerelease false. From develop, `X.Y.Z-g<sha>`, prerelease true. S8 (other ref): the plan task exits 1. S10 (classification mismatch): the pinned hub validate-release job fails. A re-dispatch at the same version refreshes the release per D4.4. S14: handled inside the pinned hub release task.

## Defects (most severe first)

None.

## Drift Findings

None.

## Pending Adoption

None.

## Proposed Registry / Spec Updates

- Registry driftNote "Operational onboarding completed ..." describes finished work (setup.driftnotes.current) and names `spec/secrets.json` as part of the repo's self-audit, but the repository tracks no spec/ directory. Delete or trim the note.
