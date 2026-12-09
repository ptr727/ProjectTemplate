# Audit: ImmichPeopleMerge

- **Audited branch:** develop (`cfbeb12`), before the first `develop -> main` promotion, so not the registry's `groundTruthBranch`
- **Types:** python, docker (from registry), release workflow model, two-phase release trigger
- **Verdict:** not operational, on one hand-judged defect, the missing root `.code-workspace`
- **Date:** 2026-12-09
- **Run stamp:** `audit run 2026-12-09T23:36:54Z | hub c7d0b266 | main 8a7e9e32 | branch override develop`
- **Tracking issue:** ptr727/ImmichPeopleMerge#38

First audit, run after the standup pull request ptr727/ImmichPeopleMerge#36 merged into `develop` as `cfbeb12`.
The registry's `groundTruthBranch` is `main`, which still holds only the empty root commit.
Auditing `main` would therefore report the whole baseline as absent rather than measure what the standup delivered.
So this run reads `develop` through `spec/audit.py --branch develop`, as AUDIT.md section 8 allows for verifying a convergence before it is promoted.
The registry is unchanged, and a re-audit at `main` is owed after the first promotion.
Whether a standup report may come from a `develop` run is ptr727/ProjectTemplate#4699.

The mechanical run reports two letter findings and four drift findings:

```text
audit run 2026-12-09T23:36:54Z | hub c7d0b266 | main 8a7e9e32 | branch override develop
== ImmichPeopleMerge (python, docker; release) @ develop@cfbeb12 ==
  DRIFT  tree: .github/skills/dotnet-codestyle/SKILL.md differs from the canonical and matches no past hub revision
  DRIFT  tree: .github/skills/python-codestyle/SKILL.md differs from the canonical and matches no past hub revision
  DRIFT  tree: .github/skills/workflow-ci-contract/references/d-guarantees.md differs from the canonical and matches no past hub revision
  DRIFT  tree: .github/skills/workflow-ci-contract/references/test-methodology.md differs from the canonical and matches no past hub revision
  LETTER markdown: CONTRIBUTING.md:1: H1 heading must end with <!-- omit from toc -->
  LETTER markdown: CONTRIBUTING.md:10: heading at or above the Table of Contents must end with <!-- omit from toc -->
1 repo(s) audited; 2 defect/letter/error finding(s).
```

The host gate passed against the target checkout, and its note named the target's own `host-tools.json` as layered.
Settings, rulesets, labels, secrets, and the project link were applied on 2026-12-09 from hub `develop`.

## Develop Drift

`develop` vs `main`: ahead 1, behind 0.
`main` holds only the root commit, so `develop` carries the whole standup and `main` carries nothing `develop` lacks.
That is un-promoted work under AUDIT.md section 1, not a drift finding.
The same holds for `.github/agent-policy.json`, `.coderabbit.yaml`, and `.pr_agent.toml`.
`configure.sh check` reports them missing because it reads the default branch, while all three are tracked on `develop`.

## Dimensions

Judged at `develop@cfbeb12`, read from a local checkout whose tree hash equals that commit's.

