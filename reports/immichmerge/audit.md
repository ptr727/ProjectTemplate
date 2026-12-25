# Audit: ImmichMerge

- **Audited branch:** main (`62ffa62`)
- **Run stamp:** `audit run 2026-12-25T19:06:29Z | hub e4dedc7b`
- **Types:** python, docker (from registry), release workflow model
- **Verdict:** not operational
- **Date:** 2026-12-25

Re-audit after the resync to hub release 2.0.1940. The measuring hub checkout is `main` at `e4dedc7b`, and canonicals are read from the same commit. The dimensions were judged by hand from a clone of the audited branch. A hub file a caller pins was read at `438acec4`, the release commit.

The mechanical run:

```text
audit run 2026-12-25T19:06:29Z | hub e4dedc7b

== ImmichMerge (python, docker; release) @ main@62ffa62 ==
  DRIFT  intent: GOVERNANCE.md last changed 2026-12-24T20:13:25Z on main, and the intent canonical GOVERNANCE.md changed later at 2026-12-24T13:51:12-08:00 (309485c) - the copy possibly trails the hub, verify intent per AUDIT.md section 7
  DRIFT  tree: .github/skills/python-codestyle/SKILL.md matches a past hub revision, not the current canonical
  DRIFT  tree: .github/skills/python-codestyle/references/code-style.md matches a past hub revision, not the current canonical

1 repo(s) audited; 0 defect/letter/error finding(s).
```

- The two `python-codestyle` tree lines are the hub's own change after release 2.0.1940, not a failed resync. Both files equal the hub's copies at `438acec4`. ptr727/ProjectTemplate#5275 tracks the resync they owe.
- The mechanical `intent` line on `GOVERNANCE.md` names hub commit `309485c4`. That commit adds one sentence to "Repository Onboarding and Conformance", a hub-only section this repository does not carry. There is nothing to adopt, so it is not graded as drift. Every section both files carry is identical to the hub's, apart from "Devcontainer" and "Repository Layout", which describe this repository.
- `repo-config/configure.sh check` (release) reports one mismatch, the `blocked` label description, which is owed fleet-wide per ptr727/ProjectTemplate#5198. Every other checked setting matches.
- The host gate passed, with nothing layered from the repository's own `host-tools.json`.
- Dependabot: github-actions present. github-actions, uv, npm and docker each target `main` and `develop` (`.github/dependabot.yml:16-112`). The repository is public, so the self-hosted runner check is N/A.
- The whole-tree prose gate passes with no violation. It reads the TSX files as plain text. The hub's `eol`, `eol-coverage`, `sha-pin`, `carried-trees` and `workflow-inputs` gates and its Table of Contents check pass too.

## Develop Drift

`develop` vs `main`: ahead 0, behind 102. The two trees are identical, so this is not a drift finding.

## Dimensions

Judged at `main@62ffa62`.

