# Audit: Financial-Modeling

- **Audited branch:** main (`1df08074`)
- **Run stamp:** `audit run 2026-12-25T19:06:29Z | hub e4dedc7b`
- **Types:** python, source-only (from registry), release workflow model
- **Verdict:** not operational
- **Date:** 2026-12-25

Re-audit after the fleet resync to hub release 2.0.1940. The measuring hub checkout is `main` at `e4dedc7b`, which is also where the canonicals are read. The dimensions were judged by hand from a clone of the audited branch. A hub file a caller pins was read at `438acec4`, the commit release 2.0.1940 tags.

The mechanical run:

```text
audit run 2026-12-25T19:06:29Z | hub e4dedc7b

== Financial-Modeling (python, source-only; release) @ main@1df0807 ==
  DRIFT  section: '.NET' not found as a heading in CODESTYLE.md on main (renamed or missing; verify intent per AUDIT.md section 7)
  DRIFT  section: 'PowerShell' not found as a heading in CODESTYLE.md on main (renamed or missing; verify intent per AUDIT.md section 7)
  DRIFT  section: 'Shell' not found as a heading in CODESTYLE.md on main (renamed or missing; verify intent per AUDIT.md section 7)
  DRIFT  intent: GOVERNANCE.md last changed 2026-12-24T21:01:10Z on main, and the intent canonical GOVERNANCE.md changed later at 2026-12-24T13:51:12-08:00 (309485c) - the copy possibly trails the hub, verify intent per AUDIT.md section 7
  DRIFT  intent: WORKFLOW.md last changed 2026-12-19T12:20:57Z on main, and the intent canonical WORKFLOW.md changed later at 2026-12-24T07:58:16-08:00 (de9ba7c) - the copy possibly trails the hub, verify intent per AUDIT.md section 7
  DRIFT  tree: .github/skills/python-codestyle/SKILL.md matches a past hub revision, not the current canonical
  DRIFT  tree: .github/skills/python-codestyle/references/code-style.md matches a past hub revision, not the current canonical

1 repo(s) audited; 0 defect/letter/error finding(s).
```

- The missing `CODESTYLE.md` headings are expected. The file is trimmed to General and Python by the maintainer's decision (`CODESTYLE.md:10,18-20`), which a registry driftNote records.
- The `intent` line on `GOVERNANCE.md` names hub commit `309485c4`. That commit changes one bullet of "Repository Onboarding and Conformance", a hub-only section this repository does not carry. There is nothing to adopt, so it is not graded as drift.
- The `intent` line on `WORKFLOW.md` names hub commit `de9ba7cb`. The resync did not touch this file, and the new text is not in it. The file is a source-only adaptation (`WORKFLOW.md:5-7`), not a copy. The commit changes D1.1, the `bot-push` path rules of section 3 and D4.1, the S2 wording, and the `homeassistant` and `eda` rows of section 6. This repository has no build target, no push trigger, and neither type. The adaptation records D1.1 as N/A (`WORKFLOW.md:242`). It states that the publisher has no `push` trigger (`:135-140`). It says in S2 that no pull request touches a build target (`:259`). Each still holds, so there is nothing to adopt. The earlier hub changes since the file last moved cover .NET test exclusion, the source-only wording, and the release-exists read. None contradicts the adaptation either.
- The `python-codestyle` tree lines are the hub's own change after release 2.0.1940, not a failed resync. Both files equal the hub's copies at `438acec4`. ptr727/ProjectTemplate#5275 tracks the resync they owe.
- `repo-config/configure.sh check` (release) reports one mismatch, the `blocked` label description, which is owed fleet-wide per ptr727/ProjectTemplate#5198. Every other checked setting matches.
- The host gate passed over 19 declared tools, 9 of them layered from the repository's own `host-tools.json`.
- Dependabot: github-actions present, and each ecosystem targets both `main` and `develop`. The repository is private. Its newest Dependabot run, of 2026-12-25, succeeded on a GitHub-hosted runner.
- The prose gate was run over `src`, `tests`, `.github` and the root Markdown files. It reports 5633 violations across 310 files. The fleet rule fixes each as its file is next edited, so the count is not a finding. Every other directory, the data included, was left out of the run.

## Develop Drift

`develop` vs `main`: ahead 8, behind 331. The merge base has the same tree as `main`, so `main` carries no content `develop` lacks. This is not a drift finding.

## Dimensions

Judged at `main@1df08074`.

