# Audit: AudioCleaner

- **Audited branch:** main (`3ac7416`)
- **Run stamp:** `audit run 2027-01-01T00:04:44Z | hub 7454f11d`
- **Types:** csharp, dotnet-publish (from registry), release workflow model. The second type is wrong, per Proposed Registry / Spec Updates
- **Verdict:** conformant
- **Date:** 2026-12-31

This is the repository's first report. Its standup landed in ptr727/AudioCleaner#39 and reached `main` in ptr727/AudioCleaner#25. A hub file a caller pins was read at `7454f11d`, the 2.0.2048 release commit.

`main` moved from `ced24a0` to `3ac7416` during the audit, through three dependency updates. They change the .NET tool manifest under `.config/` and `Directory.Packages.props` alone. Those two files were read at `3ac7416`, and every other file at `ced24a0`, where it is the same.

The mechanical run:

```text
audit run 2027-01-01T00:04:44Z | hub 7454f11d

== AudioCleaner (csharp, dotnet-publish; release) @ main@3ac7416 ==
  DRIFT  registry: driftNote says 'owed' but the audit is clean - verify and reconcile: "It carries no publish-release.yml yet, owed per ptr727/AudioCleaner#27..."

1 repo(s) audited; 0 defect/letter/error finding(s).
Findings are a point-in-time snapshot: re-run this audit before acting on them, and quote the
run stamp above in any issue derived from it (AUDIT.md section 8).
```

- `repo-config/configure.sh check` (release), run on 2026-12-31, reports that the configuration matches. It asks for a manual check of the description, which matches the README tagline (README.md:3).
- The hub repo gate, run on 2026-12-31 on the `ced24a0` tree, reports 0 issues on every check. It resolved the five hub pins.
- The whole-tree prose gate, run on 2026-12-31 on the `ced24a0` tree, reports 12 violations. Two are comments opening in lower case, under Drift Findings. Ten are non-Latin letters in test data, under Proposed Registry / Spec Updates.
- Dependabot: github-actions present. The nuget and github-actions ecosystems each target `main` and `develop` (.github/dependabot.yml:14-60). The repository is private, so the self-hosted runner check applies. The update run read back used the `ubuntu-latest` label and succeeded.

## Develop Drift

`develop` vs `main`: ahead 3, behind 15. The two trees are identical, so this is not a drift finding.

## Dimensions

Judged at `main@3ac7416`.

