# Audit: MediaTools

- **Audited branch:** main (`f4c4615`)
- **Run stamp:** `audit run 2026-12-24T04:15:58Z | hub 1753ab2d | main 274ca2fd`
- **Types:** csharp, nuget (from registry), release workflow model
- **Verdict:** not operational
- **Date:** 2026-12-23

Re-audit after the fleet resync to hub release 2.0.1930. The measuring hub checkout is `develop` at `1753ab2d`. That commit holds the registry corrections and the review gate fix. Canonicals are read from `main` at `274ca2fd`. The dimensions were judged by hand from a clone of the audited branch. This report was later corrected against the same audited commit, per ptr727/ProjectTemplate#5250.

The mechanical run:

```text
audit run 2026-12-24T04:15:58Z | hub 1753ab2d | main 274ca2fd

== MediaTools (csharp, nuget; release) @ main@f4c4615 ==
  clean (deterministic checks only; no project-type check in spec/project-types.json runs here, and the cross-cutting ones are covered only in part - AUDIT.md section 4)

1 repo(s) audited; 0 defect/letter/error finding(s).
```

- `repo-config/configure.sh check` (release) reports one mismatch, the `blocked` label description, which is owed fleet-wide per ptr727/ProjectTemplate#5198. Every other checked setting matches.
- The host gate passed over 11 declared tools, 1 of them layered from the repository's own `host-tools.json`.
- Dependabot: github-actions present. The newest Dependabot run succeeded on a GitHub-hosted runner.
- The whole-tree prose gate reports 136 violations across 29 files. The fleet rule fixes each as its file is next edited, so the count is not a finding.

## Develop Drift

`develop` vs `main`: ahead 0, behind 143. The two trees are identical, so this is not a drift finding.

## Dimensions

Judged at `main@f4c4615`.

| Dimension | Letter | Intent | Verdict | Evidence (file:line) |
| --- | --- | --- | --- | --- |
| csharp | miss | miss | not-operational | .editorconfig:51 [*.cs] block equals the hub block. global.json and MediaTools.csproj:28 agree on net10.0. But Directory.Build.props:1-5 holds only ManagePackageVersionsCentrally, with no common analyzer or warning properties. No project, props or editorconfig file sets TreatWarningsAsErrors or AnalysisMode (MediaTools.csproj:3,8 and MediaToolsTests.csproj:3,7 set AnalysisLevel and analyzers per project). NoWarn 1591 on the library at MediaTools.csproj:33 |
| nuget | pass | pass | operational | publish-release.yml: publish-nuget in the repo publisher, OIDC via NuGet/login :101-106, no stored API key. id-token and actions write 85-88. --skip-duplicate :112-115, gated through needs: :83. consume-then-delete :116-133. expect_release_assets left default |
| pypi | N/A | N/A | N/A | no Python package and no pypi target in the publisher |
| python | N/A | N/A | N/A | only the carried hook helper hub_fetch_run.py is tracked (AUDIT.md section 2 excludes it) |
| dotnet-publish | N/A | N/A | N/A | enable_dotnet_publish false (publish-release.yml:76) |
| hugo | N/A | N/A | N/A | no Hugo config |
| docker | N/A | N/A | N/A | no Dockerfile |
| branch-model | pass | pass | operational | config check: rulesets match. main..develop tree diff empty |
| carried-scope | pass | pass | operational | mechanical audit clean (the mechanical run), no hub-only path seen in the tracked tree |
| repo-setup | pass | pass | operational | the config check: secrets ok in both stores. private-only settings correctly not owed |
| runtime-secrets | N/A | N/A | N/A | no .secrets/ directory or secret file named |
| file-naming | pass | pass | operational | only scripts: hub_fetch_run.py (snake_case) and .husky/pre-commit (extensionless hook) |
| verbatim-tree | pass | pass | operational | the repository gate reports carried-trees 0 issues. .github/skills differs from hub develop only, clean against hub main per the audit |
| linter-parity | pass | pass | operational | single root .markdownlint-cli2.jsonc, cspell.json, .editorconfig. CI reaches them through validate-task.yml (test-pull-request.yml:57-64). .husky/pre-commit:70-101 runs husky formatters, the prose gate with --skip-generated --diff-commit and the eol check through hub_fetch_run.py |
| recurring-violations | pass | pass | operational | .editorconfig:19-21, cspell en-US. whole-tree prose count (136) is backlog. Its one home-path hit is a vendor placeholder in tool help output (MediaTools/ExifTool/exiftool-help.txt:1337) |
| readme-structure | miss | pass | operational | Letter miss: Releases sub-section has no sentence saying when a release ships (README.md:17-21) and no other README line says it. Intent holds for the adoption path |
| workflow (WORKFLOW.md 5A/5B) | miss | miss | not-operational | D1.1 and D4.1: the packed `README.md` is in neither filter (test-pull-request.yml:49-55, publish-release.yml:15-20). See 5A and 5B |
| codegen | N/A | N/A | N/A | not a declared type |

