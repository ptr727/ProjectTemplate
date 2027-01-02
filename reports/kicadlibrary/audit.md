# Audit: KiCadLibrary

- **Audited branch:** main (`d01860d`)
- **Run stamp:** `audit run 2026-12-31T18:25:05Z | hub 7454f11d`
- **Types:** eda, python (from registry), release workflow model
- **Verdict:** conformant
- **Date:** 2026-12-31

A re-audit after the fleet resync to hub release 2.0.2048. It measured `main` at `d01860d`.

The mechanical run:

```text
audit run 2026-12-31T18:25:05Z | hub 7454f11d

== KiCadLibrary (eda, python; release) @ main@d01860d ==
  clean (deterministic checks only; no project-type check in spec/project-types.json runs here, and the cross-cutting ones are covered only in part - AUDIT.md section 4)

1 repo(s) audited; 0 defect/letter/error finding(s).
Findings are a point-in-time snapshot: re-run this audit before acting on them, and quote the
run stamp above in any issue derived from it (AUDIT.md section 8).
```

- `repo-config/configure.sh check` (release), run from hub `7454f11d`, reports that the configuration matches.
- Dependabot: github-actions present. The newest Dependabot run, on 2026-12-31, succeeded on a GitHub-hosted runner.
- The whole-tree prose gate reports 252 violations across 24 files. The fleet rule fixes each as its file is next edited, so the count is not a finding.

## Develop Drift

`develop` vs `main`: ahead 0, behind 129. The two trees are identical, so this is not a drift finding.

## Dimensions

Judged at `main@d01860d`.

| Dimension | Letter | Intent | Verdict | Evidence (file:line) |
| --- | --- | --- | --- | --- |
| csharp | N/A | N/A | N/A | Not a declared type. |
| nuget | N/A | N/A | N/A | Not a declared type. |
| pypi | N/A | N/A | N/A | Not a declared type. |
| python | pass | pass | conformant | `pyproject.toml:3-4,12-17,19-22` (ruff, mypy strict, versions match `.python-version` 3.13, platform named), `:28-33` coverage with `requirements-dev.txt` declaring pytest-cov. Hub validator runs the root (`test-pull-request.yml:60-62` python-directories). |
| dotnet-publish | N/A | N/A | N/A | Not a declared type. |
| hugo | N/A | N/A | N/A | Not a declared type. |
| docker | N/A | N/A | N/A | Not a declared type. |
| branch-model | pass | pass | conformant | Config check (live rulesets against composed payloads) reports a match. |
| carried-scope | pass | pass | conformant | Mechanical audit: no hub-only or retired file. |
| repo-setup | pass | pass | conformant | Mechanical audit and config check: required secrets present, none forbidden. |
| runtime-secrets | N/A | N/A | N/A | No `.secrets/` directory and no script reading a credential. |
| file-naming | pass | pass | conformant | Mechanical audit reports no name break. |
| verbatim-tree | pass | pass | conformant | Mechanical audit and the carried-trees gate at hub `7454f11d` report no issue. |
| linter-parity | pass | pass | conformant | `cspell.json:3`, root `.markdownlint-cli2.jsonc`, `.editorconfig:21`. CI reaches them through hub validate-task. Hook calls match the fleet form at `.pre-commit-config.yaml:29,34`. |
| recurring-violations | pass | pass | conformant | `.editorconfig:21,45`, `.gitattributes:5,8-9`, `cspell.json:3` (en-US). Whole-tree prose violations are the known backlog, not graded. |
| readme-structure | miss | pass | conformant | `README.md:16-19`: Releases sub-section has no sentence saying when a release happens (spec/readme-structure.md item 2. Registry releaseTrigger bot-push). Other sections present and ordered (`:5,10,21,39,50,79,480,508`). |
| workflow (WORKFLOW.md 5A/5B) | miss | pass | conformant | See 5A and 5B. Letter misses are the merge-bot drift findings below |
| eda | pass | pass | conformant | eda.release.zip: `.github/actions/build-release-asset/action.yml:33-48`. eda.validation: `.github/actions/validate/action.yml:20` (library check), `:33-48` (format drift), `:55-66` (freshness, ERC, DRC). eda.build.deterministic: zip contents come from committed files plus the computed version (`build-release-asset/action.yml:33-48`). |

