# Audit: ImmichMerge

- **Audited branch:** main (`1ac37f9`)
- **Run stamp:** `audit run 2026-12-31T22:22:16Z | hub 7454f11d`
- **Types:** python, docker (from registry), release workflow model
- **Verdict:** conformant
- **Date:** 2026-12-31

Re-audit after the fleet resync to hub release 2.0.2048, measuring `main` at `1ac37f9`. A hub file a caller pins was read at `7454f11d`, the 2.0.2048 release commit.

The mechanical run:

```text
audit run 2026-12-31T22:22:16Z | hub 7454f11d

== ImmichMerge (python, docker; release) @ main@1ac37f9 ==
  clean (deterministic checks only; no project-type check in spec/project-types.json runs here, and the cross-cutting ones are covered only in part - AUDIT.md section 4)

1 repo(s) audited; 0 defect/letter/error finding(s).
Findings are a point-in-time snapshot: re-run this audit before acting on them, and quote the
run stamp above in any issue derived from it (AUDIT.md section 8).
```

- `repo-config/configure.sh check` (release), run on 2026-12-31, reports that the configuration matches. It asks for a manual check of the description, which matches the README tagline (README.md:3).
- The hub repo gate, run on 2026-12-31 on the audited tree, reports 0 issues on every check. It resolved the hub pins. The tags of the third-party action pins were read back by hand, and each resolves to its pin.
- The whole-tree prose gate, run on 2026-12-31, reports 0 violations. It reads the TSX files as plain text.
- Dependabot: github-actions present. The github-actions, uv, npm and docker ecosystems each target `main` and `develop` (.github/dependabot.yml:16-122). The repository is public, so the self-hosted runner check is N/A.

## Develop Drift

`develop` vs `main`: ahead 0, behind 142. The two trees are identical, so this is not a drift finding.

## Dimensions

Judged at `main@1ac37f9`.

