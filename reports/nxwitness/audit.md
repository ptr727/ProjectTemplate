# Audit: NxWitness

- **Audited branch:** main (`37af041`)
- **Run stamp:** `audit run 2026-12-25T14:47:46Z | hub 0808156f | main 9efb478b`
- **Types:** docker, upstream-wrapper, codegen, csharp (from registry), release workflow model
- **Verdict:** operational
- **Date:** 2026-12-25

Re-audit after ptr727/NxWitness#770 reached `main`, which fixes the three defects the previous report recorded at `main@32f579b`. The measuring hub checkout is `develop` at `0808156f`. Canonicals are read from `main` at `9efb478b`. The dimensions were judged by hand from a clone of the audited branch. A hub file a caller pins was read at `438acec4`, the commit of release 2.0.1940. Between the two audited commits only the two workflows and four Markdown files changed. This report was later corrected against the same audited commit, per ptr727/ProjectTemplate#5272.

The mechanical run:

```text
audit run 2026-12-25T14:47:46Z | hub 0808156f | main 9efb478b

== NxWitness (docker, upstream-wrapper, codegen, csharp; release) @ main@37af041 ==
  DRIFT  intent: GOVERNANCE.md last changed 2026-12-24T20:14:59Z on main, and the intent canonical GOVERNANCE.md changed later at 2026-12-24T13:51:12-08:00 (309485c) - the copy possibly trails the hub, verify intent per AUDIT.md section 7
  DRIFT  tree: .github/skills/python-codestyle/SKILL.md matches a past hub revision, not the current canonical
  DRIFT  tree: .github/skills/python-codestyle/references/code-style.md matches a past hub revision, not the current canonical

1 repo(s) audited; 0 defect/letter/error finding(s).
```

- The two `python-codestyle` tree lines are the hub's own change after release 2.0.1940, not a failed resync. ptr727/ProjectTemplate#5275 tracks the resync they owe.
- The mechanical `intent` line on `GOVERNANCE.md` names hub commit `309485c4`. That commit adds one sentence to "Repository Onboarding and Conformance", a hub-only section no repository carries. There is nothing to adopt, so it is not graded as drift, and the registry now records that.
- `repo-config/configure.sh check` (release) reports one mismatch, the `blocked` label description, which is owed fleet-wide per ptr727/ProjectTemplate#5198. Every other checked setting matches.
- The host gate passed over 10 declared tools, 0 of them layered from the repository's own `host-tools.json`.
- Dependabot: nuget, github-actions, and docker present. The repository is public, so the self-hosted runner check is N/A.
- The whole-tree prose gate reports 289 violations across 33 files. The fleet rule fixes each as its file is next edited, so the count is not a finding.

## Develop Drift

`develop` vs `main`: ahead 0, behind 247. The two trees are identical, so this is not a drift finding.

## Dimensions

Judged at `main@37af041`.

