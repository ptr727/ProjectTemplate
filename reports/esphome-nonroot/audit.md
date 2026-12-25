# Audit: ESPHome-NonRoot

- **Audited branch:** main (`ffb8b15`)
- **Run stamp:** `audit run 2026-12-25T15:24:06Z | hub 9efb478b`
- **Types:** docker, upstream-wrapper (from registry), release workflow model
- **Verdict:** operational
- **Date:** 2026-12-25

Re-audit after ptr727/ESPHome-NonRoot#495, the fix for ptr727/ESPHome-NonRoot#494, reached `main`, together with the ESPHome 2026.12.2 pin. The measuring hub checkout is `main` at `9efb478b`. The dimensions were judged by hand from a clone of the audited branch, and a hub file a caller pins was read at `438acec4`. Since the last report at `47c55e7`, four files changed. They are the pull request filter, the `validate` hook's compile gate, the repository's own section of `WORKFLOW.md`, and the two pins. The other dimensions' evidence carries over unchanged.

The mechanical run:

```text
audit run 2026-12-25T15:24:06Z | hub 9efb478b

== ESPHome-NonRoot (docker, upstream-wrapper; release) @ main@ffb8b15 ==
  DRIFT  intent: GOVERNANCE.md last changed 2026-12-24T20:32:20Z on main, and the intent canonical GOVERNANCE.md changed later at 2026-12-24T13:51:12-08:00 (309485c) - the copy possibly trails the hub, verify intent per AUDIT.md section 7
  DRIFT  tree: .github/skills/python-codestyle/SKILL.md matches a past hub revision, not the current canonical
  DRIFT  tree: .github/skills/python-codestyle/references/code-style.md matches a past hub revision, not the current canonical

1 repo(s) audited; 0 defect/letter/error finding(s).
```

- The `intent` line names hub commit `309485c4`. That commit adds one sentence to "Repository Onboarding and Conformance", a hub-only section no repository carries. There is nothing to adopt, so it is not graded as drift, and the registry now records that.
- The two `python-codestyle` tree lines are the hub's own change after release 2.0.1940, not a failed resync. ptr727/ProjectTemplate#5275 tracks the resync they owe.
- `repo-config/configure.sh check` (release) reports one mismatch, the `blocked` label description, which is owed fleet-wide per ptr727/ProjectTemplate#5198. Every other checked setting matches.
- The host gate passed over 10 declared tools, 0 of them layered from the repository's own `host-tools.json`.
- Dependabot: github-actions and devcontainers present. The repository is public, so the self-hosted runner check is N/A.
- The whole-tree prose gate reports 47 violations across 9 files. The fleet rule fixes each as its file is next edited, so the count is not a finding.

## Develop Drift

`develop` vs `main`: ahead 1, behind 323. The two trees are identical, so this is not a drift finding.

## Dimensions

Judged at `main@ffb8b15`.

| Dimension | Letter | Intent | Verdict | Evidence (file:line) |
| --- | --- | --- | --- | --- |
| csharp | N/A | N/A | N/A | no .NET project |
| nuget | N/A | N/A | N/A | publish-release.yml:77 |
| pypi | N/A | N/A | N/A | publish-release.yml:78 |
| python | N/A | N/A | N/A | only the carried `hub_fetch_run.py`. The dashboard.sh heredoc is not a tracked .py file |
| dotnet-publish | N/A | N/A | N/A | publish-release.yml:76 |
| hugo | N/A | N/A | N/A | no site config |
| docker | pass | pass | operational | cache: hub@438acec4:build-docker-task.yml:297-300 with `cache-repo` from docker-prepare/action.yml:62. Docker/README.md pushed by publish-release.yml:85-98. re-push at publish-release.yml:74. Drift: .devcontainer/devcontainer.json:21 |
| branch-model | pass | pass | operational | config check: no ruleset failure. test-pull-request.yml:81 |
| carried-scope | pass | pass | operational | the mechanical run reports no hub-only path |
| repo-setup | pass | pass | operational | the config check reports these. Only the known label FAIL  |
| runtime-secrets | N/A | N/A | N/A | no secrets directory or env file tracked |
| file-naming | pass | pass | operational | Docker/entrypoint/{cache,dashboard,entrypoint}.sh |
| verbatim-tree | miss | pass | operational | the only two differing files match the resynced release, and the hub changed them after it. See Drift Findings |
| linter-parity | pass | pass | operational | .pre-commit-config.yaml:6-16. .vscode/tasks.json:12-118 |
| recurring-violations | pass | pass | operational | prose gate backlog only. The README.md:81 warning marker is an admitted callout |
| readme-structure | miss | pass | operational | Drift: README.md:240 and :317 cross-repo reference. README.md:11, Docker/README.md:13 and :17-19 accuracy |
| workflow (WORKFLOW.md 5A/5B) | miss | pass | operational | see below |
| upstream-wrapper | pass | pass | operational | `wrapper.tag.fromstate`: docker-prepare/action.yml:36-59. `wrapper.tracker.branches`: check-upstream-version.yml:23-28 takes the default prefix and branches, matching the merge-bot built-ins |
| dependabot | pass | pass | operational | .github/dependabot.yml:7-85: github-actions (with `/.github/actions/*`), docker, devcontainers, each on main and develop |

