# STANDUP.md

How an agent takes a repository from nothing (or a partial state) to **conformant** against the fleet ground truth. This is the create-to-conformance procedure, and [`AUDIT.md`][audit] is its read-only verifier and owns the definition of done. Both read the same ground truth ([`registry/repos.json`][repos], the [`spec/`][spec] manifests, [`repo-config/`][repo-config], and the prose authorities [`GOVERNANCE.md`][governance], [`CODESTYLE.md`][codestyle] and [`WORKFLOW.md`][workflow]). So a repo stood up by this file passes the audit by construction.

Standing up a repo is **applying the manifests until the audit passes**, nothing more invented. If a repo needs a construct no manifest covers, that is a spec gap: raise it ([`AUDIT.md`][audit] section 9), never improvise a per-repo answer. This is the downward-audit model (standard-style repos the hub audits against their declared type), which the fleet uses because managing downstream divergence is too costly.

```mermaid
flowchart TD
  s0["0: verify identity, signing, host_gate"] --> s0a["0A: maintainer hands over repo, App, secrets"]
  s0a --> s0b["0B: create main + develop empty, feature branch off develop"]
  s0b --> s1["1: classify, write registry/repos.json entry"]
  s1 --> s1a["1A: carry the instruction set, before authoring anything"]
  s1a --> s1b["1B: capture external source, if this repo replaces one"]
  s1b --> s2["2: carry the baseline files"]
  s2 --> s3["3: stand up the workflows"]
  s3 --> s4["4: apply settings, rulesets, secrets"]
  s4 --> s5["5: run AUDIT.md"]
  s5 -->|"conformant, or deltas tracked with an issue"| done["stood up"]
  s5 -->|"a construct no manifest covers"| gap["spec gap: raise it, AUDIT.md section 9"]
```

## 0. Verify Commit Identity and Signing, Before the First Commit

Do this before `git init` or any commit, because the window closes at the first one. A repo whose initial history is unsigned or committed under the wrong identity cannot be cleanly repaired, for the reasons that follow. `Require signed commits` blocks the first `develop -> main` release. Re-signing that history is a non-fast-forward the `Block force pushes` rule rejects. Completing it needs the ruleset temporarily disabled plus a maintainer force-push that [`docs/repo-config.md`][repo-config-doc] forbids an agent to perform. Greenfield repos where signing is live before the first commit never hit this.

**Verify the inherited configuration. Never set it.** The host already carries the correct identity, so a repo-local `user.email` is redundant at best and a wrong identity at worst. Such a value silently shadows the global it overrides. Read the **`--global`** scope explicitly, and run these before there is a repo:

```shell
git config --global --get user.email        # the GitHub noreply address, per GOVERNANCE.md "Git and Commit Rules"
git config --global --get commit.gpgsign    # true
git config --global --get user.signingkey   # set
git config --global --get gpg.format        # ssh for an SSH key; unset or openpgp for GPG

# prove signing works with a live scratch commit in a disposable scratch repo, not this
# repo (its own git init is still section 0B, below), and not an agent-liveness probe
# (ssh-add -L, gpg --list-secret-keys): a host that signs straight from a key file with no
# agent running passes cleanly and fails that probe. See
# .agents/skills/git-commit-conventions/SKILL.md "Signing, verified not configured" for why.
# One physical line, not backslash-joined, so the whole probe copy-pastes cleanly into a shell.
d=$(mktemp -d "${TMPDIR:-/tmp}/sign-check.XXXXXX") && ( trap 'rm -rf "$d"' 0; email=$(git config --global --get user.email) && git init -q "$d" && git -C "$d" commit --allow-empty -q -m check && out=$(git -C "$d" log -1 --format='sig=%G? author=%an <%ae> committer=%cn <%ce>') && echo "$out" && ae=$(git -C "$d" log -1 --format='%ae') && ce=$(git -C "$d" log -1 --format='%ce') && case "$out" in sig=G\ *|sig=U\ *) true ;; *) false ;; esac && case "$email" in *@users.noreply.github.com) true ;; *) false ;; esac && [ "$ae" = "$email" ] && [ "$ce" = "$email" ] )
```

`--global` rather than the effective config, because the effective value depends on where the command runs. Inside any existing repository a repo-local override wins. So a bare `git config --get user.email` there reports that repository's identity and hides the host setting this step exists to check. The two scopes together are what make the result sound. That is because this block proves the host is right and the block below proves nothing shadows it.

**Verify the host's tools in the same step, since identity is only half of what a standup needs from a machine.** The tools carry version floors. A host below one does not fail cleanly: it answers `--version`, looks healthy, and produces a wrong answer. That is how both host defects this fleet has hit arrived.

```shell
python3 scripts/host_gate.py            # from a hub checkout, against the fleet floors in spec/host-tools.json
```

**No `--repo` here, and that is the one place in these procedures where it is omitted deliberately.** The flag points the gate at a repo's own `host-tools.json` so its floors are layered over the fleet ones. At this step there is no repo to point it at. The target does not exist yet, since this section runs before the `git init` in section 0B. The file itself arrives with the baseline in section 2. So this run checks the fleet floors, which is all that is knowable now.

**Re-run it with `--repo` once section 2 has carried the file**. That is because a bare run reads no declaration but the one at its own working directory. So any floor the target adds goes unapplied. No warning covers the gap here. That is because the run above is not inside the target and the target is not an ancestor of the hub checkout it runs from. So this re-run is the only thing that counts the target's floors:

```shell
python3 scripts/host_gate.py --repo "<path-to-target-checkout>"   # after section 2, so the repo's own floors count
```

A finding at either point is a **host** misconfiguration to fix on the machine or surface to the maintainer, never something to patch per repo. [`docs/host-setup.md`][host-setup] is the contract it checks.

The scratch commit exercises the whole signing pipeline rather than one delivery path. That is because `ssh-add -L` or `gpg --list-secret-keys` only prove an agent holds a key. They say nothing about a host that signs straight from a key file with no agent running at all. That is a live and correctly configured case [git-commit-conventions][git-commit-conventions] documents in "Signing, verified not configured", the same rules [GOVERNANCE.md "Git and Commit Rules"][governance-git-and-commit-rules] points to. Signing is **SSH or GPG**, so this judges the configured format by its actual result, never by which delivery path produced it. A passing result is `sig=G`, or `sig=U` for a cryptographically good signature from an unrecognized signer. That signer is either a GPG key whose trust is merely undefined or an SSH key missing from the local `allowed_signers` file. A missing `--global` value, `sig` not reading `G` or `U`, or either printed email not matching the noreply address is a **host** misconfiguration. Surface it to the maintainer rather than patching it per repo. Patching it locally hides a broken host that then produces wrong identities in every other repo on that machine. [`docs/host-setup.md`][host-setup] is the setup procedure.

