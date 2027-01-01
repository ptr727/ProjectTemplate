# Audit: EspDinIoT

- **Audited branch:** main (`a35ae91`)
- **Run stamp:** `audit run 2026-12-31T23:59:54Z | hub 7454f11d`
- **Types:** eda (from registry), release workflow model. The tree also holds first-party Python that no type declares
- **Verdict:** not conformant
- **Date:** 2026-12-31

This is the repository's first report. Its standup, ptr727/EspDinIoT#36, reached `main` in ptr727/EspDinIoT#28. A hub file a caller pins was read at `7454f11d`, the 2.0.2048 release commit.

The mechanical run:

```text
audit run 2026-12-31T23:59:54Z | hub 7454f11d

== EspDinIoT (eda; release) @ main@a35ae91 ==
  DRIFT  registry: pullRequestCheck is false, yet .github/workflows/test-pull-request.yml on main and develop posts 'Check pull request workflow status job' on a pull request run. Drop the field and apply the rulesets again, so they require the check
  DRIFT  registry: tracked .py file(s) present on the tree but types omits 'python'. Declare the type, or record a driftNote naming (python.directories.declared) with the reason Python is not tracked.
  DRIFT  secrets: CODECOV_TOKEN in the actions store is claimed in that store by no applicable mechanism (stale?)
  DRIFT  secrets: CODECOV_TOKEN in the dependabot store is claimed in that store by no applicable mechanism (stale?)
  DRIFT  registry: driftNote says 'planned' while 4 finding(s) are open - confirm it describes one of them rather than closed work: "Planned: a dispatch-only source release publisher (ptr727/EspDinIoT#29..."

1 repo(s) audited; 0 defect/letter/error finding(s).
Findings are a point-in-time snapshot: re-run this audit before acting on them, and quote the
run stamp above in any issue derived from it (AUDIT.md section 8).
```

- `repo-config/configure.sh check` (release), run on 2026-12-31, reports that the configuration matches. It compares against payloads that leave out the required status check, because the registry entry sets `pullRequestCheck: false`.
- That command asks for a manual check of the description. The About text matches the README tagline (README.md:3) and the HISTORY.md opening (HISTORY.md:3).
- The hub repo gate, run on 2026-12-31 on the audited tree, reports 0 issues on every check. It resolved all 5 pins against GitHub.
- The whole-tree prose gate reports 244 violations across 9 files. Most are under `mechanical/`, and 16 are in the README. The fleet rule fixes each as its file is next edited, so the count is not a finding.
- Dependabot: github-actions present. Its newest runs, on 2026-12-31, succeeded on GitHub-hosted runners. Each ecosystem targets `main` and `develop` (.github/dependabot.yml:16-63).

## Develop Drift

`develop` vs `main`: ahead 0, behind 2. The two trees are identical, so this is not a drift finding.

## Dimensions

Judged at `main@a35ae91`.

