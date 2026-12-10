# Audit: ImmichPeopleMerge

- **Audited branch:** main (`079ea89`), the merge of the `develop` promotion ptr727/ImmichPeopleMerge#68 (`develop` at `3731355`)
- **Types:** python, docker (from registry), release workflow model, two-phase release trigger
- **Verdict:** operational. No defect, mechanized or hand-judged. The README letter miss, whose intent holds, and the stale carried skill and pins remain on `main`, each with its fix named below
- **Date:** 2026-12-10
- **Run stamp:** `audit run 2026-12-10T05:19:04Z | hub e037b390 | main 7e939141`
- **Tracking issue:** ptr727/ImmichPeopleMerge#38, closed, for the first run's findings. The README findings below are fixed on `develop` by ptr727/ImmichPeopleMerge#69, merged as `16b9b42`, and clear on `main` at the next promotion

Second full run, the re-audit at `main` the first report owed after the first promotion.
That first run read `develop` at `cfbeb12` through `spec/audit.py --branch develop`, because `main` then held only the root commit.
It graded the repository not operational on one hand-judged defect, the missing root `.code-workspace`.
ptr727/ImmichPeopleMerge#38 tracked that defect and the run's other findings, and it closed before the release 0.1.12 promotion.
This run reads the registry's `groundTruthBranch` with no override.
Everything was re-read rather than carried forward: the settings check, the host gate, the prose and repository gates, and each dimension's evidence.

The mechanical run reports one letter finding and five drift findings, plus three pin advisories:

```text
audit run 2026-12-10T05:19:04Z | hub e037b390 | main 7e939141
== ImmichPeopleMerge (python, docker; release) @ main@079ea89 ==
  ADVISORY pins: .github/workflows/merge-bot-pull-request.yml pins merge-bot-task.yml at `8a7e9e32d1435f792199dcc0785144462ba6fa58` (2.0.1689), 1 release(s) behind 2.0.1701
  ADVISORY pins: .github/workflows/publish-release.yml pins publish-plan-task.yml, validate-task.yml, build-release-task.yml, publish-docker-readme-task.yml at `8a7e9e32d1435f792199dcc0785144462ba6fa58` (2.0.1689), 1 release(s) behind 2.0.1701
  ADVISORY pins: .github/workflows/test-pull-request.yml pins validate-task.yml, build-release-task.yml at `8a7e9e32d1435f792199dcc0785144462ba6fa58` (2.0.1689), 1 release(s) behind 2.0.1701
  DRIFT  tree: .github/skills/standup-a-repo/SKILL.md matches a past hub revision, not the current canonical
  DRIFT  readme: the `Repo` group holds anchor reference(s) where it holds local (spec/readme-structure.md)
  LETTER markdown: README.md:45: Table of Contents is stale, run toc_lint.py --fix
  DRIFT  registry: driftNote says 'yet' while 3 finding(s) are open - confirm it describes one of them rather than closed work: "Standing up from a local pre-beta repository, whose content reaches th..."
  DRIFT  registry: driftNote says 'planned' while 3 finding(s) are open - confirm it describes one of them rather than closed work: "Planned: with the standup content, release is two-phase, its publisher..."
  DRIFT  registry: driftNote says 'planned' while 3 finding(s) are open - confirm it describes one of them rather than closed work: "Planned: with the standup content, version.json sets the deliberate pr..."
1 repo(s) audited; 1 defect/letter/error finding(s).
```

The host gate passed against a checkout of the target, and its note named the target's own `host-tools.json` as layered with 0 local entries.
`repo-config/configure.sh check ptr727/ImmichPeopleMerge release` at hub `e037b390` reported that the configuration matches.

## Develop Drift

`develop` vs `main`: ahead 0, behind 4.
Two of the four commits `main` holds beyond `develop` are promotion merge commits, ptr727/ImmichPeopleMerge#43 and ptr727/ImmichPeopleMerge#68.
The other two are a Dependabot bump that targeted `main` directly, ptr727/ImmichPeopleMerge#64, and its merge.
The two trees are identical, so `main` carries no content `develop` lacks, and this is not a drift finding.

## Dimensions