After `git init` and before the first commit, confirm the repo added no override of its own. This one needs a repository, since `--local` fails outside one. Read it here and run it in section 0B. That section places it between the init and the first commit, so nothing here is a prompt to init early:

```shell
git config --local --get user.email || true    # expect no output
```

**The finding is a printed value, never the exit code.** An unset key prints nothing and makes `git config --get` exit `1`, so reading that as failure inverts the check. The tolerant tail turns it into a zero exit in any case, which leaves empty output as the whole of the passing result. The tail is in the snippet above so a copy into a `set -e` script does not abort on the expected case.

After the first commit, confirm it took with `git log -1 --format='%G? author=%an <%ae> committer=%cn <%ce>'`, so the passing result is `G` plus the expected `noreply` address in **both** identities. Read both rather than the author alone. The rule governs the `author` and the `committer` together, and GitHub verifies the signature against the **committer**. A rebase, amend, or cherry-pick rewrites the committer while leaving the author untouched. That is exactly the case an author-only check passes and should not. `git verify-commit HEAD` is the pass/fail form, exiting non-zero on a bad signature and writing its "Good signature" line to stderr rather than emitting a status letter. Section 0B's block runs this line too, in the position described here, which is the same split as the check above.

## 0A. Hand Over What Only the Maintainer Can Supply

**Nothing in this procedure creates the GitHub repository.** Creating one is an outward-facing write that [GOVERNANCE.md "Repository Boundaries and Write Safety"][governance-repository-boundaries-and-write-safety] puts behind explicit per-session permission, so the agent asks for it rather than assuming it exists. Hand this list over before step 1, so it is a checklist at the start rather than a discovery partway through:

- **The repository**, with its owner, name, and visibility.
- **The visibility of each repository a git submodule pins, where this repository will be public.** Read each submodule's URL from `.gitmodules`, resolving a relative one such as `../library.git` against this repository's own URL. Where the caller fetches recursively, read each submodule's own `.gitmodules` the same way, resolving a relative URL there against that submodule's URL. Then read each repository's visibility with `gh repo view`. A public repository pinning a private submodule leaves the submodule unfetchable for every reader. Its validate hook cannot fetch it on a pull request from a fork either, since GitHub passes a fork's run no secrets. So that pairing goes to the maintainer before the repository is created public, rather than being found afterwards. The resolutions are to publish the submodule's repository, to vendor its content instead, or to keep this repository private. A private repository pinning a private submodule needs only the token section 3 names.
- **The GitHub App installed on it.** An App that is created but not installed does not work, per [`repo-config/README.md`][repo-config-readme].
- **The value file of each repository-scoped secret the repo will owe**, at the name [`repo-config/README.md`][repo-config-readme] "Provisioning From `~/.secrets/`" gives, with mode `600`. Section 1 settles that list when it writes the entry's `requiredSecrets`, which names `CODECOV_TOKEN` for a csharp or python repo carrying tests. A fleet-scoped name needs nothing here, since its one file serves every repository that owes it. Step 4's `apply` is the step that writes both secret stores from these files, so neither store is set by hand. `spec/resolve_secrets.py scaffold` can pre-create the files empty once the entry exists. It reads the registry of the hub checkout it runs from rather than `main`'s. So run from a checkout at `develop` once the entry has merged there, it covers the new repo. Before running `scaffold`, fast-forward the checked-out branch with `git pull --ff-only`, since a fetch leaves an existing local branch where it was. `scaffold` skips a repo whose ground branch it cannot read yet, creating nothing for it.
- **Every publish credential and environment the repo uses.** Outside a site deploy, the repo's mechanisms in [`spec/secrets.json`][secrets] declare the publish credentials, and a mechanism's `workflowNeeds` names any environment its publish job binds. Step 1 records the environment names in the `environments` of the repo's [`registry/repos.json`][repos] entry. Each entry also lists the `secrets` and `variables` names its environment holds, which the audit checks. For a site deploy, the hub's [`.github/workflows/deploy-site-task.yml`][deploy-site-task] fixes both the environment names it accepts and the variable and secret names it reads. The maintainer supplies the values of the variables and secrets the repo uses.

**A repo with no remote is not partially stood up. It is not started.** Early steps complete locally and report progress with no repository in existence, so local progress is not evidence of onboarding progress. [`AUDIT.md`][audit] is the check that would catch it, and it reads a live repo. So the one instrument that detects this condition is unavailable exactly while it holds.

**Escalate a blocking prerequisite the moment it is found, rather than carrying it.** In a task list a pending task and a blocking prerequisite look identical, and the second quietly becomes the first as work continues around it. Stop at the step that needs the missing input and say which input it is.

## 0B. Create the Branches, Before the First Standup Commit

**Create both long-lived branches empty and do the target repository's whole standup on a feature branch off `develop`.** An agent that starts committing onto whichever branch `git init` produced is writing the repo's permanent history. Every step below is exploratory work that has no business being permanent. Doing this first means nothing ever has to be cleaned off `main` or `develop`. That is because the only commit either carries is the empty one it starts from and every change after it arrives by pull request.

1. **Create `main` carrying nothing.** A git branch cannot exist without a commit, so carrying nothing means exactly one signed empty root commit. Section 0's signing window applies to it like any other.
2. **Create `develop` from `main`**, also carrying nothing, so the two start level.
3. **Create the first feature branch from `develop`** and run each target-repository step below on it, through section 3.
4. **Push `main` and `develop` to the new repository before section 2**, as the paragraph after the block says. Section 4's full `apply` runs while the standup pull request is still open, in the order step 5 sets, with no branch of its own.
5. **Once section 3 is done, run these steps in this order.** The standup lands as a normal pull request into `develop`, opened at the third, and squashes like any other change.
   1. Run section 4's read of the remote and the repository, and its comparison of the two.
   2. Run `repo-config/configure.sh apply "<owner>/<repo>" release --secrets-only` (substitute `operational` for an operational repo) from the hub checkout section 4 names. That is `main`, or `develop` while the entry is unpromoted. It sets only the repository's secrets from `~/.secrets/` and writes nothing else. The pull request's first CI run needs them. A Docker build's credential step exits 1 without them.
   3. Open the pull request into `develop`. The `local-strict-review` pass owed before the push that opens it reads the whole repository as changed. So it is split across reviewers per that skill's "A Whole-Repository Diff".
   4. Run the rest of section 4, its full `apply` and `check` included, once the pull request's first CI run has reported the required check. The required check binds by name and turns green only once a run has reported it. The full `apply` re-applies the secrets idempotently. It takes the `--checkout` that section 4 names, so it also writes the agent policy files into the feature checkout. Commit those files to the pull request by explicit path, and push them. A non-zero `check` is reported drift or an incomplete check, and the second does not establish drift for what it left unchecked. Its causes include `uv` missing on the host, a transport error, and a file reported unreadable rather than missing. Resolve the cause and rerun `check` until it answers. The `check` reads the agent policy files from `main`, which receives the pull request's copies only at a later promotion. So section 5's `check --ref develop` is the policy-file check that must pass, not this one.
   5. Drive the pull request to green and stop. The maintainer merges it, squashed.
   6. Once it has merged, run section 5's audit.

