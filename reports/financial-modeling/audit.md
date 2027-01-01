# Audit: Financial-Modeling

- **Audited branch:** main (`957fef75`)
- **Run stamp:** `audit run 2027-01-01T16:12:21Z | hub 7454f11d`
- **Types:** python, source-only (from registry), release workflow model
- **Verdict:** not conformant
- **Date:** 2027-01-01

Re-audit after the fleet resync to hub release 2.0.2048. The dimensions were judged by hand at `5526d7a9`, a `develop` commit that ptr727/Financial-Modeling#3544 promoted. Between it and the audited `main`, only files under `data/` and one paragraph of `DOMAIN.md` changed. A hub file a caller pins was read at `7454f11d`, the 2.0.2048 release commit.

The repository holds private records. No content under `data/`, `config/`, `notes/` or `attic/` was reviewed for this report.

The mechanical run:

```text
audit run 2027-01-01T16:12:21Z | hub 7454f11d

== Financial-Modeling (python, source-only; release) @ main@957fef7 ==
  clean (deterministic checks only; no project-type check in spec/project-types.json runs here, and the cross-cutting ones are covered only in part - AUDIT.md section 4)

1 repo(s) audited; 0 defect/letter/error finding(s).
Findings are a point-in-time snapshot: re-run this audit before acting on them, and quote the
run stamp above in any issue derived from it (AUDIT.md section 8).
```

- `repo-config/configure.sh check` (release), run on 2026-12-31, reports that the configuration matches. It asks for a manual check of the description, which matches the README tagline (README.md:3).
- The hub repo gate, run on 2026-12-31 on the judged commit, reports 0 issues on every check. It resolved the hub pins. The setup-uv tag was read back by hand, and it resolves to its pin.
- The prose gate, run on 2026-12-31, reports 6127 violations across 326 files. It read `src`, `tests`, `analysis`, `docs`, `.github`, `.secrets` and the root files. The fleet rule fixes each as its file is next edited.
- Dependabot: github-actions and uv present. Each targets `main` and `develop` (.github/dependabot.yml:9-47). The repository is private, and the newest update jobs ran on GitHub-hosted runners. Two uv jobs of 2027-01-01 UTC failed. The `main` one stopped at the XlsxWriter update, which ptr727/Financial-Modeling#3450 tracks.

## Develop Drift

`develop` vs `main`: ahead 0, behind 344, read at `906125b8` and `957fef75`. Both hold the same tree. So `main` carries no content `develop` lacks, and this is not a drift finding.

## Dimensions

Judged at `5526d7a9`.

| Dimension | Letter | Intent | Verdict | Evidence (file:line) |
| --- | --- | --- | --- | --- |
| csharp | N/A | N/A | N/A | No C# project |
| nuget | N/A | N/A | N/A | No NuGet package, enable_nuget false (.github/workflows/publish-release.yml:78) |
| pypi | N/A | N/A | N/A | No PyPI publish, enable_pypi false (.github/workflows/publish-release.yml:79) |
| python | miss | miss | not-conformant | python.pyright.config misses both, under Defects. CI runs mypy strict (pyproject.toml:92) over `src` alone (:90). The other checks hold or are letter misses, per Python Evidence below and Drift Findings |
| dotnet-publish | N/A | N/A | N/A | No .NET publish |
| hugo | N/A | N/A | N/A | No site |
| docker | N/A | N/A | N/A | No image, enable_docker false (.github/workflows/publish-release.yml:77) |
| branch-model | pass | pass | conformant | The config check reports both rulesets active and matching. Aggregator name .github/workflows/test-pull-request.yml:32 |
| carried-scope | pass | pass | conformant | The mechanical run reports no hub-only, retired or unselected path |
| repo-setup | pass | pass | conformant | The config check: settings, labels, and the Codecov and codegen secrets in both stores all match. The mechanical run reports no missing or forbidden name. Dependabot dual-targets each ecosystem: .github/dependabot.yml:9-47. Its composite action gap is under Drift Findings |
| runtime-secrets | pass | pass | conformant | `.secrets/` tracks two `.example` templates and its README, which catalogs both (.secrets/README.md:36-37). .gitignore:44-46 un-ignores only those. The mechanical run reports no name break |
| file-naming | pass | pass | conformant | The mechanical run reports no script name break. No shell, PowerShell or batch script is tracked outside `data/` |
| verbatim-tree | pass | pass | conformant | The mechanical run reports no tree difference, and the carried-trees gate reports 0 issues |
| linter-parity | pass | pass | conformant | One root config per linter: .markdownlint-cli2.jsonc, cspell.json, .editorconfig, and pyproject.toml for ruff and mypy. CI reaches them through the hub validator (.github/workflows/test-pull-request.yml:19). The prose and eol calls match the hub snippet: .pre-commit-config.yaml:23,28. The hook runs ruff and no type checker, which the check allows until the whole Python corpus passes one |
| recurring-violations | miss | pass | conformant | cspell.json:3 en-US. .editorconfig:21,44-45 and .gitattributes:5,8-9 both default to LF with the Windows exceptions, and the eol gate passes. CODESTYLE.md, WORKFLOW.md and AUDIT.md name neither the template nor a sibling repository in prose. The mechanical run covers the other carried files. Letter misses: spelling, character set and comments, under Drift Findings |
| readme-structure | miss | pass | conformant | The mechanical run reports no section, shield, link or contents finding. Letter misses: the release sentence, the Release Notes text and four tools, under Drift Findings |
| workflow (WORKFLOW.md 5A/5B) | pass | pass | conformant | Every applicable 5A item and 5B scenario passes. See 5A and 5B. Two gaps in what `WORKFLOW.md` records are in Drift Findings |
| source-only | pass | pass | conformant | The publisher sets `github: true`, every `enable_*` input false and `expect_release_assets: false` (.github/workflows/publish-release.yml:76-82). version.json is retained, and the hub task runs NBGV (`ptr727/ProjectTemplate@7454f11d:.github/workflows/get-version-task.yml:75`) |