| Dimension | Letter | Intent | Verdict | Evidence (file:line) |
| --- | --- | --- | --- | --- |
| csharp | N/A | N/A | N/A | No C# project |
| nuget | N/A | N/A | N/A | No NuGet package, enable_nuget false (.github/workflows/publish-release.yml:88) |
| pypi | N/A | N/A | N/A | No PyPI publish, enable_pypi false (.github/workflows/publish-release.yml:89) |
| python | miss | pass | conformant | uv build profile: pyproject.toml:1-31. Ruff :36-42. mypy and pyright are both strict over src, tests and scripts, with the platform pinned and a stale ignore failing: pyproject.toml:44-57. CI runs mypy in the hub validator and pyright in .github/actions/validate/action.yml:15-17. requires-python :7 matches .python-version:1 and python-versions .github/workflows/test-pull-request.yml:57,85, and no checker sets a target line. Coverage: pytest-cov :25, selector :63. The root is declared at .github/workflows/test-pull-request.yml:56 and publish-release.yml:50. Letter miss: the ignores with no reason and the unannotated JSON values, under Drift Findings |
| dotnet-publish | N/A | N/A | N/A | No .NET publish |
| hugo | N/A | N/A | N/A | No site |
| docker | pass | pass | conformant | Registry cache `buildcache-<branch>`, no type=gha (ptr727/ProjectTemplate@7454f11d:.github/workflows/build-docker-task.yml:297-300). The image push does not depend on the release-exists skip (ptr727/ProjectTemplate@7454f11d:.github/workflows/build-release-task.yml:442-461). Docker/README.md is published by .github/workflows/publish-release.yml:95-108, and the hub task gates on main. The page holds the tagline (:3), the tags and platforms (:9-14), the license (:20) and the GitHub links (:5,18), with no setup or usage content |
| branch-model | pass | pass | conformant | The config check reports both rulesets matching. Aggregator name .github/workflows/test-pull-request.yml:102. The two trees are identical |
| carried-scope | pass | pass | conformant | The mechanical run reports no hub-only path. .github/copilot-instructions.md:34-42 holds the "Disproved Claims" rules with no entry of the hub's |
| repo-setup | pass | pass | conformant | The config check: settings, labels, and the Docker Hub, Codecov and codegen secrets in both stores all match. Dependabot dual-targets each ecosystem: .github/dependabot.yml:16-122 |
| runtime-secrets | pass | pass | conformant | No secrets directory is in the tree. Docker/compose.yml:60-66 names extensionless files under .secrets/, and README.md:247-248 names the same ones. .gitignore:39-41 un-ignores only the templates and the README |
| file-naming | pass | pass | conformant | scripts/*.py are snake_case. frontend/e2e/run.sh is the one shell script. The Compose network and volume names are under Drift Findings |
| verbatim-tree | pass | pass | conformant | The mechanical run reports no tree difference, and the carried-trees gate reports 0 issues |
| linter-parity | pass | pass | conformant | .pre-commit-config.yaml:23-52 runs ruff, mypy, pyright, and the prose and eol gates. It differs from the catalog only in running both type checkers from the project environment, which the catalog allows. One root config per linter. CI adds the frontend lint and type check (.github/workflows/test-frontend-task.yml:39-44) |
| recurring-violations | miss | pass | conformant | The whole-tree prose and eol gates pass. cspell.json:3 en-US. .editorconfig:21 and .gitattributes:5 both default to LF. Letter miss recurring.spelling, under Drift Findings |
| readme-structure | miss | pass | conformant | The mechanical run reports no section, shield, link or contents finding. Release sentence README.md:27 matches the scheduled model. Letter misses: the tool descriptions in `3rd Party Tools` (README.md:1232-1287) and the split paragraphs, under Drift Findings |
| workflow (WORKFLOW.md 5A/5B) | pass | pass | conformant | Every applicable 5A item and 5B scenario passes. See 5A and 5B |

**5A.** A short name below, such as test-pull-request.yml, is a file under `.github/workflows/`.

- D1.1: the filter lists each path the Dockerfile copies (test-pull-request.yml:37-47, Docker/Dockerfile:10,12,26-27), `README.md` included, since the builder installs the package with it. `LICENSE` is not copied into the build, so it is no input. D1.4: no workflow path is listed.
- D1.2: `validate` and `frontend` run on every pull request with no condition (test-pull-request.yml:49-59,90-96). The aggregator requires `success` from both (:104,110-117), and the publisher gates on both too (publish-release.yml:69-70).
- D1.3: `smoke: true` with both publish flags false (test-pull-request.yml:76-78), and the image is pushed only when not smoke (`ptr727/ProjectTemplate@7454f11d:.github/workflows/build-release-task.yml:451`). The one upload in this repository is outside the smoke build and runs only after a failed test (test-frontend-task.yml:56-62).
- D1.5: the aggregator runs under `always()`, needs every other job, and accepts a skipped smoke build alone (test-pull-request.yml:104-121). It takes the ruleset name only on a pull request (:102).
- D1.6: pytest runs under coverage and fails without a report (`ptr727/ProjectTemplate@7454f11d:.github/workflows/validate-task.yml:1044-1050,1077-1080`). The upload is best-effort (:1088-1096). The token is mapped on both paths (test-pull-request.yml:58-59, publish-release.yml:52-53), and both statuses are informational (.codecov.yml:7-13).
- D1.7 and D1.8: N/A, no NuGet or PyPI target. D1.9: one declared Python line, equal in both callers (test-pull-request.yml:57, publish-release.yml:51).
- D2.1: the plan runs first, and validate, frontend and publish gate on it (publish-release.yml:32-70). D2.2 and D2.5: `ptr727/ProjectTemplate@7454f11d:.github/workflows/build-release-task.yml:142-175`. D2.3: `ptr727/ProjectTemplate@7454f11d:.github/workflows/publish-plan-task.yml:67-73`.
- D2.4: the readme caller passes `repositories` alone (publish-release.yml:108), and the hub task fails a conflicting mix (`ptr727/ProjectTemplate@7454f11d:.github/workflows/publish-docker-readme-task.yml:74-81`).
- D3.1: one branch per run (publish-release.yml:81-82). D3.2 and D3.3: version.json:3-6 sets the floor and names `main` as public. D3.4: N/A, no package registry. D3.5: N/A, no upstream wrapper.
- D4.1: a dispatch and a weekly schedule, with no push trigger (publish-release.yml:14-18). D4.2 and D4.3: `ptr727/ProjectTemplate@7454f11d:.github/workflows/build-release-task.yml:614-627`, with `expect_release_assets: false` (publish-release.yml:90). D4.4: the same hub file at :506-528 and :615. D4.5: the same file at :445 and :470. D4.6: N/A, no deploy destination. D4.7: the same file at :530-570, with `actions: write` granted at publish-release.yml:75.
- D5.1 to D5.3 and D5.5: the hub release task holds the `release-asset-*` delete (`ptr727/ProjectTemplate@7454f11d:.github/workflows/build-release-task.yml:634-655`). It is gated on `expect_release_assets` (:635), so it is skipped on this caller. It is best-effort (:639) and matches the branch-scoped prefix alone (:647). D5.4: the one upload this repository owns sets `retention-days: 1` (test-frontend-task.yml:62). D5.6: N/A, no deploy destination.
- D6.1: the download is by `pattern:` with `merge-multiple:` (`ptr727/ProjectTemplate@7454f11d:.github/workflows/build-release-task.yml:496-502`). D6.2 and D6.3: the frontend task names its artifact from `inputs.branch` (test-frontend-task.yml:50-60), and both callers pass it (test-pull-request.yml:96, publish-release.yml:63). D6.4: both callers enable the Docker target alone (test-pull-request.yml:79-83, publish-release.yml:86-90).
- D7.1: a ref-scoped group that never cancels (publish-release.yml:22-24). No per-run suffix is owed, since there is no push trigger and the schedule always publishes. D7.2: permissions deny by default (publish-release.yml:27, test-pull-request.yml:13), and each calling job grants what its callee needs. D7.3: no workflow reads `github.event.inputs`, and each output is compared to `'true'` (publish-release.yml:44,58,70, test-pull-request.yml:68). D7.4: test-pull-request.yml:105,118, and the hub jobs guard optional needs with `!failure() && !cancelled()`.
- D8.1: merge-bot-pull-request.yml:5-24, keyed on the pull request number. D8.2: .github/dependabot.yml:16-122, with no codegen. D8.3: N/A, no upstream tracker. D8.4: `ptr727/ProjectTemplate@7454f11d:.github/workflows/publish-plan-task.yml:85-91`, a path this publisher never triggers.
- D9.1: every action and hub task is SHA-pinned with its tag. D9.2: names carry their suffixes, and the ruleset-bound name is at test-pull-request.yml:102. D9.3: each multi-line bash block opens with `set -Eeuo pipefail` (test-pull-request.yml:109, test-immich-tier2.yml:50), and no `if:` spans lines. D9.4: `ptr727/ProjectTemplate@7454f11d:.github/workflows/build-docker-task.yml:297-300`. D9.5: the eol gate passes.

**5B.**

- S1 (PR on `src`, `frontend`, the Dockerfile, `README.md` or another listed path): validate, frontend and the smoke build run. The image is amd64 only, with no push and no transfer artifact. The release job is skipped and the aggregator passes.
- S2 (docs no target ships, such as `ARCHITECTURE.md`) and S3 (workflows only): the filter marks nothing, so the smoke build is skipped. Validate and frontend run, and the aggregator passes.
- S4 (PR into main): the validate-release check exits early on smoke, so the promotion is not blocked.
- S5 and S6: N/A, no push trigger (publish-release.yml:14-18).
- S7: the schedule or a main dispatch publishes a stable release, pushes `latest` and the version tag, and updates the Docker Hub readme. A develop dispatch cuts a prerelease and pushes `develop` and the version tag, and the readme task does nothing. Both build amd64 and arm64. No transfer artifact exists to clean up.
- S8 (dispatch from another ref): the plan job fails, and nothing else runs.
- S9 (weekly schedule at an unchanged version): the release create is skipped and the image is pushed again.
- S10 (branch and version disagree): the validate-release job fails, and the build and release are skipped.
- S14 (workflow files moved during a publish that creates a new tag): the pinned hub task dispatches the publisher and cancels this run. It fails instead where a person's push moved the branch. The caller's `actions: write` lets it do both.
- S11, S12, S13, S15, S16 and S17: N/A, no upstream tracker, no deploy workflow, no NuGet or PyPI job, and no main-only job.

**5C.** Read-only. The newest publish is a main dispatch at `8dc974e`, before the audited commit and on the 2.0.1980 pins. It cut 0.3.151 as a stable release whose tag is that full commit, with LICENSE and README attached. Docker Hub serves `latest`, `0.3.151` and `develop` for amd64 and arm64. The run left no `release-asset-*` artifact, only the build record the Docker action emits itself. No publish from `1ac37f9` exists yet, so the 2.0.2048 publisher pins are untested in a real publish. On ptr727/ImmichMerge#667, which holds the audited tree, validate, frontend, the smoke build and the required check all passed on the 2.0.2048 pins. No writing probe was run.

## Defects (most severe first)

None.

## Drift Findings

- Compose names: `tests/tier2/compose.yml:66-69` gives `upload`, `model-cache` and `pgdata` no explicit `name:`. Neither that file nor `Docker/compose.yml` names its `default` network. `CODESTYLE.md:96` asks for a hyphenated name on each. It is recorded at <https://github.com/ptr727/ImmichMerge/issues/258#issuecomment-8265896270>.
- python: 72 of the 74 lines carrying a `# pyright: ignore` or `# type: ignore` name the rule but no reason, such as `tests/support.py:95`. All 74 are in the tests. The rule asks for both (.github/skills/python-codestyle/references/code-style.md:102-104). The `# noqa` at `src/immich_merge/face_settings.py:216` has no reason either, against :11-12 of that file.
- python: a value read from JSON enters the code with no annotation at `src/immich_merge/duplicates.py:306` and `src/immich_merge/immich_client.py:472`. The scripts do the same at `scripts/duplicate_bench.py:147`, `scripts/replay.py:75,95` and `scripts/rotation_score.py:211`. The rule asks for one there (.github/skills/python-codestyle/references/code-style.md:61-64), and no checker reports it. The first is recorded at <https://github.com/ptr727/ImmichMerge/issues/258#issuecomment-8074777271>.
- readme-structure: several `3rd Party Tools` descriptions state this project's use of the tool, where item 12 of the hub's `spec/readme-structure.md` asks what the tool is. Among them are FastAPI (`README.md:1246`), HTTPX (`README.md:1251`), HTTPX2 (`README.md:1252`), PostgreSQL (`README.md:1265`), React (`README.md:1273`) and Uvicorn (`README.md:1284`). The ESLint entry holds three tools on one line (`README.md:1245`).
- readme-structure: a paragraph is split over several source lines, one sentence each, such as `README.md:5-10`. The style rule asks for one logical paragraph per line (.github/skills/comment-and-doc-style/SKILL.md:110). It is recorded at <https://github.com/ptr727/ImmichMerge/issues/258#issuecomment-8135094120>.
- recurring.spelling: British spellings stand in docstrings and test code, which the prose gate does not read for spelling. They are "labelled" at `scripts/tier2.py:256` and `scripts/tier2_corpus.py:37,57`, and "centre" at `tests/tier2/test_tier2_writes_crops.py:112`. The frontend tests hold more at `frontend/src/logic.test.ts:264,274`, `frontend/src/Lightbox.test.tsx:261,263`, `frontend/src/filterAddress.test.ts:23-25` and `frontend/e2e/behavior.e2e.ts:260`. They are recorded in part at <https://github.com/ptr727/ImmichMerge/issues/258#issuecomment-8074777520>.

Observation, not a finding: the Tier 2 cache path keeps the pre-rename name (`.github/workflows/test-immich-tier2.yml:43`, `scripts/tier2_corpus.py:4,102`). The two sides agree, so the cache works.

## Pending Adoption

None.

## Proposed Registry / Spec Updates

None. The frontend note still describes `test-frontend-task.yml` and both its callers. The floor note matches `version.json:3`. The run reports the `(version.floor-agent)` acknowledgement neither stale nor missing. The types, publish targets, secrets, release trigger and Python directories match the tree.