Steps 1 through 3 are the block below, run before the repository exists on GitHub, except in the guarded session described after it. It carries the procedure's only `git init`. So section 0 is read as its `--global` checks running ahead of this block and its two repository-scoped checks sitting inside it. Section 0 is not read as an init of its own to run first.

```shell
git init                                                        # The host default may be master, which the rename below corrects.
git config --local --get user.email || true                     # Section 0's override check, whose passing case is no output.
git commit --allow-empty --message "Initial commit"             # The one signed empty root commit.
git log -1 --format='%G? author=%an <%ae> committer=%cn <%ce>'  # Section 0's verification of that commit.
git branch -M main                                              # Renames whichever branch git init produced, in a repo holding only it.
git branch develop                                              # From main, so the two start level.
git checkout -b "<feature-branch>" develop                      # Target-repository edits below run here.
```

The rename runs unconditionally rather than behind a test of `init.defaultBranch`. That is because forcing it is correct whether the host produced `master` or `main` and a conditional is one more thing to get wrong. What makes the force safe is where the block runs, in a repository holding one branch and one commit. So it is a rename with nothing to collide with rather than a general-purpose one. In a repository that already carries a `main` the same line overwrites that branch. That is why this block belongs to a fresh `git init` and never to a repair. The rename is written `-M` rather than `--move --force` because `git branch` gained those long options later than the short one. So the long spelling would add a version floor for nothing. `git switch` and `git init --initial-branch` are newer still, which is why neither appears here. It is worth the care because [`docs/host-setup.md`][host-setup] checks that `git` is present and states no floor of its own. The placeholder is quoted for the reason step 4 gives, that an unquoted `<` is input redirection. Both of section 0's checks sit in the block rather than beside it. They are placed where that section requires them rather than left to a reader to interpolate. Each is read as section 0 reads it. On the second line the finding is the printed value and never the exit status, so the passing case is empty output. Reading `$?` there answers nothing. That is because `git config --get` exits non-zero on the unset key that is the wanted result, and the tolerant tail then returns zero regardless. That tail is what keeps a copy of the block inside a `set -e` script from aborting on the expected case. On the fourth the passing result is `G` beside the noreply address in the author and the committer both. That reads the empty root commit as the first commit the signing window covers rather than as an exception to it. Once the repository exists, point `origin` at it with `git remote add origin "<url>"`. Then push `main` and `develop`, **before** section 2 runs `scripts/carry.py`. The carry tool fetches `origin develop` and refuses a feature branch that does not contain it. That also puts the push before step 4 applies the rulesets, which it has to precede. That is because [`repo-config/main.json`][repo-config-main] carries a `pull_request` rule. So an applied ruleset blocks the direct push that would otherwise seed the branch. Ordering it this way rather than relying on a bypass is deliberate. That is because who may bypass a ruleset is a human decision no payload declares. It is also because `repo-config/configure.sh` reads the live list and preserves it rather than asserting one. So an agent cannot know from the payload whether a bypass exists.

**In a session running the fleet's agent-safety kit, the block above and the seed push are the maintainer's hand-over.** The kit refuses a commit, a push, and a `git checkout -b` run directly in a primary checkout, which a fresh `git init` is. So once the repository exists, hand the maintainer the block above without its last line. Read its second and fourth lines' output as section 0 reads it, before anything is pushed. Then hand over these lines:

```shell
git remote add origin "<url>"     # The repository the maintainer created.
git push -u origin main develop   # Seeds both branches before any ruleset exists.
```

Wait until the push lands. Then create the feature branch as a linked worktree, which the kit does not refuse. Work on the target repository, edits and git commands, runs in that worktree. Hub commands (`scripts/`, `spec/`, `repo-config/configure.sh`) run from a clean hub checkout:

```shell
git worktree add -b "<feature-branch>" "<path>" develop   # Target-repository edits below run here.
```

**Committing onto `develop` and squashing afterwards does not work**. That is because `non_fast_forward` is set on both `develop` payloads, and rewriting that history is exactly what the rule rejects. This is not hypothetical. A repo stood up that way was correctly blocked at the point the history needed rewriting. Its standup was already written into the branch it had to be lifted off.

**The protection is uneven, so on an operational repo this instruction is the only thing holding the line.** A release repo's `repo-config/develop.json` carries a `pull_request` rule that blocks a direct commit outright. By contrast, `repo-config/operational/develop.json` carries three rules, `deletion`, `non_fast_forward` and `required_signatures`, and none of them stops one. A conformant operational repo therefore accepts the commit that this step exists to prevent, and reports nothing wrong afterwards. That is a recorded disposition rather than an oversight, `accepted` in the [`docs/fleet-map.md`][fleet-map] register (G7). That is because the allowance is the operational model's foundation, and a standup runs on a feature branch either way. It is also because a ruleset tightened for standup alone would leave a window where the live ruleset contradicts the registry's model. So this instruction stays the enforcement.

**On a public repo the squash is the one chance to leave the exploratory history out.** Standup is where a wrong secret value, a throwaway credential, and a run of noise commits accumulate. A squashed feature branch publishes the result rather than the route to it.

## 1. Classify and Catalog

A repo lacking any entry is exactly what [`AUDIT.md`][audit] section 0's fleet membership check surfaces on a full sweep. The finding is a `DEFECT` naming the repo by its GitHub `full_name`. That finding is what should send an agent here in the first place for a repo nobody has stood up yet. The omission would otherwise sit unnoticed.

