# Audit: Utilities

- **Audited branch:** main (`a6a4baf`)
- **Run stamp:** `audit run 2026-12-24T04:14:30Z | hub 1753ab2d | main 274ca2fd`
- **Types:** csharp, nuget (from registry), release workflow model
- **Verdict:** not operational
- **Date:** 2026-12-23

Re-audit after the fleet resync to hub release 2.0.1930. The measuring hub checkout is `develop` at `1753ab2d`. That commit holds the registry corrections and the review gate fix. Canonicals are read from `main` at `274ca2fd`. The dimensions were judged by hand from a clone of the audited branch. This report was later corrected against the same audited commit, per ptr727/ProjectTemplate#5250.

The mechanical run:

```text
audit run 2026-12-24T04:14:30Z | hub 1753ab2d | main 274ca2fd

== Utilities (csharp, nuget; release) @ main@a6a4baf ==
  clean (deterministic checks only; no project-type check in spec/project-types.json runs here, and the cross-cutting ones are covered only in part - AUDIT.md section 4)

1 repo(s) audited; 0 defect/letter/error finding(s).
```

- `repo-config/configure.sh check` (release) reports one mismatch, the `blocked` label description, which is owed fleet-wide per ptr727/ProjectTemplate#5198. Every other checked setting matches.
- The host gate passed over 12 declared tools, 2 of them layered from the repository's own `host-tools.json`.
- Dependabot: github-actions present. The repository is public, so the self-hosted runner check is N/A.
- The whole-tree prose gate reports 69 violations across 13 files. The fleet rule fixes each as its file is next edited, so the count is not a finding.

## Develop Drift

`develop` vs `main`: ahead 0, behind 253. The two trees are identical, so this is not a drift finding.

## Dimensions

Judged at `main@a6a4baf`.

| Dimension | Letter | Intent | Verdict | Evidence (file:line) |
| --- | --- | --- | --- | --- |
| csharp | miss | pass | operational | .editorconfig:50 [*.cs] block equals the hub block (248 keys, none differ). Directory.Build.props:6-9 latest-all, All, TreatWarningsAsErrors. global.json:3,8 (11.0.100, MTP). Utilities.csproj:5-6 net10.0;net11.0. Coverage through validate-task.yml with CodeCoverage (Directory.Packages.props:8). Letter miss: ManagePackageVersionsCentrally sits in Directory.Build.props:12, not Directory.Packages.props |
| nuget | pass | pass | operational | publish-release.yml: publish-nuget in the repo publisher, OIDC via NuGet/login :113-118, no stored API key. id-token and actions write 90-93. --skip-duplicate :125-128, gated through needs: :88. consume-then-delete :129-145. expect_release_assets left default |
| pypi | N/A | N/A | N/A | no Python package and no pypi target in the publisher |
| python | N/A | N/A | N/A | only the carried hook helper hub_fetch_run.py is tracked (AUDIT.md section 2 excludes it) |
| dotnet-publish | N/A | N/A | N/A | enable_dotnet_publish false (publish-release.yml:79) |
| hugo | N/A | N/A | N/A | no Hugo config |
| docker | N/A | N/A | N/A | no Dockerfile |
| branch-model | pass | pass | operational | config check: develop and main rulesets active and matching. main..develop tree diff empty (the branch comparison) |
| carried-scope | pass | pass | operational | mechanical audit clean (the mechanical run), no hub-only path seen in the tracked tree |
| repo-setup | pass | pass | operational | the config check: secrets ok in both stores. Only FAIL is the known blocked label |
| runtime-secrets | N/A | N/A | N/A | no .secrets/ directory or secret file named |
| file-naming | pass | pass | operational | only scripts: hub_fetch_run.py (snake_case) and .husky/pre-commit (extensionless hook) |
| verbatim-tree | pass | pass | operational | the repository gate reports carried-trees 0 issues. .github/skills differs from hub develop only, clean against hub main per the audit |
| linter-parity | pass | pass | operational | single root .markdownlint-cli2.jsonc, cspell.json, .editorconfig. CI reaches them through validate-task.yml (test-pull-request.yml:56-66). .husky/pre-commit:70-101 runs husky formatters, the prose gate with --skip-generated --diff-commit and the eol check through hub_fetch_run.py |
| recurring-violations | pass | pass | operational | .editorconfig:19-21 LF default, cspell en-US. whole-tree prose count (69) is the known backlog |
| readme-structure | miss | pass | operational | sections, order, Releases sentence (README.md:19, matches bot-push), 3rd Party list and License are in shape. Letter miss: inline link [Release History](./HISTORY.md) at README.md:32, where the spec requires reference-style links |
| workflow (WORKFLOW.md 5A/5B) | miss | miss | not-operational | D1.1 and D4.1: the packed `README.md` is in neither filter (test-pull-request.yml:48-54, publish-release.yml:15-20). See 5A and 5B |
| codegen | N/A | N/A | N/A | not a declared type |