| Dimension | Letter | Intent | Verdict | Evidence (file:line) |
| --- | --- | --- | --- | --- |
| csharp | N/A | N/A | N/A | No C# project |
| nuget | N/A | N/A | N/A | No NuGet package, enable_nuget false (.github/workflows/publish-release.yml:59) |
| pypi | N/A | N/A | N/A | No PyPI publish, enable_pypi false (.github/workflows/publish-release.yml:60) |
| python | miss | miss | not-conformant | `scripts/gen_schematic.py` and `scripts/_schematic_common.py` are first-party code. The tree holds no `pyproject.toml`, no `.python-version` and no test. Neither caller declares a Python directory (.github/workflows/test-pull-request.yml:23-24, publish-release.yml:37-38). See Defect 2 |
| dotnet-publish | N/A | N/A | N/A | No .NET publish |
| hugo | N/A | N/A | N/A | No site |
| docker | N/A | N/A | N/A | No image built or published, enable_docker false (.github/workflows/publish-release.yml:58) |
| branch-model | miss | pass | conformant | Both branches exist, and both rulesets match the composed payloads in the config check. Letter miss: the registry's `pullRequestCheck: false` has outlived its reason, which AUDIT.md section 4 grades as drift. The missing merge gate itself is graded under WORKFLOW.md D1.5, in Defect 1 |
| carried-scope | pass | pass | conformant | The mechanical run reports no hub-only, retired or unselected path. .github/copilot-instructions.md:34-42 holds the "Disproved Claims" rules with no entry of the hub's |
| repo-setup | miss | pass | conformant | The config check: settings and labels match, and both stores hold CODEGEN_APP_CLIENT_ID, CODEGEN_APP_PRIVATE_KEY and KICADLIBRARY_READ_TOKEN. Letter misses: the unclaimed CODECOV_TOKEN and the `Planned:` driftNote, under Drift Findings |
| runtime-secrets | N/A | N/A | N/A | No secrets directory and no env or secret file name in the tree. The one CI secret is a repository secret |
| file-naming | pass | pass | conformant | The mechanical run reports no name break. The `.py` files are snake_case, and `scripts/fetch-docs.ps1` and `mechanical/fetch-models.ps1` are lowercase-hyphenated |
| verbatim-tree | pass | pass | conformant | The mechanical run reports no tree difference, and the carried-trees gate reports 0 issues |
| linter-parity | pass | pass | conformant | One root `.markdownlint-cli2.jsonc` and one `cspell.json`. The prose and eol hooks match the catalog calls (.pre-commit-config.yaml:8-17). CI runs the same linters through the hub validator, PSScriptAnalyzer included. The absent ruff and type-check configs are part of Defect 2 |
| recurring-violations | miss | pass | conformant | The eol and eol-coverage gates report 0 issues. .editorconfig and .gitattributes:5 both default to LF. cspell.json sets en-US. Letter miss recurring.spelling, under Drift Findings |
| readme-structure | miss | pass | conformant | The mechanical run reports no section, shield, tagline, link-name or contents finding. The release sentence (README.md:17) matches the dispatch-only model. Letter misses: inline links, a missing tool entry, and the page settings text, under Drift Findings |
| workflow (WORKFLOW.md 5A/5B) | miss | miss | not-conformant | D1.5 fails at the live rulesets, per Defect 1. Every other applicable 5A item and 5B scenario passes. See 5A and 5B |
| eda | pass | pass | conformant | See Project Type Checks |

### Project Type Checks

- `eda.validation`: pass. The validate hook runs ERC on the root schematic and DRC with schematic parity on the board (.github/actions/validate/action.yml:23-95). Both run in a KiCad image pinned by digest (:8).
  - **ERC is a strict gate.** It fails on any error or warning (:35,41), and on an incomplete report (:37-40). The project file ignores 4 ERC rules and holds no exclusion.
  - **DRC gates all but three finding kinds.** They are a board with no outline, a footprint not placed, and an unconnected item (:67-70). Every other finding fails the step (:92-95), and so does an incomplete report (:61-64). The project file ignores 7 DRC rules and holds no exclusion.
  - **The green DRC says nothing about a layout.** The board has none yet. The run on ptr727/EspDinIoT#28 found only the missing outline and unplaced footprints, all ungated. The hook prints them as a warning (:89-91), and TODO.md holds the work to gate them.
  - **The gate has tripped on a real change.** ptr727/EspDinIoT#39 and ptr727/EspDinIoT#40 bump the part library. Both failed, each on 16 ERC warnings. Ten of those are symbols that no longer match the library.
- `eda.release.zip`: pass. The channel is a GitHub release, with no registry. The pipeline generates no fabrication output, so the board adds no file target (.github/workflows/publish-release.yml:53-62).
- `eda.build.deterministic`: N/A. No build-time artifact is generated. The version comes from the hub task's NBGV run over `version.json`.

**5A.** A short name below, such as test-pull-request.yml, is a file under `.github/workflows/`.

