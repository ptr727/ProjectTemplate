# ProjectTemplate <!-- omit from toc -->

Agent enablement for a fleet of repositories: autonomy and repeatable quality inside guardrails.

## Build and Distribution <!-- omit from toc -->

- **Source Code**: [GitHub][github-link] for source, issues, and CI/CD pipelines.
- **Versioned Releases**: [GitHub Releases][releases-link] for version-tagged source archives.

### Build Status <!-- omit from toc -->

[![Releases Build][releases-build-shield]][actions-link]\
[![Last Commit][last-commit-shield]][commits-link]\
[![Coverage][coverage-shield]][coverage-link]

### Releases <!-- omit from toc -->

Releases ship on demand, when the maintainer dispatches one.

[![GitHub Release][github-release-shield]][releases-link]\
[![GitHub Pre-Release][github-pre-release-shield]][releases-link]

### Release Notes <!-- omit from toc -->

**Version**: 2.0

**Summary**:

- Agent enablement for the fleet: shared rules, a machine-readable spec, a fleet registry, per-repo audit reports, and an audit-agent instruction set. These let an agent work autonomously inside guardrails that prove the result. Ships no application code.

See [Release History][history] for the full history.

## Getting Started <!-- omit from toc -->

This repo has two kinds of reader, a human and an AI coding agent, and they enter at different doors. **An agent starts at [AGENTS.md][agents]**. It maps a task to the document that governs it and is written to be read one section at a time. **A human starts here**, and the table below is the fork. Find the row that describes why you opened this page, and read the one it points at rather than the whole file.

| You are | Your question | Start at |
| --- | --- | --- |
| Browsing GitHub | What is this, and why does it exist? | [What This Repo Is][what-this-repo-is] and [What It Achieves][what-it-achieves] |
| Setting up a machine where an agent runs | How do I deploy the host guardrails? | [`docs/host-setup.md`][host-setup] |
| Adopting the rules in a repository | How do I stand a repo up? | [`STANDUP.md`][standup], then [`AUDIT.md`][audit] |
| Keeping a repository in line | It is stood up already. How do I bring it up to the current rules? | [`RESYNC.md`][resync] |
| Blocked by a rule | How do I diverge from one, or grant a write the guard denies? | [Diverging From a Rule][diverging-from-a-rule] |
| Reporting a defect or proposing a rule | Where does that go, and what does it need? | [Questions or Issues][questions-or-issues] |
| An AI coding agent | Which document governs the task in front of me? | [`AGENTS.md`][agents] |

Nothing here is installed as a dependency. The rules are read, and the baseline is carried into a repository as files it then owns. The one thing that is genuinely installed is the host guardrail kit, which lands in your home directory rather than in any repository.

## Table of Contents <!-- omit from toc -->

