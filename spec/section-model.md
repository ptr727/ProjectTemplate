# Agent Instruction Section Model

Companion to [fidelity-model.md][fidelity-model]. That doc defines how a carried *file* is verified. This one defines how the *sections* of the agent instruction set carry, and records the fidelity of each. It is the ground truth an agent or human consults before adding, removing, or re-typing a section, not a judgment re-derived each session.

The set spans two files. [`AGENTS.md`][agents] is the entry point every agent reads first. It carries only the rules that apply to every task (context and delegation) plus the map to the rest. [`GOVERNANCE.md`][governance] carries the topical rule text, one section per topic. The split exists so an agent loads the section a task needs instead of the whole rule book. It changes nothing about how a section is classified or checked.

## Why sections have fidelity

`GOVERNANCE.md` is the fleet's cross-cutting rule book, and its sections are not equal. Most state a rule that is identical in every repo. A few describe the repo they live in. Treating them all as carried-by-intent is what lets a rule silently paraphrase, weaken, or vanish, which is the recurring drift this model exists to stop. So each section carries a declared fidelity, checked by the audit against the hub canonical.

## The categories

A section is one of the following. Fidelity is declared in [files.json][files], never inferred.

- **verbatim** - universal fleet-law rule *text*, byte-identical in every repo after EOL, action-pin, and job-`needs:` normalization. The audit content-hashes each downstream copy against the hub's `## <heading>` block. A verbatim section may carry clauses only some repos exercise (for example "a source-only repo carries no build task"). The *text* is still identical everywhere, since applicability varies by repo while the wording does not.
- **intent** - the section *describes this particular repo* (its own directory tree, its own devcontainer and toolchain), so its content legitimately varies. The heading must be present, the body is judged by meaning rather than hashed.

`appliesTo` scope is orthogonal to fidelity. A section may apply to a subset of repos (for example `operational`) and is checked only for repos in that subset.

**The default is verbatim.** These files hold rule text, and rule text is universal. The repo-specific *values* live in other files (`.editorconfig`, `.devcontainer/`, the real tree), never in this prose. `intent` is the deliberate exception for a section that is inherently a description of one repo.

## The classification