- D1.1, D1.3 and D1.4: N/A, no build target and no smoke build. WORKFLOW.md section 6 lets such a repository drop the job.
- D1.2: `validate` runs on every pull request with no condition and no branch filter (test-pull-request.yml:5,17-26). The aggregator needs it (:35), and the publisher gates on it (publish-release.yml:46-47). The validator warned that no Python gate reads the two scripts, which is Defect 2.
- D1.5: **fail**. The aggregator itself is right. It runs under `always()` and accepts only `success` (test-pull-request.yml:35-44). It takes the ruleset name only on a pull request (:33). Neither live ruleset holds a `required_status_checks` rule, so the check gates no merge.
- D1.6: N/A, no Python or C# test. D1.7 and D1.8: N/A, no package target. D1.9: N/A, no declared test line.
- D2.1: the plan runs first, and validate and publish gate on it (publish-release.yml:20-47). D2.2 and D2.5: `ptr727/ProjectTemplate@7454f11d:.github/workflows/build-release-task.yml:142-175`. D2.3: `ptr727/ProjectTemplate@7454f11d:.github/workflows/publish-plan-task.yml:67-73`. D2.4: N/A, no either-or input is passed.
- D3.1: one branch per run (publish-release.yml:53-54). D3.2 and D3.3: version.json:3-6 sets the floor and names `main` as public. D3.4: N/A, no package registry. D3.5: N/A, no upstream wrapper.
- D4.1: a dispatch is the only trigger (publish-release.yml:5-6). D4.2 and D4.3: `ptr727/ProjectTemplate@7454f11d:.github/workflows/build-release-task.yml:614-627`, with `expect_release_assets: false` and every build target off (publish-release.yml:58-62). D4.4: the skip leg is unreachable on a dispatch-only publisher. D4.5: the same hub file at :470. D4.6: N/A, no deploy destination. D4.7: the same file at :531-570, with `actions: write` granted at publish-release.yml:51.
- D5.1 to D5.3 and D5.5: the hub release task holds the `release-asset-*` delete (`ptr727/ProjectTemplate@7454f11d:.github/workflows/build-release-task.yml:634-655`). It is gated on `expect_release_assets` (:635), so it is skipped on this caller. It is best-effort (:639) and matches the branch-scoped prefix alone (:647). D5.4: this repository uploads no artifact. D5.6: N/A, no deploy destination.
- D6.1: the download is by `pattern:` with `merge-multiple:` (`ptr727/ProjectTemplate@7454f11d:.github/workflows/build-release-task.yml:496-502`), and this caller skips it. D6.2: `branch` is passed (publish-release.yml:54). D6.3: N/A, no artifact. D6.4: consistent, no target is enabled anywhere.
- D7.1: a ref-scoped group that never cancels (publish-release.yml:9-11). D7.2: permissions deny by default (test-pull-request.yml:12, publish-release.yml:14, merge-bot-pull-request.yml:15). Each calling job grants only what its callee needs (publish-release.yml:34-36,49-51). D7.3: no workflow reads `github.event.inputs`, and each output is compared to `'true'` (publish-release.yml:32,47). D7.4: N/A, no optional dependency in these callers.
- D8.1: merge-bot-pull-request.yml:5-24, keyed on the pull request number. Neither base requires a check today, so the merge-bot waits for every check on the head. It refused ptr727/EspDinIoT#40 after validation failed. D8.2: .github/dependabot.yml:16-63, with no codegen. D8.3: N/A, no upstream tracker. D8.4: `ptr727/ProjectTemplate@7454f11d:.github/workflows/publish-plan-task.yml:85-91`, a path this publisher never triggers.
- D9.1: every hub task is SHA-pinned with its tag, and the gate resolved each. D9.2: names carry their suffixes. D9.3: each multi-line bash block opens with `set -Eeuo pipefail` (test-pull-request.yml:40, .github/actions/validate/action.yml:19,28,52). D9.4: N/A, no image. D9.5: the eol gate passes.