| Dimension | Letter | Intent | Verdict | Evidence (file:line) |
| --- | --- | --- | --- | --- |
| csharp | miss | pass | conformant | .editorconfig equals the hub file. Directory.Build.props:3-14 holds the zero-warnings set, `IsAotCompatible`, XML documentation and the source settings. Directory.Packages.props:3,6-19 states each version once, and no project file holds one. global.json:2-9 has 10.0.100, latestFeature, no prerelease, and the Microsoft Testing Platform runner. AudioCleaner/AudioCleaner.csproj:9-12 conditions reference verification on `PublishAot`. Tests: xunit.v3, AwesomeAssertions and CodeCoverage 18.12.0, with no coverlet. AudioCleanerTests/.editorconfig:7,10 scopes two rules to the test project, each with its reason. CI ran 139 tests and uploaded coverage. Letter misses are under Drift Findings |
| nuget | N/A | N/A | N/A | No NuGet package, Directory.Build.props:14 and .github/workflows/publish-release.yml:68-71 |
| pypi | N/A | N/A | N/A | No PyPI publish, .github/workflows/publish-release.yml:68-71 |
| python | N/A | N/A | N/A | No Python project. hub_fetch_run.py is the carried hub helper, byte for byte |
| dotnet-publish | N/A | N/A | N/A | No release builds a program, .github/workflows/publish-release.yml:68-72. The registry type is wrong, and the pending edit removes it |
| source-only | pass | pass | conformant | Judged because the pending registry edit declares it. .github/workflows/publish-release.yml:67-72 sets `github: true`, every `enable_*` input false, and no release assets. version.json:3-6 is kept, and the hub release task computes the tag from it |
| hugo | N/A | N/A | N/A | No site |
| docker | N/A | N/A | N/A | No Dockerfile or image target |
| branch-model | pass | pass | conformant | The config check reports both rulesets matching. Aggregator name .github/workflows/test-pull-request.yml:29. The two trees are identical |
| carried-scope | pass | pass | conformant | The mechanical run reports no hub-only path. The "Disproved Claims" section of .github/copilot-instructions.md holds the rules and none of the hub's entries |
| repo-setup | pass | pass | conformant | The config check: settings, labels, agent policy, and the secrets in both stores all match. Dependabot dual-targets each ecosystem: .github/dependabot.yml:14-60 |
| runtime-secrets | N/A | N/A | N/A | The tracked tree holds no secrets directory, env file or Compose file |
| file-naming | pass | pass | conformant | hub_fetch_run.py is the one script with an extension, in snake_case. The other script is the Git hook, whose name Git sets |
| verbatim-tree | pass | pass | conformant | The mechanical run reports no tree difference, and the carried-trees gate reports 0 issues |
| linter-parity | pass | pass | conformant | .husky/pre-commit:67-101 is the catalog hook without its Python block, and .husky/task-runner.json runs CSharpier and the style check. .vscode/tasks.json:5-64,163-297 holds the clean-compile and lint tasks. One root config per linter |
| recurring-violations | miss | pass | conformant | cspell.json:3 en-US. .editorconfig and .gitattributes both equal the hub's LF default, and the eol gates pass. The mechanical run reports no template reference. Letter miss recurring.comments, under Drift Findings |
| readme-structure | pass | pass | conformant | The mechanical run reports no section, shield, link or contents finding. Tagline README.md:3 matches HISTORY.md:3. The release sentence README.md:20 matches the dispatch-only model. 3rd Party Tools README.md:131-161 is alphabetical under its fixed lead-in, and License README.md:163-167 is last |
| workflow (WORKFLOW.md 5A/5B) | pass | pass | conformant | Every applicable 5A item and 5B scenario passes by reading. See 5A and 5B, and 5C for what has not run |

**5A.** A short name below, such as test-pull-request.yml, is a file under `.github/workflows/`. "Hub" names `ptr727/ProjectTemplate@7454f11d:.github/workflows/`.

- D1.1, D1.3 and D1.4: N/A, no build target, so there is no smoke build and no path filter. D1.2: `validate` runs on every pull request with no condition (test-pull-request.yml:16-23), and the publisher gates on the same task (publish-release.yml:44-59).
- D1.5: the aggregator runs under `always()` and needs the one other job (test-pull-request.yml:28-40). It takes the ruleset name only on a pull request (:29).
- D1.6: the .NET tests run with coverage and fail without a report (hub validate-task.yml:1188-1202). The upload is best-effort (:1205-1209). The token is mapped at test-pull-request.yml:19-20, and both statuses are informational (.codecov.yml:6-13).
- D1.7 and D1.8: N/A, no NuGet or PyPI target. D1.9: one .NET line, which the hub task takes from global.json:3.
- D2.1: the ref check and the plan run first, and the later jobs gate on them (publish-release.yml:21-59). D2.2 and D2.5: hub build-release-task.yml:142-175. D2.3: hub publish-plan-task.yml:67-73. D2.4: N/A, no conflicting inputs.
- D3.1: one branch per run, at `github.sha` (publish-release.yml:65-66). D3.2 and D3.3: version.json:3-6 sets the floor and names `main` as public. D3.4 and D3.5: N/A, no package registry and no upstream wrapper.
- D4.1: a dispatch only, with no push or schedule trigger (publish-release.yml:7-8). D4.2 and D4.3: hub build-release-task.yml:614-627, with no release assets expected (publish-release.yml:72). D4.4: the same hub file at :506-528.
- D4.5: the same file at :445 and :470. D4.6: N/A, no deploy destination. D4.7: the same file at :530-570, with `actions: write` granted at publish-release.yml:61-63.
- D5.1 to D5.3 and D5.5: the hub asset delete (hub build-release-task.yml:634-655) is skipped on this caller, since it expects no assets. D5.4: this repository uploads no artifact of its own. D5.6: N/A, no deploy destination.
- D6.1: the download is by pattern (hub build-release-task.yml:496-502). D6.2 and D6.3: no transfer artifact exists to name. D6.4: N/A, no build target to enable.
- D7.1: a ref-scoped group that never cancels (publish-release.yml:14-16). No per-run suffix is owed, since there is no push or schedule trigger. D7.2: permissions deny by default (publish-release.yml:11, test-pull-request.yml:12, merge-bot-pull-request.yml:15).
- D7.3: no workflow reads `github.event.inputs`, and the plan output is compared to `'true'` (publish-release.yml:47). D7.4: the hub release job guards its optional needs with `!failure() && !cancelled()` (hub build-release-task.yml:470).
- D8.1: merge-bot-pull-request.yml:5-27, keyed on the pull request number (:10-12). D8.2: .github/dependabot.yml:14-60, with no codegen. D8.3: N/A, no upstream tracker. D8.4: hub publish-plan-task.yml:85-91, a path this publisher never triggers.
- D9.1: every hub task is SHA-pinned with its tag, and the tag resolves to the pin. No workflow calls an outside action. D9.2: names carry their suffixes. D9.3: each multi-line bash block opens with `set -Eeuo pipefail`. D9.4: N/A, no image. D9.5: the eol gate passes.

