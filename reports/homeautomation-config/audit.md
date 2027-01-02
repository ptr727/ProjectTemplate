# Audit: HomeAutomation-Config

- **Audited branch:** main (`37c0a3a`)
- **Run stamp:** `audit run 2027-01-01T01:34:59Z | hub 7454f11d`
- **Types:** source-only, python, host-secrets (from registry), release workflow model
- **Verdict:** not conformant
- **Date:** 2027-01-01

Re-audit after the fleet resync to hub release 2.0.2048, measuring `main` at `37c0a3a`. A hub file a caller pins was read at `7454f11d`, the 2.0.2048 release commit. The type checker defects of the previous report are fixed, per the python row.

The mechanical run:

```text
audit run 2027-01-01T01:34:59Z | hub 7454f11d

== HomeAutomation-Config (source-only, python, host-secrets; release) @ main@37c0a3a ==
  clean (deterministic checks only; no project-type check in spec/project-types.json runs here, and the cross-cutting ones are covered only in part - AUDIT.md section 4)

1 repo(s) audited; 0 defect/letter/error finding(s).
Findings are a point-in-time snapshot: re-run this audit before acting on them, and quote the
run stamp above in any issue derived from it (AUDIT.md section 8).
```

- `repo-config/configure.sh check` (release), run on 2026-12-31, reports that the configuration matches. It asks for a manual check of the description, which matches the README tagline (README.md:3).
- The hub repo gate, run on 2026-12-31 on the audited tree, reports 0 issues on every check. It resolved the hub pins. The tags of the two third-party action pins were read back by hand, and each resolves to its pin.
- The whole-tree prose gate, run on 2026-12-31, reports 3528 violations across 182 files, of which 3190 are sentence length. The fleet rule fixes each as its file is next edited.
- Dependabot: github-actions, uv and pip present. Each targets `main` and `develop` (.github/dependabot.yml:10-94). The repository is private, and the newest uv update job ran on a GitHub-hosted runner.

## Develop Drift

`develop` vs `main`: ahead 1, behind 457, read at `c90ea737`. The tree of `main` is identical to the promoted `develop` head `817c8aca`. So `main` carries no content `develop` lacks, and this is not a drift finding. The one commit ahead was not promoted at that read, and ptr727/HomeAutomation-Config#2608 has since put it on `main`.

## Dimensions

Judged at `main@37c0a3a`.

| Dimension | Letter | Intent | Verdict | Evidence (file:line) |
| --- | --- | --- | --- | --- |
| csharp | N/A | N/A | N/A | No C# project |
| nuget | N/A | N/A | N/A | No NuGet package, enable_nuget false (.github/workflows/publish-release.yml:74) |
| pypi | N/A | N/A | N/A | No PyPI publish, enable_pypi false (.github/workflows/publish-release.yml:75) |
| python | miss | pass | conformant | The 14 declared directories match in the registry, .github/workflows/test-pull-request.yml:29-43 and publish-release.yml:39-53. Every Python file sits under one, apart from the exempt hook helper. Ruff, strict checking, tests and coverage hold in each, per Python Evidence below. Letter misses: version settings, ignores with no reason, unannotated values and unnamed encodings, under Drift Findings |
| dotnet-publish | N/A | N/A | N/A | No .NET publish |
| hugo | N/A | N/A | N/A | No site |
| docker | N/A | N/A | N/A | No image is published, enable_docker and dockerhub false (.github/workflows/publish-release.yml:72-73) |
| branch-model | pass | pass | conformant | The config check reports both rulesets matching. Aggregator name .github/workflows/test-pull-request.yml:51 |
| carried-scope | pass | pass | conformant | The mechanical run reports no hub-only path. Three path collisions are settled as accepted in the hub's `spec/divergences.json`. .github/copilot-instructions.md:34-45 holds this repository's own "Disproved Claims" entries |
| repo-setup | pass | pass | conformant | The config check: settings, labels, and the Codecov and codegen secrets in both stores all match. Dependabot dual-targets each ecosystem: .github/dependabot.yml:10-94 |
| runtime-secrets | pass | pass | conformant | `.secrets/` tracks only 74 `.example` templates and its README, and that README names every template. .gitignore:356-358 un-ignores only those. The mechanical run reports no name break |
| file-naming | pass | pass | conformant | The mechanical run reports no script name break. The Compose network and volume names are under Drift Findings |
| verbatim-tree | pass | pass | conformant | The mechanical run reports no tree difference, and the carried-trees gate reports 0 issues |
| linter-parity | pass | pass | conformant | One root config per linter: .markdownlint-cli2.jsonc, cspell.json and .editorconfig. CI reaches them through the hub validator. .pre-commit-config.yaml:13-277 runs ruff and the type checker of each Python directory. The prose and eol calls match the hub snippet: .pre-commit-config.yaml:280,285 |
| recurring-violations | miss | pass | conformant | cspell.json:3 en-US. .editorconfig:21,48-49 and .gitattributes:5,8-9 both default to LF with the Windows exceptions, and the eol gate passes. No carried file holds a coordination reference, per the mechanical run. Letter misses: prose, character set and spelling, under Drift Findings |
| readme-structure | miss | pass | conformant | The mechanical run reports no section, shield, link or contents finding. Release sentence README.md:18 matches the dispatch-only model. Letter miss: tools absent from `3rd Party Tools`, under Drift Findings |
| workflow (WORKFLOW.md 5A/5B) | pass | pass | conformant | Every applicable 5A item and 5B scenario passes. See 5A and 5B |
| source-only | pass | pass | conformant | The publisher sets `github: true`, every `enable_*` input false and `expect_release_assets: false` (.github/workflows/publish-release.yml:70-77). version.json is retained, and the hub task runs NBGV |
| host-secrets | miss | miss | not-conformant | `scripts/paths.sh:16-26` sources the carried library. Its `read_secret_value` and `load_env_file` check a file with `require_secret` before the read (scripts/paths.sh:136,378). A pattern search of the shell scripts found one read that skips the library, under Defects. PowerShell scripts were not checked |