**Python Evidence.** A bare line number is in `pyproject.toml`.

- Profile: the root is a build-profile uv project, with `[project]` (:1), `[build-system]` (:48) and a tracked `uv.lock`. No caller declares a Python directory, so the root default applies. The mechanical run reports no directory finding.
- Ruff is configured at :61-83, and CI runs its lint and format checks. Every tool has its one config in `pyproject.toml`, and no standalone config is tracked.
- Both checkers name their platform (:89,125). CI runs mypy, and pyright is editor-only.
- Coverage: `pytest-cov` is a dev dependency (:37), with a source selected (:107,117).
- `uv.lock` resolves to LF (.gitattributes:5).
- `attic/` is outside the checks as retired code. The root ruff config excludes it (:67), and the registry's `(python.directories.coverage)` note records the maintainer's decision.

**5A.** A short name below, such as test-pull-request.yml, is a file under `.github/workflows/`.

- D1.1 and D1.4: N/A, no build target and so no paths filter or smoke build. D1.3: the hub task's own upload is gated on smoke being false (`ptr727/ProjectTemplate@7454f11d:.github/workflows/build-release-task.yml:434`).
- D1.2: `validate` runs on every pull request with no condition and no branch filter (test-pull-request.yml:6,17-26). The aggregator requires its success (:34,40), and the publisher gates on it too (publish-release.yml:68).
- D1.5: the aggregator runs under `always()` and needs the one other job (test-pull-request.yml:31-43). It takes the ruleset name only on a pull request (:32).
- D1.6: the suite runs under coverage and fails without a report (`ptr727/ProjectTemplate@7454f11d:.github/workflows/validate-task.yml:1044-1080`). The upload is best-effort (:1088-1096). The token is mapped on both paths (test-pull-request.yml:23, publish-release.yml:57), and both statuses are informational (.codecov.yml:10,13).
- D1.7 and D1.8: N/A, no NuGet or PyPI target. D1.9: both callers pass one named leg, `all-extras` (test-pull-request.yml:21, publish-release.yml:55), on the root `.python-version:1` line.
- D2.1: the ref assertion runs first, then the plan, and validate and publish gate on it (publish-release.yml:24-34,41,51-52,67-68). D2.2 and D2.5: `ptr727/ProjectTemplate@7454f11d:.github/workflows/build-release-task.yml:142-175`. D2.3: publish-release.yml:31-34. D2.4: each caller passes `test-matrix` alone, and the hub refuses it beside `test-matrix-file` (`ptr727/ProjectTemplate@7454f11d:.github/workflows/validate-task.yml:161-163`).
- D3.1: one branch per run (publish-release.yml:74-75). D3.2 and D3.3: version.json:3-6 sets the floor and names `main` as public. D3.4: N/A, no package registry. D3.5: N/A, no upstream wrapper.
- D4.1: dispatch only, with no push trigger (publish-release.yml:9-10). D4.2 and D4.3: `ptr727/ProjectTemplate@7454f11d:.github/workflows/build-release-task.yml:614-627`. D4.4: the same file at :506-528 and :615. D4.5: the same file at :470. D4.6: N/A, no deploy destination. D4.7: the same file at :530-570, with `actions: write` granted at publish-release.yml:72.
- D5.1 to D5.3 and D5.5: the hub release task holds the `release-asset-*` delete (`ptr727/ProjectTemplate@7454f11d:.github/workflows/build-release-task.yml:634-655`). It is gated on `expect_release_assets` (:635), so it is skipped on this caller. It is best-effort (:639) and matches the branch-scoped prefix alone (:647). D5.4: this repository owns no upload, and the hub task's own one sets `retention-days: 1` (:440). D5.6: N/A, no deploy destination.
- D6.1: the download is by `pattern:` with `merge-multiple:` (`ptr727/ProjectTemplate@7454f11d:.github/workflows/build-release-task.yml:496-502`). D6.2 and D6.3: the task reads `inputs.branch` (:621) and names its artifact with it (:437). D6.4: the publisher disables every target and expects no asset (publish-release.yml:77-82).
- D7.1: a ref-scoped group that never cancels (publish-release.yml:17-19). D7.2: permissions deny by default (publish-release.yml:14, test-pull-request.yml:13, merge-bot-pull-request.yml:15), and each calling job grants what its callee needs. D7.3: no workflow reads `github.event.inputs`, and the plan output is compared to `'true'` (publish-release.yml:52,68). D7.4: the hub release job guards optional needs with `!failure() && !cancelled()`.
- D8.1: merge-bot-pull-request.yml:5-24, keyed on the pull request number. D8.2: .github/dependabot.yml:9-47, with no codegen. D8.3: N/A, no upstream tracker. D8.4: `ptr727/ProjectTemplate@7454f11d:.github/workflows/publish-plan-task.yml:85-91`, a path this publisher never triggers.
- D9.1: every action and hub task is SHA-pinned with its tag (test-pull-request.yml:19, publish-release.yml:42,53,69, merge-bot-pull-request.yml:21, .github/actions/validate/action.yml:13). D9.2: names carry their suffixes, and the ruleset-bound name is at test-pull-request.yml:32. D9.3: each multi-line bash block opens with `set -Eeuo pipefail` (test-pull-request.yml:39, publish-release.yml:30, .github/actions/validate/action.yml:36, .github/actions/install-test-deps/action.yml:24,30), and no `if:` spans lines. D9.4: N/A, no image build. D9.5: every file under `.github/` is LF.