| Section | File | Fidelity | Reason |
| --- | --- | --- | --- |
| Fleet Bootstrap | `AGENTS.md` | verbatim | names the hub and routes by the repo's actual state, so it must survive adaptation |
| Context and Delegation Discipline | `AGENTS.md` | verbatim | universal cost law: session scope, reading, commands, delegation |
| Where the Rules Live | `AGENTS.md` | verbatim | the map from a task to the section that governs it |
| Foundational Principles | `GOVERNANCE.md` | verbatim | the governing rationale, universal |
| Durable Knowledge and Self-Improvement | `GOVERNANCE.md` | verbatim | universal meta-rule: durable knowledge belongs in the committed docs and agents keep them current |
| Repository Boundaries and Write Safety | `GOVERNANCE.md` | verbatim | universal write-safety law |
| Representative Data in Agent-Authored Text | `GOVERNANCE.md` | verbatim | universal law on what agent-authored text may quote |
| Git and Commit Rules | `GOVERNANCE.md` | verbatim | universal git law |
| Branching Model | `GOVERNANCE.md` | verbatim | universal (repo-specific history SHAs removed so it can carry) |
| Release Model | `GOVERNANCE.md` | verbatim | universal release contract, all target shapes described inline |
| Operational Repositories | `GOVERNANCE.md` | verbatim | fleet context (the two workflow models), carried by all so the cross-references to it resolve |
| Hub-Hosted Tooling | `GOVERNANCE.md` | verbatim | universal law on what a repo carries against what it reaches, and how a hub tool is run |
| Pull Request Title and Commit Message Conventions | `GOVERNANCE.md` | verbatim | universal, with generic examples |
| Documentation Style Conventions | `GOVERNANCE.md` | verbatim | all rule text, including the Line Endings *rule* (a repo's `.editorconfig` value is not here) |
| Verification Discipline | `GOVERNANCE.md` | verbatim | universal verification law |
| Design Before Code | `GOVERNANCE.md` | verbatim | universal law on threat modeling, reuse, and consolidation before code is written |
| Trust Boundaries and Hardening Effort | `GOVERNANCE.md` | verbatim | universal law on where hardening effort is spent |
| PR Review Etiquette | `GOVERNANCE.md` | verbatim | universal review-loop contract |
| Communicating with the User | `GOVERNANCE.md` | verbatim | universal |
| Workflow YAML Conventions | `GOVERNANCE.md` | verbatim | universal conventions, applied to whatever workflows a repo has |
| Supported Development Platforms | `GOVERNANCE.md` | verbatim | universal |
| Editor and Tasks | `GOVERNANCE.md` | verbatim | universal editor convention (standard set plus per-language additions) |
| Repository Details | `GOVERNANCE.md` | verbatim | universal About-panel convention |
| Devcontainer | `GOVERNANCE.md` | intent | describes this repo's toolchain and devcontainer, genuinely per-repo |
| Repository Layout | `GOVERNANCE.md` | intent | describes this repo's directory tree, genuinely per-repo |

**Devcontainer content.** A devcontainer is optional infrastructure, not required by any repo type. An operational repo typically has none, so its Devcontainer section states that plainly. A repo that keeps one (a code repo's toolchain, or an offline-debugging aid for a config repo) describes it. The section is present in every carried `GOVERNANCE.md` so the development model is always answered, even when the answer is none.

**Not carried (hub-only).** `Repository Onboarding and Conformance` lives in the hub's `GOVERNANCE.md` as hub-audit context (reconciling the registry, the STANDUP cold-start, the conformance matrix). It is not a carried section, since a downstream agent never runs those. Its one universal rule, that a repo is done when it passes `AUDIT.md` for its type, is carried in `AUDIT.md` itself. Like the model docs, `STANDUP.md` and `RESYNC.md`, it is hub machinery, not fleet law. `Running the Linters Locally (Known-Working Invocations)` is hub-only for a different reason. A downstream agent does run what it documents, but the invocations themselves are hub-hosted rather than carried, `scripts/docker_lint.py` per `GOVERNANCE.md` "Hub-Hosted Tooling". The section is written around surfaces only the hub holds, the `catalog/snippets/` hook shapes, `validate-task.yml`, and the `spec/project-types.json` checks that read it for rationale. A carrier reaches it in a hub checkout, the same way it reaches the tooling. Each carried surface routing to it names it as hub-only rather than as a section a carrier can open. Those surfaces are `AGENTS.md`'s "Where the Rules Live" row, `CODESTYLE.md`, `GOVERNANCE.md`'s own "Repository Layout", and the `comment-and-doc-style`, `dotnet-codestyle`, `python-codestyle`, `shell-codestyle` and `workflow-ci-contract` Skills.

## Changing the structure carries review weight

The set of sections, and each section's fidelity, is itself governed.

- **Adding a section** is a fleet-wide act, declaring a new rule every repo must carry. Add it to the file it belongs in, to `files.json` under that file, and to the table above in the same change. Its fidelity is chosen deliberately in that change. A rule that applies to every task belongs in `AGENTS.md`, and a topical rule belongs in `GOVERNANCE.md`.
- **Changing a verbatim section** re-vendors it across the whole fleet. The audit drift wave that follows is the mechanism working, not a regression.
- **Changing a section's fidelity** (intent to verbatim or back) is a governance decision, recorded here with its reason.
- **A downstream repo's extra section** the hub does not declare is drift to reconcile, not a local liberty. This includes a section whose *heading* differs but whose *content* duplicates a verbatim section (compare by content, not heading name). If the rule belongs fleet-wide, promote it here. Otherwise its unique part is repo-specific content that moves to one of the topical docs below, and the duplicate is deleted. The audit lists a repo's undeclared sections as an advisory so the reconciliation is not missed.

## Where repo-specific content goes

A repo's own content is not carried. The hub declares where it goes rather than what it says, so extraction needs a predictable destination rather than a judgment call per repo. Four topical docs take it, chosen by what the content *is*:

- [`CODESTYLE.md`][codestyle]: a repo's language and formatting conventions beyond the carried rules.
- `ARCHITECTURE.md`: how a code repo is built, its module layout, data flow, and design decisions.
- `OPERATIONS.md`: how a repo is run, under the headings `Local Verification`, `Runbooks`, `Backup and Recovery`, `Logs and Debugging`, `Tool Usage`, and `Configuration Layout`. It is the operational analogue of `ARCHITECTURE.md`, and it is where an `AGENTS.md` split puts the repo-specific half. Its `Configuration Layout` heading also holds the lists `GOVERNANCE.md` "Trust Boundaries and Hardening Effort" and "Design Before Code" ask for. A list of shared helpers therefore goes there rather than in `ARCHITECTURE.md`.
- `TODO.md`: the repo's running backlog. It keeps open work out of the README's section order where it does not belong. It changes on a different cadence from everything around it.

**`OPERATIONS.md` is required for every repo**, declared in [`files.json`][files] as `appliesTo: "*"` and checked for presence only. That is the same footing as `README.md` and `HISTORY.md`, so the content of `OPERATIONS.md` is entirely the repo's own. It is mandatory rather than advisory because the convention was already emerging unevenly. Of the four operational-model repos, two wrote one unprompted and the others scattered the same material across ad-hoc names. That is the improvisation these destinations exist to prevent. That reasoning never depended on the workflow model. Every repo has operational surface, as these examples show. Publishing to a package registry needs trusted-publisher setup. Shipping an image needs registry credentials. Serving a site needs a deploy path and a staging story. A repo with nothing to say still carries the file as a stub, meaning those six headings with no content under them. That is because a stub names the destination and its shape where a blank file names only the destination. This repo's own [`OPERATIONS.md`][operations] is the worked example.

**`Local Verification` leads because it is the only pre-merge heading.** It states what verifying a change in this repo requires, and specifically which part of the repo's contract CI structurally cannot exercise. Every other heading describes the repo after a change has landed. So a file ordered without it reads as post-merge from the first line down. In such a file a pointer written from the file's most visible function routes a pre-merge task elsewhere while describing the file accurately. That is the failure the heading exists to close. That failure produces no signal, since the pipeline passes over the half it reaches and the routing description is not wrong. The content class recurs the way this list requires. That is because a runner reaches a build and not a redirect, a deploy, or a device. So every repo has some part of its contract that only a local run or a human covers. The heading is required for the same reason the file is. A repo whose gates are entirely in CI says exactly that under it. That is because a stated *nothing beyond CI* is an answer a reader can act on. An absent heading, by contrast, is one they have to guess at. [GOVERNANCE.md][governance] "Verification Discipline" carries the reader's half of this. That half is that the checks a change owes are read from what the repo declares rather than from what the pipeline happens to run.

**The workflow model and the need for this file are unrelated axes.** `operational` as a `workflowModel` describes how the checkout is consumed and how a change reaches `develop`, not whether the repo has runbooks. Keying the file to that selector read a sufficient condition as a necessary one. That is because an operational-model repo certainly has runbooks, while a release repo has them too. Reclassifying a repo between models does not change how much operational surface it has, which is the test that showed the selector was wrong.

**A destination is declared when its content class recurs across repos.** Software architecture recurs, because every code repo has one, so `ARCHITECTURE.md` is declared. A home-device inventory does not recur, so it stays the repo's own file, neither declared nor mandated. The scattering these destinations prevent is the same material landing under different names in different repos. That has no force for content existing in exactly one repo. Declaring a destination for a one-repo need would grow this list without bound and still lag whatever the next repo invents.

`CODESTYLE.md` is carried by every repo already. `ARCHITECTURE.md` stays **declared but advisory**. Every code repo has an architecture, and how much of it earns a separate document is contextual. So mandating it would produce empty files where the design needs none. Declared and required are separate questions, and only a universal need answers both.

`OPERATIONS.md` is agent-instruction content, so it takes the inline-link exception the Markdown rules name, not the reference-style default. `ARCHITECTURE.md` is not on that closed list and follows the reference-style rule.

## Migrating a repo onto the split

A repo that carried its governance inside `AGENTS.md` before the router split holds two things in one file. They are sections that are stale copies of fleet law, and local additions written after a fault the fleet has never seen. Re-vendoring the canonical over the whole file silently deletes the second kind.

**Probe the canonical for each local rule's distinctive phrase.** That is the check that works. A word-overlap or similarity heuristic does not. A repo-specific rule written in ordinary governance vocabulary scores as a reworded duplicate of a rule it has nothing to do with. So the cheap check is confidently wrong in exactly the direction that loses content. Take each candidate rule, pick the phrasing that is peculiar to it, and grep the hub's canonical for that. Absent means it is a local addition. It is then either promoted here or moved to the repo's topical doc, never dropped because a heuristic called it redundant. The declaration `GOVERNANCE.md` "Operational Repositories" requires is the exception, and it stays in the repo's own part of `AGENTS.md`.

## Enforcement

`files.json` declares each section's fidelity. [validate.py][validate] proves every declared section resolves to a real level-two heading in the hub's own copy of the file that declares it. So a renamed or mistyped section cannot silently stop being checked. [audit.py][audit] checks each repo's copy and classifies a `verbatim` mismatch as stale (re-vendor) or modified (review).

The undeclared-heading advisory also runs against `.github/copilot-instructions.md`, not only `AGENTS.md` and `GOVERNANCE.md`. That file carries its own declared sections in `files.json`, and repo-specific content can accumulate there unseen. The advisory names the heading as undeclared and points at this doc's destinations. It does not name which destination a heading belongs in. Neither `OPERATIONS.md`'s six headings nor `ARCHITECTURE.md`'s are declared anywhere as data, and matching by heading name misses content filed under a differently worded heading.

<!-- Internal -->

[agents]: ../AGENTS.md
[audit]: ./audit.py
[codestyle]: ../CODESTYLE.md
[fidelity-model]: ./fidelity-model.md
[files]: ./files.json
[governance]: ../GOVERNANCE.md
[operations]: ../OPERATIONS.md
[validate]: ./validate.py
