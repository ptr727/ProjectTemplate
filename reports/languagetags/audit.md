# Audit: LanguageTags

- **Audited branch:** main (`8c74457`)
- **Run stamp:** `audit run 2026-12-24T04:14:30Z | hub 1753ab2d | main 274ca2fd`
- **Types:** csharp, nuget, codegen (from registry), release workflow model
- **Verdict:** operational
- **Unsettled:** whether the path filters owe the packed `README.md`, under 5A
- **Date:** 2026-12-23

Re-audit after the fleet resync to hub release 2.0.1930. The measuring hub checkout is `develop` at `1753ab2d`. That commit holds the registry corrections and the review gate fix. Canonicals are read from `main` at `274ca2fd`. The dimensions were judged by hand from a clone of the audited branch. This report was later corrected against the same audited commit, per ptr727/ProjectTemplate#5250.

`main` moved during the run. The mechanical run read `8c74457` and the hand-judged checks read `a109497`, which differ by generated language data alone.

The mechanical run:

```text
audit run 2026-12-24T04:14:30Z | hub 1753ab2d | main 274ca2fd

== LanguageTags (csharp, nuget, codegen; release) @ main@8c74457 ==
  clean (deterministic checks only; no project-type check in spec/project-types.json runs here, and the cross-cutting ones are covered only in part - AUDIT.md section 4)

1 repo(s) audited; 0 defect/letter/error finding(s).
```

- `repo-config/configure.sh check` (release) reports one mismatch, the `blocked` label description, which is owed fleet-wide per ptr727/ProjectTemplate#5198. Every other checked setting matches.
- The host gate passed over 12 declared tools, 2 of them layered from the repository's own `host-tools.json`.
- Dependabot: github-actions present. The repository is public, so the self-hosted runner check is N/A.
- The whole-tree prose gate reports 133 violations across 23 files. The fleet rule fixes each as its file is next edited, so the count is not a finding.

## Develop Drift

`develop` vs `main`: ahead 1, behind 339. The two trees are identical, so this is not a drift finding.

## Dimensions

Judged at `main@a109497`, per the note above.

