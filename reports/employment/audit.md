# Audit: Employment

- **Audited branch:** main (`a4a598b`)
- **Run stamp:** `audit run 2026-12-31T18:22:40Z | hub 7454f11d`
- **Types:** source-only, python (from registry), operational workflow model
- **Verdict:** conformant
- **Date:** 2026-12-31

Re-audit after the fleet resync to hub release 2.0.2048. It measured `main` at `a4a598b`.

The mechanical run:

```text
audit run 2026-12-31T18:22:40Z | hub 7454f11d

== Employment (source-only, python; operational) @ main@a4a598b ==
  clean (deterministic checks only; no project-type check in spec/project-types.json runs here, and the cross-cutting ones are covered only in part - AUDIT.md section 4)

1 repo(s) audited; 0 defect/letter/error finding(s).
```

- `repo-config/configure.sh check` (operational), run 2026-12-31, reports that the configuration matches.
- The host gate passed over 10 declared tools, 0 of them layered from the repository's own `host-tools.json`.
- Dependabot: github-actions present.
- The whole-tree prose gate reports 118 violations across 11 files. The fleet rule fixes each as its file is next edited, so the count is not a finding.

## Develop Drift

`develop` vs `main`: ahead 0, behind 66. The two trees are identical, so this is not a drift finding.

## Dimensions

Judged at `main@a4a598b`.

