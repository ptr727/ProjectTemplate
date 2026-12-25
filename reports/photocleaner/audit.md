# Audit: PhotoCleaner

- **Audited branch:** main (`847c098`)
- **Run stamp:** `audit run 2026-12-25T19:06:28Z | hub e4dedc7b`
- **Types:** csharp, dotnet-publish, docker (from registry), release workflow model
- **Verdict:** operational
- **Date:** 2026-12-25

Re-audit after ptr727/PhotoCleaner#499 carried the fix for ptr727/PhotoCleaner#496 to `main`. The measuring hub checkout is `main` at `e4dedc7b`. Every dimension was judged by hand from a clone of the audited branch. A hub file a caller pins was read at `438acec4`, the 2.0.1940 release commit.

The mechanical run:

```text
audit run 2026-12-25T19:06:28Z | hub e4dedc7b

== PhotoCleaner (csharp, dotnet-publish, docker; release) @ main@847c098 ==
  DRIFT  tree: .github/skills/python-codestyle/SKILL.md matches a past hub revision, not the current canonical
  DRIFT  tree: .github/skills/python-codestyle/references/code-style.md matches a past hub revision, not the current canonical

1 repo(s) audited; 0 defect/letter/error finding(s).
```

- The two `python-codestyle` tree lines are the hub's own change after release 2.0.1940, not a failed resync. ptr727/ProjectTemplate#5275 tracks the resync they owe.
- `repo-config/configure.sh check` (release) reports one mismatch, the `blocked` label description, which is owed fleet-wide per ptr727/ProjectTemplate#5198. Every other checked setting matches.
- The host gate passed over 10 declared tools, 0 of them layered from the repository's own `host-tools.json`.
- The repo gate's `sha-pin`, `eol`, `eol-coverage`, `carried-trees` and `workflow-inputs` checks report no issue.
- Dependabot: github-actions present. The github-actions and nuget ecosystems each target `main` and `develop` (.github/dependabot.yml:6-7,15-16,26-27,35-36). The repository is public, so the self-hosted runner check is N/A.
- The whole-tree prose gate reports 62 violations across 10 files. The fleet rule fixes each as its file is next edited, so the count is not a finding.

## Develop Drift

`develop` vs `main`: ahead 0, behind 239. The two trees are identical, so this is not a drift finding.

## Dimensions

Judged at `main@847c098`.

