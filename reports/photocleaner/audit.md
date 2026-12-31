# Audit: PhotoCleaner

- **Audited branch:** main (`aa65c7d`)
- **Run stamp:** `audit run 2026-12-31T18:50:32Z | hub 7454f11d`
- **Types:** csharp, dotnet-publish, docker (from registry), release workflow model
- **Verdict:** conformant
- **Date:** 2026-12-31

Re-audit after the fleet resync to hub release 2.0.2048, measuring `main` at `aa65c7d`. A hub file a caller pins was read at `7454f11d`, the 2.0.2048 release commit.

The mechanical run:

```text
audit run 2026-12-31T18:50:32Z | hub 7454f11d

== PhotoCleaner (csharp, dotnet-publish, docker; release) @ main@aa65c7d ==
  clean (deterministic checks only; no project-type check in spec/project-types.json runs here, and the cross-cutting ones are covered only in part - AUDIT.md section 4)

1 repo(s) audited; 0 defect/letter/error finding(s).
Findings are a point-in-time snapshot: re-run this audit before acting on them, and quote the
run stamp above in any issue derived from it (AUDIT.md section 8).
```

- `repo-config/configure.sh check` (release), run on 2026-12-31, reports that the configuration matches. It asks for a manual check of the description, which matches the README tagline.
- The repo gate, re-run on 2026-12-31, reports no issue. Its `sha-pin` check read the pins for shape only.
- The whole-tree prose gate, re-run on 2026-12-31, reports no charset or dash violation. Its other findings are backlog, fixed as each file is next edited.
- Dependabot: github-actions present. The github-actions and nuget ecosystems each target `main` and `develop` (.github/dependabot.yml:6-7,15-16,26-27,35-36). The repository is public, so the self-hosted runner check is N/A.

## Develop Drift

`develop` vs `main`: ahead 0, behind 256. The two trees are identical, so this is not a drift finding.

## Dimensions

Judged at `main@aa65c7d`.

| Dimension | Letter | Intent | Verdict | Evidence (file:line) |
| --- | --- | --- | --- | --- |
| csharp | pass | pass | conformant | .editorconfig equals the hub file, with its `[*.cs]` block from :51. Directory.Build.props:3-9 net11.0, documentation file on, latest-all, All, TreatWarningsAsErrors. Directory.Packages.props:3 central versions. global.json:3-5,8. CS1591 is off per project, as the rule allows outside a library: PhotoCleaner/PhotoCleaner.csproj:6-7, PhotoCleanerBenchmarks/PhotoCleanerBenchmarks.csproj:3-4 and PhotoCleanerTests/.editorconfig:16. No file sets LangVersion. PhotoCleaner/Lifetime.cs suppresses per symbol with a justification (:5-9,26-30,79-83,176-180,207-211). Its stop handling reads as CODESTYLE.md "Interrupts in .NET" states: three signals registered (:39-41) and a Unix SIGHUP left uncounted (:116-118). That is from the source, not from a test run. CodeCoverage 18.12.0 (Directory.Packages.props:11), coverage via validate-task.yml (test-pull-request.yml:60-67) |
| nuget | N/A | N/A | N/A | enable_nuget false (publish-release.yml:94) |
| pypi | N/A | N/A | N/A | no Python package, and enable_pypi false (publish-release.yml:95) |
| python | N/A | N/A | N/A | only the carried hook helper hub_fetch_run.py is tracked (AUDIT.md section 2 excludes it) |
| dotnet-publish | pass | pass | conformant | ptr727/ProjectTemplate@7454f11d:.github/actions/dotnet-publish-default/action.yml:67-69 smoke set linux-x64 and win-x64 is a strict subset of the full set. :91,109-115 archive and `release-asset-<branch>-dotnet-publish` only when not smoke. Wired at publish-release.yml:93,97 |
| hugo | N/A | N/A | N/A | no Hugo config |
| docker | pass | pass | conformant | ptr727/ProjectTemplate@7454f11d:.github/workflows/build-docker-task.yml:297-300 registry `buildcache-<branch>`, no type=gha. ptr727/ProjectTemplate@7454f11d:.github/workflows/build-release-task.yml:442-461 image builds regardless of release-create. Docker/README.md published by publish-release.yml:100-113 (hub task gates on main). Docker/Dockerfile:8,34 SDK and runtime 11.0 match global.json |
| branch-model | pass | pass | conformant | config check: the configuration matches. main and develop hold the same tree |
| carried-scope | pass | pass | conformant | the mechanical run reports no hub-only path |
| repo-setup | pass | pass | conformant | the config check: settings, labels, and the Docker Hub, Codecov and codegen secrets in both stores all match |
| runtime-secrets | pass | pass | conformant | .secrets/README.md:7 catalogs immich_api_key (no extension), .secrets/immich_api_key.example tracked, .gitignore:23-25 ignores real files |
| file-naming | pass | pass | conformant | only scripts: hub_fetch_run.py (snake_case) and .husky/pre-commit (extensionless hook) |
| verbatim-tree | pass | pass | conformant | the mechanical run reports no tree difference |
| linter-parity | pass | pass | conformant | single root .markdownlint-cli2.jsonc, cspell.json, .editorconfig. CI reaches them through validate-task.yml (test-pull-request.yml:60-67). .husky/pre-commit equals the catalog hook without its Python block, which a non-Python repository drops (:70,98-101) |
| recurring-violations | pass | pass | conformant | .editorconfig:19-21 and .gitattributes:5 agree on LF. cspell.json:3 en-US. The prose gate finds no charset or dash violation |
| readme-structure | miss | pass | conformant | Letter miss: inline links, under Drift Findings. README.md:20 says when a release ships. README.md:1374,1385 list Microsoft.Testing.Platform and uv. The mechanical run reports no section, shield or contents finding |
| workflow (WORKFLOW.md 5A/5B) | pass | pass | conformant | every applicable guarantee and scenario passes, traced below |
| codegen | N/A | N/A | N/A | not a declared type |