| Dimension | Letter | Intent | Verdict | Evidence (file:line) |
| --- | --- | --- | --- | --- |
| csharp | miss | pass | operational | .editorconfig:58 [*.cs] block equals the hub block. Directory.Build.props:6-9. Directory.Packages.props:3. global.json:3,8. LanguageTags.csproj:5-6 multi-target, its conditioned NoWarn IDE0028 (csproj:34-37) names net11.0, the non-lowest target, as allowed. Letter miss: LanguageTags/.editorconfig:10 turns CS1591 off for the library, which CODESTYLE (dotnet-codestyle skill, Project-scoped rung) says is never done for a library |
| nuget | pass | pass | operational | publish-release.yml: publish-nuget in the repo publisher, OIDC via NuGet/login :124-129, no stored API key. id-token and actions write 101-104. --skip-duplicate :136-139, gated through needs: :99. consume-then-delete :140-157. expect_release_assets left default |
| pypi | N/A | N/A | N/A | no Python package and no pypi target in the publisher |
| python | N/A | N/A | N/A | only the carried hook helper hub_fetch_run.py is tracked (AUDIT.md section 2 excludes it) |
| dotnet-publish | N/A | N/A | N/A | enable_dotnet_publish false (publish-release.yml:88) |
| hugo | N/A | N/A | N/A | no Hugo config |
| docker | N/A | N/A | N/A | no Dockerfile |
| branch-model | pass | pass | operational | config check: rulesets match. main..develop tree diff empty at clone time |
| carried-scope | pass | pass | operational | mechanical audit clean (the mechanical run), no hub-only path seen in the tracked tree |
| repo-setup | pass | pass | operational | the config check: secrets ok in both stores |
| runtime-secrets | N/A | N/A | N/A | no .secrets/ directory or secret file named |
| file-naming | pass | pass | operational | only scripts: hub_fetch_run.py (snake_case) and .husky/pre-commit (extensionless hook) |
| verbatim-tree | pass | pass | operational | the repository gate reports carried-trees 0 issues. .github/skills differs from hub develop only, clean against hub main per the audit |
| linter-parity | pass | pass | operational | single root .markdownlint-cli2.jsonc, cspell.json, .editorconfig. CI reaches them through validate-task.yml (test-pull-request.yml:60-71). .husky/pre-commit:86-117 runs husky formatters, the prose gate with --skip-generated --diff-commit and the eol check through hub_fetch_run.py |
| recurring-violations | pass | pass | operational | .editorconfig:19-21, LanguageData/** unset by design. Cspell en-US. whole-tree prose count (133) is backlog, generated data excluded by .github/prose-gate-excludes |
| readme-structure | miss | pass | operational | order and shields in shape, Releases sentence README.md:19. Letter miss: direct test dependency Microsoft.CodeAnalysis.CSharp (LanguageTagsTests.csproj:11, used by UnM49Tests.cs:2) has no 3rd Party Tools entry (README.md:546-579) |
| workflow (WORKFLOW.md 5A/5B) | pass | pass | operational | see 5A and 5B. README in the filters is unsettled |
| codegen | pass | pass | operational | run-periodic-codegen-pull-request.yml:23-28 calls the hub task, which runs a main and develop matrix. .github/actions/codegen/action.yml:13-18. Offline drift guard .github/actions/validate/action.yml:17-44 asserts regeneration is byte-stable. No timestamp or GUID source found in the generator grep |

**5A.** D1: changes filter with inclusion list, unconditional validate, smoke true, expression-named aggregator under always() (test-pull-request.yml:26-58,60-71,79-96,102-122). D2/D3: publish-plan and validate-release in the hub (ptr727/ProjectTemplate@aae843c:.github/workflows/publish-plan-task.yml, build-release-task.yml:142-176). version.json names main as the only public ref. D4: publisher gates on plan and validate (publish-release.yml:44-89). release-create, supersede step and latest decision in ptr727/ProjectTemplate@aae843c:.github/workflows/build-release-task.yml:525-640. D5: hub uploads retention-days 1 and deletes release-asset by pattern. The repo publisher deletes nuget-build after download (best-effort, by id). D6: branch passed as input, branch-named artifacts. D7: ref-scoped non-cancelling publisher group with run_id suffix for non-publishing pushes. id-token granted only on publish-nuget. D8: merge-bot caller under pull_request_target. Dependabot dual-target. D9: third-party and hub refs SHA-pinned with tag comments (gate sha-pin ok). README.md and LanguageData/** are in both the publisher paths (:19-29) and the PR filter (:50-58), matching what is packed. Whether a packed README belongs in either filter is unsettled: D4.1 and section 3 read as including it, while S2 expects a docs-only pull request to skip the smoke build. Under the second reading this README entry runs a smoke build S2 would skip. This report counts it neither way. A ruling that such a pull request is docs-only makes the workflow row not operational. Codegen: cron plus dispatch, App token in the hub task (D8.2).

**5B.** S1 PR on a shipped input: validate and smoke run, no upload. A README-only pull request also runs both, which is left unsettled between S1 and S2 as 5A states. S2 other docs and S3 workflow-only: smoke skipped, aggregator success. S4 passes. S5 bot push outside paths: nothing. S6 bot push of codegen data to main: release plus NuGet push. Develop codegen PR merge publishes nothing. S7/S8/S9/S10/S14/S15 as the hub tasks and publish-release.yml:97-157 give: stable on main, prerelease on develop dispatch, other ref fails, re-run dedupes. S11-S13, S16 N/A.

## Defects (most severe first)

None.

## Drift Findings

- csharp (letter): CS1591 off for a library, LanguageTags/.editorconfig:10.
- readme-structure (letter): Microsoft.CodeAnalysis.CSharp missing from 3rd Party Tools.
- readme-structure (letter): the `3rd Party Tools` list omits Docker, which `.vscode/tasks.json` lint tasks run.

## Pending Adoption

None.

## Proposed Registry / Spec Updates

- Registry driftNote "No get-version-task, relying on validate-task instead." describes nothing current: the release runs the hub build-release-task get-version job. Propose removing it.
