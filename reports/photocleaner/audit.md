# Audit: PhotoCleaner

- **Audited branch:** main (`99c5cdc`)
- **Run stamp:** `audit run 2026-12-25T14:44:34Z | hub 0808156f | main 9efb478b`
- **Types:** csharp, dotnet-publish, docker (from registry), release workflow model
- **Verdict:** not operational
- **Date:** 2026-12-25

Re-audit after the fleet resync to hub release 2.0.1940. The measuring hub checkout is `develop` at `0808156f`. Canonicals are read from `main` at `9efb478b`. The dimensions were judged by hand from a clone of the audited branch. A hub file a caller pins was read at `438acec4`, the release commit. This report was later corrected against the same audited commit, per ptr727/ProjectTemplate#5272 and the review of ptr727/ProjectTemplate#5284.

The mechanical run:

```text
audit run 2026-12-25T14:44:34Z | hub 0808156f | main 9efb478b

== PhotoCleaner (csharp, dotnet-publish, docker; release) @ main@99c5cdc ==
  DRIFT  intent: GOVERNANCE.md last changed 2026-12-24T20:42:15Z on main, and the intent canonical GOVERNANCE.md changed later at 2026-12-24T13:51:12-08:00 (309485c) - the copy possibly trails the hub, verify intent per AUDIT.md section 7
  DRIFT  tree: .github/skills/python-codestyle/SKILL.md matches a past hub revision, not the current canonical
  DRIFT  tree: .github/skills/python-codestyle/references/code-style.md matches a past hub revision, not the current canonical
  DRIFT  readme: the `External` group is not sorted by reference name (spec/readme-structure.md)
  LETTER readme: 3rd Party Tools describes MKVToolNix as 'MKV remuxer and tag editor.' where the fleet describes it as 'Matroska container toolset.' - a shared tool carries one description (spec/third-party-tools.json)
  LETTER markdown: README.md:39: Table of Contents is stale, run toc_lint.py --fix

1 repo(s) audited; 2 defect/letter/error finding(s).
```

- The two `python-codestyle` tree lines are the hub's own change after release 2.0.1940, not a failed resync. ptr727/ProjectTemplate#5275 tracks the resync they owe.
- The mechanical `intent` line on `GOVERNANCE.md` names hub commit `309485c4`. That commit adds one sentence to "Repository Onboarding and Conformance", a hub-only section no repository carries. There is nothing to adopt, so it is not graded as drift, and the registry now records that.
- `repo-config/configure.sh check` (release) reports one mismatch, the `blocked` label description, which is owed fleet-wide per ptr727/ProjectTemplate#5198. Every other checked setting matches.
- The host gate passed over 10 declared tools, 0 of them layered from the repository's own `host-tools.json`.
- Dependabot: github-actions present. The repository is public, so the self-hosted runner check is N/A.
- The whole-tree prose gate reports 63 violations across 10 files. The fleet rule fixes each as its file is next edited, so the count is not a finding.

## Develop Drift

`develop` vs `main`: ahead 0, behind 236. The two trees are identical, so this is not a drift finding.

## Dimensions

Judged at `main@99c5cdc`.

| Dimension | Letter | Intent | Verdict | Evidence (file:line) |
| --- | --- | --- | --- | --- |
| csharp | pass | pass | operational | .editorconfig:51 [*.cs] block equals the hub block. Directory.Build.props:3-8 net11.0, latest-all, All, TreatWarningsAsErrors. Directory.Packages.props:3. global.json:3,8. CodeCoverage 18.12.0 (Directory.Packages.props:11), coverage via validate-task.yml (test-pull-request.yml:52-59) with .github/actions/pre-test/action.yml, which installs the real media tools |
| nuget | N/A | N/A | N/A | enable_nuget false (publish-release.yml:85) |
| pypi | N/A | N/A | N/A | no Python package and no pypi target in the publisher |
| python | N/A | N/A | N/A | only the carried hook helper hub_fetch_run.py is tracked (AUDIT.md section 2 excludes it) |
| dotnet-publish | pass | pass | operational | ptr727/ProjectTemplate@438acec4:.github/actions/dotnet-publish-default/action.yml:67-69 smoke set linux-x64 and win-x64 is a strict subset of seven. :91,:109-115 zip and `release-asset-<branch>-dotnet-publish` only when not smoke. Wired at publish-release.yml:84,88 |
| hugo | N/A | N/A | N/A | no Hugo config |
| docker | pass | pass | operational | ptr727/ProjectTemplate@438acec4:.github/workflows/build-docker-task.yml:297-300 registry `buildcache-<branch>`, no type=gha. build-release-task.yml:442-461 image builds regardless of release-create. Docker/README.md published by publish-release.yml:91-104 (hub task gates on main). Docker/Dockerfile:8,34 SDK and runtime 11.0 match global.json |
| branch-model | pass | pass | operational | config check: rulesets match. main..develop tree diff empty |
| carried-scope | pass | pass | operational | the mechanical run reports no hub-only path |
| repo-setup | pass | pass | operational | the config check: Docker Hub, Codecov and codegen secrets ok in both stores |
| runtime-secrets | pass | pass | operational | .secrets/README.md:7 catalogs immich_api_key (no extension), .secrets/immich_api_key.example tracked, .gitignore:23-25 ignores real files |
| file-naming | pass | pass | operational | only scripts: hub_fetch_run.py (snake_case) and .husky/pre-commit (extensionless hook) |
| verbatim-tree | miss | pass | operational | the only two differing files match the resynced release, and the hub changed them after it. See Drift Findings |
| linter-parity | pass | pass | operational | single root .markdownlint-cli2.jsonc, cspell.json, .editorconfig. CI reaches them through validate-task.yml (test-pull-request.yml:52-59). .husky/pre-commit:70-101 runs husky formatters, the prose gate with --skip-generated --diff-commit and the eol check through hub_fetch_run.py |
| recurring-violations | pass | pass | operational | .editorconfig:19-21, cspell en-US. whole-tree prose count (63) is backlog |
| readme-structure | miss | pass | operational | Letter miss: Releases sub-section has no sentence saying when a release ships (README.md:18-23. ReleaseTrigger scheduled, publish-release.yml:19-22) and no other README line says it. 3rd Party Tools (README.md:1165-1197) omits uv, which the hook runs (.husky/pre-commit:99), and Microsoft.Testing.Platform (global.json:8), both listed by sibling repos. The mechanical run adds the stale Table of Contents (:39), the MKVToolNix description (:1188) and the unsorted `External` group (:1254-1255) |
| workflow (WORKFLOW.md 5A/5B) | miss | miss | not-operational | D1.1, under Defects. See 5A and 5B |
| codegen | N/A | N/A | N/A | not a declared type |

