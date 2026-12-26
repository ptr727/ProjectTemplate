# Audit: ESPHome-Config

- **Audited branch:** main (`b021406`)
- **Run stamp:** `audit run 2026-12-26T16:06:06Z | hub 5c70402a | main 0755e72a`
- **Types:** source-only, python, cpp (from registry), operational workflow model
- **Verdict:** operational
- **Date:** 2026-12-26

Re-audit after ptr727/ESPHome-Config#423 promoted ptr727/ESPHome-Config#422 to `main`. The one defect of the last report is fixed, a release that skipped the compile check. No other defect was found, so the repository is operational.

**What was judged again.** `main` moved from `07b11c5` to `b021406`. The compare names four files: the publisher, the pull request gate, a new compile task the two share, and OPERATIONS.md. Every row and item those files bear on was judged by hand from a clone of `b021406`. The other rows are carried from the last report, since no file they cite changed. Every hub pin still names `0755e72a`, and a pinned file was read at that commit. The measuring hub checkout is `develop` at `5c70402a`. It differs from `main` only in the last report and three registry notes of other repositories.

The mechanical run:

```text
audit run 2026-12-26T16:06:06Z | hub 5c70402a | main 0755e72a

== ESPHome-Config (source-only, python, cpp; operational) @ main@b021406 ==
  clean (deterministic checks only; no project-type check in spec/project-types.json runs here, and the cross-cutting ones are covered only in part - AUDIT.md section 4)

1 repo(s) audited; 0 defect/letter/error finding(s).
```

- `repo-config/configure.sh check` (operational) reports one mismatch, the `blocked` label description, which is owed fleet-wide per ptr727/ProjectTemplate#5198. Every other checked setting matches.
- The host gate passed over 10 declared tools, 0 of them layered from the repository's own `host-tools.json`.
- The repo gate's six checks, `sha-pin`, `eol`, `eol-coverage`, `carried-trees`, `composite-actions` and `workflow-inputs`, report no issue.
- Dependabot: github-actions, devcontainers and uv present, each for `main` and `develop`. The repository is public, so the self-hosted runner check is N/A.
- The whole-tree prose gate reports 178 violations across 15 files. The fleet rule fixes each as its file is next edited, so the count is not a finding.

## Develop Drift

`develop` vs `main`: ahead 0, behind 150. The two trees are identical, so this is not a drift finding.

## Dimensions

Judged at `main@b021406`.