| Dimension | Letter | Intent | Verdict | Evidence (file:line) |
| --- | --- | --- | --- | --- |
| csharp | N/A | N/A | N/A | No C# project in the tree |
| nuget | N/A | N/A | N/A | No NuGet package |
| pypi | N/A | N/A | N/A | No PyPI publish, the registry `publish[]` names docker and github-release only |
| python | pass | pass | operational | `pyproject.toml:1-29` is the build profile with a `[project]` table and `[build-system]`. Ruff is configured at `pyproject.toml:34-39`. Pyright runs strict on `src` at `pyproject.toml:41-43`, and mypy strict at `pyproject.toml:45-47`. No standalone linter config exists. `.python-version:1` reads `3.14`, matching `requires-python` and the `python-versions` input. `uv.lock` checks out LF. The hub `validate-task.yml` runs the tests under coverage with `CODECOV_TOKEN` (`.github/workflows/test-pull-request.yml:58-68`) |
| dotnet-publish | N/A | N/A | N/A | No .NET publish |
| hugo | N/A | N/A | N/A | No site |
| docker | pass | pass | operational | `docker.cache.registry`: the build reaches the hub `build-release-task.yml` at `8a7e9e32` (`.github/workflows/publish-release.yml:55-81`), whose Docker task caches to `buildcache-<branch>`. `docker.hub.readme`: `Docker/README.md` is published by `publish-docker-readme-task.yml` (`.github/workflows/publish-release.yml:83-96`). `docker.always.repush`: the hub task re-pushes on every publish |
| branch-model | pass | pass | operational | `repo-config/configure.sh check ptr727/ImmichPeopleMerge release` at hub `c7d0b266` matched both rulesets, every general setting, the Actions token defaults, and the event policy. The required context is the aggregator's pull request name at `.github/workflows/test-pull-request.yml:149` |
| carried-scope | pass | pass | operational | No `hub-only` finding in the run |
| repo-setup | pass | pass | operational | No `secrets:` finding, and the check lists all five required names in both stores. Every declared label and the project link match. The live description equals the README tagline at `README.md:3`. The three agent policy files read missing because the check reads `main`, while all three are tracked on `develop`. `.github/dependabot.yml:15-102` dual-targets `github-actions`, `uv`, `npm`, and `docker`. The repository is public, so the self-hosted runner check is N/A |
| runtime-secrets | pass | pass | operational | No tracked secrets directory. `Docker/compose.yml:46-50` names `./.secrets/immich_api_key` and `./.secrets/immich_database_url`, dotted and extensionless. `.gitignore:39-41` keeps any `.secrets/` content untracked except examples and the README |
| file-naming | pass | pass | operational | No `file-naming` finding. `scripts/*.py` and `hub_fetch_run.py` are snake_case, and `frontend/e2e/run.sh` is lowercase-hyphenated |
| verbatim-tree | miss | pass | operational | Four `tree:` drift findings under `.github/skills/`. Each file equals hub `develop` and the carry source `1431feeb`, and differs from hub `main`. See Drift Findings |
| linter-parity | pass | pass | operational | One root config per linter: `.markdownlint-cli2.jsonc`, `cspell.json`, `pyproject.toml`, `.editorconfig` with `.editorconfig-checker.json`. The hub validator runs each. `parity.hooks`: `.pre-commit-config.yaml:35-44` runs the diff-scoped prose gate and the eol gate through `hub_fetch_run.py`. The hook's pyright-only type check against CI's mypy is tracked by ptr727/ImmichPeopleMerge#24 |
| recurring-violations | pass | pass | operational | Every tracked file is ASCII. The hub prose gate at `c7d0b266` read 128 files outside the carried skills tree with 0 violations. The hub repo gate's `eol`, `eol-coverage`, `sha-pin`, and `workflow-inputs` checks are clean |
| readme-structure | miss | miss | not-operational | The README checks are clean, and `README.md:40` marks its Table of Contents. No root `.code-workspace` exists, so no shared setting or recommendation is tracked anywhere. See Defects. `CONTRIBUTING.md:1` and `CONTRIBUTING.md:10` lack the omit marker. See Drift Findings |
| workflow (WORKFLOW.md 5A/5B) | pass | pass | operational | 5A below |

**5A.**
Every hub task the workflows call is pinned at hub `main` `8a7e9e32` (2.0.1689).
Beyond the `changes` filter and the aggregator cited below, two jobs are repository-owned rather than hub tasks.
The `frontend` job runs the frontend lint, type check, vitest, and Playwright suites (`.github/workflows/test-pull-request.yml:103-143`).
D5.4: its failure-only upload keeps the Playwright results for one day (`.github/workflows/test-pull-request.yml:137-143`).
`test-immich-tier2.yml` runs on dispatch and a Monday 04:00 schedule, calls no hub task, and publishes nothing (`.github/workflows/test-immich-tier2.yml:8-12`).
Its concurrency cancels a superseded run, which is safe for a test-only workflow (`.github/workflows/test-immich-tier2.yml:14-16`).
It starts with no token permissions and grants them per job (`.github/workflows/test-immich-tier2.yml:18`).
D1.1: `changes` filters each target's own paths (`.github/workflows/test-pull-request.yml:19-56`).
D1.3: the pull request smoke build passes `smoke: true` (`.github/workflows/test-pull-request.yml:85`).
D1.5 and D7.4: the aggregator treats skipped as pass and failure as a block (`.github/workflows/test-pull-request.yml:148-172`).
D9.2: the aggregator takes the ruleset-bound name on a pull request only (`.github/workflows/test-pull-request.yml:149`).
Two-phase: the publisher runs on dispatch and a Monday schedule with no push trigger (`.github/workflows/publish-release.yml:12-16`).
Its concurrency never cancels a running publish (`.github/workflows/publish-release.yml:20-22`).
D5.1: the publish job grants `actions: write` for the transfer-artifact deletion (`.github/workflows/publish-release.yml:60-63`).