| Dimension | Letter | Intent | Verdict | Evidence (file:line) |
| --- | --- | --- | --- | --- |
| csharp | N/A | N/A | N/A | No C# project |
| nuget | N/A | N/A | N/A | No NuGet package, enable_nuget false (.github/workflows/publish-release.yml:88) |
| pypi | N/A | N/A | N/A | No PyPI publish, enable_pypi false (.github/workflows/publish-release.yml:89) |
| python | miss | miss | not-operational | python.pyright.config: CI mypy is strict over `src` alone (pyproject.toml:54-55), so no CI checker reads `tests` or `scripts`. See Defects. Otherwise pass: uv build profile pyproject.toml:1-29. Ruff :34-40. Platform pinned :43,53. requires-python :7 matches .python-version:1 and python-versions .github/workflows/test-pull-request.yml:57, with no explicit target setting. Coverage :59 |
| dotnet-publish | N/A | N/A | N/A | No .NET publish |
| hugo | N/A | N/A | N/A | No site |
| docker | pass | pass | operational | Registry cache `buildcache-<branch>`, no type=gha (ptr727/ProjectTemplate@438acec4:.github/workflows/build-docker-task.yml:297-300). Docker/README.md published by .github/workflows/publish-release.yml:95-108 (callee gates on main). The image push does not depend on the release-exists skip (ptr727/ProjectTemplate@438acec4:.github/workflows/build-release-task.yml:442-451) |
| branch-model | pass | pass | operational | Config check reports no ruleset mismatch. Aggregator .github/workflows/test-pull-request.yml:101-105. Trees identical |
| carried-scope | miss | pass | operational | The mechanical run reports no hub-only path. Letter miss: .github/copilot-instructions.md:44-51 carries the hub's own "Disproved Claims" entries. See Drift Findings |
| repo-setup | pass | pass | operational | Config check: every required secret is in both stores. The label mismatch is the hub's own owed action. Dependabot dual-targets .github/dependabot.yml:16-112 |
| runtime-secrets | pass | pass | operational | Docker/compose.yml:58-64 names extensionless files under .secrets/. .gitignore:39-41 un-ignores only the templates and README. No secrets directory is tracked |
| file-naming | pass | pass | operational | scripts/*.py are snake_case. frontend/e2e/run.sh is the one shell script |
| verbatim-tree | miss | pass | operational | The only two differing files match the resynced release, and the hub changed them after it. See Drift Findings |
| linter-parity | pass | pass | operational | .pre-commit-config.yaml:20-47 runs ruff, mypy, prose and eol gates, and its prose call (:40) equals the catalog's. One root config per linter. CI adds the frontend lint and type check (.github/workflows/test-frontend-task.yml:39-44) |
| recurring-violations | miss | pass | operational | Letter miss recurring.spelling, under Drift Findings. Whole-tree prose and eol gates pass. cspell.json:3 en-US. .editorconfig:21 and .gitattributes:5 both default to LF |
| readme-structure | miss | pass | operational | Sections, shields and links pass the mechanical run. Release sentence README.md:26 matches the scheduled model. Letter miss in 3rd Party Tools (README.md:874-923). See Drift Findings |
| workflow (WORKFLOW.md 5A/5B) | pass | pass | operational | Every applicable 5A item and 5B scenario passes. See 5A and 5B |

**5A.** A short name below, such as test-pull-request.yml, is a file under `.github/workflows/`.

- D1.1: the filter lists each path the Dockerfile copies (test-pull-request.yml:37-47, Docker/Dockerfile:10,12,21-22), `README.md` included, since the builder installs the package with it. `LICENSE` is not copied into the build, so it is no input. D1.4: no workflow path is listed.
- D1.2: validate and frontend run unconditionally (test-pull-request.yml:49-59,90-96), and the aggregator requires `success` from both (:104,110-117). The publisher gates on both too (publish-release.yml:69-70).
- D1.3: `smoke: true` with both publish flags false (test-pull-request.yml:76-78). D1.5: the `always()` aggregator needs every other job and passes a skipped smoke build alone (:104-105,118-121). It takes the ruleset name only on a pull request (:102).
- D1.6: pytest runs under coverage and fails without a report (`ptr727/ProjectTemplate@438acec4:.github/workflows/validate-task.yml:1048-1049,1073-1075`). The upload is best-effort (:1084-1092). The token is mapped on both paths (test-pull-request.yml:58-59, publish-release.yml:52-53), and both statuses are informational (.codecov.yml:7-13). pyproject.toml:24,59 declare pytest-cov and its selector, and .gitignore:31 excludes the report.
- D1.7 and D1.8: N/A, no NuGet or PyPI target. D1.9: one declared Python line, the selector's own (test-pull-request.yml:57, .python-version:1).
- D2.1: the plan runs first, and validate, frontend and publish gate on it (publish-release.yml:32-70). D2.2 and D2.5: `ptr727/ProjectTemplate@438acec4:.github/workflows/build-release-task.yml:157-175`. D2.3: `ptr727/ProjectTemplate@438acec4:.github/workflows/publish-plan-task.yml:67-73`. D2.4: the readme caller passes `repositories` alone (publish-release.yml:108), and the hub task fails a conflicting mix (`ptr727/ProjectTemplate@438acec4:.github/workflows/publish-docker-readme-task.yml:74-81`).
- D3.1: one branch per run (publish-release.yml:81-82). D3.2 and D3.3: version.json:3-6 sets the floor and names `main` as public. D3.4: N/A, no package registry. D3.5: N/A, no upstream wrapper.
- D4.1: dispatch and a weekly schedule, with no push trigger (publish-release.yml:14-18). D4.2: `ptr727/ProjectTemplate@438acec4:.github/workflows/build-release-task.yml:618`. D4.3: prerelease keys on the branch (:619), with `expect_release_assets: false` (publish-release.yml:90). D4.4: `ptr727/ProjectTemplate@438acec4:.github/workflows/build-release-task.yml:506-527,613`. D4.5: :445 and :470 of that file. D4.6: N/A, no deploy destination. D4.7: :530-569 of that file, and the caller grants `actions: write` for it (publish-release.yml:75).
- D5.1 to D5.3 and D5.5: the hub release task holds the `release-asset-*` delete (`ptr727/ProjectTemplate@438acec4:.github/workflows/build-release-task.yml:632-653`). It is gated on `expect_release_assets` and the release create condition (:633), so it is skipped on this caller. It is best-effort (:637) and matches the branch-scoped prefix alone (:645). D5.4: the one upload this repository owns sets `retention-days: 1` (test-frontend-task.yml:62). D5.6: N/A, no deploy destination.
- D6.1: the download is by `pattern:` with `merge-multiple:` (`ptr727/ProjectTemplate@438acec4:.github/workflows/build-release-task.yml:496-501`). D6.2: the called frontend task reads `inputs.branch` (test-frontend-task.yml:54). D6.3: the Playwright artifact name now carries the branch (test-frontend-task.yml:50-60), and both callers pass it (test-pull-request.yml:96, publish-release.yml:63). D6.4: both callers enable the Docker target alone (test-pull-request.yml:79-83, publish-release.yml:86-90).
- D7.1: ref-scoped, never cancelled (publish-release.yml:22-24). No per-run suffix is owed, since there is no push trigger and the schedule always publishes. D7.2: permissions deny by default (publish-release.yml:27, test-pull-request.yml:13), and each calling job grants what its callee needs. D7.3: no workflow reads `github.event.inputs`, and each output is compared to `'true'` (publish-release.yml:44,58,70, test-pull-request.yml:68). D7.4: the aggregator allowlists a skipped smoke build under `always()` (test-pull-request.yml:105,118), and the hub release job uses `!failure() && !cancelled()` (`ptr727/ProjectTemplate@438acec4:.github/workflows/build-release-task.yml:470`).
- D8.1: merge-bot-pull-request.yml:5-24, keyed on the pull request number. D8.2: .github/dependabot.yml:16-112 for Dependabot, with no codegen. D8.3: N/A, no upstream tracker. D8.4: the plan warns on an unrecognized actor pushing to main (`ptr727/ProjectTemplate@438acec4:.github/workflows/publish-plan-task.yml:85-91`), a path this publisher never triggers.
- D9.1: every action and hub task is SHA-pinned with its tag, and each tag was read back and resolves to its pin. D9.2: names carry their suffixes, and the ruleset-bound name is at test-pull-request.yml:102. D9.3: each multi-line bash block opens with `set -Eeuo pipefail` (test-pull-request.yml:109, test-immich-tier2.yml:50), and no `if:` spans lines. D9.4: `ptr727/ProjectTemplate@438acec4:.github/workflows/build-docker-task.yml:297-300`. D9.5: the eol gate passes.

**5B.**

- S1 (PR on `src`, `frontend`, the Dockerfile, `README.md` or another listed path): validate, frontend and the smoke build run. The image is amd64 only, with no push and no transfer artifact. The release job is skipped and the aggregator passes.
- S2 (docs no target ships, such as `ARCHITECTURE.md`) and S3 (workflows only): the filter marks nothing, so smoke is skipped. Validate and frontend run, and the aggregator passes.
- S4 (PR into main): the smoke build exits the validate-release check early (D2.2), so the promotion is not blocked.
- S5 and S6: N/A, no push trigger (publish-release.yml:14-18).
- S7: the schedule or a main dispatch publishes stable, pushes `latest` and the version tag for amd64 and arm64, and updates the Docker Hub readme. A develop dispatch cuts a prerelease and pushes `develop` and the version tag for amd64, and the readme job is a no-op. No transfer artifact exists to clean up.
- S8: the hub plan task rejects a ref other than main or develop.
- S9 (weekly schedule at an unchanged version): the release create is skipped and the image is pushed again.
- S10: the pinned hub validate-release job fails, and the build and release skip.
- S14: handled inside the pinned hub release task. The caller's `actions: write` lets it dispatch and cancel.
- S11, S12, S13, S15 and S16: N/A, no upstream tracker, no deploy workflow, and no NuGet or PyPI job.

**5C, reads only.** The newest publish is a main dispatch at `768c3ced`, before the audited commit. It cut 0.3.33 as a stable release targeting that full commit. The run left no `release-asset-*` artifact, only the build record the Docker action emits itself. No publish from `62ffa62` exists yet, so the 2.0.1940 pins are untested in a real publish. No writing probe was run.

## Defects (most severe first)

1. python.pyright.config: `pyproject.toml:54` sets mypy `files = ["src"]`. mypy is the one type checker CI runs (OPERATIONS.md:20-21), so nothing in `tests` or `scripts` is type-checked there. The editor-only pyright is strict over `src` alone too (`pyproject.toml:45`). Expected: each CI checker is strict over all live first-party code, tests included, with the tests in mypy's `files` (.github/skills/python-codestyle/SKILL.md:66-69). The rule arrived with release 2.0.1940. ptr727/ImmichMerge#443 tracks the work.

## Drift Findings

- `.github/copilot-instructions.md:44-51`: the "Disproved Claims" entries are the hub's own, about `STANDUP.md` and `host-setup/agent-safety/claude/gh-write-guard.py`, and this repository has neither. The section's own text says a carrier deletes an entry whose subject it does not carry (`:42`). ptr727/ImmichMerge#448 tracks the fix. The file has been unchanged since before the last audit, which missed it.
- `Docker/Dockerfile:16` pins `ghcr.io/astral-sh/uv:0.13.13` in a `COPY --from`, mirrored at `frontend/e2e/run.sh:121` and held equal by `tests/test_image_build.py:30`. Dependabot does not track it. Its Dockerfile parser matches `FROM` lines only. Its grouped Docker update of 2026-12-22 (ptr727/ImmichMerge#382) offered node and python but not uv, when newer uv releases existed. So the pin goes stale unseen.
- `src/immich_merge/api.py:930` and the other `# pyright: ignore` comments name the rule but no reason. So do the `# type: ignore` comments in the tests, such as `tests/support.py:90`. The rule asks for both (.github/skills/python-codestyle/references/code-style.md:102-104). ptr727/ImmichMerge#443 states the same form.
- `src/immich_merge/duplicates.py:213`: a value read from `json.loads` is used with no annotation, where code-style.md "Type hints" asks for one at the point it enters the code. Strict mypy does not report it.
- readme-structure: `3rd Party Tools` omits Qodo, a service `.pr_agent.toml:1-5` configures, and the direct dependencies `globals` (frontend/eslint.config.js:3) and `@vitejs/plugin-react` (frontend/vite.config.ts:3). It lists Node.js (README.md:897) and Python (:910), language runtimes, and Hatchling (:890), build-only packaging, which hub spec/readme-structure.md item 12 leaves out.
- recurring.spelling: British spellings stand in the authored source, such as "labelled" at `scripts/tier2.py:241` and "centre" at `tests/tier2/test_tier2_writes_crops.py:122`. The prose gate's spelling rule reads comments and Markdown alone, so it passes these docstrings.
- `.github/skills/python-codestyle/SKILL.md` and its `references/code-style.md` trail the hub, which changed both after release 2.0.1940. ptr727/ProjectTemplate#5275 tracks the resync they owe.

Observation, not a finding: the Tier 2 cache path keeps the pre-rename name (`.github/workflows/test-immich-tier2.yml:43`, `scripts/tier2_corpus.py:4,102`). The two sides agree, so the cache works.

## Pending Adoption

None.

## Proposed Registry / Spec Updates

- The registry gains a `(files.intent)` driftNote naming `GOVERNANCE.md@309485c`, verified 2026-12-25 with nothing to adopt. It clears the advisory above.
- The existing driftNotes match what was observed. The frontend note still describes test-frontend-task.yml and both its callers. The floor note matches `version.json:3`. The run reports the `(version.floor-agent)` acknowledgement neither stale nor missing.