| Dimension | Letter | Intent | Verdict | Evidence (file:line) |
| --- | --- | --- | --- | --- |
| csharp | pass | pass | operational | .editorconfig equals the hub file, with its `[*.cs]` block from :51. Directory.Build.props:3-9 net11.0, documentation file on, latest-all, All, TreatWarningsAsErrors. Directory.Packages.props:3 central versions. global.json:3-5,8. CS1591 is off per project, as the rule allows outside a library: PhotoCleaner/PhotoCleaner.csproj:6-7, PhotoCleanerBenchmarks/PhotoCleanerBenchmarks.csproj:3-4 and PhotoCleanerTests/.editorconfig:16. No file sets LangVersion. CodeCoverage 18.12.0 (Directory.Packages.props:11), coverage via validate-task.yml (test-pull-request.yml:60-67) |
| nuget | N/A | N/A | N/A | enable_nuget false (publish-release.yml:85) |
| pypi | N/A | N/A | N/A | no Python package, and enable_pypi false (publish-release.yml:86) |
| python | N/A | N/A | N/A | only the carried hook helper hub_fetch_run.py is tracked (AUDIT.md section 2 excludes it) |
| dotnet-publish | pass | pass | operational | ptr727/ProjectTemplate@438acec4:.github/actions/dotnet-publish-default/action.yml:67-69 smoke set linux-x64 and win-x64 is a strict subset of the full set. :91,:109-115 archive and `release-asset-<branch>-dotnet-publish` only when not smoke. Wired at publish-release.yml:84,88 |
| hugo | N/A | N/A | N/A | no Hugo config |
| docker | pass | pass | operational | ptr727/ProjectTemplate@438acec4:.github/workflows/build-docker-task.yml:297-300 registry `buildcache-<branch>`, no type=gha. ptr727/ProjectTemplate@438acec4:.github/workflows/build-release-task.yml:442-461 image builds regardless of release-create. Docker/README.md published by publish-release.yml:91-104 (hub task gates on main). Docker/Dockerfile:8,34 SDK and runtime 11.0 match global.json |
| branch-model | pass | pass | operational | config check: both rulesets match. main and develop hold the same tree |
| carried-scope | pass | pass | operational | the mechanical run reports no hub-only path |
| repo-setup | pass | pass | operational | the config check: Docker Hub, Codecov and codegen secrets ok in both stores. Only the known label mismatch |
| runtime-secrets | pass | pass | operational | .secrets/README.md:7 catalogs immich_api_key (no extension), .secrets/immich_api_key.example tracked, .gitignore:23-25 ignores real files |
| file-naming | pass | pass | operational | only scripts: hub_fetch_run.py (snake_case) and .husky/pre-commit (extensionless hook) |
| verbatim-tree | miss | pass | operational | the only two differing files match the resynced release, and the hub changed them after it. See Drift Findings |
| linter-parity | pass | pass | operational | single root .markdownlint-cli2.jsonc, cspell.json, .editorconfig. CI reaches them through validate-task.yml (test-pull-request.yml:60-67). .husky/pre-commit:70-101 equals the catalog hook without its Python block, which a non-Python repository drops |
| recurring-violations | miss | pass | operational | Letter miss recurring.spelling, under Drift Findings. .editorconfig:19-21 and .gitattributes:5 agree on LF. cspell.json:3 en-US. The prose gate finds no charset or dash violation, and its other counts are backlog |
| readme-structure | miss | pass | operational | README.md:18-23 has no sentence saying when a release ships, and no other README line says it. README.md:1275-1308 omits uv and Microsoft.Testing.Platform. The Table of Contents (:40-63), the MKVToolNix entry (:1298) and the `External` group are now right |
| workflow (WORKFLOW.md 5A/5B) | miss | pass | operational | every applicable guarantee and scenario passes. The letter miss is the two concurrency comments under Drift Findings |
| codegen | N/A | N/A | N/A | not a declared type |

**The D1.1 fix.** The old single `release` entry is gone. The `changes` job now outputs `docker` and `dotnet-publish` (test-pull-request.yml:24-26), each from its own filter entry (:42-58). The smoke build runs when either is true (:75), and each output drives its own `enable_` input (:86-87). The pinned filter action marks an entry when any one of its patterns matches, and it matches dotfiles.

| Pull request touches | docker | dotnet-publish | What builds |
| --- | --- | --- | --- |
| `Docker/Dockerfile` or `.dockerignore` | true | false | The image alone. The .NET job is skipped by its own condition (`ptr727/ProjectTemplate@438acec4:.github/workflows/build-release-task.yml:179`). The Docker job still runs, since its condition admits a skipped need (:445) |
| `global.json` | false | true | The binaries alone. The Docker job is skipped (:445) |
| `PhotoCleaner/**`, either root props file, `.editorconfig` or `version.json` | true | true | Both, the binaries first |
| `.github/workflows/**`, docs or tests alone | false | false | Nothing. The smoke build is skipped |

- The entries are complete. The image copies the root props files, `.editorconfig` and `PhotoCleaner/` (Docker/Dockerfile:20-21), never `global.json`. The publish project references no other project (PhotoCleaner/PhotoCleaner.csproj:31-43).
- The required check cannot go green wrongly. If the filter job fails, the smoke build is skipped but `changes` reads failure, so the aggregator fails (test-pull-request.yml:108-115). If the .NET build fails, the Docker job is skipped and the called workflow still reports failure.
- The required check cannot go red wrongly. A disabled target is a skipped job inside the called workflow, which still reports success. A smoke build that is skipped whole passes.
- The runs so far agree. On ptr727/PhotoCleaner#497, which touched a workflow file and a document, the smoke build was skipped and the required check passed. On ptr727/PhotoCleaner#498, which touched shared source, both targets built. No pull request touching one target's inputs alone has run yet, so those two rows rest on the trace.

