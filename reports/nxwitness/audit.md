# Audit: NxWitness

- **Audited branch:** main (`7cb061d`)
- **Run stamp:** `audit run 2026-12-24T04:15:58Z | hub 1753ab2d | main 274ca2fd`
- **Types:** docker, upstream-wrapper, codegen, csharp (from registry), release workflow model
- **Verdict:** not operational
- **Date:** 2026-12-23

Re-audit after the fleet resync to hub release 2.0.1930. The measuring hub checkout is `develop` at `1753ab2d`. That commit holds the registry corrections and the review gate fix. Canonicals are read from `main` at `274ca2fd`. The dimensions were judged by hand from a clone of the audited branch. This report was later corrected against the same audited commit, per ptr727/ProjectTemplate#5250. It was corrected again against the same audited commit, per ptr727/ProjectTemplate#5261.

The mechanical run:

```text
audit run 2026-12-24T04:15:58Z | hub 1753ab2d | main 274ca2fd

== NxWitness (docker, upstream-wrapper, codegen, csharp; release) @ main@7cb061d ==
  clean (deterministic checks only; no project-type check in spec/project-types.json runs here, and the cross-cutting ones are covered only in part - AUDIT.md section 4)

1 repo(s) audited; 0 defect/letter/error finding(s).
```

- `repo-config/configure.sh check` (release) reports one mismatch, the `blocked` label description, which is owed fleet-wide per ptr727/ProjectTemplate#5198. Every other checked setting matches.
- The host gate passed over 10 declared tools, 0 of them layered from the repository's own `host-tools.json`.
- Dependabot: github-actions present. The repository is public, so the self-hosted runner check is N/A.
- The whole-tree prose gate reports 299 violations across 33 files. The fleet rule fixes each as its file is next edited, so the count is not a finding.

## Develop Drift

`develop` vs `main`: ahead 0, behind 245. The two trees are identical, so this is not a drift finding.

## Dimensions

Judged at `main@7cb061d`.

