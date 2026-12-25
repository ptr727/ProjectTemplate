# Audit: ESPHome-NonRoot

- **Audited branch:** main (`47c55e7`)
- **Run stamp:** `audit run 2026-12-24T22:19:24Z | hub 309485c4 | main 438acec4`
- **Types:** docker, upstream-wrapper (from registry), release workflow model
- **Verdict:** operational
- **Date:** 2026-12-24

Re-audit after the fleet resync to hub release 2.0.1940. The measuring hub checkout is `develop` at `309485c4`. Canonicals are read from `main` at `438acec4`, the release commit. The dimensions were judged by hand from a clone of the audited branch, and a hub file a caller pins was read at `438acec4`. The workflows changed only in their hub pins.

The mechanical run:

```text
audit run 2026-12-24T22:19:24Z | hub 309485c4 | main 438acec4

== ESPHome-NonRoot (docker, upstream-wrapper; release) @ main@47c55e7 ==
  clean (deterministic checks only; no project-type check in spec/project-types.json runs here, and the cross-cutting ones are covered only in part - AUDIT.md section 4)

1 repo(s) audited; 0 defect/letter/error finding(s).
```

- `repo-config/configure.sh check` (release) reports one mismatch, the `blocked` label description, which is owed fleet-wide per ptr727/ProjectTemplate#5198. Every other checked setting matches.
- The host gate passed over 10 declared tools, 0 of them layered from the repository's own `host-tools.json`.
- Dependabot: github-actions and devcontainers present. The repository is public, so the self-hosted runner check is N/A.
- The whole-tree prose gate reports 49 violations across 9 files. The fleet rule fixes each as its file is next edited, so the count is not a finding.

## Develop Drift

`develop` vs `main`: ahead 0, behind 320. The two trees are identical, so this is not a drift finding.

## Dimensions

Judged at `main@47c55e7`.

| Dimension | Letter | Intent | Verdict | Evidence (file:line) |
| --- | --- | --- | --- | --- |
| csharp | N/A | N/A | N/A | no .NET project |
| nuget | N/A | N/A | N/A | publish-release.yml:77 |
| pypi | N/A | N/A | N/A | publish-release.yml:78 |
| python | N/A | N/A | N/A | only the carried `hub_fetch_run.py`. The dashboard.sh heredoc is not a tracked .py file |
| dotnet-publish | N/A | N/A | N/A | publish-release.yml:76 |
| hugo | N/A | N/A | N/A | no site config |
| docker | pass | pass | operational | cache: hub@438acec4:build-docker-task.yml:297-300 with `cache-repo` from docker-prepare/action.yml:62. Docker/README.md pushed by publish-release.yml:85-98. re-push at publish-release.yml:74. Drift: .devcontainer/devcontainer.json:21 |
| branch-model | pass | pass | operational | config check: no ruleset failure. test-pull-request.yml:80 |
| carried-scope | pass | pass | operational | mechanical audit clean |
| repo-setup | pass | pass | operational | the config check reports these. Only the known label FAIL  |
| runtime-secrets | N/A | N/A | N/A | no secrets directory or env file tracked |
| file-naming | pass | pass | operational | Docker/entrypoint/{cache,dashboard,entrypoint}.sh |
| verbatim-tree | pass | pass | operational | mechanical audit clean |
| linter-parity | pass | pass | operational | .pre-commit-config.yaml:6-16. .vscode/tasks.json:12-118 |
| recurring-violations | pass | pass | operational | prose gate backlog only. The README.md:81 warning marker is an admitted callout |
| readme-structure | miss | pass | operational | Drift: README.md:240 and :317 cross-repo reference. README.md:11, Docker/README.md:13 and :17-19 accuracy |
| workflow (WORKFLOW.md 5A/5B) | miss | pass | operational | see below |
| upstream-wrapper | pass | pass | operational | `wrapper.tag.fromstate`: docker-prepare/action.yml:36-59. `wrapper.tracker.branches`: check-upstream-version.yml:23-28 takes the default prefix and branches, matching the merge-bot built-ins |
| dependabot | pass | pass | operational | .github/dependabot.yml:7-85: github-actions (with `/.github/actions/*`), docker, devcontainers, each on main and develop |