**The D1.1 trace.** The `changes` job outputs `docker` and `dotnet-publish` (test-pull-request.yml:24-26), each from its own filter entry (:41-58). The smoke build runs when either is true (:75), and each output drives its own `enable_` input (:86-87). The pinned filter action marks an entry when any one of its patterns matches, and it matches dotfiles.

| Pull request touches | docker | dotnet-publish | What builds |
| --- | --- | --- | --- |
| `Docker/Dockerfile` or `.dockerignore` | true | false | The image alone. The .NET job is skipped by its own condition (`ptr727/ProjectTemplate@7454f11d:.github/workflows/build-release-task.yml:179`). The Docker job still runs, since its condition admits a skipped need (:445) |
| `global.json` | false | true | The binaries alone. The Docker job is skipped (:445) |
| `PhotoCleaner/**`, either root props file, `.editorconfig` or `version.json` | true | true | Both, the binaries first |
| `.github/workflows/**`, docs or tests alone | false | false | Nothing. The smoke build is skipped |

- The entries are complete. The image copies the root props files, `.editorconfig` and `PhotoCleaner/` (Docker/Dockerfile:20-21), never `global.json`. The publish project references no other project (PhotoCleaner/PhotoCleaner.csproj:31-43).
- Each entry also names a hook directory the repository does not have (test-pull-request.yml:50,58).
- The required check cannot go green wrongly. If the filter job fails, the smoke build is skipped but `changes` reads failure, so the aggregator fails (test-pull-request.yml:118-125). If the .NET build fails, the Docker job is skipped and the called workflow still reports failure.
- The required check cannot go red wrongly. A disabled target is a skipped job inside the called workflow, which still reports success. A smoke build that is skipped whole passes.
- On ptr727/PhotoCleaner#578, into `develop` and touching shared source, both targets built and the platform tests were skipped. On ptr727/PhotoCleaner#579, into `main`, the three platform legs ran and the required check passed.

**5A.**