| Dimension | Letter | Intent | Verdict | Evidence (file:line) |
| --- | --- | --- | --- | --- |
| csharp | pass | pass | operational | .editorconfig:50 onward identical to the hub `[*.cs]` block. Directory.Build.props:3-8. Directory.Packages.props:3. global.json:3-5,8. CreateMatrixTests.csproj:8,13. CODECOV_TOKEN mapped at test-pull-request.yml:93-94 and publish-release.yml:61-62. .codecov.yml:5-12 |
| nuget | N/A | N/A | N/A | Directory.Build.props:9 `IsPackable` false. publish-release.yml:88 |
| pypi | N/A | N/A | N/A | publish-release.yml:89 |
| python | N/A | N/A | N/A | only the carried `hub_fetch_run.py` |
| dotnet-publish | N/A | N/A | N/A | publish-release.yml:87. Type not declared |
| hugo | N/A | N/A | N/A | no site config |
| docker | pass | pass | operational | cache: docker-build-base/action.yml:63-68,78-83 and hub@aae843c:build-docker-task.yml:297-300. docker-prepare/action.yml:41-51. Docker/README.md pushed by publish-release.yml:96-110 |
| branch-model | pass | pass | operational | config check: no ruleset failure. test-pull-request.yml:132 |
| carried-scope | pass | pass | operational | mechanical audit clean |
| repo-setup | pass | pass | operational | the config check reports these. Only the known label FAIL  |
| runtime-secrets | N/A | N/A | N/A | no secrets directory or env file tracked |
| file-naming | pass | pass | operational | Docker/*.sh and Make/*.sh are lowercase-hyphenated |
| verbatim-tree | pass | pass | operational | mechanical audit clean |
| linter-parity | pass | pass | operational | .husky/pre-commit:70,95-101. .husky/task-runner.json:4-31. .vscode/tasks.json Lint group |
| recurring-violations | miss | pass | operational | Drift: ARCHITECTURE.md:61 describes the hub Docker shape as dispatch plus schedule alone |
| readme-structure | miss | pass | operational | Drift: README.md:22 pre-release badge is frozen |
| workflow (WORKFLOW.md 5A/5B) | miss | miss | not-operational | D1.1 and D1.4: .github/workflows/test-pull-request.yml:74. D4.3 and S7: .github/workflows/publish-release.yml:83-84. See Defects |
| upstream-wrapper | miss | pass | operational | the upstream pins arrive by codegen (ARCHITECTURE.md:67), so there is no tracker or state-file caller. docker-prepare/action.yml:41-51 builds tags and args from Make/Matrix.json |
| codegen | pass | pass | operational | run-periodic-codegen-pull-request.yml:19-23. Hub run-codegen-pull-request-task.yml:23-28 matrix over main and develop. codegen/action.yml:13-14. No timestamp source found in CreateMatrix (the one `Guid` is a temp file name, AtomicFile.cs:18). Determinism not proven by running it |
| dependabot | miss | pass | operational | .github/dependabot.yml:57-75 github-actions uses `directory: "/"` only |

**5A.** D1: test-pull-request.yml:34-83 change gate, :86-94 validate, :101-125 smoke (NxMeta and NxMeta-LSIO, amd64, `smoke: true`), :131-153 `always()` aggregator. D2: hub build-release-task.yml:142-175. docker-build-base/action.yml:37-40. docker-prepare/action.yml:52-55. D3: version.json:3-6. D4: publish-release.yml:20-27 (dispatch, weekly, push of Make/Matrix.json), :44-50 plan, :83-84 release on main only, :91. D5.1 to D5.3 and D5.5: the hub release task holds the `release-asset-*` delete (`ptr727/ProjectTemplate@aae843c:.github/workflows/build-release-task.yml:627-653`), gated on `expect_release_assets` and the release create condition (:633), so it is skipped on this caller. It is best-effort (:637-652) and deletes by the branch-scoped name prefix alone (:645). D5.4: each `upload-artifact` in the task and its default leaves sets `retention-days: 1`. D5.6: N/A, no deploy destination. D6.1: the download is by `pattern:` with `merge-multiple:` (:496-501). D7: publish-release.yml:34-36, :39. D8: merge-bot-pull-request.yml:6-29. D9: SHA pins at docker-build-base/action.yml:45,50,56,71.

**5B.** PR on Docker/ or Matrix: validate and smoke, no push. PR changing the root `version.json` alone: smoke skipped, where S1 expects it to run. MISMATCH. PR on a base Dockerfile: base also builds, unpushed. Workflow-only PR: smoke runs (test-pull-request.yml:74), where hub D1.4 expects a skip. App Matrix push to main: full matrix, stable release, readme. Human Matrix edit: declined. Develop dispatch: `develop*` images, no GitHub release (publish-release.yml:84), where the hub release model expects a prerelease. Dispatch from another ref: plan fails. S4 (PR into main): the smoke build exits the validate-release check early (D2.2). S10: the pinned hub validate-release job fails. S14: handled inside the pinned hub release task.

## Defects (most severe first)

1. D1.4 (S3): a workflow-only pull request is smoke-built. Expected: the paths-filter marks no target. Observed: `.github/workflows/test-pull-request.yml:74` includes `.github/workflows/`. The repository's own WORKFLOW.md states it as deliberate.
2. D4.3 and S7: a `develop` publish cuts no GitHub prerelease. Expected: tag and prerelease. Observed: `.github/workflows/publish-release.yml:83-84` releases on the stable leg alone. ARCHITECTURE.md states it as deliberate.
3. D1.1 and S1: a root `version.json` change marks no image smoke build. That file sets the version every image ships, as its `:SemVer2` tag and `LABEL_VERSION` build argument (`ptr727/ProjectTemplate@aae843c:.github/workflows/build-docker-task.yml:253-301`), so it is an input of the images. Expected: the filter marks the images. Observed: `.github/workflows/test-pull-request.yml:74` matches `Make/Version.json` and not the root `version.json`.

The maintainer decided on 2026-12-23 that the repository follows the hub on the first two, so no registry driftNote is owed for them.

## Drift Findings

- `.github/dependabot.yml:59,69` name `/` alone for github-actions, so the pins in `.github/actions/docker-build-base/action.yml` never get an update pull request. The hub snippet adds `/.github/actions/*`. Graded drift because the ecosystem the audit requires is declared.
- `README.md:22`: the pre-release badge can no longer update, because of defect 2.
- `ARCHITECTURE.md:61`: says the hub's Docker shape is dispatch plus schedule alone.
- `.github/workflows/merge-bot-pull-request.yml:11`: the concurrency comment does not cite GOVERNANCE.md "Workflow YAML Conventions" exception (1) by number.
- readme-structure: the README `Releases` sub-section holds shields with no sentence saying when a release happens (spec/readme-structure.md item 2). The README says so elsewhere.
- upstream-wrapper: no tracker or state-file caller, since the upstream pins arrive by codegen (ARCHITECTURE.md:67).
- `.github/workflows/publish-release.yml:34`: the concurrency comment does not cite GOVERNANCE.md "Workflow YAML Conventions" exception (2) by number.
- `.github/workflows/run-periodic-codegen-pull-request.yml:10`: the concurrency comment does not cite exception (5) by number.

## Pending Adoption

None.

## Proposed Registry / Spec Updates

None.