| Dimension | Letter | Intent | Verdict | Evidence (file:line) |
| --- | --- | --- | --- | --- |
| csharp | pass | pass | operational | .editorconfig:51 onward identical to the hub `[*.cs]` block. Directory.Build.props:3-8. Directory.Packages.props:3. global.json:3-5,8. CreateMatrixTests.csproj:8,13. CODECOV_TOKEN mapped at test-pull-request.yml:95-96 and publish-release.yml:61-62. .codecov.yml:5-12 |
| nuget | N/A | N/A | N/A | Directory.Build.props:9 `IsPackable` false. publish-release.yml:87 |
| pypi | N/A | N/A | N/A | publish-release.yml:88 |
| python | N/A | N/A | N/A | only the carried `hub_fetch_run.py` |
| dotnet-publish | N/A | N/A | N/A | publish-release.yml:86. Type not declared |
| hugo | N/A | N/A | N/A | no site config |
| docker | pass | pass | operational | cache: docker-build-base/action.yml:63-68,78-83 and hub@438acec4:build-docker-task.yml:297-300. docker-prepare/action.yml:41-51. Docker/README.md pushed by publish-release.yml:95-109 |
| branch-model | pass | pass | operational | config check: no ruleset failure. test-pull-request.yml:135 |
| carried-scope | pass | pass | operational | the mechanical run reports no hub-only path |
| repo-setup | pass | pass | operational | the config check reports these. Only the known label FAIL  |
| runtime-secrets | N/A | N/A | N/A | no secrets directory or env file tracked |
| file-naming | pass | pass | operational | Docker/*.sh and Make/*.sh are lowercase-hyphenated |
| verbatim-tree | miss | pass | operational | the only two differing files match the resynced release, and the hub changed them after it. See Drift Findings |
| linter-parity | pass | pass | operational | .husky/pre-commit:70,95-101. .husky/task-runner.json:4-31. .vscode/tasks.json Lint group |
| recurring-violations | pass | pass | operational | no recurring violation found. The whole-tree prose count is backlog |
| readme-structure | miss | pass | operational | README.md:19-22: `Releases` has no sentence saying when a release ships |
| workflow (WORKFLOW.md 5A/5B) | miss | pass | operational | See 5A and 5B. The letter misses are D1.1's negated path, D1.2's extra smoke dependency and the concurrency comments, under Drift Findings |
| upstream-wrapper | miss | pass | operational | the upstream pins arrive by codegen (ARCHITECTURE.md:67), so there is no tracker or state-file caller. docker-prepare/action.yml:41-51 builds tags and args from Make/Matrix.json |
| codegen | pass | pass | operational | run-periodic-codegen-pull-request.yml:19-23. Hub run-codegen-pull-request-task.yml:23-28 matrix over main and develop. codegen/action.yml:13-14. No timestamp source found in CreateMatrix (the one `Guid` is a temp file name, AtomicFile.cs:18). Determinism not proven by running it |
| dependabot | miss | pass | operational | .github/dependabot.yml:57-75 github-actions uses `directory: "/"` only |

**5A.** D1: test-pull-request.yml:35-85 change gate, :88-96 validate, :104-128 smoke (NxMeta and NxMeta-LSIO, amd64, `smoke: true`), :134-156 `always()` aggregator. D1.1: the filter marks every path the images are built from, the root `version.json` included (:76). It drops `Docker/README.md` by an exclusion rather than by listing paths (:70). D1.4: no workflow path marks a target (:76). D1.2: smoke needs validate as well as changes (:106), where D1.2 describes a need for changes alone. D1.9: the caller declares no line, so one leg runs the line global.json selects. D2: hub build-release-task.yml:142-175. docker-build-base/action.yml:37-40. docker-prepare/action.yml:52-55. D2.4: the readme caller passes `manifest` with `manifest-jq` (publish-release.yml:105-106), and the hub task fails any other mix (`ptr727/ProjectTemplate@438acec4:.github/workflows/publish-docker-readme-task.yml:74-81`). D3: version.json:3-6. D3.5: the image tags come from Make/Matrix.json (docker-prepare/action.yml:41-51), and NBGV tags the release. D4: publish-release.yml:20-27 (dispatch, weekly, push of Make/Matrix.json), :44-50 plan, :83 release on both branches, :91 base images on main only. The hub marks a release off main a prerelease (`ptr727/ProjectTemplate@438acec4:.github/workflows/build-release-task.yml:619`). D5.1 to D5.3 and D5.5: the hub release task holds the `release-asset-*` delete (`ptr727/ProjectTemplate@438acec4:.github/workflows/build-release-task.yml:627-653`). It is gated on `expect_release_assets` and the release create condition (:633), so it is skipped on this caller. It is best-effort (:637-652) and deletes by the branch-scoped name prefix alone (:645). D5.4: each `upload-artifact` in the task and its default leaves sets `retention-days: 1`. D5.6: N/A, no deploy destination. D6.1: the download is by `pattern:` with `merge-multiple:` (:496-501). D7: publish-release.yml:34-36, :39. D8: merge-bot-pull-request.yml:6-29. D9: SHA pins at docker-build-base/action.yml:45,50,56,71.

**5B.** S1 (PR on a Dockerfile, `Make/Matrix.json` or the root `version.json`): validate and smoke, no push. A PR on a base Dockerfile also builds the base, unpushed. S2 (docs only, `Docker/README.md` included): the filter sets `image=false` (test-pull-request.yml:70-80), so smoke is skipped, validate runs, and the aggregator passes. S3 (workflows only): the same (:76). S4 (PR into main): the smoke build exits the validate-release check early (D2.2). S5 (a bot push to main such as an Actions bump): the publisher's paths name `Make/Matrix.json` alone (publish-release.yml:25-27), so nothing runs. S6 (App push of a matrix pin to main): full matrix, stable release, readme. A human matrix edit is declined with a warning. S7: a main dispatch publishes stable, and a develop dispatch pushes the `develop*` images and cuts a GitHub prerelease (:83). S8: the plan fails a dispatch from another ref. S9 (weekly schedule at an unchanged version): the images and base images are pushed again, and the release create is skipped. This caller uploads no release asset, so there is none to delete. S10: the pinned hub validate-release job fails. S14: handled inside the pinned hub release task. S11 to S13, S15 and S16 are N/A.

The develop prerelease in S7 is a trace. No develop publish has run since ptr727/NxWitness#770 changed that path.

## Defects (most severe first)

None. ptr727/NxWitness#770 fixed the three the previous report listed.

## Drift Findings

- `.github/dependabot.yml:59,69` name `/` alone for github-actions, so the pins in `.github/actions/docker-build-base/action.yml` never get an update pull request. The hub snippet adds `/.github/actions/*`. Graded drift because the ecosystem the audit requires is declared.
- `.github/workflows/test-pull-request.yml:70`: the filter subtracts `Docker/README.md` with a git exclusion, where D1.1 asks for listed paths rather than a negated one. The outcome holds, since the rest of the filter is a list.
- `.github/workflows/test-pull-request.yml:106`: `smoke-build` needs `validate` as well as `changes`, where D1.2 describes a need for `changes` alone. The outcome holds, since the aggregator needs all three jobs and fails on a failed `validate`.
- `.github/skills/python-codestyle/SKILL.md` and its `references/code-style.md` trail the hub, which changed both after release 2.0.1940. ptr727/ProjectTemplate#5275 tracks the resync they owe.
- `.github/workflows/merge-bot-pull-request.yml:11`: the concurrency comment does not cite GOVERNANCE.md "Workflow YAML Conventions" exception (1) by number.
- readme-structure: the README `Releases` sub-section holds shields with no sentence saying when a release happens (spec/readme-structure.md item 2). The README says so elsewhere.
- upstream-wrapper: no tracker or state-file caller, since the upstream pins arrive by codegen (ARCHITECTURE.md:67).
- `.github/workflows/publish-release.yml:34`: the concurrency comment does not cite GOVERNANCE.md "Workflow YAML Conventions" exception (2) by number.
- `.github/workflows/run-periodic-codegen-pull-request.yml:10`: the concurrency comment does not cite exception (5) by number.

## Pending Adoption

None.

## Proposed Registry / Spec Updates

The registry gains a `(files.intent)` driftNote naming `GOVERNANCE.md@309485c`, which clears the advisory above. The note the previous report proposed for `WORKFLOW.md` is no longer needed, since the audit does not raise that advisory any more.