**Python Evidence.**

- Profiles: CloudInit, USBDev, Notify and `Docker/stacks/immich/rotation` are uv projects, each with a tracked `uv.lock`. `Docker/stacks/search/api` is the pip form. The other nine are lint-only.
- CloudInit and USBDev run pyright in strict mode over `src` and `tests`, and a stale ignore fails (CloudInit/pyproject.toml:29-32, USBDev/pyproject.toml:33-36). The other 12 set mypy `strict = true` and list their tests, such as VPS/pyproject.toml:19-30.
- Every mypy config names its platform. USBDev names none on purpose, which the registry's `(python.typecheck-platform)` note records, and its hooks check Linux and Windows (.pre-commit-config.yaml:44-55).
- The three extensionless Python scripts under `VPS` are named in both its ruff and mypy config (VPS/pyproject.toml:8-12,20-26).
- The import exemptions are per named module, for libraries that ship no types (Docker/stacks/immich/rotation/pyproject.toml:26-29, Docker/stacks/search/api/pyproject.toml:19-23).
- CI runs the checker and the tests in the hub validator (`ptr727/ProjectTemplate@7454f11d:.github/workflows/validate-task.yml:597-675,998-1096`). Each pytest directory declares pytest-cov and a coverage source, such as Notify/pyproject.toml:15,33.
- VPS and Notify target Python 3.12 under a 3.13 root line. `CODESTYLE.md:21` allows that for code a host's system interpreter runs, with a comment that names the line. Both carry one (VPS/pyproject.toml:2, Notify/pyproject.toml:5).

**5A.** A short name below, such as test-pull-request.yml, is a file under `.github/workflows/`.