| Dimension | Letter | Intent | Verdict | Evidence (file:line) |
| --- | --- | --- | --- | --- |
| csharp | N/A | N/A | N/A | type not declared, no C# tracked |
| nuget | N/A | N/A | N/A | type not declared. .github/workflows/publish-release.yml passes enable_nuget: false |
| pypi | N/A | N/A | N/A | type not declared. .github/workflows/publish-release.yml passes enable_pypi: false |
| python | miss | pass | conformant | A registry driftNote keeps the one retired `.py` under `Resume/Archive` outside the declared `scripts` (python.directories.declared). scripts/pyproject.toml: ruff and strict mypy, build profile with uv.lock, requires-python matching .python-version (3.13), mypy strict over the directory (`files = ["."]`), tests included. Letter miss python.pyright.config: an `ignore_missing_imports` override covers the pywin32 modules although a maintained stub package exists (`scripts/pyproject.toml:42-44`). .github/workflows/test-pull-request.yml:27-33 declares scripts and passes CODECOV_TOKEN. The pull request run on the promotion head `76727a9` succeeded |
| dotnet-publish | N/A | N/A | N/A | type not declared. .github/workflows/publish-release.yml passes enable_dotnet_publish: false |
| hugo | N/A | N/A | N/A | type not declared, no Hugo config tracked |
| docker | N/A | N/A | N/A | type not declared, no image built or published |
| branch-model | pass | pass | conformant | main and develop exist. The config check of 2026-12-31 reports a match. .github/workflows/test-pull-request.yml:7-11 triggers on unfiltered pull_request, push to develop and dispatch. .github/workflows/test-pull-request.yml:39-51 aggregator posts the required check. develop trails main only by history (operational promotion model) |
| carried-scope | pass | pass | conformant | mechanical audit clean at the audited ref. No spec/ or hub-hosted script tracked beyond the carried hub_fetch_run.py |
| repo-setup | pass | pass | conformant | mechanical audit clean for secrets and Dependabot. .github/dependabot.yml dual-targets main and develop. The config check reports a match |
| runtime-secrets | N/A | N/A | N/A | no repo-scoped secrets directory or env file named |
| file-naming | pass | pass | conformant | scripts/*.py are snake_case. No shell script tracked |
| verbatim-tree | pass | pass | conformant | carried-trees gate 0 issues |
| linter-parity | pass | pass | conformant | .pre-commit-config.yaml:37-46 prose and eol gates match the catalog call. :12-31 ruff and mypy per platform. Nested .markdownlint-cli2.jsonc files do not count as a second root config |
| recurring-violations | pass | pass | conformant | eol and eol-coverage gates 0 issues. US spelling set in cspell.json:3 and the pull request run on `76727a9`, a tree identical to the audited one, succeeded. .editorconfig:19-21 and .gitattributes:5 pair LF. Whole-tree prose violations are the known backlog, not graded. .github/prose-gate-excludes leaves out archived material |
| readme-structure | miss | pass | conformant | README.md:18-21: Releases has shields only, without the sentence saying when a release happens (spec/readme-structure.md:12). Shields, sections and order mechanical clean |
| workflow (WORKFLOW.md 5A/5B) | miss | pass | conformant | .github/workflows/test-pull-request.yml:21-51. .github/workflows/publish-release.yml:21-64. .github/workflows/merge-bot-pull-request.yml:5-24 |
| source-only | pass | pass | conformant | .github/workflows/publish-release.yml:50-64 tag-only release shape. version.json retained |

**5A.** D1.2: `validate` has no `if:` (.github/workflows/test-pull-request.yml:21-33). D1.5: one `always()` aggregator needs it (.github/workflows/test-pull-request.yml:39-51). D1.1/D1.3/D1.4/D1.7-D1.9: N/A, no build target or smoke build. D2.1/D2.3: `plan` runs first and the hub plan task refuses a ref other than main or develop (.github/workflows/publish-release.yml:21-27). Validation gates the publish (.github/workflows/publish-release.yml:30-43). D2.2/D2.5: in the pinned hub release task. D2.4: N/A. D3.1-D3.3: dispatch versions `github.ref_name` (.github/workflows/publish-release.yml:46-64). version.json:3-6 sets the floor and names main. D3.4/D3.5: N/A. D4.1: only `workflow_dispatch` publishes (.github/workflows/publish-release.yml:8-9). D4.2-D4.4/D4.7: pinned hub task (target_commitish is GitCommitId). Caller passes github: true, all enable_* false or default-off, expect_release_assets: false (.github/workflows/publish-release.yml:46-64). D4.5/D4.6: N/A. D5.1 to D5.3 and D5.5: the hub release task holds the `release-asset-*` delete (`ptr727/ProjectTemplate@7454f11d:.github/workflows/build-release-task.yml:634-655`). It is gated on `expect_release_assets` and the release create condition (:635), so it is skipped on this caller. It is best-effort (:638-655) and deletes by the branch-scoped name prefix alone (:647). D5.4: each `upload-artifact` in the task and its default leaves sets `retention-days: 1`. D5.6: N/A, no deploy destination. D6.1: the download is by `pattern:` with `merge-multiple:` (:495-501). D6.1-D6.3: hub task, `branch` passed (.github/workflows/publish-release.yml:46-64). D6.4: consistent. D7.1: ref-scoped group, cancel-in-progress false (.github/workflows/publish-release.yml:11-13). D7.2: publish grants contents and actions write (.github/workflows/publish-release.yml:46-64). D7.3: N/A. D7.4: `needs.validate.result == 'success'` (.github/workflows/publish-release.yml:46-64). D8.1: merge-bot caller on pull_request_target with per-PR group and both App secrets (.github/workflows/merge-bot-pull-request.yml:5-24). D8.2: Dependabot targets both branches. D8.3: N/A. D8.4: allowlist warning lives in the hub plan task. D9.1: every `uses:` SHA-pinned with tag comment (sha-pin gate 0 issues). D9.2: names carry the action/job/step suffixes. D9.3: multi-line run blocks start `set -Eeuo pipefail` (.github/workflows/test-pull-request.yml:39-51). D9.4: N/A. D9.5: eol gate 0 issues.

**5B.** S1, S4-S6, S9, S11-S13, S15, S16: N/A (no build target, push trigger, wrapper, deploy or package). S2/S3 (docs-only or workflow-only PR): validation runs, aggregator succeeds. S7 (dispatch): from main, plan publish=true, validate, tag X.Y.Z, prerelease false. From develop, `X.Y.Z-g<sha>`, prerelease true. S8 (other ref): the plan task exits 1. S10 (classification mismatch): the pinned hub validate-release job fails. A re-dispatch at the same version refreshes the release per D4.4. S14: handled inside the pinned hub release task. S17 N/A, no main-only validator job.

## Defects (most severe first)

None.

## Drift Findings

- `.github/workflows/publish-release.yml:11`: the `concurrency:` key has no comment at all, so nothing cites GOVERNANCE.md "Workflow YAML Conventions" exception (2).
- readme.sections: README.md:18-21 lacks the Releases sentence. Judged drift because the dimension's intent (structure and order) holds. The sentence itself is stated nowhere else in the README.
- python.pyright.config: `scripts/pyproject.toml:42-44` sets `ignore_missing_imports` for `win32com`, `pythoncom` and `pywintypes`, and the dev group declares no `types-pywin32`. The same override names `docx`, whose package ships its own types. Expected: own types or a maintained stub first. Judged drift because first-party code is still checked strict.

## Pending Adoption

None.

## Proposed Registry / Spec Updates

None.
