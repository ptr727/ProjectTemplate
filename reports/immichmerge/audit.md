# Audit: ImmichMerge

- **Audited branch:** main (`6000e70`)
- **Run stamp:** `audit run 2026-12-24T04:17:13Z | hub 1753ab2d | main 274ca2fd`
- **Types:** python, docker (from registry), release workflow model
- **Verdict:** not operational
- **Date:** 2026-12-23

Re-audit after the fleet resync to hub release 2.0.1930. The measuring hub checkout is `develop` at `1753ab2d`. That commit holds the registry corrections and the review gate fix. Canonicals are read from `main` at `274ca2fd`. The dimensions were judged by hand from a clone of the audited branch. This report was later corrected against the same audited commit, per ptr727/ProjectTemplate#5250.

The mechanical run:

```text
audit run 2026-12-24T04:17:13Z | hub 1753ab2d | main 274ca2fd

== ImmichMerge (python, docker; release) @ main@6000e70 ==
  clean (deterministic checks only; no project-type check in spec/project-types.json runs here, and the cross-cutting ones are covered only in part - AUDIT.md section 4)

1 repo(s) audited; 0 defect/letter/error finding(s).
```

- `repo-config/configure.sh check` (release) reports one mismatch, the `blocked` label description, which is owed fleet-wide per ptr727/ProjectTemplate#5198. Every other checked setting matches.
- The host gate passed over 10 declared tools, 0 of them layered from the repository's own `host-tools.json`.
- Dependabot: github-actions present. The repository is public, so the self-hosted runner check is N/A.
- The whole-tree prose gate reports 0 violations across 0 files. The fleet rule fixes each as its file is next edited, so the count is not a finding.

## Develop Drift

`develop` vs `main`: ahead 0, behind 94. The two trees are identical, so this is not a drift finding.

## Dimensions

Judged at `main@6000e70`.

| Dimension | Letter | Intent | Verdict | Evidence (file:line) |
| --- | --- | --- | --- | --- |
| csharp | N/A | N/A | N/A | No C# project |
| nuget | N/A | N/A | N/A | No NuGet package |
| pypi | N/A | N/A | N/A | No PyPI publish |
| python | pass | pass | operational | uv build profile: pyproject.toml:1-29. Ruff :34-40. Strict mypy on src, platform linux :52-55. Pyright editor-only :42-50 (OPERATIONS.md:20-22). Coverage :59. requires-python :7 matches .python-version:1 and python-versions .github/workflows/test-pull-request.yml:57. No explicit target settings |
| dotnet-publish | N/A | N/A | N/A | No .NET publish |
| hugo | N/A | N/A | N/A | No site |
| docker | pass | pass | operational | Hub build-docker-task at the pin caches to `buildcache-<branch>` (build-docker-task.yml:297-300). Docker/README.md published by .github/workflows/publish-release.yml:93-106 (callee gates on main). Image push does not depend on the release-exists skip (build-release-task.yml:442-451) |
| branch-model | pass | pass | operational | Config check reports no ruleset mismatch. Aggregator .github/workflows/test-pull-request.yml:100. Trees identical (ahead 0) |
| carried-scope | pass | pass | operational | Mechanical audit clean |
| repo-setup | pass | pass | operational | Audit clean. Known label FAIL only (hub issue 5198). .github/dependabot.yml:16-112 dual-targets github-actions, uv, npm and docker |
| runtime-secrets | pass | pass | operational | Docker/compose.yml:58-62 names dotted, extensionless files under .secrets/. .gitignore:39-41. No secrets directory is tracked |
| file-naming | pass | pass | operational | scripts/*.py snake_case. frontend/e2e/run.sh |
| verbatim-tree | pass | pass | operational | Audit against hub main clean |
| linter-parity | pass | pass | operational | .pre-commit-config.yaml:18-44 runs ruff, mypy, prose and eol gates. CI adds the frontend lint and typecheck (.github/workflows/test-frontend-task.yml:35-40) |
| recurring-violations | pass | pass | operational | Whole-tree prose gate: 0 violations (TSX files read as plain text) |
| readme-structure | miss | pass | operational | 3rd Party Tools omits Qodo although the repository carries `.pr_agent.toml`. Scheduled-release sentence README.md:26. issues-only contribution wording README.md:854-858 and CONTRIBUTING.md:3-4 agree with publicInteraction issues |
| workflow (WORKFLOW.md 5A/5B) | miss | miss | not-operational | README in the pull request filter is unsettled. D6.3 letter miss: artifact playwright-test-results carries no branch (.github/workflows/test-frontend-task.yml:46-52) |

**5A.** D1.1/D1.4: filter `.github/workflows/test-pull-request.yml:37-47` covers what the Dockerfile copies. Smoke gated at `:68`. Unsettled, on D1.1: the filter lists `README.md` (`:44`), which `Docker/Dockerfile:21` copies into the build, so a README-only pull request runs the smoke build. D1.1 wants a touched target built, while S2 expects a docs-only pull request to skip it. This report counts it neither way. The overall verdict is already not operational on D6.3. D1.2/D1.5: validate and frontend unconditional, aggregator needs all four (`:102-103`). D1.3: smoke true, push false (`:76-78`). D1.6: `.codecov.yml:6-13`, token mapped (`:58-59`). D4.1: dispatch plus weekly schedule, no push trigger (publish-release.yml:14-18), plan gate (`:32-38`), validate and frontend required by publish (`:65-68`). D4.3: expect_release_assets false (`:88`). D5.4: retention-days 1 (test-frontend-task.yml:52). D7.1: `:22-24`. D9.4 holds in the hub docker task. NuGet, PyPI, dotnet and deploy items are N/A.

**5B.** S1 to S4 match, with a README-only pull request left unsettled under S2 as 5A states. S7 (dispatch or schedule), S8, S9 (release skipped, image re-pushed), S10 and S14 match through the hub tasks at aae843c. S5, S6, S11, S12, S13, S15, S16 are N/A.

## Defects (most severe first)

- D6.3: the failure-only Playwright upload is named without the branch (`.github/workflows/test-frontend-task.yml:46-52`). Expected: every artifact name carries the branch. It is a one-day diagnostic and nothing collides, so the harm is slight. WORKFLOW.md makes any applicable D failure a defect.

## Drift Findings

- `Docker/Dockerfile:16` pins `ghcr.io/astral-sh/uv:0.13.13` in a `COPY --from`, mirrored in `frontend/e2e/run.sh` and held equal by `tests/test_image_build.py`. Uncertain: Dependabot's docker ecosystem is understood to read FROM lines only, so this pin would go stale unseen. Not verified live.
- readme-structure: the `3rd Party Tools` list omits Qodo, a service `.pr_agent.toml` configures.

Observation, not a finding: the Tier 2 cache path keeps the pre-rename name (`.github/workflows/test-immich-tier2.yml:43`, `scripts/tier2_corpus.py:4,102`).

## Pending Adoption

None.

## Proposed Registry / Spec Updates

- Registry driftNotes hold history and restated fields rather than current deviations (setup.driftnotes.current). The "Renamed from ImmichPeopleMerge on 2026-12-21" note describes closed work. The "Release is scheduled" note restates releaseTrigger. The first note's standup-PR history can be cut down to the frontend-job fact. Keep the (version.floor-agent) acknowledgement unless the audit reports it stale.
