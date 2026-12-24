# Audit: ESPHome-Config

- **Audited branch:** main (`e091edf`)
- **Run stamp:** `audit run 2026-12-24T04:14:30Z | hub 1753ab2d | main 274ca2fd`
- **Types:** source-only, python, cpp (from registry), operational workflow model
- **Verdict:** operational
- **Date:** 2026-12-23

Re-audit after the fleet resync to hub release 2.0.1930. The measuring hub checkout is `develop` at `1753ab2d`. That commit holds the registry corrections and the review gate fix. Canonicals are read from `main` at `274ca2fd`. The dimensions were judged by hand from a clone of the audited branch. This report was later corrected against the same audited commit, per ptr727/ProjectTemplate#5250.

The mechanical run:

```text
audit run 2026-12-24T04:14:30Z | hub 1753ab2d | main 274ca2fd

== ESPHome-Config (source-only, python, cpp; operational) @ main@e091edf ==
  clean (deterministic checks only; no project-type check in spec/project-types.json runs here, and the cross-cutting ones are covered only in part - AUDIT.md section 4)

1 repo(s) audited; 0 defect/letter/error finding(s).
```

- `repo-config/configure.sh check` (operational) reports one mismatch, the `blocked` label description, which is owed fleet-wide per ptr727/ProjectTemplate#5198. Every other checked setting matches.
- The host gate passed over 10 declared tools, 0 of them layered from the repository's own `host-tools.json`.
- Dependabot: github-actions and devcontainers present. The repository is public, so the self-hosted runner check is N/A.
- The whole-tree prose gate reports 181 violations across 15 files. The fleet rule fixes each as its file is next edited, so the count is not a finding.

## Develop Drift

`develop` vs `main`: ahead 0, behind 144. The two trees are identical, so this is not a drift finding.

## Dimensions

Judged at `main@e091edf`.

| Dimension | Letter | Intent | Verdict | Evidence (file:line) |
| --- | --- | --- | --- | --- |
| csharp | N/A | N/A | N/A | type not declared, no C# tracked |
| nuget | N/A | N/A | N/A | type not declared. .github/workflows/publish-release.yml passes enable_nuget: false |
| pypi | N/A | N/A | N/A | type not declared. .github/workflows/publish-release.yml passes enable_pypi: false |
| python | pass | pass | operational | pyproject.toml: virtual uv workspace root (build shape) with uv.lock, ruff, pyright strict on both member src trees, pytest-cov. Members' requires-python >=3.13 matches .python-version. Registry driftNote covers the unset pythonPlatform. .pre-commit-config.yaml:32-46 checks three platforms. CODECOV_TOKEN passed. Latest PR run: ruff clean, pyright 0 errors, 74 tests passed. The ESPHome codegen component is left out of the type check, as pyproject.toml documents |
| dotnet-publish | N/A | N/A | N/A | type not declared. .github/workflows/publish-release.yml passes enable_dotnet_publish: false |
| hugo | N/A | N/A | N/A | type not declared, no Hugo config tracked |
| docker | N/A | N/A | N/A | type not declared, no image built. .github/workflows/test-pull-request.yml:171-198 only runs a consumer image to compile |
| branch-model | pass | pass | operational | main and develop exist. Rulesets match in the config check. .github/workflows/test-pull-request.yml:20-24 triggers on unfiltered pull_request, push to develop and dispatch. .github/workflows/test-pull-request.yml:205-228 aggregator posts the required check. develop trails main only by history (operational promotion model) |
| carried-scope | pass | pass | operational | mechanical audit clean at the audited ref. No spec/ or hub-hosted script tracked beyond the carried hub_fetch_run.py |
| repo-setup | pass | pass | operational | mechanical audit clean for secrets and Dependabot. .github/dependabot.yml dual-targets main and develop. Config check's one FAIL is the known `blocked` label |
| runtime-secrets | N/A | N/A | N/A | no .secrets/ directory. The platform-fixed secrets.yaml is ignored (.gitignore:2) with a tracked template |
| file-naming | pass | pass | operational | Python files snake_case. .devcontainer/python/post-create.sh and easystart/tools/pull-apk.sh lowercase-hyphenated |
| verbatim-tree | pass | pass | operational | carried-trees gate 0 issues (.github/skills differs from hub develop only, known) |
| linter-parity | pass | pass | operational | .pre-commit-config.yaml:47-56 prose and eol gates match the catalog call. :22-46 ruff and pyright via uv run, matching CI. One root .markdownlint-cli2.jsonc |
| recurring-violations | pass | pass | operational | eol and eol-coverage gates 0 issues. US spelling set in cspell.json:3 and the validation run on the audited line passed. .editorconfig:19-21 and .gitattributes:5 pair LF. Carried AUDIT.md, CODESTYLE.md, WORKFLOW.md name no hub or sibling repo. Whole-tree prose violations are the known backlog, not graded |
| readme-structure | miss | pass | operational | README.md:16-19: Releases has shields only, without the sentence saying when a release happens (spec/readme-structure.md:12). Shields, sections and order mechanical clean |
| workflow (WORKFLOW.md 5A/5B) | miss | pass | operational | .github/workflows/merge-bot-pull-request.yml:7 lacks the `closed` type the catalog caller lists. Inert, since no delete-branch input is set. .github/workflows/test-pull-request.yml:34-228. .github/workflows/publish-release.yml:18-68 |
| source-only | pass | pass | operational | .github/workflows/publish-release.yml:50-68 tag-only release shape. version.json retained |
| cpp | pass | pass | operational | .clang-format drives .github/actions/validate/action.yml:16-27 (clang-format --Werror over tracked C/C++). The editor extension is recommended in ESPHome-Config.code-workspace:54 |

