# Audit: PhotoCleaner

- **Audited branch:** main (`0a8d0ba`)
- **Run stamp:** `audit run 2026-12-24T04:17:13Z | hub 1753ab2d | main 274ca2fd`
- **Types:** csharp, dotnet-publish, docker (from registry), release workflow model
- **Verdict:** operational
- **Date:** 2026-12-23

Re-audit after the fleet resync to hub release 2.0.1930. The measuring hub checkout is `develop` at `1753ab2d`. That commit holds the registry corrections and the review gate fix. Canonicals are read from `main` at `274ca2fd`. The dimensions were judged by hand from a clone of the audited branch. This report was later corrected against the same audited commit, per ptr727/ProjectTemplate#5250.

The mechanical run:

```text
audit run 2026-12-24T04:17:13Z | hub 1753ab2d | main 274ca2fd

== PhotoCleaner (csharp, dotnet-publish, docker; release) @ main@0a8d0ba ==
  clean (deterministic checks only; no project-type check in spec/project-types.json runs here, and the cross-cutting ones are covered only in part - AUDIT.md section 4)

1 repo(s) audited; 0 defect/letter/error finding(s).
```

- `repo-config/configure.sh check` (release) reports one mismatch, the `blocked` label description, which is owed fleet-wide per ptr727/ProjectTemplate#5198. Every other checked setting matches.
- The host gate passed over 10 declared tools, 0 of them layered from the repository's own `host-tools.json`.
- Dependabot: github-actions present. The repository is public, so the self-hosted runner check is N/A.
- The whole-tree prose gate reports 63 violations across 10 files. The fleet rule fixes each as its file is next edited, so the count is not a finding.

## Develop Drift

`develop` vs `main`: ahead 0, behind 230. The two trees are identical, so this is not a drift finding.

## Dimensions

Judged at `main@0a8d0ba`.

| Dimension | Letter | Intent | Verdict | Evidence (file:line) |
| --- | --- | --- | --- | --- |
| csharp | pass | pass | operational | .editorconfig:51 [*.cs] block equals the hub block. Directory.Build.props:3-8 net11.0, latest-all, All, TreatWarningsAsErrors. Directory.Packages.props:3. global.json:3,8. CodeCoverage 18.12.0 (Directory.Packages.props:11), coverage via validate-task.yml (test-pull-request.yml:52-59) with .github/actions/pre-test/action.yml |
| nuget | N/A | N/A | N/A | enable_nuget false (publish-release.yml:85) |
| pypi | N/A | N/A | N/A | no Python package and no pypi target in the publisher |
| python | N/A | N/A | N/A | only the carried hook helper hub_fetch_run.py is tracked (AUDIT.md section 2 excludes it) |
| dotnet-publish | pass | pass | operational | ptr727/ProjectTemplate@aae843c:.github/actions/dotnet-publish-default/action.yml:67-69 smoke set linux-x64 and win-x64 is a strict subset of seven. :91,:109-115 zip and `release-asset-<branch>-dotnet-publish` only when not smoke. Wired at publish-release.yml:84,88 |
| hugo | N/A | N/A | N/A | no Hugo config |
| docker | pass | pass | operational | ptr727/ProjectTemplate@aae843c:.github/workflows/build-docker-task.yml:297-300 registry `buildcache-<branch>`, no type=gha. build-release-task.yml:442-461 image builds regardless of release-create. Docker/README.md published by publish-release.yml:91-104 (hub task gates on main). Docker/Dockerfile:8,34 SDK and runtime 11.0 match global.json |
| branch-model | pass | pass | operational | config check: rulesets match. main..develop tree diff empty |
| carried-scope | pass | pass | operational | mechanical audit clean (the mechanical run), no hub-only path seen in the tracked tree |
| repo-setup | pass | pass | operational | the config check: Docker Hub, Codecov and codegen secrets ok in both stores |
| runtime-secrets | pass | pass | operational | .secrets/README.md:7 catalogs immich_api_key (no extension), .secrets/immich_api_key.example tracked, .gitignore:23-25 ignores real files |
| file-naming | pass | pass | operational | only scripts: hub_fetch_run.py (snake_case) and .husky/pre-commit (extensionless hook) |
| verbatim-tree | pass | pass | operational | the repository gate reports carried-trees 0 issues. .github/skills differs from hub develop only, clean against hub main per the audit |
| linter-parity | pass | pass | operational | single root .markdownlint-cli2.jsonc, cspell.json, .editorconfig. CI reaches them through validate-task.yml (test-pull-request.yml:52-59). .husky/pre-commit:70-101 runs husky formatters, the prose gate with --skip-generated --diff-commit and the eol check through hub_fetch_run.py |
| recurring-violations | pass | pass | operational | .editorconfig:19-21, cspell en-US. whole-tree prose count (63) is backlog |
| readme-structure | miss | pass | operational | Letter miss: Releases sub-section has no sentence saying when a release ships (README.md:18-23. ReleaseTrigger scheduled, publish-release.yml:19-22) and no other README line says it. 3rd Party Tools (README.md:1067-1094) omits uv, which the hook runs (.husky/pre-commit:99), and Microsoft.Testing.Platform (global.json:8), both listed by sibling repos. |
| workflow (WORKFLOW.md 5A/5B) | miss | pass | operational | see 5A and 5B |
| codegen | N/A | N/A | N/A | not a declared type |

**5A.** D1: filter (test-pull-request.yml:35-50), unconditional validate (:52-59), smoke true with dockerhub false (:64-86), expression-named aggregator under always() (:91-107). D2/D3: hub plan and validate-release. version.json names main as public. D4: weekly schedule plus dispatch, no push trigger (publish-release.yml:18-22), publish gated on plan and validate (:62-67). D5/D6: hub tasks, release-asset by pattern, branch passed as input (:79). D7: ref-scoped non-cancelling group (:26-28), actions write only where cleanup needs it. D8: merge-bot caller with delete-branch. Dependabot lists nuget and github-actions for main and develop. D9: SHA pins pass the sha-pin gate. Docker cache is registry (D9.4).

**5B.** S1 PR on PhotoCleaner/** or the Dockerfile: validate and smoke (two runtimes, amd64 image, no push or upload), success. S2/S3: smoke skipped, success. S4 passes. S5, S6 N/A (no push trigger). S7 schedule on main: stable release with 7z, multi-arch image, Docker Hub readme. Develop dispatch: prerelease, develop tag, readme no-op. S8 other ref: plan fails. S9 unchanged version on schedule: create and asset delete skipped, image re-pushed. S10, S14 per hub tasks. S11-S13, S15, S16 N/A.

## Defects (most severe first)

None.

## Drift Findings

- readme-structure (letter): missing release-cadence sentence, uv and Microsoft.Testing.Platform entries.
- `.github/workflows/merge-bot-pull-request.yml:11`: the concurrency comment does not cite GOVERNANCE.md "Workflow YAML Conventions" exception (1) by number.
- `.github/workflows/publish-release.yml:26`: the concurrency comment does not cite GOVERNANCE.md "Workflow YAML Conventions" exception (2) by number.

## Pending Adoption

None.

## Proposed Registry / Spec Updates

None. The publish-shape, files.intent, version.floor-agent and dependabot exclude-patterns notes match what was observed.