| Dimension | Letter | Intent | Verdict | Evidence (file:line) |
| --- | --- | --- | --- | --- |
| csharp | N/A | N/A | N/A | type not declared, no C# tracked |
| nuget | N/A | N/A | N/A | type not declared. .github/workflows/publish-release.yml:79 passes enable_nuget: false |
| pypi | N/A | N/A | N/A | type not declared. .github/workflows/publish-release.yml:80 passes enable_pypi: false |
| python | miss | pass | operational | All first-party code is now type-checked in strict mode, as traced below. The workspace root is the build shape with uv.lock, ruff and pytest-cov (`pyproject.toml:5-45`). Pyright is strict over both member src trees and `tests`, and a stale ignore fails (`pyproject.toml:38-40`). Each requires-python floor is 3.13, as .python-version says. CODECOV_TOKEN is passed. The letter miss is the codegen check's platform and clean-compile coverage, under Drift Findings |
| dotnet-publish | N/A | N/A | N/A | type not declared. .github/workflows/publish-release.yml:81 passes enable_dotnet_publish: false |
| hugo | N/A | N/A | N/A | type not declared, no Hugo config tracked |
| docker | N/A | N/A | N/A | type not declared, no image built. .github/workflows/compile-configs-task.yml:106-139 only runs a consumer image to compile |
| branch-model | pass | pass | operational | main and develop exist. Rulesets match in the config check. .github/workflows/test-pull-request.yml:16-20 triggers on unfiltered pull_request, push to develop and dispatch. The aggregator posts the required check (:108-129). develop trails main only by history (operational promotion model) |
| carried-scope | pass | pass | operational | mechanical audit clean at the audited ref. No spec/ or hub-hosted script tracked beyond the carried hub_fetch_run.py |
| repo-setup | miss | pass | operational | the config check finds each secret in both stores. .github/dependabot.yml dual-targets main and develop. The letter miss is the composite action's pins, under Drift Findings. The config check's one FAIL is the known `blocked` label |
| runtime-secrets | N/A | N/A | N/A | no .secrets/ directory. The platform-fixed secrets.yaml is ignored (.gitignore:2) with a tracked template |
| file-naming | pass | pass | operational | Python files snake_case. .devcontainer/python/post-create.sh and easystart/tools/pull-apk.sh lowercase-hyphenated |
| verbatim-tree | pass | pass | operational | carried-trees gate 0 issues |
| linter-parity | miss | pass | operational | .pre-commit-config.yaml:47-56 prose and eol gates match the catalog call. :22-46 ruff and pyright via uv run, matching CI for the workspace. One root .markdownlint-cli2.jsonc. The letter miss is the codegen check, which no hook or editor task runs, under Drift Findings |
| recurring-violations | pass | pass | operational | eol and eol-coverage gates 0 issues. US spelling is set in cspell.json:3, and the validation run on the promotion head passed. .editorconfig:19-21 and .gitattributes:5 pair LF. The carried AUDIT.md names the hub by its hosted paths alone, as the rule allows. CODESTYLE.md and WORKFLOW.md name no hub or sibling repo. Whole-tree prose violations are the known backlog, not graded |
| readme-structure | miss | pass | operational | README.md:16-19: Releases has shields only, without the sentence saying when a release happens (spec/readme-structure.md). The 3rd Party Tools list omits two tools (README.md:304-331). Shields, sections and order mechanical clean |
| workflow (WORKFLOW.md 5A/5B) | pass | pass | operational | D1.2: the publisher now runs the compile matrix beside `validate`, and publishes only where both succeed (.github/workflows/publish-release.yml:39-67). Every other applicable item passes, as traced below |
| source-only | pass | pass | operational | .github/workflows/publish-release.yml:61-82 tag-only release shape. version.json retained |
| cpp | pass | pass | operational | .clang-format drives .github/actions/validate/action.yml:16-27 (clang-format --Werror over tracked C/C++). The editor extension is recommended in ESPHome-Config.code-workspace:54 |

**The compile check before a release.** The last report's defect was that a publish neither ran nor needed the compile matrix.

- The matrix moved into a reusable workflow, .github/workflows/compile-configs-task.yml. The pull request gate calls it (.github/workflows/test-pull-request.yml:94-101), and so does the publisher (.github/workflows/publish-release.yml:51-59).
- The publisher passes `compile: true`, so no changed-path filter narrows a release (.github/workflows/publish-release.yml:58-59). The job runs whenever the plan publishes, from `develop` as well as `main` (:54).
- The publish job lists the call in its `needs:` and requires its result to be `success` (.github/workflows/publish-release.yml:63-67). A failed or cancelled leg fails the call, and so does a failed config list, so publish is skipped.
- Both compile checkouts take the default ref, the dispatched commit. That is the `github.sha` the publish job releases (.github/workflows/publish-release.yml:73).
- The move changed no check. The config list, the template and reboot checks, the compile and the lint match the old jobs line for line apart from comments.
- The pull request run on the promotion head `c2355a4` compiled all 32 configs through the shared workflow, and the aggregator succeeded.
- No release has been dispatched since the fix, so the publisher's side is judged by trace.

**The codegen type check.** Carried from the last report, its inputs unchanged.

- The validate action runs pyright over the codegen (.github/actions/validate/action.yml:35-39). The hub validator runs that action on every pull request and every publish.
- The config is `tools/component-types/pyproject.toml:14-17`. It includes the whole `easystart/components` folder in strict mode, and a stale ignore is an error. It switches no rule off and excludes nothing.
- The project has its own uv.lock with `esphome` in it, so the check reads the installed library (`tools/component-types/pyproject.toml:8`). The workspace config names that project as the checker of this folder (`pyproject.toml:37`).
- Each ignore sits on one line and names its rule and its reason. No file-wide pyright switch is set. `esphome` ships no type marker, so its loose calls sit in one typed wrapper, `easystart/components/easystart/codegen_types.py:38-56`. That is the order the `python-codestyle` Skill sets.
- The test settings are not loosened. `tests` sits in the workspace's one strict `include`, with no per-folder override (`pyproject.toml:38-41`).
- At `07b11c5`, a local run read 2 files with 0 errors. A wrong type added to `__init__.py` in the clone made the same command fail.

**5A.**