Resolve the repo's type(s) with the [`AUDIT.md`][audit] section 2 detection rules. Then write or repair its [`registry/repos.json`][repos] entry: `shortName`, `status`, `types[]`, `groundTruthBranch`, `hasDevelop`, `publish[]`, `requiredSecrets[]`, `consumerModel`, `releaseTrigger`, and `workflowModel` (omit to take the `release` default). [GOVERNANCE.md "Operational Repositories"][governance-operational-repositories] decides the model. An operational entry also declares `lineEndings` and `inPlaceConsumer`. Also write `environments` (only where the repo uses a deployment environment). Write `publicInteraction` as `issues` or `community` only where the maintainer has decided the repo takes outside issues. That value also decides whether it carries `CONTRIBUTING.md`. In a private repo's entry, write an `agentPolicy` with the CodeRabbit and Qodo triggers set to `off`, since neither reviews a private repo. Remove that override when the repo goes public. Write `driftNotes` that describe what the repo **actually is**. Take the `shortName` from the maintainer where he has named one, and otherwise make it short, lowercase, and obvious from the repo's name. A repo with no pin yet gets one for its `shortName` in `SHORT_NAME_PINS` in [`spec/validate.py`][validate]. An existing pin changes only with the maintainer's go-ahead, since a short name is permanent once a host secret uses it. A repository whose validate hook needs a private git submodule also lists, in `requiredSecrets`, the secret holding the token section 3 names. A name with no scope yet gets one in `secretScopes` in [`spec/secrets.json`][secrets]. Run [`spec/validate.py`][validate] to confirm it classifies cleanly. The entry and its pin are hub edits, so they land through a hub pull request into `develop`. Section 2 waits for it to merge, since `scripts/carry.py` refuses a repository the fetched hub's registry does not hold. The registry is ground truth about reality, not intent, and this entry is the one exception [GOVERNANCE.md "Repository Onboarding and Conformance"][governance-repository-onboarding-and-conformance] states. It describes the repository as the standup pull request delivers it, and each `driftNote` describing content not yet on the live repository starts with `Planned:`.

## 1A. Carry the Instruction Set, Before Authoring Anything

**Stop here until the instruction set is present and read.** The one exception is a line-ending conversion, with the re-level that precedes it, for an existing repository that [`docs/eol-lf-rollout.md`][eol-lf-rollout] "Per-Repo Conversion" says needs one. That conversion lands first, as its own merged pull request carrying only the renormalization, `.editorconfig`, and `.gitattributes`. The branch for the rest of the standup is cut from `develop` after it merges. Read the `branch:` findings of `uv run --no-project --script spec/audit.py "<Repo>"` first. Where one names paths `develop` is behind on, re-level `develop` before the conversion, as [`RESYNC.md`][resync] section 3 describes. That section also covers a finding too large to classify and a path changed on both branches. While its instruction set is partial, a partly stood-up repository takes this same shape. That is any re-level and conversion pull requests, then one standup pull request. `RESYNC.md` section 6 applies once the set is whole. The baseline in step 2 is one list, but it holds two kinds of file, and this kind is not a deliverable. `AGENTS.md`, `GOVERNANCE.md`, `CODESTYLE.md` and `WORKFLOW.md` are **the rules for producing every other file in the repo**. So carrying them late means everything authored beforehand was authored against unknown rules. The cost of that is rework rather than a warning, and it scales with how much got written first.

This is the same shape as step 0. Signing has to be live before the first commit rather than retrofitted. Governance has to be loaded before the first authored file, for the same reason. That reason is that the window closes quietly, and the repair is expensive out of proportion to the prevention.

Carry these before writing any repo content of your own:

- [`AGENTS.md`][agents], [`GOVERNANCE.md`][governance], [`CODESTYLE.md`][codestyle], [`WORKFLOW.md`][workflow] and [`AUDIT.md`][audit], adapted rather than cloned for the ones that describe a repo. An operational repo's `AGENTS.md` also carries the declaration [GOVERNANCE.md "Operational Repositories"][governance-operational-repositories] requires.
- **A downstream `AUDIT.md` is the short, repository-scoped form.** It says how the repository reaches the hub for its audit and configuration check. Write it from [`catalog/snippets/configs/AUDIT.md`][audit-snippet], filling each placeholder [`spec/files.json`][files] declares for it. A near-whole copy of the hub's file only drifts from it.
- **No `CLAUDE.md` is carried.** Claude Code reads `AGENTS.md` itself, from the 2.1.281 floor [`docs/host-setup.md`][host-setup] names. The host-safety kit sets it to load `CLAUDE.md` and `AGENTS.md` both, so a stray `CLAUDE.local.md` cannot stop the fleet rules loading. The audit reports a carried `CLAUDE.md` as one to delete where it matches a past hub version, and as one for the maintainer otherwise.
- **`.markdownlint-cli2.jsonc` and `cspell.json`**, which are the mechanical half. A rule nothing checks drifts silently, so a repo that carries the prose authorities without the linter configs has guidance and no gate. Scope a linter's **file set in the workflow** rather than relaxing either config, since `.markdownlint-cli2.jsonc` is carried `verbatim`. A git submodule needs no scoping of its own, because its files belong to another repository and neither lint route reaches them. CI's lint job never fetches a submodule. The local route, `scripts/docker_lint.py`, lints only what `git ls-files` lists, which names a submodule by its one entry rather than by its files. So no config and no `markdown-exclude-globs` line takes an entry for it. A bare linter run over the working tree is not that route, since it reaches a fetched submodule's files.

Then **read** `CODESTYLE.md` and the `GOVERNANCE.md` documentation-style rules, rather than only placing the files. Comment shape, one sentence per line, US spelling and the character rules all govern the code and config you are about to write. None of them are recoverable cheaply afterwards.

**A caution about learning house style from the carried files.** Some carried configuration still holds comment blocks that predate the current rules. So read the rule text as the authority and do not infer style from a file's existing formatting. Where a carried file and the rules disagree, the rules win and the file is a backlog item for the hub.

## 1B. Capture the Source, Before It Changes

**This step applies only when the repo's content comes from a live external system the repo replaces.** The capture is independent of every other step here and runs as early as the source is reachable. It runs ahead of scaffolding where the source is paid for, rented, or scheduled for shutdown. It is the same window-closes shape as steps 0 and 1A, with a harder edge. The harder edge is that a source system is not under version control, so nothing about it can be re-derived once it stops serving.

