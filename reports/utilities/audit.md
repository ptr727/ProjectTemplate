# Audit: Utilities

- **Audited branch:** main (`2b78e08`)
- **Run stamp:** `audit run 2026-12-31T18:26:29Z | hub 7454f11d`
- **Types:** csharp, nuget (from registry), release workflow model
- **Verdict:** conformant
- **Date:** 2026-12-31

A re-audit after the fleet resync to hub release 2.0.2048, measuring `main@2b78e08`. A hub file a caller pins was read at `7454f11d`, the commit of that release.

The mechanical run:

```text
audit run 2026-12-31T18:26:29Z | hub 7454f11d

== Utilities (csharp, nuget; release) @ main@2b78e08 ==
  clean (deterministic checks only; no project-type check in spec/project-types.json runs here, and the cross-cutting ones are covered only in part - AUDIT.md section 4)

1 repo(s) audited; 0 defect/letter/error finding(s).
```

- `repo-config/configure.sh check` (release), run on 2026-12-31, reports that the configuration matches.
- Dependabot: nuget and github-actions each target main and develop. The repository is public, so the self-hosted runner check is N/A.

## Develop Drift

`develop` vs `main`: ahead 0, behind 261. The two trees are identical, so this is not a drift finding.

## Dimensions

Judged at `main@2b78e08`.

| Dimension | Letter | Intent | Verdict | Evidence (file:line) |
| --- | --- | --- | --- | --- |
| csharp | miss | pass | conformant | .editorconfig:50 [*.cs] block equals the hub block (250 keys, none differ). Directory.Build.props:6-9 latest-all, All, TreatWarningsAsErrors. global.json:3,8 (11.0.100, MTP). Utilities.csproj:5-6 net10.0;net11.0. Coverage through validate-task.yml with CodeCoverage (Directory.Packages.props:8). Letter miss: ManagePackageVersionsCentrally sits in Directory.Build.props:12, not Directory.Packages.props |
| nuget | pass | pass | conformant | publish-release.yml: publish-nuget in the repo publisher, OIDC via NuGet/login :114-119, no stored API key. id-token and actions write 91-94. --skip-duplicate :126-129, gated through needs: :89. consume-then-delete :130-146. expect_release_assets left default |
| pypi | N/A | N/A | N/A | no Python package and no pypi target in the publisher |
| python | N/A | N/A | N/A | only the carried hook helper hub_fetch_run.py is tracked (AUDIT.md section 2 excludes it) |
| dotnet-publish | N/A | N/A | N/A | enable_dotnet_publish false (publish-release.yml:80) |
| hugo | N/A | N/A | N/A | no Hugo config |
| docker | N/A | N/A | N/A | no Dockerfile |
| branch-model | pass | pass | conformant | config check: configuration matches. The main and develop trees are identical |
| carried-scope | pass | pass | conformant | the mechanical run is clean, and no hub-only path is in the tracked tree |
| repo-setup | pass | pass | conformant | the mechanical run reports no secrets finding, and the config check matches |
| runtime-secrets | N/A | N/A | N/A | no .secrets/ directory or secret file named |
| file-naming | pass | pass | conformant | only scripts: hub_fetch_run.py (snake_case) and .husky/pre-commit (extensionless hook) |
| verbatim-tree | pass | pass | conformant | the mechanical run reports no tree finding |
| linter-parity | pass | pass | conformant | single root .markdownlint-cli2.jsonc, cspell.json, .editorconfig. CI reaches them through validate-task.yml (test-pull-request.yml:58-68). .husky/pre-commit:70,99-101 runs husky formatters, the prose gate with --skip-generated --diff-commit and the eol check through hub_fetch_run.py |
| recurring-violations | pass | pass | conformant | .editorconfig:19-21 LF default, cspell en-US |
| readme-structure | miss | pass | conformant | sections, order, Releases sentence (README.md:19, matches bot-push), 3rd Party list and License are in shape. Letter miss: inline link [Release History](./HISTORY.md) at README.md:32, where the spec requires reference-style links |
| workflow (WORKFLOW.md 5A/5B) | pass | pass | conformant | see 5A and 5B |
| codegen | N/A | N/A | N/A | not a declared type |

**5A.** D1: changes filter with inclusion list, unconditional validate, smoke true, expression-named aggregator under always() (test-pull-request.yml:25-56,58-68,76-93,100-120). D2/D3: publish-plan and validate-release in the hub (ptr727/ProjectTemplate@7454f11d:.github/workflows/publish-plan-task.yml, build-release-task.yml:142-175). version.json names main as the only public ref. D4: publisher gates on plan and validate (publish-release.yml:36-81). release-create, supersede step and latest decision in ptr727/ProjectTemplate@7454f11d:.github/workflows/build-release-task.yml:531-655. D5: hub uploads retention-days 1 and deletes release-asset by pattern. The repo publisher deletes nuget-build after download (best-effort, by id). D6: branch passed as input, branch-named artifacts. D7: ref-scoped non-cancelling publisher group with run_id suffix for non-publishing pushes. id-token granted only on publish-nuget. D8: merge-bot caller under pull_request_target. Dependabot dual-target. D9: third-party and hub refs SHA-pinned with tag comments. The package packs `README.md` (`Utilities/Utilities.csproj:25,49`), and both the publisher paths and the pull request filter list it, as `WORKFLOW.md` D1.1 requires.

**5B.** S1 PR on Utilities/**: validate and smoke run, nothing uploaded, aggregator success. A README-only pull request is such a change and runs both. S2 docs no target ships and S3 workflow-only: smoke skipped, success. S4 PR to main: smoke, validate-release exits early. S5 bot push outside paths (publish-release.yml:15-21): no run. S6 bot push on a listed path: plan publishes, stable release then NuGet push. Human push: nothing. S7 dispatch main stable, develop prerelease. S8 other ref: plan fails. S9 re-run at a released version: create skipped unless dispatch, push deduped, build artifact still deleted. S10 classification mismatch: validate-release fails. S14 hub supersede step. S15 hub default leaf consumes both frameworks (dotnet-versions 11.0 and 10.0). S11-S13, S16 N/A. S17 N/A, no main-only validator job.

## Defects (most severe first)

None.

## Drift Findings

- csharp (letter): ManagePackageVersionsCentrally sits in `Directory.Build.props:12`, not `Directory.Packages.props`.
- readme-structure (letter): inline link at `README.md:32`.

## Pending Adoption

None.

## Proposed Registry / Spec Updates

None. The registry version.floor-agent note describes shipped moves and is accurate as an acknowledgement.