**5B.**

- S1 and S4: N/A, no build target for a pull request to change or smoke build.
- S2 (docs only) and S3 (workflows only): validation runs as on any pull request, and the aggregator passes on its success.
- S5, S6 and S9: N/A, no push or schedule trigger.
- S7: a `main` dispatch cuts a stable release and a `develop` dispatch cuts a prerelease. Each holds the tag, the source zip, LICENSE and README, with no built file.
- S8 (dispatch from another ref): the ref check fails, and every later job is skipped.
- S10 (branch and version disagree): the hub's validate-release job fails, and no release is created.
- S14 (workflow files moved during a publish that creates a new tag): the hub task dispatches the publisher again and cancels this run. It fails instead where a person's push moved the branch.
- S11, S12, S13, S15, S16 and S17: N/A, no upstream tracker, deploy workflow, package job or main-only job.

**5C.** Read-only. No release and no tag exists, so the publisher has never run, and D2 to D5 above rest on reading alone. The maintainer decided on 2026-12-31 that no release is made yet. ptr727/AudioCleaner#27 stays open for the first dispatch. On ptr727/AudioCleaner#48 and ptr727/AudioCleaner#51, two of the updates in the audited commit, lint, the unit tests and the required check passed. The pull request workflow has no push trigger, so nothing ran on `3ac7416` itself. No writing probe was run.

Not checked: a local build, a native publish, and a run of the program. CI does not run `dotnet publish` (AudioCleaner/AudioCleaner.csproj:8). So the native program is untested with the updated packages. The host gate was not run either.

## Defects (most severe first)

None.

## Drift Findings

ptr727/AudioCleaner#28 tracks the interrupt rule, and ptr727/ProjectTemplate#5543 the `IL3058` one. The others are on the findings ledger, ptr727/AudioCleaner#46.