**5B.**

- S2 (docs only) and S3 (workflows only): validate runs and the aggregator passes. No smoke build exists.
- S1 and S4: N/A, no build target. S5, S6 and S9: N/A, no push or schedule trigger (publish-release.yml:9-10).
- S7 (dispatch): the ref assertion and the plan run, then validate, then the release job. No image or package job runs, since every `enable_*` input is false. From main the version is `0.1.Z` with prerelease false, and from develop `0.1.Z-g<sha>` with prerelease true. Each release holds the source archive, `LICENSE` and `README.md`. No transfer artifact exists to clean up.
- S8 (dispatch from another ref): the assertion job fails, and nothing else runs.
- S10 (branch and version disagree): the validate-release job fails, and the release is skipped.
- S14 (workflow files moved during a publish that creates a new tag): the pinned hub task dispatches the publisher and cancels this run. It fails instead where any update was not a push or merge by `ptr727-codegen[bot]` or `dependabot[bot]`.
- S11, S12, S13, S15, S16 and S17: N/A, no upstream tracker, no deploy workflow, no NuGet or PyPI job, and no main-only job.

**5C.** Read-only. The newest release is stable 0.1.1226, from a main dispatch of 2026-12-06 at `a65e24b5` on the 2.0.1655 pins. Its tag is on that commit, it holds the Latest flag, and it has `LICENSE` and `README.md` attached. The run left no artifact. A later dispatch of 2026-12-07 ended cancelled. No publish has run on the 2.0.2048 pins, so they are untested in a real publish. On ptr727/Financial-Modeling#3544 at `906125b8`, whose tree is the audited one, validate and the required check passed on those pins. No retained release is a prerelease, so the develop leg of S7 rests on the trace alone. No writing probe was run.

## Defects (most severe first)

1. python.pyright.config: CI type-checks `src` alone. A type error in `tests/` or `analysis/` passes every gate. The check asks for all live first-party code, tests included. `pyproject.toml:90` sets the scope, and `CODESTYLE.md:351-353` records the rest as owed. Tracked at ptr727/Financial-Modeling#3347, whose comment adds `analysis/`.