**5B.**
A pull request touching only docs runs `changes` and `validate`, skips the smoke build and the frontend job, and the aggregator passes.
A pull request touching `src/` also runs the smoke build and the frontend job, and publishes nothing.
The weekly schedule on `main` plans a stable publish, validates, pushes the image, and publishes the Docker Hub README.
A dispatch on `develop` publishes a prerelease image, and the README job is a no-op there.

## Defects (most severe first)

1. **No root `.code-workspace`** (readme-structure).
   The tree carries no `*.code-workspace` file, and `.vscode/` tracks only `tasks.json`.
   `GOVERNANCE.md:317` ("Editor and Tasks") puts every shared setting and extension recommendation in that file, so none exists anywhere.
   AUDIT.md section 4 requires it to carry `catalog/snippets/vscode/base.jsonc`, `python.jsonc`, and `docker.jsonc`.
   Every other audited fleet repository tracks one at its root.
   `spec/audit.py` checks those fragments only inside a workspace file that exists, so the run is silent on this absence.
   Recorded under `## Manual findings` in ptr727/ImmichPeopleMerge#38.

## Drift Findings

- **Carried skills differ from hub `main`.**
  The four `tree:` findings name files that equal hub `develop`, which the standup carried from at `1431feeb` per STANDUP.md section 2.
  They clear at the hub's next promotion with no change here, tracked by ptr727/ProjectTemplate#4693.
- **CONTRIBUTING.md Table of Contents markers.**
  `CONTRIBUTING.md:1` and `CONTRIBUTING.md:10` lack `<!-- omit from toc -->`, which the run reports at letter.
  The list at `CONTRIBUTING.md:12-17` already matches the headings, so intent holds and this is drift.

## Convergence in Flight

ptr727/ImmichPeopleMerge#38 holds every finding above.
Issues ptr727/ImmichPeopleMerge#2 to ptr727/ImmichPeopleMerge#35 come from the repository's own pre-merge review, and ptr727/ImmichPeopleMerge#31 among them is already closed.
ptr727/ImmichPeopleMerge#36 is the standup pull request, and ptr727/ImmichPeopleMerge#37 is the Immich 4.0.0 final follow-up.
These issues are code defects rather than conformance findings, apart from ptr727/ImmichPeopleMerge#24, cited under linter-parity.

## Proposed Registry / Spec Updates

- **Retire the stale prose in `driftNotes`.**
  The first note says no CI job runs the vitest and Playwright suites and cites ptr727/ImmichPeopleMerge#1.
  That issue is closed, and the `frontend` job runs both suites (`.github/workflows/test-pull-request.yml:103-143`).
  The second and third notes open with "Planned:" for content `develop` now holds.
  Restate all three in the present tense once that content reaches `main`.
- No `classificationPending` to resolve, since the declared types match the tree.

## Escalations

Hub findings this run surfaced, reported to the dispatching session rather than filed by this audit:

1. ptr727/ProjectTemplate#4693, already filed.
   A carry from hub `develop` reads as "matches no past hub revision" against `main`, which points at tampering.
2. `configure.sh check` has no branch override like `spec/audit.py --branch`.
   Before the first promotion it always fails the agent policy group and cannot confirm the `develop` copies.
3. No mechanical check reports a missing root `.code-workspace`.
   `spec/files.json` declares no such file, so STANDUP.md never carries one and the fragment check never fires.
4. `spec/audit.py --branch develop --issue` stamps its body without the `branch override` marker.
   Its regenerate command also omits `--branch`, so following it reads the empty `main`.
5. The `driftNotes` pending-marker list lacks "planned" and "yet", so the stale notes above went unflagged.
6. The generated issue files a Table of Contents marker under "Must fix", whose lead sentence reads "A missing carried file, or a broken workflow contract".