- [What This Repo Is](#what-this-repo-is)
- [What It Achieves](#what-it-achieves)
- [How This Repo Operates](#how-this-repo-operates)
- [Using This Repo](#using-this-repo)
  - [Deploy the Host Guardrails](#deploy-the-host-guardrails)
  - [Install the Fleet Skills](#install-the-fleet-skills)
  - [Carry the Rules into a Repository](#carry-the-rules-into-a-repository)
  - [Adopting Outside This Fleet](#adopting-outside-this-fleet)
- [Diverging From a Rule](#diverging-from-a-rule)
  - [A Repository Diverging From a Carried Unit](#a-repository-diverging-from-a-carried-unit)
  - [A Write the Host Guard Denies](#a-write-the-host-guard-denies)
- [Rules](#rules)
  - [Always](#always)
  - [Never](#never)
  - [If a C# Project](#if-a-c-project)
  - [If a Python Project](#if-a-python-project)
  - [If Both C# and Python](#if-both-c-and-python)
  - [If Publishing a Package (NuGet or PyPI)](#if-publishing-a-package-nuget-or-pypi)
  - [If a Docker Image](#if-a-docker-image)
  - [For a README or Human-Facing Doc](#for-a-readme-or-human-facing-doc)
  - [For Workflows](#for-workflows)
- [Questions or Issues](#questions-or-issues)
- [Development Environment Setup](#development-environment-setup)
- [3rd Party Tools](#3rd-party-tools)
- [License](#license)

## What This Repo Is

**The purpose is agent enablement.** An AI coding agent is fast and inconsistent, so a fleet built by one drifts a different way in every repository. For the same reason, the drift stays invisible until something breaks where it matters. What this repo makes repeatable is the outcome: an agent stands a repository up, changes it, and releases it on its own. Every time, it lands in the same known-good shape. The guardrails are what make granting that autonomy sound rather than reckless.

**Guardrails here enable rather than restrain.** A rule earns its place by removing a decision an agent would otherwise make differently every time. A rule can instead earn it by making a failure loud that would otherwise pass green. Write safety bounds what an agent can reach outside the project in front of it. The review loop closes before anything merges. The audit proves the result instead of accepting the agent's report of it. Autonomy extends exactly as far as the verification reaches.

**Nothing here is finished.** Every rule traces to a specific failure, nearly all of them observed in this fleet rather than imagined. A procedure that lets a new failure through is corrected as part of the work that found it. The ground truth improves by being used.

This repo is the single home for those rules and for a machine-readable spec they are checked against. It is likewise the single home for a registry of the projects and an audit-agent instruction set. It ships no application code. Each project owns its own implementation. Each project is **audited** against the ground truth here, to the letter (exact file, section, or config) or to intent (an equivalent outcome).

- **[AGENTS.md][agents]** - the agent entry point: context and delegation rules, plus the map from a task to the section that governs it.
- **[GOVERNANCE.md][governance]** - cross-cutting rules for AI coding agents. They cover git, branching, release model, doc style, the recurring-violation rules (comments, ASCII charset, US spelling, line endings), PR review etiquette, and workflow YAML conventions.
- **[CODESTYLE.md][codestyle]** - code style for .NET and Python.
- **[WORKFLOW.md][workflow]** - the CI/CD workflow contract (behavioral guarantees D1-D9) and its audit methodology.
- **[CONTRIBUTING.md][contributing]** - the contribution policy each public repository that takes outside issues carries unchanged. This repository takes none, per [Questions or Issues][questions-or-issues].
- **[STANDUP.md][standup]** - how an agent stands a repository up and carries the baseline it is owed.
- **[AUDIT.md][audit]** - how an agent audits a repository against the spec and reports drift.
- **[RESYNC.md][resync]** - how an agent brings an already-stood-up repository back into line, in the order the remedies require.
- **[spec/][spec]** - the machine-readable ground truth. It covers project-type requirements, the file/section baseline, required/forbidden secrets, the host tool contract and its version floors, and the preferred README structure.
- **[registry/repos.json][repos]** - the fleet registry: every project, its type(s), publish mechanism, and status (cataloged, standardization backlog, archived, or excluded). `spec/audit.py` checks the registry against the owner's actual GitHub repos, not just against itself, so a repo can't go missing from it unnoticed.
- **[repo-config/][repo-config]** - hub-only branch rulesets, fleet settings, the apply script, and the GitHub setup reference (kept out of `.github/`, which is Actions-owned).
- **[host-setup/][host-setup-dir]** - the host guardrail kit, which is per machine rather than per repository.
- **[catalog/][catalog]** - reusable reference snippets (workflow tasks, config exemplars, devcontainers) the audit compares implementations against.
- **[reports/][reports]** - per-repo audit output.
- **[docs/][docs]** - the human setup and reference guides: host prerequisites, SSH signing, devcontainers, and the carry procedures.

**The words a request is phrased in are defined here.** A repository is asked to audit itself against the hub, or to close the review loop on a pull request. The phrasing carries the whole instruction, so each term below names the file that answers it. For the same reason, a request using one is a complete instruction rather than a starting point for interpretation.

- **The hub** - this repository. It is the single authority on what a fleet project is supposed to hold, and every rule naming the hub means this one.
- **The fleet** - the projects listed in [registry/repos.json][repos], each audited downward against the ground truth here rather than negotiating its own.
- **Stand a repository up** - carry the baseline a project is owed for its declared types and workflow model, per [STANDUP.md][standup]. An absent file is a baseline that never arrived rather than drift.
- **Audit a repository** - read a live project against the spec and report its drift, per [AUDIT.md][audit]. The audit never edits what it measures, so a fix is a separate change.
- **Resync a repository** - bring an already-stood-up project up to the current hub, per [RESYNC.md][resync]. It audits for the findings and then applies them in order, which includes deleting what the hub hosts rather than carries.
- **Close the review loop** - request a review at the defined moments and confirm the head commit is covered. Triage every finding, reply and resolve, and escalate when stuck. The steps are set out in [GOVERNANCE.md "PR Review Etiquette"][governance-pr-review-etiquette].
- **Carried against reached** - a project carries the content it is audited against and reaches the machinery that is identical everywhere, per [GOVERNANCE.md "Hub-Hosted Tooling"][governance-hub-hosted-tooling].

## What It Achieves

Keeping a fleet of repositories consistent has always been a tax paid in review attention. It stops scaling at the point where one person can no longer hold every repo in their head. An agent changes that arithmetic in both directions at once. It can apply a convention across every repository in an afternoon, and it can spread a mistake exactly as fast. What makes the speed worth having is a ground truth an agent can read and a gate that proves the result rather than reporting it. A boundary naming the decisions that are never the agent's to make is equally what makes the speed worth having. Each objective below is a standing capability, with the machinery that delivers it named so the claim is checkable.

- **Workflow consistency, by contract rather than by copy.** Every repo satisfies one behavioral CI/CD contract ([WORKFLOW.md][workflow], guarantees D1 to D9) instead of inheriting one YAML file it then edits. The fixed part is the orchestration seam, meaning job names, the ruleset-bound required check, and the artifact handoff. What a repo builds inside that seam is its own. A Hugo site and a NuGet package therefore satisfy the same contract without pretending to be the same pipeline.
- **Technical consistency that does not depend on anyone remembering it.** One line-ending policy, one comment shape, one character set, one US-English convention, and one config per linter shared by the editor, the CLI, and CI. A rule that holds in review therefore holds on a laptop and in the pipeline. This is because all three read the same file rather than three copies that drift apart.
- **Best practices promoted once, not re-litigated per repo.** A practice that proves itself becomes fleet law in [GOVERNANCE.md][governance] or [CODESTYLE.md][codestyle] and is carried, rather than being rediscovered and re-argued in the next repository. Every rule here traces to a specific failure that actually happened, which is why the collection is opinionated and small rather than exhaustive.
- **Feedback loops that close on the procedure, not the instance.** [AUDIT.md][audit] reads a live repo and reports drift. The per-repo reports in [reports/][reports] record it. A repo that cannot be stood up from the docs alone is a documentation defect tracked in the [conformance matrix][matrix]. When a downstream agent hits something the procedure did not cover, the fix lands in the procedure so the next repo never meets it.
- **Onboarding a new language or deployment target is a spec change.** Thirteen project types are declared today in [spec/project-types.json][project-types]. Adding one means declaring its detection, its checks, and the files it carries, then proving a context-free agent can stand it up cold. No fleet-wide rewrite, and no per-repo improvisation.
- **Re-deployment that is measured and traceable.** Versions come from git history through NBGV rather than a hand-edited number. A release is always a deliberate act and never a side effect of a merge. Staleness is detected by **content hash against the hub's own past revisions**. The audit can therefore say whether a repo is behind the canonical or has forked it. A version stamp is a claim a repo can keep while editing the content underneath, so it is never trusted for that answer.
- **Every carried unit declares how much freedom it grants.** This is the distinction that makes the whole thing tolerable to work in. It is a field on each [spec/files.json][files] entry rather than something a reader infers from the file's shape. An entry that names no level takes `presence`, the most permissive one, so silence grants freedom rather than withholding it:

  | Level | The obligation | Who owns the content |
  | --- | --- | --- |
  | `verbatim` | Byte-identical to canonical, after governed normalization | The hub. A paraphrase is a defect, not an adaptation. |
  | `interface` | Honor a named contract, checked by name and wiring | The repo owns the body entirely. |
  | `intent` | Reach the same outcome, judged by meaning | The repo owns the wording and shape. |
  | `presence` | The unit exists | The repo owns all of it. |

- **The human contributes where domain expertise is decisive, and only there.** The maintainer keeps what an agent cannot know or must not decide:

  - creating a repository
  - granting a write outside the owner boundary
  - changing a ruleset
  - approving every merge
  - every judgment about the domain a repo actually serves

  The agent takes the mechanical scale-out, which is the part that does not benefit from human attention and degrades under it. A repo's own knowledge also has a declared destination rather than an improvised one, chosen by what the content is. The destinations are `CODESTYLE.md` for conventions beyond the carried rules and `ARCHITECTURE.md` for how a code repo is built. They are also `OPERATIONS.md` for how a repo is run and `TODO.md` for its backlog. Which of those a repo carries follows from what it is, so this hub holds the two that apply to it. Domain expertise therefore lands somewhere declared instead of being diluted into a carried file that the next re-vendor overwrites.

## How This Repo Operates

ProjectTemplate follows the same model it documents. It audits its own rules against itself (it classifies as the source-only, docs, and python project types in [WORKFLOW.md][workflow]).

The doors a session enters through, and where each leads, matching the "Getting Started" table above:

```mermaid
flowchart TD
  start["new session: human via this README, or agent via AGENTS.md Fleet Bootstrap"]
  start -->|"set up a machine"| hostsetup["host-setup/: guardrails, then fleet skills"]
  start -->|"repo does not exist yet"| standup["STANDUP.md"]
  start -->|"repo exists, in or out of conformance"| resync["RESYNC.md"]
  hostsetup --> standup
  standup --> audit["AUDIT.md: verify"]
  resync --> audit
  audit -->|"blocked by a rule"| diverging["Diverging From a Rule"]
  audit -->|"gap in the rules or docs"| issues["Questions or Issues"]
```

The full entry-point map behind these doors, with the gap register and the roadmap that closes it, is [docs/fleet-map.md][fleet-map].

Within this repo, day-to-day development follows the same branching, CI, review, and release model it documents for the fleet:

- **Branching.** Persistent `main` and `develop`, each with its own ruleset. This repo uses the `release` workflow model: commit on feature branches only, and a feature branch to `develop` is squash-merged. In that model, promotion from `develop` to `main` is a merge commit, and `develop` is forward-only (no `main -> develop` back-merges). Repos on the `operational` model instead take direct signed commits to `develop`, promoted to `main` by an occasional PR. See [GOVERNANCE.md "Branching Model"][governance-branching-model], and its ["Operational Repositories"][governance-operational-repositories] for which repos those are.
- **CI lints and tests, and builds nothing.** The PR gate calls the fleet's reusable validator, `.github/workflows/validate-task.yml`. Among its jobs is the unit-test job that runs the Python suite under `tests/` with coverage uploaded to Codecov. The hub's own validate hook, `.github/actions/validate/action.yml`, adds the registry and spec checks and the self-tests outside that suite. The ruleset-bound `Check pull request workflow status job` aggregator gates the merge. The same lint configs (`.markdownlint-cli2.jsonc`, `cspell.json`) drive the editor extensions, the CLI, and CI.
- **Review loop.** Every PR enters the GitHub Copilot review loop and must reach a green review result before merging. The agent drives that loop and merges only with explicit maintainer permission. CodeRabbit and Qodo remain advisory candidates under the measured [pull request reviewer evaluation][pr-reviewer-evaluation]. The [reviewer reference][pr-reviewer-reference] records how each reviewer behaves and which repositories it covers. See [GOVERNANCE.md "PR Review Etiquette"][governance-pr-review-etiquette].
- **Release.** A `develop -> main` merge is promoted through a GitHub release (tag plus a source zip, README, and LICENSE). Versioning is NBGV-driven from [version.json][version]. See [WORKFLOW.md][workflow].

## Using This Repo

Four things are deployed from here, and they land in different places. The host guardrails install once per machine, and the fleet skills install once per user on that machine. The baseline is carried once per repository, and the audit is run whenever a repository changes materially. Do them in that order on a new machine. This is because the guardrails bound every session that follows and retrofitting them means the sessions in between ran unguarded.

### Deploy the Host Guardrails

The guardrails are **host state rather than repository content**, because they have to cover ad-hoc sessions in no project at all. Each provider's implementation stays separate:

- **Claude Code:** the installable safety kit denies a mis-targeted GitHub write under your identity. It also denies a git operation that would bypass a branch rule, or run directly against a primary checkout. [`host-setup/agent-safety/claude/README.md`][agent-safety-claude] has the details.
- **Codex:** no equivalent host hook ships yet. The carried repository rules and Codex's own sandbox and execution policies remain active. [Issue #781][issue-781-link] tracks the missing hook, and [`host-setup/agent-safety/codex/README.md`][agent-safety-codex] states the gap.
- **opencode:** no equivalent host hook ships yet. The carried repository rules and opencode's own permission model remain active. [Issue #781][issue-781-link] tracks the missing hook, and [`host-setup/agent-safety/opencode/README.md`][agent-safety-opencode] states the gap.

The requirements every agent's kit is built and audited against, agent-agnostic, are in
[`host-setup/agent-safety/README.md`][agent-safety].

#### Claude Code

```shell
host-setup/agent-safety/claude/install.sh        # Linux, WSL, macOS
```

```powershell
.\host-setup\agent-safety\claude\install.ps1     # Windows, and the .\ prefix is required
```

Restart Claude Code sessions on the machine afterward so the hook and the rendered `CLAUDE.md` load. The installer is idempotent, so re-running it is also how a machine picks up an upstream change to the guard. It owns the whole of `~/.claude/CLAUDE.md`. The first run on an existing file, or any run after a hand edit, copies that file to a timestamped `.bak` before replacing it. Host-specific text belongs in `agent-fleet/local.md` under `XDG_CONFIG_HOME` where that is an absolute path, otherwise under `~/.config`. What it installs, how to verify it, and what it deliberately does not catch are in [`host-setup/agent-safety/claude/README.md`][agent-safety-claude]. The surrounding host prerequisites are in [`docs/host-setup.md`][host-setup].

### Install the Fleet Skills

The skills are the per-topic rules packaged to surface in an agent session by trigger, instead of being re-read from the law docs each time. They install once per user per machine, from a hub checkout, and land beside the guardrails rather than in any repository:

```shell
python3 scripts/skills_install.py            # or the scripts/skills_install.sh / .ps1 wrapper
python3 scripts/skills_install.py --report   # read-only: what does each channel hold?
```

A host stood up end to end by the [`host-setup/`][host-setup-dir] bootstrap gets this step at the end of its host mode. It runs as part of the agent setup, which also installs the Claude Code safety kit and writes the host-wide rules for Codex and opencode. A fresh machine therefore finishes with the tools, the identity, and the skills copy Codex and opencode read. The Claude Code plugin registration, the kit, and the host-wide rules act only on agents already installed. So run the agent setup again after installing a coding agent, before its first session. `bootstrap.sh --agent-setup` or `bootstrap.ps1 -AgentSetup` runs that setup on its own. `--agent-status` or `-AgentStatus` reports it. [`docs/host-setup.md`][host-setup] "Fleet Skills Install" carries the details, including how the install degrades where the `claude` CLI is absent.

### Carry the Rules into a Repository

A repository that does not exist yet is stood up with [`STANDUP.md`][standup], which is ordered rather than a menu. The order is to verify commit identity and signing before the first commit, and to hand the maintainer what only they can supply. Next, classify the repo and write its [registry][repos] entry, and carry the instruction set before authoring anything of your own. Then carry the remaining baseline, the workflows, and the settings. The two steps with a closing window are first. This is because signing has to be live before the first commit, and the rules have to be loaded before the first authored file.

A repository that already exists is measured with [`AUDIT.md`][audit] instead. The audit is read-only and ends in a report under [reports/][reports], so nothing is changed by measuring. Applying what it found is a separate reviewable change per its section 10. Onboarding is complete when the repo passes, or has a hub-committed report plus a tracking issue for the residual deltas, per [GOVERNANCE.md "Repository Onboarding and Conformance"][governance-repository-onboarding-and-conformance].

A repository that is stood up already and has fallen behind is resynced with [`RESYNC.md`][resync]. That is the third entry point and the one a request to sync a repository with the hub resolves to. It runs the audit for the findings and then applies them in an order that matters. The rules come first, because they govern what comes after them. The deletions come next, because a re-vendor would otherwise refresh a file that is about to go. The re-vendors, the workflow contracts, and the repository configuration follow. [`RESYNC.md`][resync] also states what the measurement cannot see.

The mechanical helpers that go with those procedures are documented beside them. [`docs/repo-config.md`][repo-config-doc] covers branch rulesets and repository settings, and [`docs/content-import.md`][content-import] covers importing existing content into a new repo.

### Adopting Outside This Fleet

The rules, the spec, and the procedures are readable and reusable by anyone, and the guardrail kit installs on any host. What does not transfer is the registry, since [registry/repos.json][repos] lists this fleet's projects, and standing a repository up writes an entry in it. Adopting outside this fleet therefore means running your own hub, forked or copied, holding your own registry and your own reports. For the same reason it also means adapting `AGENTS.md`, `GOVERNANCE.md`, `CODESTYLE.md`, `WORKFLOW.md`, and `spec/` to what your projects actually are. There is no supported mode where an outside repository points at this hub's registry.

## Diverging From a Rule

A rule that cannot be diverged from is a rule people work around silently, which is worse than the divergence. Both kinds of exception therefore have a declared channel. The two kinds are genuinely different: one is a repository not matching a carried unit, and the other is a host guard denying a write. Neither is granted by editing the thing that blocked you.

### A Repository Diverging From a Carried Unit

**Check the unit's fidelity level first, because most apparent divergences are not divergences at all.** Each [spec/files.json][files] entry declares one of `verbatim`, `interface`, `intent`, or `presence`, defaulting to `presence`. The two permissive levels already hand the repo its content outright. A repo rewriting a `presence` or `intent` file to suit itself is exercising the freedom the level grants rather than breaking a rule. See [spec/fidelity-model.md][fidelity-model] for which unit sits where and why.

**A divergence from a `verbatim` or `interface` unit is recorded, not hidden.** The ledger is [spec/divergences.json][divergences]. Every entry names a path, a disposition, and a reason. A `dispositions` entry also names the repos it covers. An `investigate` entry carries a `tracking` value naming where its pending decision is being made, and every other disposition may leave that value null. `uv run --no-project --script spec/fidelity_honesty.py --report` joins the ledger against live fleet reality to regenerate [reports/divergences.md][divergences-report]. A divergence recorded as `accepted` is a legitimate permanent one and no further action is owed. A live divergence with no entry renders as `UNTRIAGED`, which is the point. The audit does not care whether a difference is deliberate, only whether someone decided about it. Edit the ledger and regenerate the report, never the report.

**A rule that is wrong for many repositories is a hub defect rather than a per-repo exception.** [AUDIT.md][audit] section 9 says so directly: a repeated letter miss many repos share is a signal the spec needs adjusting. Therefore raise it here instead of accumulating one exception per repository.

### A Write the Host Guard Denies

The guard denies a `gh` write whose explicit target sits under an owner other than the checkout's `origin` owner. That is the shape that once put a stray comment on a stranger's repository. Sibling repositories under the same owner are allowed, so the denial appears only on a write that leaves the owner. The common case that raises it is a fork, where `origin` is yours and `upstream` is the project you forked from.

The only way past it is a grant the maintainer makes **outside the session**, in `GH_WRITE_GUARD_ALLOW`. It is deliberately not something an agent can do for itself once blocked. An inline `GH_WRITE_GUARD_ALLOW=owner/repo gh ...` prefix and an `export` inside a shell call therefore both leave the write denied. The worked example, the file the grant goes in, and how to confirm one took effect are in [`host-setup/agent-safety/claude/README.md` "Granting a Write That the Guard Denies"][agent-safety-claude-grant].

## Rules

A human-readable index of the rules agents enforce, implement, and audit. The authority for each is [GOVERNANCE.md][governance], [CODESTYLE.md][codestyle], and [WORKFLOW.md][workflow]. The machine-checkable form lives in [spec/][spec].

### Always

- Sign every commit (SSH or GPG).
- Branch feature -> develop (squash) -> main (merge commit), and develop is forward-only.
- Drive every PR through the Copilot review loop and merge only with maintainer approval.
- Write US English and ASCII only (no em-dash, straight quotes), apart from the letters of a recorded name.
- Write docs and comments in the present tense, describing only the current state, never as a change from a prior one.
- Keep comments concise and only for the non-obvious, and never grow them on edit.
- Follow `.editorconfig` line endings (LF default, CRLF for `.bat`/`.cmd`) and preserve a file's endings on edit.
- One logical paragraph per line, with a trailing `\` for an intentional hard break.
- Pin every GitHub Action to a commit SHA with a version comment.
- Share one lint config per tool across the editor, the CLI, and CI.
- Run the repo's whole lint gate before pushing, not just the parts that look relevant.
- Run the repo's whole test suite before pushing, not just the modules a change touches.
- Make gates fail loud, since a gate that stops gating must error or annotate, never pass silently.
- Favor VS Code tasks and launch configs for building, running, and testing over ad-hoc shell scripts.

### Never

- Never force-push or rewrite shared history.
- Never treat a merge as a release. Publishing is a separate, explicit step.
- Never blanket-delete a workflow run's artifacts.
- Never store a static key when OIDC Trusted Publishing is available.

### If a C# Project

- Carry the shared `[*.cs]` block in `.editorconfig` and build with zero warnings.

### If a Python Project

- Configure ruff and a type checker in `pyproject.toml`. Use pyright strict, mypy with its strict flags (run in CI and the editor, with pyright kept editor-only), or both. Every checker CI runs is a gate.

### If Both C# and Python

- Both sections above apply, and a repo can be both (a C# app plus a Python subtree). The Python is either a build-profile project or a lint-only scripts subtree. A build-profile project is a uv project (`uv.lock`, `uv run`) or a `pyproject.toml` beside a `requirements*.txt`, installed with pip. A scripts subtree has no `uv.lock`, and its `pyproject.toml` carries tool configuration only. See the [`python-codestyle`][python-codestyle] Skill "Two profiles".

### If Publishing a Package (NuGet or PyPI)

- Publish via OIDC Trusted Publishing, never a stored API key.
- Keep the push in a separate publish job in the repo's own publisher. Never put it in a build leaf or in a reusable workflow another repository hosts. Trusted publishing validates the OIDC token's `job_workflow_ref` claim against the repository owning the package, so a push from elsewhere is rejected at the token exchange. The split is also what keeps `id-token: write` at one entry point.
- Keep the registry's trusted-publishing policy pointed at that publisher's own workflow file. Confirm it before the first release after any change that moves the push. A smoke build never reaches the token exchange, so a stale policy surfaces only on a real release.

### If a Docker Image

- Cache layers to a registry tag (never `type=gha`).
- Publish the Docker Hub README separately, as the mostly static page [spec/readme-structure.md][readme-structure] "Docker Hub README" defines.

### For a README or Human-Facing Doc

- Follow the section order in [spec/readme-structure.md][readme-structure] and put every URI as a grouped, alphabetized reference link at the bottom.

### For Workflows

- Make GitHub Actions satisfy the [WORKFLOW.md][workflow] contract (guarantees D1-D9), which the audit verifies.

## Questions or Issues

File everything at [Issues][issues-link]. That includes a defect in a rule, a procedure that did not survive contact with a real repository, and a proposal for a new rule. An open question that is not yet a defect is filed there too. This repository is public for reference rather than for outside participation. So its registry entry takes the `collaborators` policy that [`repo-config/README.md` "Public Interaction"][repo-config-public-interaction] describes. Under it only collaborators can open or comment on an issue or a pull request. It has no channel for anyone else to raise one. Anyone can still read the issues and fork the repository. A question an agent parks for the maintainer is not an open question of that kind. It is filed here as an issue carrying the `decision` label, on the terms [GOVERNANCE.md "Communicating with the User"][governance-communicating-with-the-user] sets. This repo ships no application code, so an issue here is about the rules, the spec, the procedures, or the tooling under [`scripts/`][scripts] and [`spec/`][spec]. For the same reason it is never about a downstream project's behavior, which belongs on that project's own tracker.

An issue is most useful when it names the ground truth it disagrees with. So include the file and section that states the rule, the repository and branch where the problem was observed, and what you expected instead. A finding measured against a specific commit is worth more than one measured against a memory of the docs, per [GOVERNANCE.md "Verification Discipline"][governance-verification-discipline].

Two kinds of report are worth calling out because they are the ones that improve the procedures rather than one repository:

- **A procedure that could not be followed cold.** The onboarding docs are sufficient only when a context-free agent can stand a repo shape up from them alone. A step that needed knowledge the docs never gave is therefore a documentation defect tracked in the [conformance matrix][matrix]. For the same reason it is fixed here rather than worked around per repo.
- **A rule that many repositories miss the same way.** That is a signal the spec needs adjusting rather than a queue of per-repo exceptions, per [AUDIT.md][audit] section 9.

Issues are also filed here **by agents working in downstream repositories**. This is the normal path rather than an exception, since the agent that hit the gap is the one holding the evidence for it.

## Development Environment Setup

Contributors sign every commit. See [docs/ssh-signing.md][ssh-signing] for SSH commit-signing setup, [docs/host-setup.md][host-setup] for host prerequisites, and [docs/devcontainer.md][devcontainer] for devcontainer SSH-agent forwarding. Run the linters before pushing (see [GOVERNANCE.md "Running the Linters Locally"][governance-running-the-linters-locally-known-working-invocations]).

Changes land the same way every fleet change does: a feature branch and a squash merge into `develop`. The process also has a Copilot review loop driven to green and a merge only with the maintainer's explicit approval. The backlog is [`TODO.md`][todo], which holds the work that is ready to pick up along with the reasoning behind each item. Therefore read it before proposing something it already covers.

## 3rd Party Tools

The third-party tools, libraries, and actions this project depends on.

- [1Password CLI][1password-cli-link]: Command-line client for 1Password.
- [actionlint][actionlint-link]: GitHub Actions workflow linter.
- [check-jsonschema][check-jsonschema-link]: JSON Schema validator for files.
- [Codecov][codecov-link]: Coverage reporting service.
- [CodeRabbit][coderabbit-link]: AI code review service.
- [coverage.py][coverage-py-link]: Code coverage tool for Python.
- [Create Pull Request][create-pull-request-link]: GitHub action that opens a pull request from workspace changes.
- [CSharpier][csharpier-link]: C# code formatter.
- [cspell][cspell-link]: Spell checker.
- [Docker][docker-link]: Container build and runtime platform.
- [Docker Hub Description][docker-hub-description-link]: GitHub action that publishes a Docker Hub repository overview.
- [editorconfig-checker][editorconfig-checker-link]: Line-ending and whitespace linter.
- [editorconfig-core-py][editorconfig-core-py-link]: EditorConfig file parser for Python.
- [GH Release][gh-release-link]: GitHub action that creates a release.
- [GitHub Actions][github-actions-link]: CI and automation runner.
- [GitHub CLI][github-cli-link]: Command-line client for GitHub.
- [GitHub Copilot][github-copilot-link]: AI coding assistant and code reviewer.
- [GitHub Dependabot][dependabot-link]: Dependency update bot.
- [Husky.Net][husky-net-link]: Git hook manager for .NET.
- [jq][jq-link]: JSON processor.
- [markdown-it-py][markdown-it-py-link]: Markdown parser for Python.
- [markdownlint-cli2][markdownlint-link]: Markdown linter.
- [mypy][mypy-link]: Static type checker for Python.
- [Nerdbank.GitVersioning][nbgv-link]: Version computation from git height.
- [pre-commit][pre-commit-link]: Git hook manager.
- [PSScriptAnalyzer][psscriptanalyzer-link]: PowerShell script linter.
- [Pygments][pygments-link]: Syntax highlighter for Python.
- [pyright][pyright-link]: Static type checker for Python.
- [pytest][pytest-link]: Test framework for Python.
- [pytest-cov][pytest-cov-link]: Coverage plugin for pytest.
- [PyYAML][pyyaml-link]: YAML parser for Python.
- [Qodo][qodo-link]: AI code review service.
- [ruamel.yaml][ruamel-yaml-link]: Round-trip YAML parser for Python.
- [ruff][ruff-link]: Python linter and formatter.
- [ShellCheck][shellcheck-link]: Shell script linter.
- [shfmt][shfmt-link]: Shell script formatter.
- [tomlkit][tomlkit-link]: Style-preserving TOML library for Python.
- [uv][uv-link]: Python package and project manager.

## License

Licensed under the [MIT License][license]\
![License][license-shield]

<!-- Sections -->

[diverging-from-a-rule]: #diverging-from-a-rule
[questions-or-issues]: #questions-or-issues
[what-it-achieves]: #what-it-achieves
[what-this-repo-is]: #what-this-repo-is

<!-- Shields -->

[coverage-shield]: https://img.shields.io/codecov/c/github/ptr727/ProjectTemplate/main?logo=codecov&label=Coverage
[github-pre-release-shield]: https://img.shields.io/github/v/release/ptr727/ProjectTemplate?include_prereleases&filter=*-g*&label=GitHub%20Pre-Release&logo=github
[github-release-shield]: https://img.shields.io/github/v/release/ptr727/ProjectTemplate?logo=github&label=GitHub%20Release
[last-commit-shield]: https://img.shields.io/github/last-commit/ptr727/ProjectTemplate?logo=github&label=Last%20Commit
[license-shield]: https://img.shields.io/github/license/ptr727/ProjectTemplate?label=License
[releases-build-shield]: https://img.shields.io/github/actions/workflow/status/ptr727/ProjectTemplate/publish-release.yml?event=schedule&logo=github&label=Releases%20Build

<!-- Distribution -->

[actions-link]: https://github.com/ptr727/ProjectTemplate/actions
[commits-link]: https://github.com/ptr727/ProjectTemplate/commits
[github-link]: https://github.com/ptr727/ProjectTemplate
[issue-781-link]: https://github.com/ptr727/ProjectTemplate/issues/781
[issues-link]: https://github.com/ptr727/ProjectTemplate/issues
[releases-link]: https://github.com/ptr727/ProjectTemplate/releases

<!-- Repo -->

[agent-safety]: ./host-setup/agent-safety/README.md
[agent-safety-claude]: ./host-setup/agent-safety/claude/README.md
[agent-safety-claude-grant]: ./host-setup/agent-safety/claude/README.md#granting-a-write-that-the-guard-denies
[agent-safety-codex]: ./host-setup/agent-safety/codex/README.md
[agent-safety-opencode]: ./host-setup/agent-safety/opencode/README.md
[agents]: ./AGENTS.md
[audit]: ./AUDIT.md
[catalog]: ./catalog/
[codestyle]: ./CODESTYLE.md
[content-import]: ./docs/content-import.md
[contributing]: ./CONTRIBUTING.md
[devcontainer]: ./docs/devcontainer.md
[divergences]: ./spec/divergences.json
[divergences-report]: ./reports/divergences.md
[docs]: ./docs/
[fidelity-model]: ./spec/fidelity-model.md
[files]: ./spec/files.json
[fleet-map]: ./docs/fleet-map.md
[governance]: ./GOVERNANCE.md
[governance-branching-model]: ./GOVERNANCE.md#branching-model
[governance-communicating-with-the-user]: ./GOVERNANCE.md#communicating-with-the-user
[governance-hub-hosted-tooling]: ./GOVERNANCE.md#hub-hosted-tooling
[governance-operational-repositories]: ./GOVERNANCE.md#operational-repositories
[governance-pr-review-etiquette]: ./GOVERNANCE.md#pr-review-etiquette
[governance-repository-onboarding-and-conformance]: ./GOVERNANCE.md#repository-onboarding-and-conformance
[governance-running-the-linters-locally-known-working-invocations]: ./GOVERNANCE.md#running-the-linters-locally-known-working-invocations
[governance-verification-discipline]: ./GOVERNANCE.md#verification-discipline
[history]: ./HISTORY.md
[host-setup]: ./docs/host-setup.md
[host-setup-dir]: ./host-setup/
[license]: ./LICENSE
[matrix]: ./reports/conformance-matrix.md
[pr-reviewer-evaluation]: ./docs/pr-reviewer-evaluation.md
[pr-reviewer-reference]: ./docs/pr-reviewer-reference.md
[project-types]: ./spec/project-types.json
[python-codestyle]: ./.agents/skills/python-codestyle/SKILL.md#two-profiles
[readme-structure]: ./spec/readme-structure.md
[repo-config]: ./repo-config/
[repo-config-doc]: ./docs/repo-config.md
[repo-config-public-interaction]: ./repo-config/README.md#public-interaction
[reports]: ./reports/
[repos]: ./registry/repos.json
[resync]: ./RESYNC.md
[scripts]: ./scripts/
[spec]: ./spec/
[ssh-signing]: ./docs/ssh-signing.md
[standup]: ./STANDUP.md
[todo]: ./TODO.md
[version]: ./version.json
[workflow]: ./WORKFLOW.md

<!-- External -->

[1password-cli-link]: https://developer.1password.com/docs/cli/
[actionlint-link]: https://github.com/rhysd/actionlint
[check-jsonschema-link]: https://github.com/python-jsonschema/check-jsonschema
[codecov-link]: https://about.codecov.io/
[coderabbit-link]: https://www.coderabbit.ai/
[coverage-link]: https://app.codecov.io/gh/ptr727/ProjectTemplate/tree/main
[coverage-py-link]: https://coverage.readthedocs.io/
[create-pull-request-link]: https://github.com/marketplace/actions/create-pull-request
[csharpier-link]: https://csharpier.com/
[cspell-link]: https://cspell.org
[dependabot-link]: https://github.com/dependabot
[docker-hub-description-link]: https://github.com/marketplace/actions/docker-hub-description
[docker-link]: https://www.docker.com/
[editorconfig-checker-link]: https://github.com/editorconfig-checker/editorconfig-checker
[editorconfig-core-py-link]: https://github.com/editorconfig/editorconfig-core-py
[gh-release-link]: https://github.com/marketplace/actions/gh-release
[github-actions-link]: https://github.com/actions
[github-cli-link]: https://cli.github.com/
[github-copilot-link]: https://github.com/features/copilot
[husky-net-link]: https://alirezanet.github.io/Husky.Net/
[jq-link]: https://jqlang.org/
[markdown-it-py-link]: https://github.com/executablebooks/markdown-it-py
[markdownlint-link]: https://github.com/DavidAnson/markdownlint-cli2
[mypy-link]: https://mypy-lang.org/
[nbgv-link]: https://github.com/dotnet/Nerdbank.GitVersioning
[pre-commit-link]: https://pre-commit.com/
[psscriptanalyzer-link]: https://github.com/PowerShell/PSScriptAnalyzer
[pygments-link]: https://pygments.org/
[pyright-link]: https://github.com/microsoft/pyright
[pytest-cov-link]: https://github.com/pytest-dev/pytest-cov
[pytest-link]: https://docs.pytest.org/
[pyyaml-link]: https://pyyaml.org/
[qodo-link]: https://www.qodo.ai/
[ruamel-yaml-link]: https://yaml.dev/doc/ruamel.yaml/
[ruff-link]: https://docs.astral.sh/ruff/
[shellcheck-link]: https://www.shellcheck.net/
[shfmt-link]: https://github.com/mvdan/sh
[tomlkit-link]: https://github.com/python-poetry/tomlkit
[uv-link]: https://docs.astral.sh/uv/