**Secrets and the submodule token.** `KICADLIBRARY_READ_TOKEN` is in both stores, and the registry entry requires it.

- Both callers map it by name to `SUBMODULES_TOKEN` (test-pull-request.yml:26, publish-release.yml:40). Neither uses `secrets: inherit`.
- The hub checkout uses it with `persist-credentials: false` (`ptr727/ProjectTemplate@7454f11d:.github/workflows/validate-task.yml:1240-1245`), so the hook that runs pull request content never receives it.
- Dependabot reads it for the submodule registry (.github/dependabot.yml:7-12).
- The submodule is pinned to the library's 2.1.28 tag, and the ERC run on the audited tree resolved it. The token's own scope and expiry cannot be read through the API, so they were not checked.

**5B.**

- S2 (docs only) and S3 (workflows only): validate runs, and the aggregator passes on its success. There is no smoke build to skip.
- S7: a `main` dispatch tags the built commit as `0.1.<height>` with prerelease false. A `develop` dispatch tags `0.1.<height>-g<sha>` with prerelease true. Each release holds the source zip, LICENSE and README, and leaves no artifact.
- S8 (dispatch from another ref): the plan job fails, and nothing else runs.
- S10 (branch and version disagree): the validate-release job fails, and the release is skipped.
- S14 (workflow files moved during a publish that creates a new tag): the pinned hub task dispatches the publisher and cancels this run. It fails instead where a person's push moved the branch. The caller's `actions: write` lets it do both.
- S1 and S4: N/A, no build target. S5, S6 and S9: N/A, no push or schedule trigger. S11, S12, S13, S15, S16 and S17: N/A, no upstream tracker, no deploy workflow, no NuGet or PyPI job, and no main-only job.

**5C.** Read-only. On ptr727/EspDinIoT#28, which holds the audited tree, validate and the aggregator passed on the 2.0.2048 pins. ERC reported 0 findings there. The publisher has never run and no release exists, so its path is untested in a real publish. The maintainer decided on 2026-12-31 to make no release yet, and ptr727/EspDinIoT#29 stays open for the first one. The prepared probe is a dispatch of `publish-release.yml` on `main`, which is his to run.

## Defects (most severe first)

1. **No branch requires the pull request check (WORKFLOW.md D1.5).** Input: a pull request whose ERC or DRC failed, into `develop` or `main`. Observed: neither ruleset holds a `required_status_checks` rule, so a person can merge it. Expected: both rulesets require `Check pull request workflow status job`, which `.github/workflows/test-pull-request.yml:33` already posts. The registry's `pullRequestCheck: false` keeps the rule out. The maintainer approved requiring the check on both branches on 2026-12-31. The fix is the registry edit on this report's branch, then `configure.sh apply` once it merges.
2. **The first-party Python has no gate (the python dimension).** Input: a pull request changing `scripts/gen_schematic.py` or `scripts/_schematic_common.py`. Observed: no ruff, no type checker and no test reads either file, and the validator only warns. Expected: ruff, a strict type checker and tests over all first-party code (.github/skills/python-codestyle/SKILL.md:66-67, references/profiles.md:77-85 beside it). A root `.python-version` is also owed (CODESTYLE.md:17). ERC checks the schematic the generator wrote and not the code. Nothing in CI compares the committed sheets with the generator either, which ptr727/EspDinIoT#20 tracks. ptr727/EspDinIoT#41 tracks the work, and the registry note on this report's branch names it. That note records why the type is not declared. It accepts no exception from the gate.

## Drift Findings

The findings below that name no issue, apart from the registry and secret ones, are on the findings ledger, ptr727/EspDinIoT#38, or under ptr727/EspDinIoT#41.