**5A.** D1: test-pull-request.yml:36-41 filter (no workflow paths), :44-49 validate, :53-74 smoke, :79-100 aggregator. D2: hub build-release-task.yml:142-175. docker-prepare/action.yml:38-41 fails on empty pins. D3: version.json:3-6. D3.5 docker-prepare/action.yml:36-47. D4: publish-release.yml:15-22 (dispatch, weekly, push of `upstream-version.json` only), :36-42 plan, :56-81. D5.1 to D5.3 and D5.5: the hub release task holds the `release-asset-*` delete (`ptr727/ProjectTemplate@438acec4:.github/workflows/build-release-task.yml:627-653`), gated on `expect_release_assets` and the release create condition (:633), so it is skipped on this caller. It is best-effort (:637-652) and deletes by the branch-scoped name prefix alone (:645). D5.4: each `upload-artifact` in the task and its default leaves sets `retention-days: 1`. D5.6: N/A, no deploy destination. D6.1: the download is by `pattern:` with `merge-multiple:` (:496-501). D7: publish-release.yml:26-28 matches D7.1 for a push-carrying publisher. :31 deny by default. D8: merge-bot-pull-request.yml:6-28. check-upstream-version.yml:7-28. The dependency watcher's head `upstream-dependency-develop` (check-upstream-dependency.yml:127) matches no merge rule, so it waits for a human. D9: SHA pins at check-upstream-dependency.yml:34,40,123 and validate/action.yml:76,83.

**5B.** PR on Docker/ or pins: validate (compile test, validate/action.yml:41) and smoke, no publish. Workflow-only PR: smoke skipped. A change to the two caller stubs still compile-tests (validate/action.yml:41). App pin push to main: plan publishes, multi-arch `latest` and the ESPHome version tag (docker-prepare/action.yml:45). Human pin edit: plan declines with a warning. Weekly run: rebuilds main, existing release skipped, image re-pushed. Develop dispatch: amd64 prerelease. S4 (PR into main): the smoke build exits the validate-release check early (D2.2). S10: the pinned hub validate-release job fails. S14: handled inside the pinned hub release task. S8: the hub plan task rejects a ref other than main or develop.

## Defects (most severe first)

None.

## Drift Findings

1. .devcontainer/devcontainer.json:21 pins `uv==0.11.8` in `postCreateCommand`. It is below the fleet floor 0.12.2 (hub spec/host-tools.json, `uv`), and no Dependabot ecosystem tracks it.
2. Docker/README.md:13 says a new upstream release publishes on the next scheduled or manual run. publish-release.yml:20-22 publishes it at once on the pin push. README.md:11 omits the same path.
3. Docker/README.md:17-19 omits the SemVer2 image tag that docker-prepare/action.yml:43 pushes.
4. README.md:240 (link at :317) points readers to another repository, against spec/readme-structure.md:58 (no cross-repo references).
5. check-upstream-dependency.yml:25-27 grants the `GITHUB_TOKEN` `contents: write` and `pull-requests: write`, while every write and the checkout use the App token (:43, :103, :125). The grant looks unused. Not tied to a specific D-guarantee.

- readme-structure: the README `Releases` sub-section holds shields with no sentence saying when a release happens (spec/readme-structure.md item 2). The README says so elsewhere.
- `.github/workflows/check-upstream-version.yml:13` and `check-upstream-dependency.yml:15`: neither has a comment above its `concurrency:` key, so nothing cites GOVERNANCE.md "Workflow YAML Conventions" exception (5).

## Pending Adoption

None.

## Proposed Registry / Spec Updates

None.