| Dimension | Letter | Intent | Verdict | Evidence (file:line) |
| --- | --- | --- | --- | --- |
| csharp | N/A | N/A | N/A | Not a declared type. |
| nuget | N/A | N/A | N/A | Not a declared type. |
| pypi | N/A | N/A | N/A | Not a declared type. |
| python | miss | miss | not-operational | python.pyright.config: mypy is the CI checker and is now strict (`pyproject.toml:92`), but `files = ["src"]` (`:90`) leaves `tests/` and `analysis/` unchecked, under Defects. python.version.consistent: `[project]` with `requires-python` (`:6`) also sets ruff `target-version` (`:62`) and mypy `python_version` (`:87`). The rest pass. It is the build profile (`:1,48-50` with `uv.lock`), with ruff configured (`:61-83`) and one config file for every tool. Both checkers name their platform (`:89,125`). `pytest-cov` and a coverage source are set (`:37,107,117`). `uv.lock` resolves to LF (`.gitattributes:5`). No Python directory is declared, so the root default applies. |
| dotnet-publish | N/A | N/A | N/A | Not a declared type. |
| hugo | N/A | N/A | N/A | Not a declared type. |
| docker | N/A | N/A | N/A | Not a declared type. |
| branch-model | pass | pass | operational | Config check: both live rulesets match the composed payloads. The only FAIL is the fleet-wide `blocked` label (ptr727/ProjectTemplate#5198). |
| carried-scope | pass | pass | operational | The mechanical run reports no hub-only or retired path. |
| repo-setup | pass | pass | operational | Config check: the Codecov and codegen secrets are in both stores. The mechanical run reports no missing or forbidden name. |
| runtime-secrets | pass | pass | operational | `.secrets/` tracks `README.md` and `.example` templates only. `.secrets/README.md:36-37` catalogs each template, and `.gitignore:44-46` ignores everything else there. |
| file-naming | pass | pass | operational | The mechanical run reports no name break. No shell, PowerShell or batch script is tracked. |
| verbatim-tree | miss | pass | operational | The only differing files match the resynced release, and the hub changed them after it. See Drift Findings. |
| linter-parity | pass | pass | operational | One root config per linter: `.markdownlint-cli2.jsonc`, `cspell.json`, `.editorconfig`, and `pyproject.toml` for ruff and mypy. CI reaches them through the hub validator (`test-pull-request.yml:19`). The hook's prose gate and eol calls equal the catalog snippet (`.pre-commit-config.yaml:23,28`). |
| recurring-violations | miss | pass | operational | The charset check passes over the authored files read. The spelling check reports British spellings, under Drift Findings. Line endings are LF (`.editorconfig:21`), and `cspell.json:3` sets en-US. |
| readme-structure | miss | pass | operational | `README.md:18-21` has no sentence saying when a release happens. `README.md:23-25` gives no current version or summary. `README.md:424-473` omits tools the tree uses. See Drift Findings. |
| workflow (WORKFLOW.md 5A/5B) | pass | pass | operational | See 5A and 5B. |
| source-only | pass | pass | operational | `publish-release.yml:76-82` sets `github: true`, every `enable_*` false, and `expect_release_assets: false`. `version.json` is retained, and the hub task runs NBGV (`ptr727/ProjectTemplate@438acec4:.github/workflows/get-version-task.yml:75`). |

**5A.** `HUB` below stands for `ptr727/ProjectTemplate@438acec4:.github/workflows`.

- D1.1, D1.4: N/A, no build target and so no paths-filter or smoke build. D1.2: `validate` has no condition (`test-pull-request.yml:17-26`). D1.3: the release task gates its own upload on smoke being false (`HUB/build-release-task.yml:434`), and so does each default leaf. D1.5: the aggregator runs under `if: always()`, needs `validate`, and requires `success` (`test-pull-request.yml:31-43`). Its name is the ruleset's only on a pull request (`:32`).
- D1.6: the suite selects its coverage source (`pyproject.toml:107`), and the hub fails a run that wrote no report and uploads best-effort (`HUB/validate-task.yml:1073-1093`). Both callers map the token (`test-pull-request.yml:22-23`, `publish-release.yml:56-57`), and the statuses are informational (`.codecov.yml:10,13`). D1.7, D1.8: N/A, no package is built. D1.9: one named leg, `all-extras` (`test-pull-request.yml:21`), on the line `.python-version:1` selects.
- D2.1: the ref assertion runs first, then the plan, and validation and publishing gate on the plan (`publish-release.yml:24-52,67-68`). D2.2: `HUB/build-release-task.yml:161-175`. D2.3: `publish-release.yml:31-34` and `HUB/publish-plan-task.yml:67-73`. D2.4: both callers pass `test-matrix` alone, and the hub fails a run given `test-matrix-file` as well (`HUB/validate-task.yml:162-164`). D2.5: `HUB/build-release-task.yml:157-160`.
- D3.1: one branch per run (`publish-release.yml:74-75`). D3.2, D3.3: `version.json:3-6`. D3.4: N/A, no registry target. D3.5: N/A, no wrapped upstream.
- D4.1: dispatch is the only trigger (`publish-release.yml:9-10`), and publishing needs the plan and a successful validation (`:67-68`). D4.2: `HUB/build-release-task.yml:618`. D4.3: `HUB/build-release-task.yml:619-625`, with `expect_release_assets: false` (`publish-release.yml:82`). D4.4: `HUB/build-release-task.yml:506-527,613`. A dispatch refreshes the release, so the skip leg is unreachable here. D4.5: `HUB/build-release-task.yml:470`. D4.6: N/A, no deploy destination. D4.7: the supersede step (`HUB/build-release-task.yml:530`) has the `actions: write` it needs (`publish-release.yml:72`).
- D5.1 to D5.3 and D5.5: the hub task holds the `release-asset-*` delete (`HUB/build-release-task.yml:632-653`). It is gated on `expect_release_assets` and the release create condition (`:633`), so it is skipped on this caller. It is best-effort (`:637`) and deletes by the branch-scoped prefix alone (`:645`). D5.4: each `upload-artifact` in the task (`:440`) and its default leaves sets `retention-days: 1`. D5.6: N/A, no deploy destination.
- D6.1: the download is by `pattern:` with `merge-multiple:` (`HUB/build-release-task.yml:496-502`), skipped on this caller. D6.2: the `prerelease` value reads `inputs.branch` (`:619`). D6.3: the artifact name carries the branch (`:437`). D6.4: the publisher disables every target (`publish-release.yml:77-80`), and there is no filter or smoke build to keep in step.
- D7.1: a ref-scoped group that does not cancel (`publish-release.yml:17-19`). D7.2: every workflow denies by default, and each call grants what its callee needs (`publish-release.yml:14,58-60,70-72`, `test-pull-request.yml:13,24-26`). D7.3: the plan output is compared to `'true'` (`publish-release.yml:52,68`). D7.4: the hub release job tolerates skipped targets and fails closed on a failure (`HUB/build-release-task.yml:470`).
- D8.1: `merge-bot-pull-request.yml:5-25`, keyed on the pull request number, with `auto_merge_disabled` among its types. The hub task picks the method by base branch (`HUB/merge-bot-task.yml:46`), merges every Dependabot tier (`:78-86`), and re-arms once (`:284`). D8.2: `.github/dependabot.yml:9-47` lists github-actions and uv for both branches. The codegen half is N/A, no codegen workflow. D8.3: N/A, no upstream tracker. D8.4: the plan warns on an unrecognized actor (`HUB/publish-plan-task.yml:85-91`).
- D9.1: every reference is SHA-pinned with its tag (`test-pull-request.yml:19`, `publish-release.yml:42,53,69`, `merge-bot-pull-request.yml:22`, `.github/actions/validate/action.yml:13`). D9.2: job and step names carry their suffix, and the required check name matches the ruleset. D9.3: each multi-line bash block opens with `set -Eeuo pipefail` (`test-pull-request.yml:39`, `publish-release.yml:30`, `.github/actions/validate/action.yml:36`, `.github/actions/install-test-deps/action.yml:24,30`). D9.4: N/A, no image. D9.5: every file under `.github/` is LF.

**5B.**

| Scenario | Predicted run and skip | Version | Release | Artifacts left |
| --- | --- | --- | --- | --- |
| S2, docs only | validation runs, no smoke build exists, aggregator success | none | none | none |
| S3, workflows only | validation runs with actionlint, aggregator success | none | none | none |
| S7, dispatch of `main` | ref assertion, plan, validation, then the release job. Every build job skips | `X.Y.Z` | stable, with README and LICENSE | none |
| S7, dispatch of `develop` | as above | `X.Y.Z-g<sha>` | prerelease, with README and LICENSE | none |
| S8, dispatch of another ref | the ref assertion fails, and every later job skips | none | none | none |
| S10, classification mismatch | `validate-release` fails, and the release job skips | mismatched | none | none |
| S14, branch workflows moved on before a new tag | bot updates only: the publisher is dispatched and this run is cancelled. Any other update: the step fails | superseded | none from this run | none |

Each row equals the expected output. S1 and S4 are N/A, no build target. S5, S6 and S9 are N/A, no push or schedule trigger. S11 is N/A, no upstream tracker. S12 and S13 are N/A, no deploy workflow. S15 and S16 are N/A, no NuGet or PyPI job.

**5C.** Read-only probes: the newest release is stable, its tag is on the commit it names, and its attached files are README and LICENSE. No retained release is a prerelease, so the `develop` leg of S7 rests on the trace alone. The S8 dispatch from another ref was not run and is the maintainer's to run.

One live observation is outside the verdict. The newest publisher run, a dispatch of `main` on 2026-12-07, still reads `queued` with no job started. It runs an older commit than this audit, so it says nothing about the audited YAML. It sits in the concurrency group the next `main` dispatch joins, so it may hold that dispatch back. Cancelling it is the maintainer's step.

## Defects (most severe first)

1. python.pyright.config: CI type-checks `src` alone. A type error in `tests/` or `analysis/` passes every gate, where the check asks for all live first-party code, tests included. `pyproject.toml:90` sets the scope, and `CODESTYLE.md:311-312` records the rest as owed. ptr727/Financial-Modeling#3347 tracks the tests, and a comment on it adds `analysis/`.

## Drift Findings

- `pyproject.toml:62,87`: `target-version` and `python_version` are redundant beside `requires-python` (`:6`). `CODESTYLE.md:285-287` still tells a reader to set the first.
- `.github/dependabot.yml:11,21`: `directory: "/"` does not cover composite actions, where the hub's reference adds `/.github/actions/*`. The effect is visible. `.github/actions/validate/action.yml:13` pins setup-uv v10.0.1, and the hub validator this repository calls pins v10.4.2.
- `.github/skills/python-codestyle/SKILL.md` and its `references/code-style.md` trail the hub, which changed both after release 2.0.1940. ptr727/ProjectTemplate#5275 tracks the resync they owe.
- `attic/` holds retired Python that ruff excludes (`pyproject.toml:64-67`) and mypy does not read. No registry note records it as retired, which the hub's exemption asks for. The hub has no working form for that note here, as the last section says.
- `pyproject.toml:97`: the `ignore_missing_imports` list names numpy and matplotlib, which ship their own types. The rule allows the entry for an untyped module alone. ptr727/Financial-Modeling#3351 tracks the matching text at `CODESTYLE.md:235-238`.
- `README.md:18-21`: no sentence says releases ship on demand.
- `README.md:23-25`: the Release Notes sub-section gives no current version or summary.
- `README.md:424-473`: 3rd Party Tools omits the direct dependencies fonttools (`pyproject.toml:22`) and onnxruntime (`:29`), and the host tools Tesseract (`host-tools.json:171`) and jpegtran (`:241`). The repository's findings ledger, ptr727/Financial-Modeling#3077, lists onnxruntime.
- `WORKFLOW.md:244-245` records D2.4 as N/A because no workflow here declares an input. The validator both callers reach holds an either/or pair, `test-matrix` and `test-matrix-file`, and the file's own rule (`:27-31`) counts a called construct as contained.
- recurring.spelling: British spellings run across the authored source and docs. Examples are `OPERATIONS.md:382`, `src/finmodel/acquire/amazon.py:23`, `src/finmodel/models/catalog.py:777`, and `tests/test_catalog.py:302,339`.
- `.github/workflows/merge-bot-pull-request.yml:9-11`: the comment above `concurrency:` restates its reason and does not cite GOVERNANCE.md "Workflow YAML Conventions" exception (1) by number.
- `.github/workflows/merge-bot-pull-request.yml:7` lacks the `closed` type the catalog caller lists. Inert, since no `delete-branch` input is set.

## Pending Adoption

None.

## Proposed Registry / Spec Updates

- The registry gains a `(files.intent)` driftNote for each of `GOVERNANCE.md@309485c` and `WORKFLOW.md@de9ba7c`, both verified with nothing to adopt. They clear both advisories above.
- Hub gap: the retired-Python exemption needs a `(python.directories.coverage)` driftNote for code outside the declared Python directories. A repository that declares none has its whole root as the expected directory, so `spec/audit.py` never reports `attic/`. It would then call a note naming it stale. The hub needs either a form that works for a root-gated repository or a rule that such a repository declares its directories. ptr727/ProjectTemplate#5290 tracks it.
- No existing driftNote is stale.