**5A.** D1.2/D1.5 `test-pull-request.yml:51-53,89-109` validate always runs, always() aggregator with the expression name. D1.3 `:65-84` smoke true, contents: read. D2 and D3 are in the pinned hub tasks (`ptr727/ProjectTemplate@7454f11d` `build-release-task.yml:142-175`, `publish-plan-task.yml:69`). D4.1's trigger, plan gate, and validate gate hold at `publish-release.yml:9-25,39-51,65-68`. D4.2/D4.3 hub `build-release-task.yml:614-627`. D6.1 file target via the hook (`publish-release.yml:82`), upload and delete in the hub task. D5.1 to D5.3 and D5.5: the hub release task holds the `release-asset-*` delete (`ptr727/ProjectTemplate@7454f11d:.github/workflows/build-release-task.yml:634-656`), gated on `expect_release_assets` and the release create condition (:635). It follows the download and the release create. It is best-effort (:639-656) and deletes by the branch-scoped name prefix alone (:647). D5.4: each `upload-artifact` in the task and its default leaves sets `retention-days: 1`. D5.6: N/A, no deploy destination. D6.1: the download is by `pattern:` with `merge-multiple:` (:496-501). D6.4 enable set matches in both callers (`publish-release.yml:78-82`, `test-pull-request.yml:77-81`). D7.1 `publish-release.yml:27-31`. D7.2 `:34,70-72`. D8.1 `merge-bot-pull-request.yml:5-25` (pull_request_target, PR-number group, `permissions: {}`, hub task SHA-pinned with release comment). D8.2 `.github/dependabot.yml:10-48` github-actions and pip, each on main and develop (the two composite actions use no third-party action). D9 pins carry tags, workflow and job names follow the suffix rules. The release zip ships `README.md`, `LICENSE` and `provenance.tsv` (`.github/actions/build-release-asset/action.yml:33-35`), and both filters list each (`test-pull-request.yml:35-48`, `publish-release.yml:12-24`), as `WORKFLOW.md` D1.1 requires.

**5B.** S1 library PR: filter true, validate and smoke-build run, nothing uploaded, github-release skipped, aggregator success. A pull request changing only `README.md` or `LICENSE` is such a change and runs both. S2/S3 PR changing only docs no target ships, or only workflows: smoke-build skipped, aggregator success. S4 PR into main: smoke skips the version check, success. S5 Actions bump pushed to main: paths exclude it, nothing publishes. S6 bot push matching paths: plan publishes. A human merge does not. S7 dispatch: main stable, develop prerelease, asset consumed then deleted. S8 other ref: plan fails. S9 unchanged version on a push: release create and asset delete skipped. S10 classification mismatch: validate-release fails. S14 hub supersede path. S11-S13 and S15-S17 N/A.

## Defects (most severe first)

None.

## Drift Findings

- readme-structure: `README.md:16-19` lacks the release-cadence sentence. Graded drift rather than defect by judgment (one missing sentence, structure otherwise holds).
- `.github/workflows/merge-bot-pull-request.yml:11`: the concurrency comment does not cite GOVERNANCE.md "Workflow YAML Conventions" exception (1) by number.
- `.github/workflows/merge-bot-pull-request.yml:7` lacks the `closed` type the catalog caller lists. Inert, since no `delete-branch` input is set.
- readme-structure: the `3rd Party Tools` list omits shellcheck and shfmt, which `.vscode/tasks.json` lint tasks run.

## Pending Adoption

None.

## Proposed Registry / Spec Updates

None.