**5A.**

- D1.1 and D1.4: pass, as traced above. No entry lists a workflow path (test-pull-request.yml:42-58).
- D1.2: `validate` has no condition (test-pull-request.yml:60-67). D1.3: `smoke: true` with both publish flags false (:83-85), and the hub leaf uploads only when not smoke (`ptr727/ProjectTemplate@438acec4:.github/actions/dotnet-publish-default/action.yml:91,109`).
- D1.5: the aggregator runs under `always()`, needs all three jobs, and takes the ruleset name only on a pull request (test-pull-request.yml:99-115). Its loop also accepts a skipped `changes` or `validate`. Neither job has a condition or a need, so neither can be skipped.
- D1.6: the token is mapped (test-pull-request.yml:66-67, publish-release.yml:55-56), and the statuses are informational (.codecov.yml:9,12). The hub leg collects, renames, checks and uploads the report (`ptr727/ProjectTemplate@438acec4:.github/workflows/validate-task.yml:1184-1206`). .github/actions/pre-test/action.yml:8-16 installs the real media tools first.
- D1.7 and D1.8: N/A, no NuGet or PyPI target. D1.9: the caller declares no line, so one leg runs the line global.json selects.
- D2.1: the plan runs first, and validate and publish gate on it (publish-release.yml:37-66). D2.2 and D2.5: `ptr727/ProjectTemplate@438acec4:.github/workflows/build-release-task.yml:142-175`. D2.3: `ptr727/ProjectTemplate@438acec4:.github/workflows/publish-plan-task.yml:67-73`.
- D2.4: the readme caller passes `repositories` alone (publish-release.yml:104), and the hub task fails a conflicting mix (`ptr727/ProjectTemplate@438acec4:.github/workflows/publish-docker-readme-task.yml:74-81`).
- D3.1: one branch per run (publish-release.yml:78-79). D3.2 and D3.3: version.json:3-6. D3.4: N/A, no package registry. D3.5: N/A, not a wrapper.
- D4.1: a weekly schedule and a dispatch, with no push trigger (publish-release.yml:18-22). D4.2 and D4.3: `ptr727/ProjectTemplate@438acec4:.github/workflows/build-release-task.yml:612-625`. D4.4: the same file at :506-527 and :613. D4.5: the same file at :444-445 and :470-472. D4.6: N/A, no deploy destination. D4.7: the same file at :530-569, with `actions: write` granted at publish-release.yml:71.
- D5.1 to D5.3 and D5.5: the asset delete follows the release create, is best-effort, and matches the branch-scoped name alone (`ptr727/ProjectTemplate@438acec4:.github/workflows/build-release-task.yml:627-653`). D5.4: `retention-days: 1` (`ptr727/ProjectTemplate@438acec4:.github/actions/dotnet-publish-default/action.yml:115`). D5.6: N/A, no deploy destination.
- D6.1: the download is by `pattern:` with `merge-multiple:` (`ptr727/ProjectTemplate@438acec4:.github/workflows/build-release-task.yml:496-502`). D6.2 and D6.3: both callers pass `branch` (test-pull-request.yml:94, publish-release.yml:79), which names every artifact. D6.4: both targets are enabled in the publisher (publish-release.yml:83-84) and have a filter entry, an output and an enable-forward in the pull request workflow.
- D7.1: a ref-scoped group that never cancels (publish-release.yml:26-28). D7.2: permissions deny by default (:30), and each job grants its own. D7.3: no workflow reads `github.event.inputs`, and each output is compared to `'true'` (publish-release.yml:50,66, test-pull-request.yml:75,86-87). D7.4: test-pull-request.yml:103-115, and the hub jobs guard optional needs with `!failure() && !cancelled()`.
- D8.1: merge-bot-pull-request.yml:5-29. D8.2: .github/dependabot.yml:5-43, with no codegen. D8.3: N/A, no upstream tracker. D8.4: `ptr727/ProjectTemplate@438acec4:.github/workflows/publish-plan-task.yml:85-91`.
- D9.1: SHA pins with tag comments at test-pull-request.yml:32,39,62,76, publish-release.yml:39,51,67,97 and merge-bot-pull-request.yml:22. D9.2: every job and step name carries its suffix, and the ruleset-bound name is at test-pull-request.yml:100. D9.3: test-pull-request.yml:107 and .github/actions/pre-test/action.yml:11 open with `set -Eeuo pipefail`, and publish-release.yml:65 uses `>-`. D9.4: `ptr727/ProjectTemplate@438acec4:.github/workflows/build-docker-task.yml:297-300`. D9.5: the `eol` check passes.