**5A.** D1.2: `validate` has no `if:` (.github/workflows/test-pull-request.yml:34-43). D1.5: one `always()` aggregator needs it (.github/workflows/test-pull-request.yml:205-228). D1.1/D1.3/D1.4/D1.7-D1.9: N/A, no build target or smoke build. D2.1/D2.3: `plan` runs first and the hub plan task refuses a ref other than main or develop (.github/workflows/publish-release.yml:30-37). Validation gates the publish (.github/workflows/publish-release.yml:39-48). D2.2/D2.5: in the pinned hub release task. D2.4: N/A. D3.1-D3.3: dispatch versions `github.ref_name` (.github/workflows/publish-release.yml:50-68). version.json:3-6 sets the floor and names main. D3.4/D3.5: N/A. D4.1: only `workflow_dispatch` publishes (.github/workflows/publish-release.yml:5-6). D4.2-D4.4/D4.7: pinned hub task (target_commitish is GitCommitId). Caller passes github: true, all enable_* false or default-off, expect_release_assets: false (.github/workflows/publish-release.yml:50-68). D4.5/D4.6: N/A. D5: N/A, no transfer artifact. D6.1-D6.3: hub task, `branch` passed (.github/workflows/publish-release.yml:50-68). D6.4: consistent. D7.1: ref-scoped group, cancel-in-progress false (.github/workflows/publish-release.yml:10-12). D7.2: publish grants contents and actions write (.github/workflows/publish-release.yml:50-68). D7.3: N/A. D7.4: `needs.validate.result == 'success'` (.github/workflows/publish-release.yml:50-68). D8.1: merge-bot caller on pull_request_target with per-PR group and both App secrets (.github/workflows/merge-bot-pull-request.yml:5-25). D8.2: Dependabot targets both branches. D8.3: N/A. D8.4: allowlist warning lives in the hub plan task. D9.1: every `uses:` SHA-pinned with tag comment (sha-pin gate 0 issues). D9.2: names carry the action/job/step suffixes. D9.3: multi-line run blocks start `set -Eeuo pipefail` (.github/workflows/test-pull-request.yml:205-228). D9.4: N/A. D9.5: eol gate 0 issues. The template compile matrix is the repository's own validation rather than a smoke build. So D1.4 stays N/A, although a change to the pull request workflow also runs that matrix (.github/workflows/test-pull-request.yml:86-91).

**5B.** S1, S4-S6, S9, S11-S13, S15, S16: N/A (no build target, push trigger, wrapper, deploy or package). S2/S3 (docs-only or workflow-only PR): validation runs, aggregator succeeds. A change to the pull request workflow also runs the compile matrix. S7 (dispatch): from main, plan publish=true, validate, tag X.Y.Z, prerelease false. From develop, `X.Y.Z-g<sha>`, prerelease true. S8 (other ref): the plan task exits 1. S10 (classification mismatch): the pinned hub validate-release job fails. A re-dispatch at the same version refreshes the release per D4.4. S14: handled inside the pinned hub release task. Repository compile gate: a PR touching templates/, test/, easystart/components/, tools/compile-lint/, a top-level device YAML or the PR workflow compiles the matrix (.github/workflows/test-pull-request.yml:91-94). A docs-only PR skips it and the aggregator passes. In the latest PR run every compile leg and the aggregator succeeded.

## Defects (most severe first)

None.

## Drift Findings

- readme.sections: README.md:16-19 lacks the Releases sentence. Judged drift because the dimension's intent (structure and order) holds. The sentence itself is stated nowhere else in the README.
- `.github/dependabot.yml:18-51` names `/` alone for github-actions, so the third-party pin in the repository's composite action gets no update pull request.
- `.github/workflows/merge-bot-pull-request.yml:11`: the concurrency comment does not cite GOVERNANCE.md "Workflow YAML Conventions" exception (1) by number.
- readme-structure: the README `3rd Party Tools` list omits pre-commit, which runs `.pre-commit-config.yaml`, and jq, which `.github/workflows/test-pull-request.yml:127` runs.
- `.github/workflows/publish-release.yml:10`: the concurrency comment does not cite GOVERNANCE.md "Workflow YAML Conventions" exception (2) by number.

## Pending Adoption

None.

## Proposed Registry / Spec Updates

None.
