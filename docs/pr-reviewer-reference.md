# Pull Request Reviewer Reference <!-- omit from toc -->

This document is the operational reference for how each pull request reviewer in this fleet behaves. It records which repositories each covers, how each is triggered, what its output looks like, and which committed file shapes it. It answers what a reviewer will actually do here, separately from [`pr-reviewer-evaluation.md`][pr-reviewer-evaluation]. That file measures whether a candidate is worth keeping, and changes as that measurement changes.

The split is deliberate. A reader mid-review needs the behavior and needs it to be stable. The evaluation is a living argument and moves for reasons that have nothing to do with the behavior.

Much of what follows is external product state that the fleet observes rather than sets, so it goes stale without warning. An observation disagreeing with this file is not always that, though. A skipped review also comes from a rate limit, or from a repository's own committed configuration, both described below. Rule those out first, and where neither explains it, the product moved and this file is what gets corrected.

## Table of Contents <!-- omit from toc -->

- [Coverage](#coverage)
- [Interaction and Operations](#interaction-and-operations)
  - [GitHub Copilot](#github-copilot)
  - [CodeRabbit](#coderabbit)
  - [Qodo](#qodo)
  - [Generated Mirrors](#generated-mirrors)
  - [Review Configuration](#review-configuration)
- [Plan and Repository Scope](#plan-and-repository-scope)

## Coverage

As of November 2026 Qodo runs on its open-source tier alone. CodeRabbit runs on its open-source tier for public repositories and on the Free plan for private ones. On a private repository the Free plan gives CodeRabbit summaries and walkthroughs only, with no line findings, per [CodeRabbit's plan documentation][coderabbit-plans]. A private pull request on which CodeRabbit runs therefore carries a CodeRabbit comment and no CodeRabbit review object. A review loop never waits on a CodeRabbit finding there. Some private pull requests instead carry a "Review limit reached" comment naming the plan's review rate limit. No Qodo comment or review appears on private pull requests, and Qodo's paid app is uninstalled. Copilot's own review budget, a self-configured premium request cap, runs out under concurrent pull requests. CodeRabbit's open-source tier auto-reviews only a repository with at least ten stars, so on `ProjectTemplate`, which holds fewer, it reviews only on an explicit trigger. Qodo's open-source program auto-reviews only a public repository past a 200-star threshold, so in this fleet it auto-reviews `PlexCleaner` alone. The Claude GitHub App is installed on the account. It is not configured as a reviewer, since the `local-strict-review` Skill already runs a review pass before every push toward a pull request.

The consequence a review loop actually needs: **a private repository gets no Qodo review and no CodeRabbit line findings**. Copilot is the only reviewer that can produce a finding there. Setting CodeRabbit's trigger to `off` stays acceptable for a private repository where its summary is unwanted, since the summary is all CodeRabbit gives there. **A public repository below CodeRabbit's star gate still has a CodeRabbit review for the asking**. **A repository below Qodo's star gate gets no automatic Qodo review**, so its absence there is not waited on. `pr-review-conduct` "Which Reviewers a Repository Actually Has" states the rule an agent applies. That rule needs none of the facts above, since the skill is carried into repositories that hold no copy of this file.

## Interaction and Operations

### GitHub Copilot

The repository already has first-class status, wait, comment, reply, resolution, coverage, and output-shape handling in `scripts/pr_review.py`.

A review is requested by that script rather than by hand. `wait` requests one on the current head where nothing it reads already settles the round and nothing is outstanding. An accepted request that is never picked up is therefore a state it cannot clear for itself. Where the review policy hands the head to a local pass, `wait` requests none unless a partial round or a truncated history is on record. By default that is a head into a branch other than the default. It requests none at all where the policy waits on no Copilot round. An attested local pass covers that head instead. Clearing the request set is what leaves the next `wait` nothing to defer to. A `wait` ending `REQUEST_NOT_RECORDED`, exit 40, is a different state and takes none of this recovery. The request returned success and left neither a pending reviewer nor a review-request event. That is how an exhausted Copilot allowance has shown itself. So clearing and requesting again does not clear this state, and it goes to the maintainer. Nothing in the commands below is the script. So none of its scope refusals reaches them, and the owner in the target is checked by whoever runs them:

```sh
PR_NODE=$(gh pr view "<N>" --repo "<owner>/<repo>" --json id --jq '.id')
[ -n "$PR_NODE" ] || { echo "no pull request id was read, so nothing is written" >&2; exit 1; }
humans=$(gh pr view "<N>" --repo "<owner>/<repo>" --json reviewRequests --jq '.reviewRequests | length')
[ -n "$humans" ] || { echo "the pending set was not read, so nothing is written" >&2; exit 1; }
[ "$humans" = 0 ] || { echo "a human or team reviewer is requested, so this stall is the maintainer's" >&2; exit 1; }
gh api graphql -f query='
mutation($pr: ID!) {
  requestReviews(input: { pullRequestId: $pr, botIds: [], union: false }) { pullRequest { id } }
}' -F pr="$PR_NODE"
```

`union: false` replaces the whole request set rather than adding to it, and nothing here restores a request it drops, which is what the count guards. The count is a snapshot rather than a lock, since GitHub offers this mutation no precondition to hold the set still. So a request arriving between the read and the write is replaced out of it. What the guard bounds is therefore the ordinary case rather than that race. The race is left standing because the alternative is the maintainer's manual click on every stall. That click is what this recovery exists to retire. That read omits a Bot reviewer. So it answers whether a human or a team is requested, and never whether the reviewer bot is. The digest's own `requested` field answers that instead. The next `wait` then requests afresh. Where no review in the repository carries the reviewer's node id to request with, it polls and says so on its own auto-request line. A stall still pending after that wait is the maintainer's too, rather than a second clear. This was measured on a live pull request in another repository in this fleet on 2026-09-21, and reported on [issue #1741][stall-issue]. There a request sat unpicked for roughly eight minutes across two plain re-requests. A clear followed by a request drew a round within a minute, twice. The pull request UI offers the same recovery by removing and re-adding the reviewer, and no agent seat can reach it.

### CodeRabbit

The review body provides an actionable summary and links each finding to an inline thread. This makes manual triage straightforward.

Automatic review skips a pull request whose base is not the repository default unless `.coderabbit.yaml` lists the base under [`reviews.auto_review.base_branches`][coderabbit-auto-review]. The hub's file does so for `develop`. The default branch is always included, and each entry is a regex. On the open-source tier, automatic review also needs the repository to hold at least ten stars, which `ProjectTemplate` does not. So a review here is triggered by commenting `@coderabbitai review`. Until then CodeRabbit's summary comment says so in place of a review, while its status check reports success.

Its collapsed analysis is verbose and can dominate API output. Its status context reports success while actionable comments remain, so finding state is read from review threads rather than from that check.

A clean pass can leave no pull request review object. After an explicit `@coderabbitai review`, CodeRabbit can rewrite its summary and post "Review finished". It then leaves no review and no inline thread, as on ProjectTemplate pull request 4116, whose summary reads "No actionable comments were generated in the recent review". "Review finished" alone does not prove a clean pass, since it also appears on passes that had findings. Read the summary line, and match the commit range its review details print (`between <sha> and <sha>`) against the current head. A later push leaves the line stale. A count of review objects shows no CodeRabbit round for a clean pass. `scripts/pr_review.py` `wait` reads the summary as well. The summary counts there only where it carries that line and prints at least one range, every range it prints ending at the same commit. It must also carry no rate-limit notice, since that notice prints the range it would read. Where that commit is the head, `wait` does not ask again. A `rounds: once` or `maxRounds` cap counts the pass as a round after later pushes too, until CodeRabbit's next pass rewrites the summary. The digest's `other_reviewed` field reads the summary the same way, and names CodeRabbit only where that commit is the head. Where neither a review on the head nor any summary is in view, and older comments sit behind the window, `other_unknown` names CodeRabbit instead. It does so only where the review policy covers CodeRabbit on the base, since the summary may then be the comment the window cut off. By default CodeRabbit reads `.coderabbit.yaml` from the pull request's head for a same-repository pull request whose author is trusted, and from the base commit otherwise. A fork pull request always reads the base commit. A repository's configuration-source setting can instead select the default branch or a named branch, so read the run's own configuration rather than assuming one source. Its [configuration guide][coderabbit-yaml] describes the head case as "the configuration present in the feature branch under review". `pr_review.py` reads the agent policy from the base branch, so the two can disagree.

On the open-source tier it is also rate limited. A rate-limited pull request receives a notice naming when a review can next run, in place of the review. The notice has the same shape as the star-gate skip notice while behaving oppositely. Re-triggering returns the notice again rather than a review.

Incremental follow-up needed an explicit command on [pull request #892][pr-892]. Completion is reported by updating the command reply rather than by creating a new formal review.

### Qodo

It posts as `qodo-free-for-open-source-projects`, its open-source app's identity and the login `scripts/pr_review.py` tracks.

The findings are individually anchored and usually concise after HTML presentation is removed.

After a corrective push it updates the existing review comment and its resolved state rather than creating another review. So a reader comparing review creation events alone sees no second round.

The formal review body was empty. All useful state lived in inline comments, so a body-only reader would report no findings.

### Generated Mirrors

`.github/skills/` and `.claude-plugin/fleet-skills/` are the trees `scripts/build_dist.py` generates from `.agents/skills/`, and CI holds them current. So a finding in either belongs at its source, and a review of every copy is one finding three times. Two committed files tell CodeRabbit and Qodo to skip them. A fleet repository carries `.github/skills/` byte for byte, so the `.coderabbit.yaml` and `.pr_agent.toml` that `repo-config/configure.sh` renders there skip it too. They skip every other tree `spec/files.json` carries verbatim as well. Copilot's exclusion is a repository setting this account does not have, so `.github/copilot-instructions.md` asks instead.

- **CodeRabbit** reads [`reviews.path_filters`][coderabbit-config] from `.coderabbit.yaml` at the repository root, where a pattern prefixed with `!` excludes.
- **Qodo** reads [its configuration][qodo-config] from `.pr_agent.toml` at the root of the default branch, so the file binds only once it is promoted to `main`. Its [`[ignore]` glob list][qodo-ignore] names the paths to skip.
- **GitHub Copilot** honors [content exclusion][copilot-exclusion], a repository setting under Copilot rather than a file in the tree. Its paths are `fnmatch` patterns, anchored to the repository root by a leading slash and matched anywhere without one. Availability and enforcement vary by plan and by surface, so confirm the setting on this repository rather than assuming it. Note that it was unavailable here when last checked. In its place, `.github/copilot-instructions.md` "Reviewing Carried Fleet Content" asks Copilot to post no comment on either tree. GitHub's [code review customization tutorial][copilot-customize] documents instruction compliance as non-deterministic. So an instruction may be overlooked where a setting cannot.

### Review Configuration

Each reviewer's behavior is shaped by a committed file rather than accepted as given. Each setting below carries the finding or the cost that earned it.

- **CodeRabbit** is configured in `.coderabbit.yaml`, whose [settings reference][coderabbit-config] names each option. Its automatic review is off, since this repository's review policy has `wait` ask CodeRabbit explicitly instead. The file still lists `develop` as a base, the setting that governs where a repository left on automatic review is reviewed. No pause follows five reviewed commits, since a fleet pull request routinely passes five pushes and the pause reads as a reviewer that stopped. A path instruction for Markdown asks for false, stale, unverifiable, or unfollowable claims only. That is because CI lints style and the local review pass reads canonical prose whole. Sequence diagrams, suggested labels and reviewers, and the in-progress fortune are off. The markdownlint, actionlint, shellcheck, and ruff tools are off, since CI runs the same four and fails the pull request on them.
- **Qodo** is configured in `.pr_agent.toml`, whose [configuration reference][qodo-config] names each option. An issues guideline asks for a reproduction with any claimed crash. That guideline came after a claimed `IsADirectoryError` on this repository's build was disproven by running it. A compliance guideline asks for the rule's own sentence and routes a rule against unchanged text to the summary. Informational findings go to the [summary][qodo-verbosity] rather than a thread, since a thread blocks the merge until resolved. Images are off so a finding's title is plain text a matcher can see. Qodo's [review standards][qodo-rules] import from `AGENTS.md`, `CLAUDE.md`, `copilot-instructions.md`, and `SKILL.md` files when changes merge. Each is scoped to its folder at any depth. Only new rules are added, so an edited or deleted rule is changed in its portal instead. This repository sits below Qodo's star gate and gets no automatic Qodo review.
- **Which reviewer runs, and when**, is the repository's review policy, the `review` section of `.github/agent-policy.json`, or the hub default `spec/agent-policy.default.json` where it states none. `scripts/README.md` "`pr_review.py`" describes how `wait` applies it. A bot's own automatic trigger is a setting the policy does not read. `repo-config/configure.sh apply --checkout` derives it from the policy rendered from the registry. That covers Copilot's ruleset rule, CodeRabbit, and Qodo. A repository's `.coderabbit.yaml` replaces CodeRabbit's central and UI settings rather than merging with them, unless it sets `inheritance: true`. So the rendered file sets `auto_pause_after_reviewed_commits` to `0` itself, or CodeRabbit's default pause after five reviewed commits applies. `auto` says only that the bot may start on its own. `explicit` assumes it does not, so turn the bot's own trigger off before moving it to `explicit`. Otherwise it reviews twice. For Copilot, `wait` also notes any request already pending when it starts. That includes one an earlier `wait` sent, so the note points at a trigger left on only where no session sent the request.
- **Central settings**: the account-wide `coderabbit` and `pr-agent-settings` repositories turn automatic review off, and only while every fleet repository carries its own file. [Repository Configuration "Central Bot Settings"][repo-config-central] describes the gate.
- **GitHub Copilot**: the carried `.github/copilot-instructions.md`, which bootstraps the `fleet-code-review` Skill, is the lever this repository uses. GitHub also documents path-scoped `.github/instructions/*.instructions.md` files, unused here.

## Plan and Repository Scope

The paid trials are over. Qodo runs on its no-cost open-source tier, and CodeRabbit on its open-source tier for public repositories and the Free plan for private ones. Qodo's paid app is uninstalled rather than suspended, so its `qodo-code-review` identity posts nothing, its billing notice included. Qodo use is therefore limited to public repositories unless the maintainer approves a later plan change.

[CodeRabbit's current plan documentation][coderabbit-plans] provides an open-source tier for public repositories with rate limits, and a Free plan that gives summaries and walkthroughs only. Product plans are external state, so confirm the terms again before relying on them.

Qodo's use on a private repository needs a separate review of its approved plan, data terms, and GitHub App permissions.

<!-- Docs -->

[pr-reviewer-evaluation]: ./pr-reviewer-evaluation.md

<!-- GitHub -->

[pr-892]: https://github.com/ptr727/ProjectTemplate/pull/892
[stall-issue]: https://github.com/ptr727/ProjectTemplate/issues/1741

<!-- Repo -->

[repo-config-central]: repo-config.md#central-bot-settings

<!-- External -->

[coderabbit-auto-review]: https://docs.coderabbit.ai/configuration/auto-review
[coderabbit-config]: https://docs.coderabbit.ai/reference/configuration
[coderabbit-plans]: https://docs.coderabbit.ai/management/plans
[coderabbit-yaml]: https://docs.coderabbit.ai/getting-started/yaml-configuration
[copilot-customize]: https://docs.github.com/en/copilot/tutorials/customize-code-review
[copilot-exclusion]: https://docs.github.com/en/copilot/how-tos/configure-content-exclusion/exclude-content-from-copilot
[qodo-config]: https://docs.qodo.ai/install-and-configure/configuration-overview/configuration-file
[qodo-ignore]: https://docs.pr-agent.ai/usage-guide/additional_configurations/
[qodo-rules]: https://docs.qodo.ai/governance/rule-enforcement/building-review-standards
[qodo-verbosity]: https://docs.qodo.ai/code-review/review-verbosity