- D1.1, D1.3 and D1.4: N/A, no build target and so no paths filter or smoke build.
- D1.2: `validate` runs on every pull request with no condition and no branch filter (test-pull-request.yml:8-10,22-24). The aggregator requires its success (:53,59-62), and the publisher gates on it too (publish-release.yml:62).
- D1.5: the aggregator runs under `always()` and needs the one other job (test-pull-request.yml:50-62). It takes the ruleset name only on a pull request (:51).
- D1.6: each suite runs under coverage and fails without a report (`ptr727/ProjectTemplate@7454f11d:.github/workflows/validate-task.yml:1044-1081`). The upload is best-effort (:1088-1096). The token is mapped on both paths (test-pull-request.yml:45, publish-release.yml:55), and both statuses are informational (.codecov.yml:2-9).
- D1.7 and D1.8: N/A, no NuGet or PyPI target. D1.9: no caller passes `python-versions`, so the one leg runs on the root `.python-version:1`.
- D2.1: the plan runs first, and validate and publish gate on it (publish-release.yml:32-33,61-62). D2.2 and D2.5: `ptr727/ProjectTemplate@7454f11d:.github/workflows/build-release-task.yml:142-175`. D2.3: `ptr727/ProjectTemplate@7454f11d:.github/workflows/publish-plan-task.yml:67-73`. D2.4: N/A, no workflow with paired inputs is called.
- D3.1: one branch per run (publish-release.yml:68-69). D3.2 and D3.3: version.json:3-6 sets the floor and names `main` as public. D3.4: N/A, no package registry. D3.5: N/A, no upstream wrapper.
- D4.1: dispatch only, with no push trigger (publish-release.yml:5-6). D4.2 and D4.3: `ptr727/ProjectTemplate@7454f11d:.github/workflows/build-release-task.yml:614-627`. D4.4: the same file at :506-528 and :615. D4.5: the same file at :470. D4.6: N/A, no deploy destination. D4.7: the same file at :530-570, with `actions: write` granted at publish-release.yml:66.
- D5.1 to D5.3 and D5.5: the hub release task holds the `release-asset-*` delete (`ptr727/ProjectTemplate@7454f11d:.github/workflows/build-release-task.yml:634-655`). It is gated on `expect_release_assets` (:635), so it is skipped on this caller. It is best-effort (:639) and matches the branch-scoped prefix alone (:647). D5.4: this repository owns no upload, and the hub task's own one sets `retention-days: 1` (:440). D5.6: N/A, no deploy destination.
- D6.1: the download is by `pattern:` with `merge-multiple:` (`ptr727/ProjectTemplate@7454f11d:.github/workflows/build-release-task.yml:496-502`). D6.2 and D6.3: the task reads `inputs.branch` and names its artifact with it (:437,500). D6.4: the publisher disables every target and expects no asset (publish-release.yml:72-77).
- D7.1: a ref-scoped group that never cancels (publish-release.yml:9-11). D7.2: permissions deny by default (publish-release.yml:14, test-pull-request.yml:17), and each calling job grants what its callee needs. D7.3: no workflow reads `github.event.inputs`, and the plan output is compared to `'true'` (publish-release.yml:33,62). D7.4: test-pull-request.yml:54, and the hub release job guards optional needs with `!failure() && !cancelled()`.
- D8.1: merge-bot-pull-request.yml:5-24, keyed on the pull request number. D8.2: .github/dependabot.yml:10-94, with no codegen. D8.3: N/A, no upstream tracker. D8.4: `ptr727/ProjectTemplate@7454f11d:.github/workflows/publish-plan-task.yml:85-91`, a path this publisher never triggers.
- D9.1: every action and hub task is SHA-pinned with its tag. D9.2: names carry their suffixes, and the ruleset-bound name is at test-pull-request.yml:51. D9.3: each multi-line bash block opens with `set -Eeuo pipefail`, such as .github/actions/validate/action.yml:28,41,50,68, and no `if:` spans lines. D9.4: N/A, no image build. D9.5: the eol gate passes.

test-homelab-runner.yml is the repository's own diagnostic. It is dispatch only, read-only and limited to the owner (:3-4,14-15,25), so it touches no guarantee above but D9.

**5B.**

- S2 (docs only) and S3 (workflows only): validate runs and the aggregator passes. No smoke build exists.
- S1 and S4: N/A, no build target. S5, S6 and S9: N/A, no push or schedule trigger (publish-release.yml:5-6).
- S7 (dispatch): the plan runs, then validate, then the release job. No image or package job runs, since every `enable_*` input is false. From main the version is `2.0.Z` with prerelease false, and from develop `2.0.Z-g<sha>` with prerelease true. Each release holds the source archive, `LICENSE` and `README.md`. No transfer artifact exists to clean up.
- S8 (dispatch from another ref): the plan job fails, and nothing else runs.
- S10 (branch and version disagree): the validate-release job fails, and the release is skipped.
- S14 (workflow files moved during a publish that creates a new tag): the pinned hub task dispatches the publisher and cancels this run. It fails instead where any update was not a push or merge by `ptr727-codegen[bot]` or `dependabot[bot]`.
- S11, S12, S13, S15, S16 and S17: N/A, no upstream tracker, no deploy workflow, no NuGet or PyPI job, and no main-only job.

**5C.** Read-only. No publish ran from `37c0a3a` itself. The newest one is a main dispatch at `3a39a93d`, two pull requests after the audited commit and on the same 2.0.2048 pins. It cut stable release 2.0.1132, which targets that full commit, holds the Latest flag, and has `LICENSE` and `README.md` attached. The run left no artifact. On ptr727/HomeAutomation-Config#2605, which promoted the audited tree, validate and the required check passed on the 2.0.2048 pins. No writing probe was run.

## Defects (most severe first)