## Drift Findings

- python: all 143 lines carrying a `# type: ignore` name the rule but give no reason, 14 of them under `src`. An example is `src/finmodel/models/reconcile.py:97`. The rule asks for both (`CODESTYLE.md:356`). ptr727/Financial-Modeling#3347 tracks them.
- python: 40 `# noqa` lines give no reason on the line, 8 of them under `src`. Examples are `src/finmodel/doctext.py:553` and `tests/search/test_tnef.py:29`. The rule asks for one (`.github/skills/python-codestyle/references/code-style.md:11-12`).
- python: a parsed JSON value is assigned with no annotation in about 16 places outside the tests. Examples are `src/finmodel/config.py:674`, `src/finmodel/configschema.py:136` and `analysis/ocr_benchmark.py:246`. The tests do the same in about 320 places. The rule asks for one (`.github/skills/python-codestyle/references/code-style.md:61-64`), and no checker reports it.
- python: about 26 text-mode `subprocess` calls name no encoding, 12 of them outside the tests. Examples are `src/finmodel/doctext.py:211`, `src/finmodel/office/convert.py:110` and `src/finmodel/search/orient.py:285`. The rule asks for one (`.github/skills/python-codestyle/references/code-style.md:154-156`), and no checker reports it.
- python.version.consistent: `pyproject.toml:62,87` sets ruff `target-version` and mypy `python_version`. A project with a `[project]` table leaves both unset (`.github/skills/python-codestyle/SKILL.md:115-118`). The values agree with the root line today. `CODESTYLE.md:326-327` still tells a reader to set the first.
- python: the `ignore_missing_imports` list (`pyproject.toml:97`) names numpy, matplotlib and pdfplumber, which ship their own types. The rule allows the entry for an untyped module alone. Tracked at ptr727/Financial-Modeling#3351, with the matching text at `CODESTYLE.md:272-273`.
- setup.dependabot: `.github/dependabot.yml:11,21` watches `/` alone for github-actions, which does not cover composite actions. So `.github/actions/validate/action.yml:13` pins setup-uv v10.0.1, where the hub validator pins v10.4.2. Tracked at ptr727/Financial-Modeling#3389.
- workflow: `WORKFLOW.md:246-247` records D2.4 as N/A, yet the validator both callers reach holds an either/or pair of inputs. The file's own rule (:27-31) counts a called construct as contained. The behavior passes, per 5A. Tracked at ptr727/Financial-Modeling#3390.
- workflow: `WORKFLOW.md:16-23` places every hub scenario but S17, which is N/A here for want of a main-only job.
- readme-structure: the Releases sub-section has no sentence saying releases ship on demand (`README.md:18-21`).
- readme-structure: the Release Notes sub-section gives no current version or summary (`README.md:23-25`).
- readme-structure: `3rd Party Tools` (`README.md:424-471`) omits tools the tree uses. They are fonttools (`pyproject.toml:22`), onnxruntime (`pyproject.toml:29`), Tesseract (`host-tools.json:171`) and jpegtran (`host-tools.json:241`).
- recurring.spelling: British spellings run across the source, tests and docs. Examples are `OPERATIONS.md:382`, `src/finmodel/models/catalog.py:777` and `tests/test_catalog.py:302,339`. Most stand in docstrings and strings the prose gate does not check for spelling.
- recurring.charset: spaced hyphens stand as dashes in the root documents, such as `AUDIT.md:23`, `CODESTYLE.md:21`, `README.md:168` and `WORKFLOW.md:3`. One file under `docs/` holds an ellipsis character.
- recurring.comments: some comments narrate at length, such as the nine lines above one step at `.github/actions/validate/action.yml:46-54`. This and the rest of the prose backlog are fixed as each file is next edited.

The version, README, spelling, `# noqa`, JSON, encoding and S17 findings are on that repository's findings ledger, ptr727/Financial-Modeling#3077. A comment on ptr727/Financial-Modeling#3347 adds the `# type: ignore` lines in the tests.

## Pending Adoption

None.

## Proposed Registry / Spec Updates

- Registry: the note saying `CODESTYLE.md` is trimmed to General and Python is stale. The file now holds the .NET, Python, Shell and PowerShell sections (`CODESTYLE.md:181,228,398,411`). The change that carries this report deletes the note, which clears the finding.
- Registry: the other notes still describe the tree. The types, empty publish list, required secret and release trigger match it.
- Spec: none.
