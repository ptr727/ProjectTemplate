# Audit: HomeAssistant-Config

- **Audited branch:** main (`82cd943`)
- **Run stamp:** `audit run 2026-12-31T18:24:19Z | hub 7454f11d`
- **Types:** source-only (from registry), operational workflow model
- **Verdict:** conformant
- **Date:** 2026-12-31

A re-audit after the fleet resync to hub release 2.0.2048. It measured `main` at `82cd943`.

The mechanical run:

```text
audit run 2026-12-31T18:24:19Z | hub 7454f11d

== HomeAssistant-Config (source-only; operational) @ main@82cd943 ==
  clean (deterministic checks only; no project-type check in spec/project-types.json runs here, and the cross-cutting ones are covered only in part - AUDIT.md section 4)

1 repo(s) audited; 0 defect/letter/error finding(s).
Findings are a point-in-time snapshot: re-run this audit before acting on them, and quote the
run stamp above in any issue derived from it (AUDIT.md section 8).
```

- `repo-config/configure.sh check` (operational), run from hub `7454f11d`, reports that the configuration matches.
- Dependabot: github-actions present. The newest Dependabot run, on 2026-12-31, succeeded on a GitHub-hosted runner.
- The whole-tree prose gate reports 976 violations across 26 files. The fleet rule fixes each as its file is next edited, so the count is not a finding.

## Develop Drift

`develop` vs `main`: ahead 0, behind 86. The two trees are identical, so this is not a drift finding.

## Dimensions

Judged at `main@82cd943`.

| Dimension | Letter | Intent | Verdict | Evidence (file:line) |
| --- | --- | --- | --- | --- |
| csharp | N/A | N/A | N/A | type not declared, no C# tracked |
| nuget | N/A | N/A | N/A | type not declared. .github/workflows/publish-release.yml passes enable_nuget: false |
| pypi | N/A | N/A | N/A | type not declared. .github/workflows/publish-release.yml passes enable_pypi: false |
| python | N/A | N/A | N/A | type not declared. The two root helpers are covered by the registry driftNote naming (python.directories.declared) |
| dotnet-publish | N/A | N/A | N/A | type not declared. .github/workflows/publish-release.yml passes enable_dotnet_publish: false |
| hugo | N/A | N/A | N/A | type not declared, no Hugo config tracked |
| docker | N/A | N/A | N/A | type not declared, no image built or published |
| branch-model | pass | pass | conformant | main and develop exist. Rulesets match in the config check. .github/workflows/test-pull-request.yml:8-12 triggers on unfiltered pull_request, push to develop and dispatch. .github/workflows/test-pull-request.yml:33-45 aggregator posts the required check. AGENTS.md:3 declares the operational model. develop trails main only by history (operational promotion model). |
| carried-scope | pass | pass | conformant | mechanical audit clean at the audited ref. No spec/ or hub-hosted script tracked beyond the carried hub_fetch_run.py |
| repo-setup | pass | pass | conformant | mechanical audit clean for secrets and Dependabot. .github/dependabot.yml:7-28 dual-targets main and develop. The config check reports a match |
| runtime-secrets | N/A | N/A | N/A | no .secrets/ directory. The platform-fixed secrets.yaml is ignored (.gitignore:41) with a tracked template |
| file-naming | pass | pass | conformant | resize_snapshot.py and rename_entities.py snake_case. run-psscriptanalyzer.ps1 lowercase-hyphenated |
| verbatim-tree | pass | pass | conformant | carried-trees gate 0 issues |
| linter-parity | pass | pass | conformant | .pre-commit-config.yaml:18-27 prose and eol gates match the catalog call. One root .markdownlint-cli2.jsonc. run-psscriptanalyzer.ps1:13 pins 1.25.0, matching the pinned hub validator (`ptr727/ProjectTemplate@7454f11d:.github/workflows/validate-task.yml:405`) |
| recurring-violations | pass | pass | conformant | eol and eol-coverage gates 0 issues. US spelling set in cspell.json:3 and the validation run on the promotion head `1616167` passed. .editorconfig:19-21 and .gitattributes:5 pair LF. Carried AUDIT.md, CODESTYLE.md, WORKFLOW.md name no hub or sibling repo. Whole-tree prose violations are the known backlog, not graded (the largest share in OPERATIONS.md) |
| readme-structure | pass | pass | conformant | README.md:15-17 states releases ship on demand. Reference groups sorted and suffixed. Section order mechanical clean |
| workflow (WORKFLOW.md 5A/5B) | pass | pass | conformant | .github/workflows/test-pull-request.yml:22-45. .github/workflows/publish-release.yml:19-60. .github/workflows/merge-bot-pull-request.yml:5-24 |
| source-only | pass | pass | conformant | .github/workflows/publish-release.yml:42-60 tag-only release shape. version.json retained |

