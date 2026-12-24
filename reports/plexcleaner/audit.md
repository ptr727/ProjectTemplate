# Audit: PlexCleaner

- **Audited branch:** develop (`94c6c5d`), since the maintainer holds the `develop` promotion for a trial build (ptr727/PlexCleaner#1317). A re-audit at `main` is owed after that promotion
- **Run stamp:** `audit run 2026-12-24T04:17:13Z | hub 1753ab2d | main 274ca2fd | branch override develop`
- **Types:** csharp, dotnet-publish, docker, python (from registry), release workflow model
- **Verdict:** not operational
- **Date:** 2026-12-23

Re-audit after the fleet resync to hub release 2.0.1930. The measuring hub checkout is `develop` at `1753ab2d`. That commit holds the registry corrections and the review gate fix. Canonicals are read from `main` at `274ca2fd`. The dimensions were judged by hand from a clone of the audited branch.

The mechanical run:

```text
audit run 2026-12-24T04:17:13Z | hub 1753ab2d | main 274ca2fd | branch override develop

== PlexCleaner (csharp, dotnet-publish, docker, python; release) @ develop@94c6c5d ==
  DRIFT  branch: 4 path(s) changed on both main and develop since the merge-base - reconcile before promoting (develop may already supersede main): .github/workflows/merge-bot-pull-request.yml, .github/workflows/publish-release.yml, .github/workflows/test-pull-request.yml, README.md

1 repo(s) audited; 0 defect/letter/error finding(s).
```

- `repo-config/configure.sh check` (release) reports one mismatch, the `blocked` label description, which is owed fleet-wide per ptr727/ProjectTemplate#5198. Every other checked setting matches.
- The host gate passed over 11 declared tools, 1 of them layered from the repository's own `host-tools.json`.
- Dependabot: github-actions present. The repository is public, so the self-hosted runner check is N/A.
- The whole-tree prose gate reports 701 violations across 77 files. The fleet rule fixes each as its file is next edited, so the count is not a finding.

## Develop Drift

`develop` vs `main`: ahead 51, behind 332. `develop` carries unpromoted work, held by the maintainer for a trial build (ptr727/PlexCleaner#1317). This report grades `develop`.

## Dimensions

Judged at `develop@94c6c5d`.

| Dimension | Letter | Intent | Verdict | Evidence (file:line) |
| --- | --- | --- | --- | --- |
| csharp | miss | miss | not-operational | .editorconfig:149. Passing parts: Directory.Build.props:3-12. global.json:3-5,8. PlexCleanerTests.csproj:9,23. test-pull-request.yml:80-81. .codecov.yml:1-30. `ManagePackageVersionsCentrally` sits in Directory.Build.props:12, not Directory.Packages.props (drift) |
| nuget | N/A | N/A | N/A | Directory.Build.props:11. publish-release.yml:107 |
| pypi | N/A | N/A | N/A | publish-release.yml:108 |
| python | pass | pass | operational | lint-only: RegressionTests/pyproject.toml:6-19 (ruff, mypy, python_version and platform). .python-version:1. test-pull-request.yml:83-84 and publish-release.yml:58-59 declare the directory. Tests use unittest. .husky/pre-commit:73-75 (judged against hub main, not develop's newer `python.scripts.uvx` text) |
| dotnet-publish | pass | pass | operational | hub@aae843c:.github/actions/dotnet-publish-default/action.yml: two-runtime smoke set against seven, `release-asset-<branch>-dotnet-publish` skipped on smoke. publish-release.yml:106,110 |
| hugo | N/A | N/A | N/A | no site config |
| docker | pass | pass | operational | hub build-docker-task.yml:297-300. Docker/README.md pushed by publish-release.yml:115-129. re-push at :104 |
| branch-model | miss | pass | operational | config check: no ruleset failure. Audit DRIFT: four paths changed on both branches. Comparison shows develop carries the newer hub pin and README text, so it supersedes main on those paths |
| carried-scope | pass | pass | operational | mechanical audit clean |
| repo-setup | pass | pass | operational | the config check reports these. Only the known label FAIL  |
| runtime-secrets | N/A | N/A | N/A | no secrets directory or env file tracked |
| file-naming | pass | pass | operational | .py snake_case, .sh hyphenated |
| verbatim-tree | pass | pass | operational | mechanical audit clean |
| linter-parity | pass | pass | operational | .husky/pre-commit:70-75,104-106. .vscode/tasks.json:552 `Lint: All (CI parity)` |
| recurring-violations | miss | pass | operational | Drift: Docker/Dockerfile:5 and :13 name an image tag `ptr727/plexcleaner:ubuntu` that the publisher does not push (Docker/README.md lists latest, develop, versions) |
| readme-structure | miss | pass | operational | The Releases sub-section holds no release-timing sentence. README.md:3 tagline. 3rd Party Tools list and License last. Mechanical check clean |
| workflow (WORKFLOW.md 5A/5B) | pass | pass | operational | see below |
| dependabot | pass | pass | operational | .github/dependabot.yml:7-59: nuget and github-actions (with `/.github/actions/*`) on main and develop |

**5A.** D1: test-pull-request.yml:36-72 inclusion filters (no workflow paths), covering every `COPY` source in Docker/Dockerfile:60-72. :74-84 validate. :88-109 smoke. :112-127 integration run. :131-155 `always()` aggregator. D2: hub build-release-task.yml:142-175. D3: version.json:3-6. D4: publish-release.yml:18-22 (dispatch and weekly), :38-44 plan, :85-91 publish gated on validate and integration. D5: hub build-release-task.yml:646-651 and `retention-days: 1` in the publish leaf. D6: the `release-asset-` name above. D7: publish-release.yml:26-31. D8: merge-bot-pull-request.yml:6-22. D9: SHA pins at integration-coverage/action.yml:15,37.

**5B.** PR on source: validate, smoke, integration. No uploads to a release and nothing pushed. Workflow-only PR: smoke and integration skip, aggregator success (test-pull-request.yml:151). Failing integration on publish: publish skipped (publish-release.yml:88-90). Main publish: stable release with 7z asset, multi-arch `latest`, readme. Develop dispatch: prerelease, amd64, readme skipped. Bot merge: publishes nothing until the weekly run. S4 (PR into main): the smoke build exits the validate-release check early (D2.2). S10: the pinned hub validate-release job fails. S14: handled inside the pinned hub release task. S8: the hub plan task rejects a ref other than main or develop.

## Defects (most severe first)

1. .editorconfig:149 `dotnet_analyzer_diagnostic.severity = suggestion` relaxes analyzer severities repo-wide, against `csharp.analyzers.zerowarnings`. It is not part of the hub `[*.cs]` block and ARCHITECTURE.md records no reason. Scope, checked with a scratch project: CA rules under `AnalysisMode All` that are not set to none, and compiler warnings, still fail the build. The repo-wide CA rules set to none (`.editorconfig:153-173`) carry reasons that CODESTYLE.md:152 of the repository records, so they are not counted here. A third-party analyzer warning does not: xunit.analyzers 2.4.0 `xUnit1026` is a build error without the line and the build succeeds with it. The test project references that analyzer package (PlexCleanerTests.csproj:10). IDE rules are largely unaffected because :56-148 set them explicitly.

## Drift Findings

1. Directory.Build.props:12 holds `ManagePackageVersionsCentrally`. `csharp.centralconfig.props` puts it in Directory.Packages.props.
2. Docker/Dockerfile:5 and :13 name a tag that is not published.
3. main and develop both changed the three workflows and README.md since the merge base. Reconcile at promotion (develop's content is newer).

- The mechanical run's `branch` finding, quoted above. The workflow and README paths are reconciled at the promotion.

- readme-structure: the README `Releases` sub-section holds shields with no sentence saying when a release happens (spec/readme-structure.md item 2). The README says so elsewhere.

- readme-structure: the README holds inline links where spec/readme-structure.md allows reference-style links only, `./HISTORY.md` among them.

## Pending Adoption

None.

## Proposed Registry / Spec Updates

None.