Judged at `main@079ea89`, read from a fresh clone of that commit.

| Dimension | Letter | Intent | Verdict | Evidence (file:line) |
| --- | --- | --- | --- | --- |
| csharp | N/A | N/A | N/A | No C# project in the tree |
| nuget | N/A | N/A | N/A | No NuGet package |
| pypi | N/A | N/A | N/A | No PyPI publish, the registry `publish[]` names docker and github-release only |
| python | pass | pass | operational | `pyproject.toml:1` opens the build profile's `[project]` table, with `[build-system]` at `pyproject.toml:26`. Ruff is configured at `pyproject.toml:33`, pyright at `pyproject.toml:40`, and mypy at `pyproject.toml:44`. `.python-version:1` reads `3.14`, matching `requires-python` at `pyproject.toml:7` and the `python-versions` input at `.github/workflows/test-pull-request.yml:66`. The hub `validate-task.yml` runs the tests under coverage with `CODECOV_TOKEN` (`.github/workflows/test-pull-request.yml:58-68`) |
| dotnet-publish | N/A | N/A | N/A | No .NET publish |
| hugo | N/A | N/A | N/A | No site |
| docker | pass | pass | operational | `docker.cache.registry`: the build reaches the hub `build-release-task.yml` (`.github/workflows/publish-release.yml:55-59`), whose Docker task caches to `buildcache-<branch>`. `docker.hub.readme`: `Docker/README.md` is published by `publish-docker-readme-task.yml` (`.github/workflows/publish-release.yml:83-89`), and release 0.1.12's run published it. `docker.always.repush`: the hub task re-pushes on every publish |
| branch-model | pass | pass | operational | `configure.sh check` matched both rulesets, every general setting, the Actions token defaults, and the event policy. The required context is the aggregator's pull request name at `.github/workflows/test-pull-request.yml:149` |
| carried-scope | pass | pass | operational | No `hub-only` finding in the run |
| repo-setup | pass | pass | operational | `configure.sh check` reported no secret, label, or project-link mismatch. The live description equals the README tagline at `README.md:3`. The three agent policy files the first run read as missing from the default branch are on `main` now, and the check passes them. `.github/dependabot.yml:16-93` dual-targets `github-actions`, `uv`, `npm`, and `docker`. The repository is public, so the self-hosted runner check is N/A |
| runtime-secrets | pass | pass | operational | No tracked secrets directory. `Docker/compose.yml:59-61` names `./.secrets/immich_api_key` and `./.secrets/immich_database_url`, dotted and extensionless. `.gitignore:39-41` keeps any `.secrets/` content untracked except examples and the README |
| file-naming | pass | pass | operational | No `file-naming` finding |
| verbatim-tree | miss | pass | operational | One `tree:` drift finding, `.github/skills/standup-a-repo/SKILL.md`, stale against release 2.0.1701. See Drift Findings |
| linter-parity | pass | pass | operational | One root config per linter: `.markdownlint-cli2.jsonc`, `cspell.json`, `pyproject.toml`, `.editorconfig` with `.editorconfig-checker.json`. The hub validator runs each. `parity.hooks`: `.pre-commit-config.yaml:30-44` runs mypy, the CI checker, then the diff-scoped prose gate and the eol gate through `hub_fetch_run.py`. ptr727/ImmichPeopleMerge#24, the pyright-only hook the first run cited, is closed |
| recurring-violations | pass | pass | operational | The hub prose gate at `e037b390` read all 198 tracked files, 43 of them in the carried skills tree, with 0 violations. The hub repo gate's `carried-trees`, `composite-actions`, `eol`, `eol-coverage`, `sha-pin`, and `workflow-inputs` checks are clean |
| readme-structure | miss | pass | operational | `ImmichPeopleMerge.code-workspace` is tracked at the root, which clears the first run's defect, and the run reports no fragment finding in it. `README.md:45` holds a Table of Contents that omits the Setup subsections, and `[setup]: #setup` sits in the `Repo` group. Every Table of Contents entry still resolves and every top-level section is listed, so intent holds. See Drift Findings |
| workflow (WORKFLOW.md 5A/5B) | pass | pass | operational | 5A below |

