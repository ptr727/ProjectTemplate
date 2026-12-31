# Audit: NxWitness

- **Audited branch:** main (`cc56d59`)
- **Run stamp:** `audit run 2026-12-31T18:26:11Z | hub 7454f11d`
- **Types:** docker, upstream-wrapper, codegen, csharp (from registry), release workflow model
- **Verdict:** conformant
- **Date:** 2026-12-31

A re-audit after the fleet resync to hub release 2.0.2048, measuring `main@cc56d59`. A hub file a caller pins was read at `7454f11d`, the commit of that release.

The mechanical run:

```text
audit run 2026-12-31T18:26:11Z | hub 7454f11d

== NxWitness (docker, upstream-wrapper, codegen, csharp; release) @ main@cc56d59 ==
  clean (deterministic checks only; no project-type check in spec/project-types.json runs here, and the cross-cutting ones are covered only in part - AUDIT.md section 4)

1 repo(s) audited; 0 defect/letter/error finding(s).
```

- `repo-config/configure.sh check` (release), run on 2026-12-31, reports that the configuration matches.
- Dependabot: nuget, github-actions, and docker present. The repository is public, so the self-hosted runner check is N/A.

## Develop Drift

`develop` vs `main`: ahead 0, behind 255. The two trees are identical, so this is not a drift finding.

## Dimensions

Judged at `main@cc56d59`.