- branch-model: the registry's `pullRequestCheck: false` has outlived its reason, since both branches carry a `test-pull-request.yml` that posts the check. The registry edit clears the field, and the rulesets need the apply in Defect 1.
- repo-setup: `CODECOV_TOKEN` is in both secret stores and no mechanism claims it. The registry note says it is kept for the planned Python tests. Both findings stay until Defect 2 is closed or the secret is removed.
- repo-setup: the `Planned:` driftNote still names the publisher and `dependabot.yml` as future work, and both are on `main`. The registry edit replaces the note with one that states the present fact.
- registry: `types` omits `python` while two first-party `.py` files are tracked. The registry edit records the reason in a note naming `(python.directories.declared)`, as the finding asks.
- readme-structure: the README holds 300 inline links where the style rule asks for reference links (.github/skills/comment-and-doc-style/SKILL.md:96), such as `README.md:889` and `README.md:1039-1061`. A further 38 inline anchors sit outside the Table of Contents, such as `README.md:177`. `docs/README.md`, `mechanical/` and `fabrication/README.md` hold inline links too. TODO.md names the README work, and ptr727/EspDinIoT#23 lists the rule.
- readme-structure: `3rd Party Tools` (`README.md:1063-1079`) omits jq, which the validate hook runs (`.github/actions/validate/action.yml:61,66,76,84,87-88`). The hub catalog holds an entry for it.
- readme-structure: the README says the project files already carry its configuration (`README.md:889`), and one stated setting does not match. The page title it gives (`README.md:929`) differs from the one at line 8 of `EspDinIoT.kicad_sch`. ptr727/EspDinIoT#42 tracks it.
- readme-structure: the heading at `README.md:951` is not in title case.
- recurring.spelling: "centre" at `mechanical/fusion-models.md:53`.
- Prose layout: `fabrication/README.md:3-5` hard-wraps a paragraph, against .github/skills/comment-and-doc-style/SKILL.md:110.
- Script rules, `CODESTYLE.md:74`: `scripts/fetch-docs.ps1:17-20` and `mechanical/fetch-models.ps1:20-23` declare parameters and answer no `-Help` or `-h`.
- Script rules, `CODESTYLE.md:60-62`: `scripts/gen_schematic.py:629-633` writes each sheet in place, and its entry point handles no signal (:651-667). An interrupt can leave a mixed set of sheets. The rule binds a script at its next edit, and ptr727/EspDinIoT#37 edited this one.

Observations, not findings:

- `OPERATIONS.md:45` and `.github/dependabot.yml:40` say a submodule bump proposes the library's highest version tag. The bumps of 2026-12-31 propose 2.1.40, and the highest tag is 2.1.104. The update log says 4 versions were filtered out by a cooldown, which `.github/dependabot.yml` does not set. GitHub lists 2.1.40 as a prerelease, and `CODESTYLE.md` "KiCad Board" says the pin is a release tag. ptr727/EspDinIoT#42 tracks it.
- No Dependabot ecosystem reads the KiCad image digest at `.github/actions/validate/action.yml:8`, so it moves only by hand.
- Design work that no dimension judges is tracked in the repository. The datasheets still to archive are in ptr727/EspDinIoT#20, and the conflicting mechanical notes in ptr727/EspDinIoT#14. ptr727/EspDinIoT#17 holds the schematic that lags the README's selections.

## Pending Adoption

None.

## Proposed Registry / Spec Updates

The branch that carries this report edits the registry entry. Read against this audit:

- **Cleared by the edit:** the `pullRequestCheck` field, the empty `publish` list, the `Planned:` note, and the undeclared Python files. The new `github-release` target matches `.github/workflows/publish-release.yml`.
- **Left open by the edit:** the unclaimed `CODECOV_TOKEN` in both stores.
- **After the merge:** run `configure.sh apply`, then `check`. Until the apply, the config check will report both rulesets as missing the required check.

The remaining fields match the tree: `eda`, the release model, `dispatch-only`, `hasDevelop` and `KICADLIBRARY_READ_TOKEN`. Spec updates: none.