**5A.**
Every hub task the workflows call is pinned at hub `main` `8a7e9e32` (2.0.1689), one release behind 2.0.1701.
Beyond the `changes` filter and the aggregator cited below, two jobs are repository-owned rather than hub tasks.
The `frontend` job runs the frontend lint, type check, vitest, and Playwright suites (`.github/workflows/test-pull-request.yml:103-143`).
D5.4: its failure-only upload keeps the Playwright results for one day (`.github/workflows/test-pull-request.yml:143`).
`test-immich-tier2.yml` runs on dispatch and a Monday 04:00 schedule, calls no hub task, and publishes nothing (`.github/workflows/test-immich-tier2.yml:12`).
Its concurrency cancels a superseded run, which is safe for a test-only workflow (`.github/workflows/test-immich-tier2.yml:16`).
It starts with no token permissions and grants them per job (`.github/workflows/test-immich-tier2.yml:18`).
D1.1: `changes` filters each target's own paths (`.github/workflows/test-pull-request.yml:19-56`).
D1.3: the pull request smoke build passes `smoke: true` (`.github/workflows/test-pull-request.yml:85`).
D1.5 and D7.4: the aggregator treats skipped as pass and failure as a block (`.github/workflows/test-pull-request.yml:157-172`).
Two-phase: the publisher runs on dispatch and a Monday 02:00 schedule with no push trigger (`.github/workflows/publish-release.yml:12-16`).
Its concurrency never cancels a running publish (`.github/workflows/publish-release.yml:22`).
D5.1: the publish job grants `actions: write` for the transfer-artifact deletion (`.github/workflows/publish-release.yml:63`).

**5B.**
A pull request touching only docs runs `changes` and `validate`, skips the smoke build and the frontend job, and the aggregator passes.
A pull request touching `src/` also runs the smoke build and the frontend job, and publishes nothing.
The weekly schedule on `main` plans a stable publish, validates, pushes the image, and publishes the Docker Hub README.
A dispatch on `develop` publishes a prerelease image, and the README job is a no-op there.
Release 0.1.12 was a dispatch on `main`, and it published both the GitHub release and the Docker Hub `latest` image.

## Defects (most severe first)

None.
The first run's one defect, the missing root `.code-workspace`, is fixed on `main`.

## Drift Findings

- **README Table of Contents and reference groups** (readme-structure, at letter).
  ptr727/ImmichPeopleMerge#67 added the Setup section with seven subsections, and the Table of Contents at `README.md:45` lists none of them.
  The same pull request defined the in-page reference `[setup]: #setup` inside the `Repo` group, which holds only paths inside the repository.
  ptr727/ImmichPeopleMerge#69 regenerates the Table of Contents and moves the anchor to a `Sections` group, and it merged into `develop` as `16b9b42`.
  Both clear on `main` at the next promotion.
- **Carried `standup-a-repo` skill and hub pins one release behind** (verbatim-tree, pins).
  `.github/skills/standup-a-repo/SKILL.md` matches a past hub revision, and every hub task pin is 2.0.1689 against 2.0.1701.
  Both are the fleet-wide resync release 2.0.1701 made owed, tracked by ptr727/ProjectTemplate#4713, with no repository-specific cause.
- **Registry `driftNotes` in the future tense** (registry).
  All three notes describe work the standup has since delivered. This pull request restates them in the present tense. See below.

## Proposed Registry / Spec Updates

- **Restate the three `driftNotes` in the present tense**, applied in the pull request committing this report.
  The first note drops "no CI job runs its vitest and Playwright suites yet", since the `frontend` job runs both (`.github/workflows/test-pull-request.yml:103-143`).
  The second and third notes drop "Planned:", since `main` holds the two-phase publisher (`.github/workflows/publish-release.yml:12-16`) and the `0.1` version floor (`version.json`).
- No `classificationPending` to resolve, since the declared types match the tree.

## Escalations

None new.
The first run's escalations stand where they were filed.
ptr727/ProjectTemplate#4699, whether a standup's first report may come from a `develop` run, is still open.
This run is the `main` re-audit that question assumed would follow.