- D1.1, D1.3 and D1.4: N/A, no build target or smoke build. The compile matrix is the repository's own validation rather than a smoke build. A change to the pull request workflow or the compile task also runs it (.github/workflows/test-pull-request.yml:81-87).
- D1.2: `validate` has no `if:` (.github/workflows/test-pull-request.yml:30-39), and the aggregator needs it. The repository also adds a validator job of its own, `compile-configs` (:94-101). The publisher runs both and its publish job gates on both (.github/workflows/publish-release.yml:39-67), as traced above.
- D1.5: one `always()` aggregator needs all three jobs and requires `success` from each (.github/workflows/test-pull-request.yml:108-129). Where the `changes` output is not `'true'`, the compile legs are skipped inside the call (.github/workflows/compile-configs-task.yml:80). The config list still runs there, so the call succeeds and the aggregator accepts no skip. It takes the ruleset name only on a pull request (.github/workflows/test-pull-request.yml:109).
- D1.6: the token is mapped (.github/workflows/test-pull-request.yml:38-39, .github/workflows/publish-release.yml:47-48). The statuses are informational (.codecov.yml:8-13). The packages measured are named at `pyproject.toml:45`.
- D1.7 and D1.8: N/A, no NuGet or PyPI target. D1.9: the caller declares no line, so one leg runs the line .python-version selects.
- D2.1 and D2.3: the `assert-dispatch-ref` job runs first and refuses a ref other than main or develop (.github/workflows/publish-release.yml:18-28). The `plan` job needs it (:32), and both validator jobs need `plan` (:41,53). D2.2 and D2.5: `ptr727/ProjectTemplate@0755e72a:.github/workflows/build-release-task.yml:142-175`. D2.4: N/A, no such input pair.
- D3.1: dispatch versions `github.ref_name` (.github/workflows/publish-release.yml:73-74). D3.2 and D3.3: version.json:3-6 sets the floor and names main. D3.4 and D3.5: N/A, no package registry and not a wrapper.
- D4.1: only `workflow_dispatch` publishes (.github/workflows/publish-release.yml:5-6). D4.2 and D4.3: `ptr727/ProjectTemplate@0755e72a:.github/workflows/build-release-task.yml:612-625`. The caller passes github: true, every enable_* false or default-off, and expect_release_assets: false (.github/workflows/publish-release.yml:76-82).
- D4.4: the same hub file at :506-527 and :613. Its skip leg is unreachable on a dispatch-only publisher. D4.5 and D4.6: N/A, no build and no deploy destination. D4.7: the same hub file at :530-569, with `actions: write` granted (.github/workflows/publish-release.yml:71).
- D5.1 to D5.3 and D5.5: the hub release task holds the `release-asset-*` delete (`ptr727/ProjectTemplate@0755e72a:.github/workflows/build-release-task.yml:632-653`). It is gated on `expect_release_assets` and the release create condition (:633), so it is skipped on this caller. It is best-effort (:637-652) and deletes by the branch-scoped name prefix alone (:645). D5.4: each `upload-artifact` in the task and its default leaves sets `retention-days: 1`. D5.6: N/A, no deploy destination.
- D6.1: the download is by `pattern:` with `merge-multiple:` (`ptr727/ProjectTemplate@0755e72a:.github/workflows/build-release-task.yml:496-502`). D6.2 and D6.3: the caller passes `branch` (.github/workflows/publish-release.yml:74), which the task's patterns carry. D6.4: consistent, with no target in either workflow.
- D7.1: ref-scoped group, cancel-in-progress false (.github/workflows/publish-release.yml:10-12). D7.2: permissions deny by default (:14), and publish grants contents and actions write (:69-71). The compile task declares `contents: read` on its two jobs (.github/workflows/compile-configs-task.yml:26-27,81-82), which both callers grant (.github/workflows/publish-release.yml:56-57, .github/workflows/test-pull-request.yml:98-99). D7.3: no workflow reads `github.event.inputs`, and each boolean job output is compared to `'true'` (:42,54,65, .github/workflows/test-pull-request.yml:101).
- D7.4: no job chains across an optional dependency. The aggregator pairs `always()` with an explicit success test of each job (.github/workflows/test-pull-request.yml:112,117-129). The publish job requires `success` from `validate` and `compile-configs` (.github/workflows/publish-release.yml:64-67).
- D8.1: merge-bot caller on pull_request_target with a per-PR group, the `auto_merge_disabled` type and both App secrets (.github/workflows/merge-bot-pull-request.yml:5-25). D8.2: Dependabot targets both branches, with no codegen. D8.3: N/A, no upstream tracker. D8.4: `ptr727/ProjectTemplate@0755e72a:.github/workflows/publish-plan-task.yml:85-91`.
- D9.1: every reference to another repository is SHA-pinned with a tag comment (sha-pin gate 0 issues). The two local calls to the compile task take no pin (.github/workflows/publish-release.yml:55, .github/workflows/test-pull-request.yml:97). D9.2: names carry the action, task, job and step suffixes, and the new file ends in `-task.yml`. D9.3: multi-line run blocks start `set -Eeuo pipefail`. D9.4: N/A, no image. D9.5: eol gate 0 issues.