**5A.** D1.2: `validate` has no `if:` (.github/workflows/test-pull-request.yml:22-29). D1.5: one `always()` aggregator needs it (.github/workflows/test-pull-request.yml:33-45). D1.1/D1.3/D1.4/D1.7-D1.9: N/A, no build target or smoke build. D2.1/D2.3: `plan` runs first and the hub plan task refuses a ref other than main or develop (.github/workflows/publish-release.yml:19-27). Validation gates the publish (.github/workflows/publish-release.yml:30-39). D2.2/D2.5: in the pinned hub release task. D2.4: N/A. D3.1-D3.3: dispatch versions `github.ref_name` (.github/workflows/publish-release.yml:42-60). version.json:3-6 sets the floor and names main. D3.4/D3.5: N/A. D4.1: only `workflow_dispatch` publishes (.github/workflows/publish-release.yml:6-7). D4.2-D4.4/D4.7: pinned hub task (target_commitish is GitCommitId). Caller passes github: true, all enable_* false or default-off, expect_release_assets: false (.github/workflows/publish-release.yml:42-60). D4.5/D4.6: N/A. D5.1 to D5.3 and D5.5: the hub release task holds the `release-asset-*` delete (`ptr727/ProjectTemplate@7454f11d:.github/workflows/build-release-task.yml:634-656`), gated on `expect_release_assets` and the release create condition (:635). So it is skipped on this caller. It is best-effort (:639-656) and deletes by the branch-scoped name prefix alone (:647). D5.4: each `upload-artifact` in the task and its default leaves sets `retention-days: 1`. D5.6: N/A, no deploy destination. D6.1: the download is by `pattern:` with `merge-multiple:` (:496-501). D6.1-D6.3: hub task, `branch` passed (.github/workflows/publish-release.yml:42-60). D6.4: consistent. D7.1: ref-scoped group, cancel-in-progress false (.github/workflows/publish-release.yml:10-12). D7.2: publish grants contents and actions write (.github/workflows/publish-release.yml:42-60). D7.3: N/A. D7.4: `needs.validate.result == 'success'` (.github/workflows/publish-release.yml:42-60). D8.1: merge-bot caller on pull_request_target with per-PR group and both App secrets (.github/workflows/merge-bot-pull-request.yml:5-24). D8.2: Dependabot targets both branches. D8.3: N/A. D8.4: allowlist warning lives in the hub plan task. D9.1: every `uses:` SHA-pinned with tag comment (sha-pin gate 0 issues). D9.2: names carry the action/job/step suffixes. D9.3: multi-line run blocks start `set -Eeuo pipefail` (.github/workflows/test-pull-request.yml:33-45). D9.4: N/A. D9.5: eol gate 0 issues.

**5B.** S1, S4-S6, S9, S11-S13, S15-S17: N/A (no build target, publishing push trigger, wrapper, deploy, package or main-only job). S2/S3 (docs-only or workflow-only PR): validation runs, aggregator succeeds. S7 (dispatch): from main, plan publish=true, validate, tag X.Y.Z, prerelease false. From develop, `X.Y.Z-g<sha>`, prerelease true. S8 (other ref): the plan task exits 1. S10 (classification mismatch): the pinned hub validate-release job fails. A re-dispatch at the same version refreshes the release per D4.4. S14: handled inside the pinned hub release task.

## Defects (most severe first)

None.

## Drift Findings

None.

## Pending Adoption

None.

## Proposed Registry / Spec Updates

None.
