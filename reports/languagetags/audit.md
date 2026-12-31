# Audit: LanguageTags

- **Audited branch:** main (`12e4601`)
- **Run stamp:** `audit run 2026-12-31T18:26:06Z | hub 7454f11d`
- **Types:** csharp, nuget, codegen (from registry), release workflow model
- **Verdict:** conformant
- **Date:** 2026-12-31

A re-audit after the fleet resync to hub release 2.0.2048, measuring `main@12e4601`. A hub file a caller pins was read at `7454f11d`, the commit of that release.

The mechanical run:

```text
audit run 2026-12-31T18:26:06Z | hub 7454f11d

== LanguageTags (csharp, nuget, codegen; release) @ main@12e4601 ==
  clean (deterministic checks only; no project-type check in spec/project-types.json runs here, and the cross-cutting ones are covered only in part - AUDIT.md section 4)

1 repo(s) audited; 0 defect/letter/error finding(s).
```

- `repo-config/configure.sh check` (release), run on 2026-12-31, reports that the configuration matches.
- Dependabot: nuget and github-actions each target main and develop. The repository is public, so the self-hosted runner check is N/A.

## Develop Drift

`develop` vs `main`: ahead 0, behind 350. The two trees are identical, so this is not a drift finding.

## Dimensions

Judged at `main@12e4601`.

| Dimension | Letter | Intent | Verdict | Evidence (file:line) |
| --- | --- | --- | --- | --- |
| csharp | miss | pass | conformant | .editorconfig:58 [*.cs] block equals the hub block. Directory.Build.props:6-9. Directory.Packages.props:3. global.json:3,8. LanguageTags.csproj:5-6 multi-target, its conditioned NoWarn IDE0028 (csproj:36-38) names net11.0, the non-lowest target, as allowed. Letter miss: LanguageTags/.editorconfig:10 turns CS1591 off for the library, which CODESTYLE (dotnet-codestyle skill, Project-scoped rung) says is never done for a library |
| nuget | pass | pass | conformant | publish-release.yml: publish-nuget in the repo publisher, OIDC via NuGet/login :124-129, no stored API key. id-token and actions write 101-104. --skip-duplicate :136-139, gated through needs: :99. consume-then-delete :140-157. expect_release_assets left default |
| pypi | N/A | N/A | N/A | no Python package and no pypi target in the publisher |
| python | N/A | N/A | N/A | only the carried hook helper hub_fetch_run.py is tracked (AUDIT.md section 2 excludes it) |
| dotnet-publish | N/A | N/A | N/A | enable_dotnet_publish false (publish-release.yml:88) |
| hugo | N/A | N/A | N/A | no Hugo config |
| docker | N/A | N/A | N/A | no Dockerfile |
| branch-model | pass | pass | conformant | config check: configuration matches. The main and develop trees are identical |
| carried-scope | pass | pass | conformant | the mechanical run is clean, and no hub-only path is in the tracked tree |
| repo-setup | pass | pass | conformant | the mechanical run reports no secrets finding, and the config check matches |
| runtime-secrets | N/A | N/A | N/A | no .secrets/ directory or secret file named |
| file-naming | pass | pass | conformant | only scripts: hub_fetch_run.py (snake_case) and .husky/pre-commit (extensionless hook) |
| verbatim-tree | pass | pass | conformant | the mechanical run reports no tree finding |
| linter-parity | pass | pass | conformant | single root .markdownlint-cli2.jsonc, cspell.json, .editorconfig. CI reaches them through validate-task.yml (test-pull-request.yml:59-70). .husky/pre-commit:86,111-117 runs husky formatters, the prose gate with --skip-generated --diff-commit and the eol check through hub_fetch_run.py |
| recurring-violations | pass | pass | conformant | .editorconfig:19-21 sets the LF default and :48-52 leaves LanguageData/** unset by design. Cspell en-US. Generated data is excluded by .github/prose-gate-excludes |
| readme-structure | miss | pass | conformant | order and shields in shape, Releases sentence README.md:19, Questions or Issues README.md:398. Letter miss: direct test dependency Microsoft.CodeAnalysis.CSharp (LanguageTagsTests.csproj:11, used by UnM49Tests.cs:2) has no 3rd Party Tools entry (README.md:545-578) |
| workflow (WORKFLOW.md 5A/5B) | pass | pass | conformant | see 5A and 5B |
| codegen | pass | pass | conformant | run-periodic-codegen-pull-request.yml:23-28 calls the hub task, which runs a main and develop matrix. .github/actions/codegen/action.yml:13-18. Offline drift guard .github/actions/validate/action.yml:17-44 asserts regeneration is byte-stable. No timestamp or GUID source found in the generator grep |

**5A.** D1: changes filter with inclusion list, unconditional validate, smoke true, expression-named aggregator under always() (test-pull-request.yml:26-57,59-70,78-95,101-121). D2/D3: publish-plan and validate-release in the hub (ptr727/ProjectTemplate@7454f11d:.github/workflows/publish-plan-task.yml, build-release-task.yml:142-175). version.json names main as the only public ref. D4: publisher gates on plan and validate (publish-release.yml:44-89). release-create, supersede step and latest decision in ptr727/ProjectTemplate@7454f11d:.github/workflows/build-release-task.yml:531-655. D5: hub uploads retention-days 1 and deletes release-asset by pattern. The repo publisher deletes nuget-build after download (best-effort, by id). D6: branch passed as input, branch-named artifacts. D7: ref-scoped non-cancelling publisher group with run_id suffix for non-publishing pushes. id-token granted only on publish-nuget. D8: merge-bot caller under pull_request_target. Dependabot dual-target. D9: third-party and hub refs SHA-pinned with tag comments. README.md and LanguageData/** are in both the publisher paths (publish-release.yml:19-29) and the PR filter (test-pull-request.yml:49-57), matching what is packed. The README entries are correct, per the maintainer's decision of 2026-12-23, since the package packs that file (`LanguageTags/LanguageTags.csproj:26,48`). `WORKFLOW.md` D1.1 states the decision: a file a target ships is an input of that target. Codegen: cron plus dispatch, App token in the hub task (D8.2).

**5B.** S1 PR on a shipped input: validate and smoke run, no upload. A README-only pull request is such a change and runs both. S2 docs no target ships and S3 workflow-only: smoke skipped, aggregator success. S4 passes. S5 bot push outside paths: nothing. S6 bot push of codegen data to main: release plus NuGet push. Develop codegen PR merge publishes nothing. S7/S8/S9/S10/S14/S15 as the hub tasks and publish-release.yml:97-157 give: stable on main, prerelease on develop dispatch, other ref fails, re-run dedupes. S11-S13, S16 N/A. S17 N/A, no main-only validator job.

## Defects (most severe first)

None.

## Drift Findings

- csharp (letter): CS1591 off for a library, LanguageTags/.editorconfig:10.
- readme-structure (letter): Microsoft.CodeAnalysis.CSharp is missing from 3rd Party Tools, `LanguageTagsTests/LanguageTagsTests.csproj:11`.
- readme-structure (letter): the `3rd Party Tools` list at `README.md:545` omits Docker, which the lint tasks run (`.vscode/tasks.json:147-148`).

## Pending Adoption

None.

## Proposed Registry / Spec Updates

None.