1. hostsecrets.library.reader: `host-install/prepare/layers/proxmox.sh:246-265,294-297` reads two settings from the host's env file under `~/.secrets/` with a parser of its own. That file also holds credentials, so the rule counts it as one, and it says a single inline read counts (`GOVERNANCE.md` "Repo-Scoped Secrets"). The script tests only that the file is readable. So a file the shared check would refuse is read with no warning. It never sources the file, and neither value is a credential. Tracked at ptr727/HomeAutomation-Config#2609.

## Drift Findings

- Compose names: none of the 11 stacks under `Docker/stacks/` gives its own network an explicit `name:`, such as `Docker/stacks/search/compose.yml:7`. The volumes of the three Immich stacks have none either, such as `Docker/stacks/immich/compose.yml:11-13`. Compose files under `VPS/` also have unnamed volumes, and one network name there uses an underscore. `CODESTYLE.md:88,96` asks for a hyphenated, explicit name on each. Tracked at ptr727/HomeAutomation-Config#2392.
- python.version.consistent: the CloudInit and USBDev projects set ruff `target-version` and pyright `pythonVersion` (`CloudInit/pyproject.toml:24,35`, `USBDev/pyproject.toml:28,37`). A project with a `[project]` table leaves both unset (.github/skills/python-codestyle/SKILL.md:115-118). The values agree with the root line today.
- python: 15 of the 17 lines carrying a `# type: ignore` or `# pyright: ignore` name the rule but give no reason on the line. An example is `PhotoCleaner/tests/test_photo_regression.py:336`. Five `# noqa` lines have none either, such as `PhotoCleaner/tests/test_regression_corpus.py:45`. The rule asks for both (.github/skills/python-codestyle/references/code-style.md:11-12,102-104). All but `CloudInit/src/cloudinit/cli.py:19` are in tests, and that one has its reason on the line above.
- python: a parsed JSON value is assigned with no annotation in about 40 places, 12 or so of them outside the tests. Examples are `Cloudflare/cloudflare_zones.py:1027`, `Notify/render_report.py:32`, `scripts/photo_set.py:68` and `Trackers/trackers.py:119`. Values from the untyped libraries do the same at `Docker/stacks/immich/rotation/immich_rotation.py:107` and `Docker/stacks/search/api/search_api.py:511`. The rule asks for one (.github/skills/python-codestyle/references/code-style.md:61-64,114), and no checker reports it.
- python: about 44 text-mode `subprocess` calls name no encoding, 8 of them outside the tests. Examples are `CloudInit/src/cloudinit/common.py:56`, `scripts/fleet_attention.py:276` and `scripts/host_secret.py:50`. The rule asks for one (.github/skills/python-codestyle/references/code-style.md:154-156), and no checker reports it.
- readme-structure: `3rd Party Tools` (`README.md:1592-1634`) omits tools the tree uses. NumPy, ONNX Runtime, Pillow and scikit-learn are direct dependencies (`Docker/stacks/immich/rotation/pyproject.toml:9`), and so is tnefparse (`Docker/stacks/search/api/requirements.txt:2`). CI runs Pester (`.github/actions/validate/action.yml:20-21`). Scripts run rsync (`scripts/appdata-migrate.sh:386`) and one log report tool.
- recurring.charset: older documents hold characters outside ASCII or a spaced hyphen as a dash. The prose gate lists 50 characters, in files such as `.secrets/README.md`, `Docker/README.md`, `Duplicacy/README.md` and `Docker/stacks/immich/immich-heic-decode-failures.md`. The dashes are at `README.md:89-91`.
- recurring.spelling: British spellings stand in comments and docstrings, which the prose gate did not report. They are at `USBDev/src/usbdev/nrf52.py:3,73`, `host-install/prepare/layers/common.sh:111` and line 1 of one template under `.secrets/`.
- recurring.comments: some comments narrate at length, such as the 12 lines above one helper at `scripts/paths.sh:34-45`. This and the rest of the whole-tree prose backlog are fixed as each file is next edited.

The Python and README findings above are on that repository's findings ledger, ptr727/HomeAutomation-Config#2295.

Observation, not a finding: the prose gate's two home-path hits, at `README.md:1773-1774`, are false. Each is part of a vendor's public web address.

## Pending Adoption

None.

## Proposed Registry / Spec Updates

- Registry: none. The types, publish target, secrets, release trigger and Python directories match the tree. The platform note still describes USBDev, and the 3.12 note still describes Notify.
- Spec: the `python.version.consistent` check in `spec/project-types.json` states no exception for code a host's system interpreter runs. `CODESTYLE.md` "Toolchain Versions" allows one. VPS and Notify follow the second and miss the first as written, so the check's text should name the exception. Filed as ptr727/ProjectTemplate#5546.