**5A.**

- D1.1 and D1.4: the filter lists the Dockerfile, the entrypoint scripts, both version files and the build hooks (test-pull-request.yml:37-42). No Dockerfile line copies `Docker/README.md` or `Docker/Compose.yml` (Docker/Dockerfile:111,153), and no workflow path is listed.
- D1.2: validate has no condition (test-pull-request.yml:45-50). D1.3: `smoke: true` with both publish flags false (:64-67). D1.5: the `always()` aggregator needs all three jobs and passes a skipped smoke build alone (:80-101).
- D1.6 to D1.9: N/A, no .NET or Python suite, and no NuGet or PyPI target.
- D2.1: the plan runs first, and validate and publish gate on it (publish-release.yml:36-59). D2.2 and D2.5: `ptr727/ProjectTemplate@438acec4:.github/workflows/build-release-task.yml:142-175`. D2.3: `ptr727/ProjectTemplate@438acec4:.github/workflows/publish-plan-task.yml:67-73`.
- D2.4: the readme caller passes `repositories` alone (publish-release.yml:98), and the hub task fails a conflicting mix (`ptr727/ProjectTemplate@438acec4:.github/workflows/publish-docker-readme-task.yml:74-81`). The docker-prepare hook fails on an empty pin (docker-prepare/action.yml:38-41).
- D3.1: one branch per run (publish-release.yml:70-71). D3.2 and D3.3: version.json:3-6. D3.4: N/A, no registry package. D3.5: the ESPHome tag comes from `upstream-version.json` (docker-prepare/action.yml:36-47), and NBGV tags the release.
- D4.1: dispatch, weekly, and a push of `upstream-version.json` alone (publish-release.yml:15-22). D4.2 and D4.3: `ptr727/ProjectTemplate@438acec4:.github/workflows/build-release-task.yml:618-619`, with `expect_release_assets: false` (publish-release.yml:80). D4.4: `ptr727/ProjectTemplate@438acec4:.github/workflows/build-release-task.yml:506-507,613`. D4.5: `ptr727/ProjectTemplate@438acec4:.github/workflows/build-release-task.yml:470`. D4.6: N/A, no deploy destination. D4.7: the caller grants `actions: write` for the hub task's supersede step (publish-release.yml:64).
- D5.1 to D5.3 and D5.5: the hub release task holds the `release-asset-*` delete (`ptr727/ProjectTemplate@438acec4:.github/workflows/build-release-task.yml:627-653`). It is gated on `expect_release_assets` and the release create condition (:633), so it is skipped on this caller. It is best-effort (:637-652) and deletes by the branch-scoped name prefix alone (:645). D5.4: each `upload-artifact` in the task and its default leaves sets `retention-days: 1`. D5.6: N/A, no deploy destination.
- D6.1: the download is by `pattern:` with `merge-multiple:` (`ptr727/ProjectTemplate@438acec4:.github/workflows/build-release-task.yml:496-501`). D6.2 to D6.4: both callers pass `branch` and enable the Docker target alone.
- D7.1: publish-release.yml:26-28, with the per-run suffix a push-carrying publisher needs. D7.2: permissions deny by default (:31), and each job grants its own. D7.3: N/A, no workflow reads `github.event.inputs`. D7.4: the aggregator runs under `always()` and allowlists a skipped smoke build (test-pull-request.yml:84-101). The hub release job guards its optional needs with `!failure() && !cancelled()` (`ptr727/ProjectTemplate@438acec4:.github/workflows/build-release-task.yml:470`).
- D8.1: merge-bot-pull-request.yml:6-28. D8.2: each ecosystem targets main and develop (`.github/dependabot.yml:7-85`). D8.3: check-upstream-version.yml:7-28 takes the default prefix and branches. D8.4: the plan warns on an unrecognized actor pushing to main (`ptr727/ProjectTemplate@438acec4:.github/workflows/publish-plan-task.yml:85-91`).
- The dependency watcher's head `upstream-dependency-develop` (check-upstream-dependency.yml:127) matches no merge rule, so it waits for a human.
- D9.1: SHA pins at check-upstream-dependency.yml:34,40,123, test-pull-request.yml:29,34 and validate/action.yml:76,83. D9.2: every job and step name carries its suffix, and the ruleset-bound name is at test-pull-request.yml:81. D9.3: each bash block opens with `set -Eeuo pipefail`, and no `if:` spans lines. D9.4: the compile build only reads the registry cache, from both branches (validate/action.yml:91-93). The hub task writes it. D9.5: every workflow file is LF, as `.editorconfig` sets.