**5B.**

- S1 (PR on a build target): validate runs, and only the touched target's smoke build runs. The .NET smoke publishes two runtimes, and the image builds for amd64 with no push. No release and no transfer artifact. The aggregator passes.
- S2 (docs only) and S3 (workflows only): the filter marks nothing, so the smoke build is skipped. Validate runs, and the aggregator passes.
- S4 (PR into main carrying a target): the validate-release check exits early on smoke, so the promotion is not blocked. The run on ptr727/PhotoCleaner#499 did this.
- S5 and S6: N/A, the publisher has no push trigger (publish-release.yml:18-22).
- S7: a schedule or dispatch on main publishes a stable release with the 7z, a multi-arch image and the Docker Hub readme. A develop dispatch publishes a prerelease and an amd64 `develop` image, and the readme task does nothing. The transfer artifact is deleted after the release.
- S8 (dispatch from another ref): the plan job fails, and nothing else runs.
- S9 (weekly schedule at an unchanged version): the release create and the asset delete are skipped, and the image is pushed again.
- S10 (branch and version disagree): the validate-release job fails, and every build and publish is skipped.
- S14 (workflow files moved during a publish that creates a new tag): the pinned hub task dispatches the publisher and cancels this run. It fails instead where a person's push moved the branch. A dispatch that refreshes an existing release skips that step, since its tag is already there.
- S11, S12, S13, S15 and S16 are N/A: no upstream tracker, no deploy workflow, and no NuGet or PyPI job.

**5C.** Read-only. Release 1.1.224, dispatched on `main` at `46ae31f8`, holds the 7z, LICENSE and README, and its run left no transfer artifact. `main` at `847c098` has not been released yet. No writing probe was run.

## Defects (most severe first)

None.

## Drift Findings

1. README.md:18-23: the `Releases` sub-section has no sentence saying when a release ships. The publisher runs weekly on Monday or on demand (publish-release.yml:18-22).
2. README.md:1275-1308: `3rd Party Tools` omits uv, which the hook runs (.husky/pre-commit:99), and Microsoft.Testing.Platform, the test runner (global.json:8). Both are in the hub's spec/third-party-tools.json.
3. `.github/skills/python-codestyle/SKILL.md` and its `references/code-style.md` trail the hub, which changed both after release 2.0.1940. ptr727/ProjectTemplate#5275 tracks the resync they owe.
4. .github/workflows/merge-bot-pull-request.yml:9-11: the concurrency comment restates the reason and does not cite GOVERNANCE.md "Workflow YAML Conventions" exception (1) by number.
5. .github/workflows/publish-release.yml:24-26: the concurrency comment restates the reason and does not cite GOVERNANCE.md "Workflow YAML Conventions" exception (2) by number.
6. recurring.spelling: "cataloguing" at ARCHITECTURE.md:114 and PhotoCleaner/MediaUtilities.cs:180. The prose gate has no entry for that form, so it passes both.

## Pending Adoption

None.

## Proposed Registry / Spec Updates

None. The publish-shape, `files.intent`, `version.floor-agent` and dependabot `exclude-patterns` notes match what was observed. The `files.intent` note on `GOVERNANCE.md@309485c` cleared the advisory the last report quoted.