Capture the source and verify the capture **against the source**. Hold the verification artifacts (a golden URL list, an export manifest of content hashes) as the before-snapshot. Then convert from that rather than from the live system. [`docs/content-import.md`][content-import] holds the three failures that make a capture look complete when it is not. One is an export that omits externally hosted media. Another is a sitemap that is not the URL contract. The third is an HTTP fetch that returns a derivative rather than the original. Each reconciles cleanly against the artifact the source hands you. That is why the verification has to read the rendered pages, a live crawl, and content hashes instead.

## 2. Carry the Baseline Files

After the baseline files are present, commit everything the standup has written on the feature branch so far. Then apply every applicable whole-tree declaration from the fetched hub checkout. That checkout is at `main`, or at `develop` while the repo's registry entry has merged there but not yet reached `main`. Fast-forward the checked-out branch with `git pull --ff-only`, since a fetch leaves an existing local branch where it was. The carry tool resolves the repository through the registry and refuses a shared or dirty target worktree, which is why the commit comes first. It also refuses a `develop` checkout for a repository whose entry has already reached `main`.

```shell
uv run --no-project --script scripts/carry.py check "<Repo>" --target /path/to/worktree
uv run --no-project --script scripts/carry.py apply "<Repo>" --target /path/to/worktree
```

Read every extra-path report before `apply` prunes it. Finish with another `check`. It uses the same comparison as `apply` and must report clean. Then commit the carried tree as a commit of its own. `scripts/carry.py` also creates the root `<name>.code-workspace` when the repository has none, and never edits an existing one.

Copy every [`spec/files.json`][files] entry whose `appliesTo` matches the repo's **selector set**, **adapted, not cloned**. The selector set is the repo's `types` plus its `workflowModel`, `releaseTrigger`, `consumerModel`, and `publicInteraction`. So filtering on type alone silently drops the entries a non-type selector carries ([`spec/scope-model.md`][scope-model] defines the namespaces and how they resolve). The prose files (`CODESTYLE.md`, `README.md`, and the like) describe the repo's own toolchain. So adapt them to reality rather than propagating template specifics verbatim (see the "Adapt before propagating" callout in [`CODESTYLE.md`][codestyle]). That is because a verbatim copy that misdescribes the repo is rejected in review. The baseline covers `WORKFLOW.md`, `version.json`, `.github/dependabot.yml`, `.editorconfig`, `.gitattributes`, `host-tools.json`, the linter configs, and the per-type files (`.vscode/tasks.json` from the language's snippet, `.codecov.yml`, `.dockerignore`, `Docker/README.md`). A repo that takes outside issues also carries `CONTRIBUTING.md`, unchanged. Repository settings and ruleset payloads stay in the hub's `repo-config/` directory.

Carry `AGENTS.md`'s skill-dependency pointer paragraph as one more verbatim unit in this same step, not a separate pass. It is the one naming `scripts/skills_install.py` and where the fleet's Skills live. It reads like boilerplate next to the surrounding text a new repo adapts to describe itself. A repo that carries `AGENTS.md` without it stands up with no path to the fleet's Skills at all. `RESYNC.md` carries the identical instruction for a repo already stood up, so the two procedures agree on what belongs in every copy.

**`version.json` is a file to carry and a floor to choose.** [`WORKFLOW.md`][workflow] D3.3 makes its `version` field the repo's own major.minor floor, with NBGV appending the git height as the patch. So the number carried in with the file is a claim about a release history the new repo does not have. Set it deliberately, at standup, before the first release:

- **A new project starts at `1.0`**, or at `0.1` while it is deliberately pre-release and its consumers are told so.
- **A project with releases behind it keeps its established scheme**, adapted to NBGV rather than restarted. The field carries a major.minor floor and NBGV counts the patch from the git height rather than from where the published sequence stopped. So a floor matching the published major.minor emits a patch counted from that floor's first commit. That patch lands under an existing tag whenever the published patch ran ahead of the height. Raise the minor above the highest published one, which clears the collision and leaves nothing to maintain. Any existing tag counts as published history, a prerelease or non-NBGV tag included. Read its major.minor, ignoring the `v` and any suffix, and set the floor to the next minor, so `0.3` over `v0.2-alpha`. A major-only tag such as `v2` reads as `2.0`, and a tag carrying no version, such as `latest`, sets no floor. `versionHeightOffset` shifts the height instead, at the cost of an offset the repo carries from then on. Either way `nbgv get-version` prints the computed version, and it has to sort above the latest tag before the first release.
- **A repo that ships no package still chooses.** An operational or source-only repo releases a tag and a source archive, which is a published version like any other. So "nothing consumes it" is not a reason to leave the carried number in place.
- **Carry only the fields the repo uses.** `nugetPackageVersion` is packaging configuration for a NuGet publisher, so a repo that publishes no package drops the block rather than carrying a setting nothing reads. `publicReleaseRefSpec` names the repo's own default branch, which D3.2 requires it to agree with.

**This decision is effectively one-way, which is why it belongs here.** Once a repo publishes against a floor, lowering it regresses the released version order. So a floor that was never chosen is kept rather than corrected. Inherited floors are the observed failure, not a hypothetical one. Four config repos, three of them operational, run on a floor none of them picked and have released against it.

**`host-tools.json` is carried at the repo's root, and it is not the fleet declaration.** [`spec/host-tools.json`][host-tools] states what every repo's procedures need and is the hub's to change. The carried root file states what this repo needs **beyond** that. So it is where a tool only this repo uses, or a floor only this repo requires, is declared. [`scripts/host_gate.py`][host-gate] layers the root file over the fleet one, tighten-only. An entry may add a tool, raise a floor, turn an optional tool required, or widen the platforms a tool applies on. It may not lower a floor, turn a required tool optional, or narrow those platforms. Each of those retires a fleet check from inside the repo it protects. A rejected relaxation is reported rather than dropped. A repo with nothing to add carries the stub with an empty `tools` list, the same footing as `OPERATIONS.md`. So the declaration is somewhere a reader finds rather than somewhere they must know to look.

**The carried copy drops the `$schema` pointer, and that is not an oversight to correct.** The schemas are hub-only and no selector carries one. So a relative pointer copied downstream resolves to a path that repo does not have. A schema-aware editor then reports the file invalid for a reason the repo cannot fix. This is settled fleet practice rather than a new rule. This repo's own root `host-tools.json` carries `./spec/host-tools-local.schema.json`, and every downstream copy of that carried file omits the key. Copy the structure and leave the pointer behind.