**5A.** D1.1: fail, one filter entry covers two targets, under Defects. D1: filter (test-pull-request.yml:35-50), unconditional validate (:52-59), smoke true with dockerhub false (:64-86), expression-named aggregator under always() (:91-107). D1.6: the token is mapped (:58-59) and the statuses are informational (.codecov.yml:9,12). D1.9: the caller declares no line, so one leg runs the line global.json selects. D2/D3: hub plan and validate-release. D2.4: the readme caller passes `repositories` alone (publish-release.yml:104), and the hub task fails a conflicting mix (`ptr727/ProjectTemplate@438acec4:.github/workflows/publish-docker-readme-task.yml:74-81`). version.json names main as public. D4: weekly schedule plus dispatch, no push trigger (publish-release.yml:18-22), publish gated on plan and validate (:62-67). D5/D6: hub tasks, release-asset by pattern, branch passed as input (:79). D7: ref-scoped non-cancelling group (:26-28), actions write only where cleanup needs it. D8: merge-bot caller with delete-branch. Dependabot lists nuget and github-actions for main and develop. D9: SHA pins pass the sha-pin gate. Docker cache is registry (D9.4).

**5B.** S1 PR on PhotoCleaner/** or the Dockerfile: validate and smoke (two runtimes, amd64 image, no push or upload), success. A pull request on the Dockerfile alone builds both targets where S1 expects one, the D1.1 defect. S2/S3: smoke skipped, success. S4 passes. S5, S6 N/A (no push trigger, publish-release.yml:18-22). S7 schedule on main: stable release with 7z, multi-arch image, Docker Hub readme. Develop dispatch: prerelease, develop tag, readme no-op. S8 other ref: plan fails. S9 unchanged version on schedule: create and asset delete skipped, image re-pushed. S10, S14 per hub tasks. S11-S13, S15, S16 N/A.

## Defects (most severe first)

- `.github/workflows/test-pull-request.yml:39-50`: one `release` filter entry covers both the Docker and the dotnet-publish target, where D1.1 asks for an entry per target. A pull request changing only `Docker/Dockerfile` therefore smoke-builds both, and D1.1 asks an unchanged target to skip. No changed target goes unbuilt, so the cost is runner time alone. ptr727/PhotoCleaner#496 tracks the fix.

## Drift Findings

- `README.md:39`: the Table of Contents omits "Video Containers" and "MKV Dates and Tags", both under "Processing Flow". `toc_lint.py --fix` adds them.
- `README.md:1188`: MKVToolNix is described as "MKV remuxer and tag editor.", where the fleet uses "Matroska container toolset."
- `README.md:1254-1255`: `mkvtoolnix-link` sits ahead of `markdownlint-link`, so the `External` group is not sorted.
- readme-structure (letter): missing release-cadence sentence, uv and Microsoft.Testing.Platform entries.
- `.github/skills/python-codestyle/SKILL.md` and its `references/code-style.md` trail the hub, which changed both after release 2.0.1940. ptr727/ProjectTemplate#5275 tracks the resync they owe.
- `.github/workflows/merge-bot-pull-request.yml:11`: the concurrency comment does not cite GOVERNANCE.md "Workflow YAML Conventions" exception (1) by number.
- `.github/workflows/publish-release.yml:26`: the concurrency comment does not cite GOVERNANCE.md "Workflow YAML Conventions" exception (2) by number.

The first three are on the repository's findings ledger, [ptr727/PhotoCleaner#412](https://github.com/ptr727/PhotoCleaner/issues/412#issuecomment-8068893791).

## Pending Adoption

None.

## Proposed Registry / Spec Updates

The registry gains a `(files.intent)` driftNote naming `GOVERNANCE.md@309485c`, which clears the advisory above. The publish-shape, files.intent, version.floor-agent and dependabot exclude-patterns notes match what was observed.