**5A.** D1: changes filter with inclusion list, unconditional validate, smoke true, expression-named aggregator under always() (test-pull-request.yml:26-55,57-64,72-89,91-114). D2/D3: publish-plan and validate-release in the hub (ptr727/ProjectTemplate@aae843c:.github/workflows/publish-plan-task.yml, build-release-task.yml:142-176). version.json names main as the only public ref. D4: publisher gates on plan and validate (publish-release.yml:35-77). release-create, supersede step and latest decision in ptr727/ProjectTemplate@aae843c:.github/workflows/build-release-task.yml:525-640. D5: hub uploads retention-days 1 and deletes release-asset by pattern. The repo publisher deletes nuget-build after download (best-effort, by id). D6: branch passed as input, branch-named artifacts. D7: ref-scoped non-cancelling publisher group with run_id suffix for non-publishing pushes. id-token granted only on publish-nuget. D8: merge-bot caller under pull_request_target. Dependabot dual-target. D9: third-party and hub refs SHA-pinned with tag comments (gate sha-pin ok). D1.1 and D4.1 fail, per the maintainer's decision of 2026-12-23: the package packs `README.md` (`MediaTools/MediaTools.csproj:22,45`), and neither filter lists it. `WORKFLOW.md` D1.1 states the decision: a file a target ships is an input of that target.

**5B.** S1 PR on MediaTools/**: validate and smoke, no upload, success. MISMATCH on a README-only pull request, where the smoke build is skipped and S1 expects it to run. S2/S3: smoke skipped, success. S4 passes. S5 bot push outside paths: nothing. S6 bot push on a listed path: release plus NuGet push. S7 main stable, develop prerelease by dispatch. S8 other ref fails. S9 re-run dedupes and still deletes the build artifact. S10, S14, S15 per the hub tasks (one framework, net10.0). S11-S13, S16 N/A.

## Defects (most severe first)

- csharp.analyzers.zerowarnings (intent) with csharp.centralconfig.props (letter). Expected: the zero-warnings property set centralized in Directory.Build.props, so compiler and analyzer warnings fail the build. Observed: Directory.Build.props:3 is its only property, TreatWarningsAsErrors appears nowhere in the tree, and neither the repo workflows nor the hub tasks pass a warnaserror switch. CI runs dotnet format style and CSharpier, which gate style diagnostics only, so a compiler or CA warning merges. AnalysisMode All is also unset. Fixing it may surface existing warnings. No build was run here to count them.
- D1.1, D4.1 and S1: the shipped `README.md` is in neither path filter, per the maintainer's decision of 2026-12-23. Input: a change to `README.md` alone. Expected: a pull request smoke-builds the package, and a bot push to `main` publishes it. Observed: `.github/workflows/test-pull-request.yml:49-55` marks no target, and `.github/workflows/publish-release.yml:15-20` starts no run.

## Drift Findings

- readme-structure (letter): no release-cadence sentence.
- The CS1591 NoWarn on the library (MediaTools.csproj:33) belongs to the same csharp fix.
- `.github/workflows/merge-bot-pull-request.yml:11`: the concurrency comment does not cite GOVERNANCE.md "Workflow YAML Conventions" exception (1) by number.
- `.github/workflows/merge-bot-pull-request.yml:7` lacks the `closed` type the catalog caller lists. Inert, since no `delete-branch` input is set.

## Pending Adoption

None.

## Proposed Registry / Spec Updates

- Registry driftNote "Rulesets applied from the hub canonical repo-config/, not committed in-repo" states the current fleet-wide shape rather than a divergence. Propose removing it.