- csharp: five `IDE0290` suppressions carry no `Justification`. They are at `AudioCleaner/CreateConversationsTask.cs:20`, `AudioCleaner/CreateSubtitlesTask.cs:7`, `AudioCleaner/NormalizeAudioTask.cs:5`, `AudioCleaner/ProcessConversationTask.cs:7` and `AudioCleaner/TranscribeAudioTask.cs:5`. The rule asks for one (.github/skills/dotnet-codestyle/SKILL.md:282-283). It also requires a primary constructor wherever `IDE0290` matches (.github/skills/dotnet-codestyle/references/conventions.md:16-18). Using one removes all five.
- csharp: `AudioCleaner/AudioCleaner.csproj:11` turns `IL3058` off through `NoWarn`. The suppression order allows a project-file `NoWarn` only for `CS1591`, or for a higher framework in a multi-targeted project (.github/skills/dotnet-codestyle/SKILL.md:293-302). The reason stands beside it (:7-8), and it covers this one warning alone. See Proposed Registry / Spec Updates.
- csharp: several types not designed for inheritance are not sealed, against .github/skills/dotnet-codestyle/SKILL.md:394. They are at `AudioCleaner/AssemblyAI.cs:8`, `AudioCleaner/CommandLine.cs:6,8`, `AudioCleaner/CreateConversationsTask.cs:5,7,14`, `AudioCleaner/Extensions.cs:30`, `AudioCleaner/NormalizeAudioTask.cs:3` and `AudioCleaner/ProcessConversationTask.cs:5`. More are at `AudioCleaner/ProcessState.cs:3`, `AudioCleaner/Program.cs:8`, and the two JSON contexts at `AudioCleaner/AssemblyAI.cs:282` and `AudioCleaner/Whisper.cs:73`.
- csharp: members are out of the SA1201 order by kind (.github/skills/dotnet-codestyle/SKILL.md:262-263). Fields follow methods at `AudioCleaner/CommandLine.cs:88-98` and `AudioCleaner/ProcessTask.cs:49`. Nested types come first at `AudioCleaner/CommandLine.cs:8`, `AudioCleaner/CreateConversationsTask.cs:7,14` and `AudioCleaner/JsonToSrtConverter.cs:5`.
- csharp: the .NET interrupt and unhandled-exception rules are not adopted (.github/skills/dotnet-codestyle/SKILL.md:414-460). They bind an app when it is next edited, and ptr727/AudioCleaner#40 edited this one. Part of the rule needs .NET 11. ptr727/AudioCleaner#28 tracks the full list of gaps and that move. No `csharp` check in the hub's `spec/project-types.json` covers this rule, so it does not set the row's verdict.
- recurring.comments: many comments restate the code below them, such as `AudioCleaner/Program.cs:19,41,49,59` and `AudioCleaner/CreateConversationsTask.cs:28,38,51,66`. A leftover question stands at `AudioCleaner/ProcessState.cs:56`. The comment rule asks only for what the code does not show (.github/skills/comment-and-doc-style/SKILL.md:144-148). It also tells an agent to leave a person's comments as written, so a cleanup is the maintainer's call.
- recurring.comments: a comment opens in lower case at `AudioCleaner/FileNameParser.cs:70` and `AudioCleaner/Whisper.cs:44`. The whole-tree prose gate reports both. CI reads only a pull request's diff, so it passes.

Observations, not findings:

- Open bugs that predate the standup are tracked at ptr727/AudioCleaner#41 to ptr727/AudioCleaner#45. None is a conformance check.
- `AudioCleaner/FfMpeg.cs:104` writes a quoted path to a list file with no escape for an apostrophe. A test with a made-up name showed ffmpeg cutting such a path short. ptr727/AudioCleaner#56 tracks it.
- ptr727/AudioCleaner#49 and ptr727/AudioCleaner#53 update CSharpier to 1.4.3, and both fail lint. The new version formats several files differently, so each needs a reformat before it can merge.
- The time and text helper tests reach private methods through reflection (`AudioCleanerTests/JsonToSrtConverterTests.cs:409-490`). CODESTYLE.md:225 records that they predate the repository's own rule.

## Pending Adoption

None.

## Proposed Registry / Spec Updates

- The branch that carries this report edits the registry entry, and that edit clears every registry finding here. It replaces `dotnet-publish` with `source-only`, and it declares the GitHub release target and the description. It also removes both stale notes, the one the mechanical run reports among them. version.json and publish-release.yml both exist now.
- The .NET suppression order has no place for a warning about a referenced package, such as `IL3058`. The hub requires reference verification on a native publish. It also treats warnings as errors, and its own text says that any unmarked package then fails the build (.agents/skills/dotnet-codestyle/references/project-config.md:15-23). The rule should name the allowed suppression, which #5543 tracks.
- The prose gate has no exemption for non-Latin letters a developer typed as test data. The character rule keeps them (.agents/skills/comment-and-doc-style/SKILL.md:334). The ten hits are at `AudioCleanerTests/ProcessTaskTests.cs:106` and `AudioCleanerTests/RegexPatternTests.cs:22,53`. #5544 tracks it.