**Repo-specific content has a declared destination, not a judgment call.** The baseline is what a repo *carries*. Anything the repo knows that the fleet does not needs somewhere to live. Improvising a location per repo is what the destinations in [`spec/section-model.md`][section-model] exist to prevent. Four topical docs take it, chosen by what the content **is**:

- [`CODESTYLE.md`][codestyle]: the repo's language and formatting conventions beyond the carried rules.
- `ARCHITECTURE.md`: how a code repo is built, its module layout, data flow, and design decisions.
- `OPERATIONS.md`: how the repo is run, under the headings `Local Verification`, `Runbooks`, `Backup and Recovery`, `Logs and Debugging`, `Tool Usage`, and `Configuration Layout`. `Local Verification` leads because it is the only pre-merge heading, and it names the part of the repo's contract CI structurally cannot exercise.
- `TODO.md`: the repo's running backlog, per [`spec/readme-structure.md`][readme-structure]. It keeps open work out of the README's section order, where it does not belong and changes on a different cadence from everything around it.

**`OPERATIONS.md` is required on every repo**, not optional, so it appears in the baseline above with `appliesTo: "*"`. It is presence-checked only, the same footing as `README.md` and `HISTORY.md`. So its content is entirely the repo's own. A repo with little to say still carries the file as a stub, meaning those six headings with no content under them. For the stub, this repo's own `OPERATIONS.md` is the worked example. Do not read the `operational` workflow model into the requirement. That is because that selector describes how the checkout is consumed rather than whether the repo has runbooks. It is also because a repo that publishes to a package registry or deploys a site has operational surface under either model. It is the operational analogue of `ARCHITECTURE.md`, and it is where an `AGENTS.md` split puts the repo-specific half. So real runbooks (a deploy procedure, a rollback, a retention policy, a credential rotation) go there rather than into a carried file. It is agent-instruction content, so it takes the inline-link exception the Markdown rules name rather than the reference-style default. `ARCHITECTURE.md` and `TODO.md` stay advisory and are required by no selector. So a repo with nothing to say in one carries no file rather than an empty one.

**A repo whose own stacks or scripts read local runtime credentials from disk documents that under `OPERATIONS.md`'s `Configuration Layout` heading**. The directory follows the repo-scoped secrets convention in [GOVERNANCE.md][governance-repo-scoped-secrets] rather than an ad hoc layout invented per repo.

**`OPERATIONS.md`'s `Configuration Layout` heading also names the repo's trust boundaries where the general classes leave them unclear, and its shared primitives once it has consolidated any.** The first is which concrete inputs are trusted and which are not, per `GOVERNANCE.md` "Trust Boundaries and Hardening Effort". The second is the helper owning each class of operation the repo has consolidated, such as file I/O or reading a secret, per `GOVERNANCE.md` "Design Before Code". A session then starts its search for a primitive there.

Choose the destination while scaffolding rather than after. Repo-specific content left in a carried file is drift, which the audit lists as an undeclared section to reconcile. Reconciling it later means moving prose that downstream readers have already started trusting in the wrong place.