| Dimension | Letter | Intent | Verdict | Evidence (file:line) |
| --- | --- | --- | --- | --- |
| csharp | pass | pass | conformant | .editorconfig:51 onward identical to the hub `[*.cs]` block. Directory.Build.props:3-8. Directory.Packages.props:3. global.json:3-5,8. CreateMatrixTests.csproj:8,13. CODECOV_TOKEN mapped at test-pull-request.yml:95-96 and publish-release.yml:61-62. .codecov.yml:5-12 |
| nuget | N/A | N/A | N/A | Directory.Build.props:9 `IsPackable` false. publish-release.yml:87 |
| pypi | N/A | N/A | N/A | publish-release.yml:88 |
| python | N/A | N/A | N/A | only the carried `hub_fetch_run.py` |
| dotnet-publish | N/A | N/A | N/A | publish-release.yml:86. Type not declared |
| hugo | N/A | N/A | N/A | no site config |
| docker | pass | pass | conformant | cache: docker-build-base/action.yml:63-68,78-83 and hub@7454f11d:build-docker-task.yml:297-300. docker-prepare/action.yml:41-51. Docker/README.md pushed by publish-release.yml:95-109 |
| branch-model | pass | pass | conformant | config check: configuration matches. test-pull-request.yml:135 |
| carried-scope | pass | pass | conformant | the mechanical run reports no hub-only path |
| repo-setup | pass | pass | conformant | the config check matches, and the mechanical run reports no secrets finding |
| runtime-secrets | N/A | N/A | N/A | no secrets directory or env file tracked |
| file-naming | pass | pass | conformant | Docker/*.sh and Make/*.sh are lowercase-hyphenated |
| verbatim-tree | pass | pass | conformant | the mechanical run reports no tree finding |
| linter-parity | pass | pass | conformant | .husky/pre-commit:70,95-101. .husky/task-runner.json:4-31. .vscode/tasks.json Lint group |
| recurring-violations | pass | pass | conformant | A grep over every tracked file outside the skills finds no smart quote. It finds an em dash in three script messages (`Docker/entrypoint.sh:21`, `Docker/s6-overlay/s6-rc.d/init-nx-relocate/run:93,96`). Known backlog, not graded |
| readme-structure | miss | pass | conformant | README.md:19-22: `Releases` has no sentence saying when a release ships |
| workflow (WORKFLOW.md 5A/5B) | miss | pass | conformant | See 5A and 5B. The letter misses are D1.1's negated path, D1.2's extra smoke dependency and the concurrency comments, under Drift Findings |
| upstream-wrapper | miss | pass | conformant | the upstream pins arrive by codegen (ARCHITECTURE.md:67), so there is no tracker or state-file caller. docker-prepare/action.yml:41-51 builds tags and args from Make/Matrix.json |
| codegen | pass | pass | conformant | run-periodic-codegen-pull-request.yml:19-23. Hub run-codegen-pull-request-task.yml:23-28 matrix over main and develop. codegen/action.yml:13-14. No timestamp source found in CreateMatrix (the one `Guid` is a temp file name, AtomicFile.cs:18). Determinism not proven by running it |
| dependabot | miss | pass | conformant | .github/dependabot.yml:57-75 github-actions uses `directory: "/"` only |

**5A.** D1: test-pull-request.yml:35-85 change gate, :88-96 validate, :104-128 smoke (NxMeta and NxMeta-LSIO, amd64, `smoke: true`), :134-157 `always()` aggregator. D1.1: the filter marks every path the images are built from, the root `version.json` included (:76). It drops `Docker/README.md` by an exclusion rather than by listing paths (:70). D1.4: no workflow path marks a target (:76). D1.2: smoke needs validate as well as changes (:106), where D1.2 describes a need for changes alone. D1.9: the caller declares no line, so one leg runs the line global.json selects. D2: hub build-release-task.yml:142-175. docker-build-base/action.yml:37-40. docker-prepare/action.yml:52-55. D2.4: the readme caller passes `manifest` with `manifest-jq` (publish-release.yml:105-106), and the hub task fails any other mix (`ptr727/ProjectTemplate@7454f11d:.github/workflows/publish-docker-readme-task.yml:74-81`). D3: version.json:3-6. D3.5: the image tags come from Make/Matrix.json (docker-prepare/action.yml:41-51), and NBGV tags the release. D4: publish-release.yml:20-27 (dispatch, weekly, push of Make/Matrix.json), :44-50 plan, :83 release on both branches, :91 base images on main only. The hub marks a release off main a prerelease (`ptr727/ProjectTemplate@7454f11d:.github/workflows/build-release-task.yml:621`). D5.1 to D5.3 and D5.5: the hub release task holds the `release-asset-*` delete (`ptr727/ProjectTemplate@7454f11d:.github/workflows/build-release-task.yml:634-655`). It is gated on `expect_release_assets` and the release create condition (:635), so it is skipped on this caller. It is best-effort (:639-655) and deletes by the branch-scoped name prefix alone (:647). D5.4: each `upload-artifact` in the task and its default leaves sets `retention-days: 1`. D5.6: N/A, no deploy destination. D6.1: the download is by `pattern:` with `merge-multiple:` (:496-502). D7: publish-release.yml:34-36, :39. D8: merge-bot-pull-request.yml:6-29. D9: SHA pins at docker-build-base/action.yml:45,50,56,71.

**5B.** S1 (PR on a Dockerfile, `Make/Matrix.json` or the root `version.json`): validate and smoke, no push. A PR on a base Dockerfile also builds the base, unpushed. S2 (docs only, `Docker/README.md` included): the filter sets `image=false` (test-pull-request.yml:70-80), so smoke is skipped, validate runs, and the aggregator passes. S3 (workflows only): the same (:76). S4 (PR into main): the smoke build exits the validate-release check early (D2.2). S5 (a bot push to main such as an Actions bump): the publisher's paths name `Make/Matrix.json` alone (publish-release.yml:25-27), so nothing runs. S6 (App push of a matrix pin to main): full matrix, stable release, readme. A human matrix edit is declined with a warning. S7: a main dispatch publishes stable, and a develop dispatch pushes the `develop*` images and cuts a GitHub prerelease (:83). Every publish now builds amd64 and arm64 (`ptr727/ProjectTemplate@7454f11d:.github/workflows/build-docker-task.yml:85`). S8: the plan fails a dispatch from another ref. S9 (weekly schedule at an unchanged version): the images and base images are pushed again, and the release create is skipped. This caller uploads no release asset, so there is none to delete. S10: the pinned hub validate-release job fails. S14: handled inside the pinned hub release task. S11 to S13, S15 and S16 are N/A. S17 N/A, no main-only validator job.

The develop prerelease and its arm64 images in S7 are a trace. This audit did not observe a develop publish of this commit.

## Defects (most severe first)

None.

## Drift Findings

- `.github/dependabot.yml:59,69` name `/` alone for github-actions, so the pins in `.github/actions/docker-build-base/action.yml` never get an update pull request. The hub snippet adds `/.github/actions/*`. Graded drift because the ecosystem the audit requires is declared.
- `.github/workflows/test-pull-request.yml:70`: the filter subtracts `Docker/README.md` with a git exclusion, where D1.1 asks for listed paths rather than a negated one. The outcome holds, since the rest of the filter is a list.
- `.github/workflows/test-pull-request.yml:106`: `smoke-build` needs `validate` as well as `changes`, where D1.2 describes a need for `changes` alone. The outcome holds, since the aggregator needs all three jobs and fails on a failed `validate`.
- `.github/workflows/merge-bot-pull-request.yml:11`: the concurrency comment does not cite GOVERNANCE.md "Workflow YAML Conventions" exception (1) by number.
- readme-structure: the README `Releases` sub-section holds shields with no sentence saying when a release happens (spec/readme-structure.md item 2). The README says so under Build Process (`README.md:469-471`).
- upstream-wrapper: no tracker or state-file caller, since the upstream pins arrive by codegen (ARCHITECTURE.md:67).
- `.github/workflows/publish-release.yml:34`: the concurrency comment does not cite GOVERNANCE.md "Workflow YAML Conventions" exception (2) by number.
- `.github/workflows/run-periodic-codegen-pull-request.yml:10`: the concurrency comment does not cite exception (5) by number.
- readme.shields: the Docker badge groups at `README.md:26-84` end no badge line with a backslash. `spec/readme-structure.md:29` asks for one on each line but a group's last.

## Pending Adoption

None.

## Proposed Registry / Spec Updates

None.