**5B.**

- S1 (PR on the Dockerfile, an entrypoint script, a build hook or either version file): validate and smoke run, with no push. The compile test runs too, unless only `version.json` or the `resolve-upstream` hook changed (validate/action.yml:41).
- S2 (docs only, `Docker/README.md` and `Docker/Compose.yml` included): the filter marks nothing, so smoke is skipped. Validate runs without the compile test, and the aggregator passes. The last report had a mismatch here, which ptr727/ESPHome-NonRoot#495 fixed.
- S3 (workflows only): smoke is skipped. A change to the two caller stubs still compile-tests (validate/action.yml:41).
- S4 (PR into main): the smoke build exits the validate-release check early (D2.2).
- S5 (a bot push to main such as an Actions bump): the publisher's paths name `upstream-version.json` alone (publish-release.yml:20-22), so nothing runs.
- S6 (App pin push to main): the plan publishes multi-arch `latest`, the version tag and the ESPHome version tag (docker-prepare/action.yml:43-45). Release 1.9.251 was published this way from the audited commit. A human pin edit is declined with a warning.
- S7: a main dispatch publishes stable, and a develop dispatch pushes an amd64 prerelease.
- S8: the hub plan task rejects a ref other than main or develop.
- S9 (weekly schedule at an unchanged version): the image is pushed again, and the release create is skipped.
- S10: the pinned hub validate-release job fails.
- S11 (scheduled upstream bump): the tracker opens a bump per branch, and the merge-bot merges each. The push of the main pin is the publish.
- S14: handled inside the pinned hub release task.
- S12, S13, S15 and S16 are N/A: no deploy workflow, and no NuGet or PyPI job.

## Defects (most severe first)

None.

## Drift Findings

1. .devcontainer/devcontainer.json:21 pins `uv==0.11.8` in `postCreateCommand`. It is below the fleet floor 0.12.2 (hub spec/host-tools.json, `uv`), and no Dependabot ecosystem tracks it.
2. Docker/README.md:13 says a new upstream release publishes on the next scheduled or manual run. publish-release.yml:20-22 publishes it at once on the pin push. README.md:11 omits the same path.
3. Docker/README.md:17-19 omits the SemVer2 image tag that docker-prepare/action.yml:43 pushes.
4. README.md:240 (link at :317) points readers to another repository, against spec/readme-structure.md:58 (no cross-repo references).
5. check-upstream-dependency.yml:25-27 grants the `GITHUB_TOKEN` `contents: write` and `pull-requests: write`, while every write and the checkout use the App token (:43, :103, :125). The grant looks unused. Not tied to a specific D-guarantee.

- `.github/skills/python-codestyle/SKILL.md` and its `references/code-style.md` trail the hub, which changed both after release 2.0.1940. ptr727/ProjectTemplate#5275 tracks the resync they owe.
- readme-structure: the README `Releases` sub-section holds shields with no sentence saying when a release happens (spec/readme-structure.md item 2). The README says so elsewhere.
- `.github/workflows/check-upstream-version.yml:13` and `check-upstream-dependency.yml:15`: neither has a comment above its `concurrency:` key, so nothing cites GOVERNANCE.md "Workflow YAML Conventions" exception (5).

## Pending Adoption

None.

## Proposed Registry / Spec Updates

The registry gains a `(files.intent)` driftNote naming `GOVERNANCE.md@309485c`, which clears the advisory above.