**Wire a local commit hook here, not after the fact.** `.husky/pre-commit` and `.pre-commit-config.yaml` are deliberately excluded from the baseline above (each repo's own formatters make the content repo-owned, per [`spec/divergences.json`][divergences]). So nothing in the carry step above wires one. Copy and adapt the applicable catalog snippet with `catalog/snippets/hub_fetch_run.py` copied into the repo root, then enable it, before the section 5 audit run. An adapted ruff call keeps the snippet's `--extend-exclude ./hub_fetch_run.py --force-exclude`, per `catalog/snippets/pre-commit/README.md`. A repository with a root ruff config also adds `./hub_fetch_run.py` to its `extend-exclude` and sets `force-exclude = true` there, per the same README. Which shape applies, what the gate must cover, and the per-clone enablement steps are all in [`GOVERNANCE.md`][governance] "Running the Linters Locally (Known-Working Invocations)", not restated here. A freshly stood-up repo with nothing wired starts pre-failed on `parity.hooks`.

## 3. Stand Up the Workflows

Implement the Actions that satisfy [`WORKFLOW.md`][workflow] for the repo's type (its section 6 per-type walkthrough). Use the source-only subset for a source-only repo, the file-target leaf(s) for a publishing repo, and the two-workflow shape for an operational repo. Reuse [`catalog/snippets/workflows/`][workflows] as the reference implementation, satisfying the contract by outcome rather than byte for byte.

A caller stub copied from a snippet carries that snippet's minimum known-good hub pin. Resolve each hub `uses:` pin to the latest hub release before committing it, per [`docs/reusable-workflows.md`][reusable-workflows] "Pinning". Dependabot bumps it from there.

**A repository whose validate hook needs a git submodule fetches it through `validate-task.yml`'s `submodules` input**, per [`docs/reusable-workflows.md`][reusable-workflows] "Adopting the Gates". A private submodule also needs a token, which the caller maps to the task's `SUBMODULES_TOKEN` secret. That token reads this repository as well as each private submodule's. Section 1 lists the secret holding it in the entry's `requiredSecrets`, so step 4's `apply` writes it to both stores. Section 0A's visibility check applies before such a repository is public.

**A `homeassistant` repository's validate step runs `hacs/action`, and the checks below fail its first run unless the standup prepares for them.**

- **License.** HACS reads the license GitHub detects on the default branch, `main`, which holds only section 0B's empty root commit until the first promotion. So pass `ignore: license` to `hacs/action`, with a comment naming when it goes. Remove it in the first pull request after the first promotion.
- **Topics.** Set the repository's topics before the first pull request, each one matching the repository's content.
- **Brand assets.** Ship them under `custom_components/<domain>/brand/` before the first pull request.

## 4. Apply Repository Configuration

**Read the remote and the repository before the first `configure.sh` run**. In a standup following section 0B step 5, that run is the secrets-only one, so that step runs this read before it. That is because `configure.sh` is the first command reading the repository itself, where section 2 reads only `origin` and its `develop` branch. The commands follow:

```shell
git remote get-url origin                                 # expect a URL, not an error
gh repo view "<owner>/<repo>" --json nameWithOwner,visibility
```

The placeholder is quoted because an unquoted `<` is input redirection, so the line fails on paste against a file rather than against the repository.

Three conditions fail here, and the two commands together are what separate them:

- **No `origin`.** The checkout has nowhere to push even where the repository exists.
- **No repository.** It surfaces as a resolution error against whatever `configure.sh` calls first. That error reads as a permissions or naming problem rather than as the missing prerequisite it is.
- **The two disagree.** Neither command checks this, so compare the `origin` URL against `nameWithOwner` and confirm they name the same repository.

Each is step 0A's escalation rather than something to work around.

Set the first public-interaction limit by hand on one `collaborators` pilot repository, since `apply` sets none until a committed record says a pilot verified one. Verify there that Copilot, CodeRabbit, Qodo, and Dependabot still work under it. Then commit that record, `repo-config/interaction-verification.json`, through a hub pull request carrying the evidence. Check also that no `collaborators` or `issues` README links a Discussions page. This is `repo-config/README.md` "Public Interaction". Run `repo-config/configure.sh apply "<owner>/<repo>" release --checkout "<feature-checkout>"` (substitute `operational` for an operational repo) from a hub checkout at `main`, naming the repo being stood up and its model. The `<feature-checkout>` is the top level of the target repository's checkout holding the standup's feature branch. With it, `apply` also writes the agent policy files there: `.github/agent-policy.json`, `.coderabbit.yaml`, and `.pr_agent.toml`. It never commits them, so commit them to the standup pull request before it merges. Section 5's `check --ref develop` reads them from `develop`. `apply` refuses, writing nothing, a repository with no entry in the registry it reads. A new entry reaches `main` only at the next hub promotion. Until then, run it from a hub checkout at `develop`, once the entry has merged there. Every other repository's run stays on `main`. Before running `apply`, fast-forward the checked-out branch with `git pull --ff-only`, since a fetch leaves an existing local branch where it was. `apply` applies the fleet settings, Dependabot security features, label set, two rulesets, and the link to the fleet project idempotently. Import the JSON, never hand-build it, per [`docs/repo-config.md`][repo-config-doc]. Once `apply` has created the label set, create the repository's findings ledger, the one open issue labeled `findings-ledger` that the `pr-review-conduct` skill's outcome 4 defines. Skip it where `gh issue list --repo "<owner>/<repo>" --label findings-ledger --state open` already lists one. Otherwise run `gh issue create --repo "<owner>/<repo>" --title "Findings Ledger" --label findings-ledger --body "Review findings that break nothing today, one comment each, per the pr-review-conduct skill's outcome 4."`. Then run `repo-config/configure.sh check "<owner>/<repo>" release` (substitute `operational` for an operational repo) from the same checkout. Both commands need project access on the token, and a token without it fails at this step rather than at any check before it. `apply` also sets every required secret per [`spec/secrets.json`][secrets] (the registry `requiredSecrets[]` list plus the implicit baseline) in the right store(s). It reads each value from that secret's file under `~/.secrets/`. A baseline name and every `requiredSecrets[]` name go in both the Actions and the Dependabot store. A mechanism's names go in the stores its own `stores` list names. Also confirm no forbidden secret is present. The required check binds by name (`Check pull request workflow status job`) and turns green only after the PR workflow has run once. A ruleset requiring a name no run has ever reported leaves the first pull request waiting on a status nothing produces. So this step's full `apply` runs once the standup pull request's first CI run has reported the check, as section 0B step 5 orders it. On an operational repo the `develop -> main` promotion is a pull request too, so the same wait applies there.

For a **private** repo, confirm the owner-level toggle named `Dependabot on self-hosted runners`, which for a user-account owner sits at `https://github.com/settings/security_analysis`, is off, along with `Automatically enable for new repositories` beside it. If self-hosted routing is wanted instead, register a matching self-hosted runner rather than disabling the toggle. Left on with no self-hosted runner registered on the owner, Dependabot's own update jobs queue for up to 24 hours, then get cancelled. Ordinary CI is unaffected throughout. A routed job is visible through the Actions API, carrying `labels: ["dependabot"]` with an empty `runner_name` and no steps. By contrast, a job GitHub's own runners took carries `labels: ["ubuntu-latest"]` with a runner name. [`AUDIT.md`][audit] section 6 carries the query that reads a routed job. GitHub never routes a public repo through this setting, so a public standup is unaffected. A repo standing up from a **partial state** may already carry queued or cancelled jobs from before this check ran. Fixing the toggle does not rerun those. A manual `Check for Updates` click on the repo's own Dependabot page does.

## 5. Verify: Run the Audit

Run [`AUDIT.md`][audit] end to end. Its report is a hub edit like the registry entry, so it lands through a hub pull request of its own into `develop`. That same pull request rewrites each `Planned:` note in the repo's registry entry to the present tense, or removes it. The content is live by then. The audit flags `planned` and `yet` in a `driftNote` as pending work, so a note left behind is caught.

The default reads see the standup only once a promotion carries it to `main`. A new repo's `main` holds only the empty root commit until then. Once the standup pull request has merged into `develop`, verify before that promotion with `uv run --no-project --script spec/audit.py --branch develop "<repo>"` and `repo-config/configure.sh check "<owner>/<repo>" release --ref develop`. A carried file that matches the hub's `develop` canonical but not its `main` is reported as an advisory rather than as drift. The advisory clears at the next hub promotion. A copy that also matches a past `main` revision stays stale drift. The standup's first `reports/<repo>/audit.md` may come from that `--branch develop` run. It quotes the run stamp, which names the override, and states that a re-audit at `main` is owed. That re-audit, run after the promotion with no override, replaces it. An issue tracks the owed re-audit until it lands, as one tracks any residual delta. [`AUDIT.md`][audit] section 8 states the same allowance. The repo is stood up only when it is **conformant** (every applicable check passes) or a hub-committed `reports/<repo>/audit.md` plus an issue tracks its residual deltas. [`AUDIT.md`][audit] section 8 defines `<repo>` in that path. Converge any drift through a Copilot-reviewed target PR ([`AUDIT.md`][audit] section 10), and the maintainer merges. A repo left partially set up and unrecorded is the exact failure this procedure exists to prevent.

## Retiring a Repository

Retire a repository's hub records when the maintainer decides to delete it. The deletion itself is his step, as are the package and secret steps below. A repository that is only archived keeps its entry with `status: "archived"`, per [GOVERNANCE.md "Repository Onboarding and Conformance"][governance-repository-onboarding-and-conformance].

1. Before the deletion, list what goes with it. Move an open issue or a finding another repository still needs. Ask the maintainer what happens to each published package, since a package outlives its repository. Where the repository keeps a `.secrets/` directory, its `.secrets/README.md` names each credential the maintainer revokes.
2. In one hub pull request, remove its [`registry/repos.json`][repos] entry, its `SHORT_NAME_PINS` line in [`spec/validate.py`][validate], and its `reports/<repo>/` directory. Remove its name from each `repos` array in [`spec/divergences.json`][divergences], and remove any row left with an empty array. Where the [conformance matrix][matrix] names it as a shape's reference, write `-` there. Remove its open items in `TODO.md` and `docs/`. Then search the tree for its name, and correct whatever else still treats it as live. A finished item, and a `reason` in that ledger, is history and stays.
3. Search the open issues of the hub and the fleet for its name, and correct each one that still plans work for it.
4. Once that pull request has merged, run `python3 spec/resolve_secrets.py scaffold --dry-run` on every host that holds a secrets directory. Run it from a hub checkout at `develop`, fast-forwarded first. It reads the registry of the checkout it runs from, and lists the files the retired repository leaves on that host as unclaimed. The maintainer then takes the steps below. They come before another repository takes the retired name or short name, since a leftover file would then read as claimed.
   1. Revoke each credential.
   2. On one host with the 1Password CLI, `op`, run `python3 scripts/secrets_sync.py status` from the same checkout. It lists what every 1Password bucket holds, each file titled with its path under the home directory. Several `host-<name>` buckets can hold the same file, and a bucket can hold one that no host still has.
   3. There too, run `python3 scripts/secrets_sync.py archive --bucket "<bucket>" ~/"<title>"` for each file of the retired repository, in every bucket that lists it. `<bucket>` is the name `status` prints, without its leading `Secrets`.
   4. Delete the files on every host. The archive comes first, since a `pull` writes back any file its bucket still holds.
5. Leave `reports/divergences.md` and `reports/workflow-reuse.md` to their next run, which drops the repository from their lists. A `reason` kept in step 2 can still name it there.

A full `spec/audit.py` sweep reports a repository that is live on GitHub and absent from the registry as a `DEFECT`. So until the deletion happens, that finding is expected.

## Onboarding a New Repo Type

When a repo matches no existing type, the work is onboarding a **type**, not just a repo:

1. Add the type to [`spec/project-types.json`][project-types] (`detect[]`, plus `checks` with verdict tiers and intent refs) and any per-type files to [`spec/files.json`][files]. Then add its publish mechanism to [`spec/secrets.json`][secrets] if new. Add the type's token to [`spec/scope-model.md`][scope-model] and the type itself to [`spec/type-model.md`][type-model] in the same change, which that file's own rule requires. A type publishing to a **new destination** also needs the target added to the closed `target` enum in [`registry/repos.schema.json`][repos-schema] and mapped in `targetMechanisms`. Otherwise the first repo declaring it fails `spec/validate.py` with an unknown-target error.
2. Add the reference workflow leaf to [`catalog/snippets/workflows/`][workflows] and document the type's [`WORKFLOW.md`][workflow] walkthrough. A leaf must not be named `build-*-task.yml` unless the type really is a build target. That is because `source-only.detect` is literally "no `build-*-task.yml`" and the name alone would make that declaration false for any repo carrying both.
3. Add the type to the [conformance matrix][matrix] and run the cold-start self-test until a context-free agent stands it up to conformant.

## Self-Test: Cold-Start Conformance

The onboarding docs are sufficient only if a **context-free agent stands up each supported repo shape from them alone**. A shape is the project type(s) plus the workflow model (`operational` is a `workflowModel` overlay, not a `spec/project-types.json` type). Run this whenever the onboarding docs or manifests change, and periodically as a fleet health check:

- For each shape in the [conformance matrix][matrix], task a fresh agent (no prior context) with "Using only this repo's docs, stand up a `<shape>` repo," pointing it at this file.
- Run [`AUDIT.md`][audit] against the result. Record pass or fail, and the first doc gap that tripped the agent, in the [conformance matrix][matrix].
- Iterate the **docs and tooling** (not the agent's memory) until every supported shape stands up cold to conformant. A shape that cannot be stood up cold is a documentation defect, tracked like any other.

The same [`AUDIT.md`][audit] run is the on-demand audit for any known repo, and its report lists deviations and repo-specific deltas. The self-test and the fleet audit are one procedure, pointed at a new repo or an existing one.

<!-- Workflow -->

[reusable-workflows]: ./docs/reusable-workflows.md
[workflows]: ./catalog/snippets/workflows/

<!-- Repo -->

[agents]: ./AGENTS.md
[audit]: ./AUDIT.md
[audit-snippet]: ./catalog/snippets/configs/AUDIT.md
[codestyle]: ./CODESTYLE.md
[content-import]: ./docs/content-import.md
[deploy-site-task]: ./.github/workflows/deploy-site-task.yml
[divergences]: ./spec/divergences.json
[eol-lf-rollout]: ./docs/eol-lf-rollout.md
[files]: ./spec/files.json
[fleet-map]: ./docs/fleet-map.md
[git-commit-conventions]: ./.agents/skills/git-commit-conventions/SKILL.md
[governance]: ./GOVERNANCE.md
[governance-git-and-commit-rules]: ./GOVERNANCE.md#git-and-commit-rules
[governance-operational-repositories]: ./GOVERNANCE.md#operational-repositories
[governance-repo-scoped-secrets]: ./GOVERNANCE.md#repo-scoped-secrets
[governance-repository-boundaries-and-write-safety]: ./GOVERNANCE.md#repository-boundaries-and-write-safety
[governance-repository-onboarding-and-conformance]: ./GOVERNANCE.md#repository-onboarding-and-conformance
[host-gate]: ./scripts/host_gate.py
[host-setup]: ./docs/host-setup.md
[host-tools]: ./spec/host-tools.json
[matrix]: ./reports/conformance-matrix.md
[project-types]: ./spec/project-types.json
[readme-structure]: ./spec/readme-structure.md
[repo-config]: ./repo-config/
[repo-config-doc]: ./docs/repo-config.md
[repo-config-main]: ./repo-config/main.json
[repo-config-readme]: ./repo-config/README.md
[repos]: ./registry/repos.json
[repos-schema]: ./registry/repos.schema.json
[resync]: ./RESYNC.md
[scope-model]: ./spec/scope-model.md
[secrets]: ./spec/secrets.json
[section-model]: ./spec/section-model.md
[spec]: ./spec/
[type-model]: ./spec/type-model.md
[validate]: ./spec/validate.py
[workflow]: ./WORKFLOW.md