**5A.** D1: changes filter with inclusion list, unconditional validate, smoke true, expression-named aggregator under always() (test-pull-request.yml:25-54,56-66,74-91,98-114). D2/D3: publish-plan and validate-release in the hub (ptr727/ProjectTemplate@aae843c:.github/workflows/publish-plan-task.yml, build-release-task.yml:142-176). version.json names main as the only public ref. D4: publisher gates on plan and validate (publish-release.yml:35-80). release-create, supersede step and latest decision in ptr727/ProjectTemplate@aae843c:.github/workflows/build-release-task.yml:525-640. D5: hub uploads retention-days 1 and deletes release-asset by pattern. The repo publisher deletes nuget-build after download (best-effort, by id). D6: branch passed as input, branch-named artifacts. D7: ref-scoped non-cancelling publisher group with run_id suffix for non-publishing pushes. id-token granted only on publish-nuget. D8: merge-bot caller under pull_request_target. Dependabot dual-target. D9: third-party and hub refs SHA-pinned with tag comments (gate sha-pin ok). D1.1 and D4.1 fail, per the maintainer's decision of 2026-12-23: the package packs `README.md` (`Utilities/Utilities.csproj:25,49`), and neither filter lists it. `WORKFLOW.md` D1.1 states the decision: a file a target ships is an input of that target.

**5B.** S1 PR on Utilities/**: validate and smoke run, nothing uploaded, aggregator success. MISMATCH on a README-only pull request, where the smoke build is skipped and S1 expects it to run. S2 docs no target ships and S3 workflow-only: smoke skipped, success. S4 PR to main: smoke, validate-release exits early. S5 bot push outside paths (publish-release.yml:15-20): no run. S6 bot push on a listed path: plan publishes, stable release then NuGet push. Human push: nothing. S7 dispatch main stable, develop prerelease. S8 other ref: plan fails. S9 re-run at a released version: create skipped unless dispatch, push deduped, build artifact still deleted. S10 classification mismatch: validate-release fails. S14 hub supersede step. S15 hub default leaf consumes both frameworks (dotnet-versions 11.0 and 10.0). S11-S13, S16 N/A.

## Defects (most severe first)

1. D1.1, D4.1 and S1: the shipped `README.md` is in neither path filter, per the maintainer's decision of 2026-12-23. Input: a change to `README.md` alone. Expected: a pull request smoke-builds the package, and a bot push to `main` publishes it. Observed: `.github/workflows/test-pull-request.yml:48-54` marks no target, and `.github/workflows/publish-release.yml:15-20` starts no run.

## Drift Findings

- csharp (letter): ManagePackageVersionsCentrally in Directory.Build.props:12.
- readme-structure (letter): inline link at README.md:32.

## Pending Adoption

None.

## Proposed Registry / Spec Updates

None. The registry version.floor-agent note describes shipped moves and is accurate as an acknowledgement.