- D1.1 and D1.4: pass, as traced above. No entry lists a workflow path (test-pull-request.yml:41-58).
- D1.2: `validate` has no condition (test-pull-request.yml:60-67). The added `test-platforms` job is main-only in the stated form, with its comment (:96-103), and every publish runs it (publish-release.yml:58-64,72,75).
- D1.3: `smoke: true` with both publish flags false (test-pull-request.yml:83-85), and the hub leaf uploads only when not smoke (`ptr727/ProjectTemplate@7454f11d:.github/actions/dotnet-publish-default/action.yml:91,109`).
- D1.5: the aggregator runs under `always()`, needs all four jobs, and takes the ruleset name only on a pull request (test-pull-request.yml:109-114). It requires success from `changes` and `validate` (:118-125). It accepts a skipped `test-platforms` only off the way to `main` (:131-137).
- D1.6: the token is mapped (test-pull-request.yml:66-67, publish-release.yml:54-55), and the statuses are informational (.codecov.yml:9,12). The hub leg collects, renames, checks and uploads the report (`ptr727/ProjectTemplate@7454f11d:.github/workflows/validate-task.yml:1188-1212`). .github/actions/pre-test/action.yml:8-30 installs the real media tools first. The platform legs run without coverage (test-platforms-task.yml:49-51).
- D1.7 and D1.8: N/A, no NuGet or PyPI target. D1.9: the caller declares no line, so one leg runs the line global.json selects.
- D2.1: the plan runs first, and every later job depends on it (publish-release.yml:36-75). D2.2 and D2.5: `ptr727/ProjectTemplate@7454f11d:.github/workflows/build-release-task.yml:142-175`. D2.3: `ptr727/ProjectTemplate@7454f11d:.github/workflows/publish-plan-task.yml:67-73`.
- D2.4: the readme caller passes `repositories` alone (publish-release.yml:113), and the hub task fails a conflicting mix (`ptr727/ProjectTemplate@7454f11d:.github/workflows/publish-docker-readme-task.yml:74-81`).
- D3.1: one branch per run (publish-release.yml:87-88). D3.2 and D3.3: version.json:3-6. D3.4: N/A, no package registry. D3.5: N/A, not a wrapper.
- D4.1: a weekly schedule and a dispatch, with no push trigger (publish-release.yml:18-22). D4.2 and D4.3: `ptr727/ProjectTemplate@7454f11d:.github/workflows/build-release-task.yml:614-627`. D4.4: the same file at :506-528 and :615. D4.5: the same file at :444-445 and :470-472. D4.6: N/A, no deploy destination. D4.7: the same file at :530-570, with `actions: write` granted at publish-release.yml:80.
- D5.1 to D5.3 and D5.5: the asset delete follows the release create, is best-effort, and matches the branch-scoped name alone (`ptr727/ProjectTemplate@7454f11d:.github/workflows/build-release-task.yml:629-655`). D5.4: `retention-days: 1` (`ptr727/ProjectTemplate@7454f11d:.github/actions/dotnet-publish-default/action.yml:115`). D5.6: N/A, no deploy destination.
- D6.1: the download is by `pattern:` with `merge-multiple:` (`ptr727/ProjectTemplate@7454f11d:.github/workflows/build-release-task.yml:496-502`). D6.2 and D6.3: both callers pass `branch` (test-pull-request.yml:94, publish-release.yml:88), which names every artifact. D6.4: both targets are enabled in the publisher (publish-release.yml:92-93) and have a filter entry, an output and an enable-forward in the pull request workflow.
- D7.1: a ref-scoped group that never cancels (publish-release.yml:24-27). D7.2: permissions deny by default (:29), and each job that needs a scope grants its own. D7.3: no workflow reads `github.event.inputs`, and each output is compared to `'true'` (publish-release.yml:49,61,74, test-pull-request.yml:75,86-87). D7.4: test-pull-request.yml:113-137, and the hub jobs guard optional needs with `!failure() && !cancelled()`.
- D8.1: merge-bot-pull-request.yml:5-28. D8.2: .github/dependabot.yml:5-43, with no codegen. D8.3: N/A, no upstream tracker. D8.4: `ptr727/ProjectTemplate@7454f11d:.github/workflows/publish-plan-task.yml:85-91`.
- D9.1: SHA pins with tag comments at test-pull-request.yml:32,39,62,76, test-platforms-task.yml:32,40, publish-release.yml:38,50,76,106 and merge-bot-pull-request.yml:21. D9.2: every job and step name carries its suffix, and the ruleset-bound name is at test-pull-request.yml:110. D9.3: test-pull-request.yml:117 and .github/actions/pre-test/action.yml:12,20,28,35 open with `set -Eeuo pipefail`, and publish-release.yml:73 uses `>-`. D9.4: `ptr727/ProjectTemplate@7454f11d:.github/workflows/build-docker-task.yml:297-300`. D9.5: the repo gate's `eol` check passes.

**5B.**

- S1 (PR into develop on a build target): validate runs, and only the touched target's smoke build runs. The .NET smoke publishes two runtimes, and the image builds for amd64 with no push. No release and no transfer artifact. The aggregator passes.
- S2 (docs only) and S3 (workflows only): the filter marks nothing, so the smoke build is skipped. Validate runs, and the aggregator passes.
- S4 (PR into main carrying a target): the validate-release check exits early on smoke, so the promotion is not blocked. The platform tests run too.
- S5 and S6: N/A, the publisher has no push trigger (publish-release.yml:18-22).
- S7: a schedule or dispatch on main publishes a stable release with the 7z, a multi-arch image and the Docker Hub readme. A develop dispatch publishes a prerelease and a multi-arch `develop` image, and the readme task does nothing. The transfer artifact is deleted after the release.
- S8 (dispatch from another ref): the plan job fails, and nothing else runs.
- S9 (weekly schedule at an unchanged version): the release create and the asset delete are skipped, and the image is pushed again.
- S10 (branch and version disagree): the validate-release job fails, and every build and publish is skipped.
- S14 (workflow files moved during a publish that creates a new tag): the pinned hub task dispatches the publisher and cancels this run. It fails instead where a person's push moved the branch. A dispatch that refreshes an existing release skips that step, since its tag is already there.
- S17 (main-only job): the platform tests are skipped on a pull request into `develop` and run on one into `main`. A publish from either branch runs them, and the publish job needs their success.
- S11, S12, S13, S15 and S16 are N/A: no upstream tracker, no deploy workflow, and no NuGet or PyPI job.

**5C.** Read-only. Release 1.1.247, published by the schedule on `main` at `2ff282d`, holds the 7z, LICENSE and README. Its run left no release asset artifact. `main` at `aa65c7d` has not been released yet. No writing probe was run.

## Defects (most severe first)

None.

## Drift Findings

- readme-structure: the README holds inline links outside the Table of Contents, against `spec/readme-structure.md:59`. One names a file, `README.md:505`. The rest are in-page links across the text, `README.md:89,96` among them.

## Pending Adoption

None.

## Proposed Registry / Spec Updates

None. The publish-shape, `files.intent`, `version.floor-agent` and dependabot `exclude-patterns` notes match what was observed.