**5B.**

- S1, S4 to S6, S9, S11 to S13, S15 and S16: N/A (no build target, push or schedule publish trigger, wrapper, deploy or package).
- S2 and S3 (docs-only or workflow-only PR): validation runs and the aggregator succeeds. A change to the pull request workflow or the compile task also runs the compile matrix.
- S7 (dispatch): from main, plan publish=true, validate and the full compile matrix, then tag X.Y.Z, prerelease false. From develop, the same checks, then `X.Y.Z-g<sha>`, prerelease true. Where either check fails, no tag or release is made.
- S8 (other ref): the `assert-dispatch-ref` job fails, and every later job is skipped.
- S10 (classification mismatch): the pinned hub validate-release job fails. A re-dispatch at the same version refreshes the release per D4.4.
- S14 (workflow files moved during a publish that creates a new tag): the pinned hub task dispatches the publisher and cancels this run. It fails instead where a person's push moved the branch. A dispatch that refreshes an existing release skips that step.
- S17: N/A, no main-only validator job. The compile job is narrowed by changed paths, not by the base branch.
- Repository compile gate: a PR touching a compile input, the PR workflow or the compile task compiles the matrix (.github/workflows/test-pull-request.yml:81-87). The inputs are templates/, test/, easystart/components/, tools/compile-lint/, a top-level device YAML and `secrets._yaml`. A docs-only PR runs the config list alone, and the aggregator passes.

**5C.** Read-only. The newest release is still 2.5.12, dispatched on `main` at `6239eeb` before the fix. It holds LICENSE and README beside its source archive, and its run left no transfer artifact. `main` at `b021406` has not been released yet. No writing probe was run.

## Defects (most severe first)

None.

## Drift Findings

1. python.typecheck-platform: `tools/component-types/pyproject.toml:14-17` names no `pythonPlatform`. The codegen runs wherever the ESPHome CLI runs, several systems included (OPERATIONS.md:428). An unset platform owes a hook check for each one, and the hook has none for this project. The registry note covers the workspace root alone. Local runs for macOS and Windows report 0 errors, so nothing is wrong today.
2. python clean-compile: the `Python Format` task type-checks the workspace alone (.vscode/tasks.json:156-166), and so does the hook (.pre-commit-config.yaml:32-46). The `python-codestyle` Skill has the clean-compile run every checker CI runs. OPERATIONS.md:132-142 gives the command and states the gap.
3. `.github/dependabot.yml:18-20,59-61` names `/` alone for github-actions. The two third-party pins in the repository's composite action therefore get no update pull request (.github/actions/validate/action.yml:9,30).
4. readme.sections: README.md:16-19 lacks the Releases sentence. Judged drift because the dimension's intent (structure and order) holds. The sentence itself is stated nowhere else in the README.
5. readme-structure: the README `3rd Party Tools` list (README.md:304-331) omits two tools. They are pre-commit, which runs `.pre-commit-config.yaml`, and jq, which `.github/workflows/compile-configs-task.yml:68` runs.
6. `.github/workflows/merge-bot-pull-request.yml:7` lacks the `closed` type the catalog caller lists. Inert, since no `delete-branch` input is set.
7. `.github/workflows/merge-bot-pull-request.yml:9-10`: the concurrency comment does not cite GOVERNANCE.md "Workflow YAML Conventions" exception (1) by number.
8. `.github/workflows/publish-release.yml:8-9`: the concurrency comment does not cite GOVERNANCE.md "Workflow YAML Conventions" exception (2) by number.

## Pending Adoption

None.

## Proposed Registry / Spec Updates

None.
