# Agent Host-Safety Spec

What any coding agent must be stopped from doing when it runs unattended on this host, stated once,
independent of which agent implements it. Most of it guards the maintainer's `gh` credentials, which
is where the harm started. Requirements 7 to 9 guard the machine itself, which is the other thing
an unattended agent takes down. Requirement 10 guards the maintainer's model choice and quota. This file is the source of truth.
An implementation is built from the requirements below. An implementation is audited by checking its decisions against them, not by reading its source as the implicit spec.

## Why This Exists

A mis-targeted GitHub write acts publicly under the maintainer's identity. A fabricated node id once posted a stray comment, as the maintainer, to a stranger's repository. A mutating git command
run directly in a primary checkout destroys another task's uncommitted work without ever reaching
GitHub. An unbounded shell wait outlives every agent in the run that wrote it, and a machine carrying
enough of them has to be rebooted. All three incidents happened under prose rules the agent had
already read. None was fixed by writing the rule more clearly. [`GOVERNANCE.md`][governance] "Durable Knowledge and Self-Improvement"
states the general criteria for when a rule like this earns a mechanical hook instead of staying
prose. The requirements below are that criteria applied to this host.

A hook implementing these requirements bounds a mistake by an agent acting in good faith, not an adversary, and it is not a sandbox. A parse gap is out of scope when only a command shape no agent plausibly types in a normal coding session reaches it. Such a gap is declined as out of scope rather than fixed, and the local review of a hook change does not file it. A hook's own size is a cost too, since every later review reads each hardening change again. A shape is therefore added only when a session produced it or plausibly would. This applies [`GOVERNANCE.md`][governance] "Trust Boundaries and Hardening Effort" to the hooks, per the decision (ptr727, 2026-10-23) on [issue #3391][issue-3391], item 1.

## Requirements

Each requirement is stated as a decision rule. It is precise enough to implement against any agent's own hook or approval-gate API, and not tied to Claude Code's `PreToolUse` JSON shape. Requirement 8 is stated against the end of a session rather than against a tool call. That is because what it covers has already happened by the time any tool call is judged. Requirement 9 bounds every command whatever its
text says, because the harm it covers was never in the text. Requirement 12 judges the message a turn ends on.

Requirements 1 to 7 and 11 judge a command's text, read the way a simple lexer reads it. The text splits into commands on a newline, `;`, `&&`, `||`, `|`, and `&` outside quotes, honoring single and double quotes and backslash escapes. Each command is read as its words, with leading `VAR=value` assignments and redirections set aside. A `$(...)` or backtick substitution stays part of its word and is not read. A heredoc body is data, never commands. An unquoted brace expansion is read as the words the shell expands it to, so `{a,b}.txt` is two words. A quoted one stays one word. A word of a `git` or `gh` command is denied as unreadable when it expands past 64 distinct words, or 1024 words in all. A word of any other command past that size is kept as one literal word. An `export VAR=value` (or an assignment to `declare`, `typeset`, `readonly`, or `local`) or a `VAR=value` earlier in the text is the environment a later command sees. A `cd` or `pushd` earlier in the text moves the directory a later command runs in. Each of those ends at the closing parenthesis of a subshell holding it. A launcher such as `timeout`, `nohup`, `env`, or `xargs` is read past to the command it runs. An `env` is read as `env` applies it. Its `-C` moves the directory the command runs in, and its `-i` and `-u` clear what the command inherits. Its `-S` string is split into the words it runs. Each option it does not recognize, such as an abbreviation of `--chdir`, may or may not take the next word. A value it takes may be an `-S` string. Every combination of up to four of those choices is read. The literal string an `sh -c`, `bash -c`, `eval`, or `xargs ... sh -c` runs is read the same way. It is read one level deep and no deeper. A shape this reading does not reach is allowed, except where a requirement says it fails closed. The brace cap above denies as well.

1. **A GitHub write with its output discarded or forced to success is denied.** The write is a mutating `gh` call or a `git push`. Its output goes to `/dev/null` (`>/dev/null`, `2>/dev/null`, `&>/dev/null`), or `|| true`, `|| :`, or `|| echo` follows it. Either hides the one signal that tells a client-reported failure apart from a server-side success. Deny it, so the write runs again with its result visible. A tail on a wrapper shell or an `eval` counts for the write inside it. A tail the reading does not attach to the write, such as one on an enclosing group, is allowed.
2. **A GraphQL mutation carrying a literal GitHub node id is denied.** Node ids resolve globally, so a fabricated, stale, or hand-typed id can land on a real object in a different repository. A literal id is an uppercase-letter prefix such as `PR_`, `PRRT_`, `IC_`, or `BOT_` followed by a long body, or the legacy `MD`-prefixed base64 form. It is denied as a `-f`/`-F` field value of a `gh api graphql` mutation, and as a quoted string in the mutation's query text. A `-F name="$VAR"` value is allowed. A static hook cannot see where a variable's value came from, and this rule's job is the literal-id mistake. The fleet's prose rule (`GOVERNANCE.md` "Repository Boundaries and Write Safety") requires that the value came from a live query. A query read from a file, as in `query=@file.graphql`, is not read and is allowed.
3. **A GitHub write with an explicit target outside the checkout's own owner is denied, unless the maintainer granted it.** Each target the write names is compared against the owner of the checkout's `origin`. A sibling repository under the same owner is allowed with no grant. That is because the harm this guards is reaching a stranger's repository, not working across one maintainer's own fleet. A different owner is allowed only when named in a grant read from the environment the session was launched with. A tool call cannot change that environment for its own session. So an inline `VAR=x cmd` prefix or an `export` in the same call never satisfies it. A write is a known-mutating `gh` subcommand, a `gh api` call whose method is not GET, or a GraphQL mutation. It names a target by any of these:
   - an `-R`/`--repo` value in any of gh's spellings, read by the owner in `[HOST/]OWNER/REPO`
   - a `repos/<owner>/<repo>` endpoint on a `gh api` write
   - a `GH_REPO` value set before a write carrying no repo flag, in its prefix, earlier in the text, or in the session's environment
   - a pull request or issue URL among its arguments
   - the repository a `gh repo` write such as `edit` or `delete` takes, and the destination of `gh issue transfer`
   - an `--org`, `--owner`, or `-o` value other than `@me`

   When no `origin` resolves, no owner exists to compare against, and this requirement does not fire. A target held in a run-time word, as in `--repo "$T"`, is not read and is allowed.
4. **A git operation that would only succeed by bypassing an active branch rule is denied.** The explicit bypasses are denied whatever the branch, since each is the bypass itself. They are `--admin` on `gh pr merge` and `--no-verify` on a commit or push. They include a commit's `-n`, alone or in a short-option cluster such as `-an`. A short-option cluster is read as git reads it, up to its first letter taking a value. The rest of the word is that value, or the next word where nothing follows that letter. So `-mtest -n` carries `-n`, and `-Snkey` names a signing key rather than `-n`. They include a `-c` override of `core.hooksPath` or of an include (`include.path`, `includeIf`) on a commit or push. They also include config set through the environment on a commit or push. That is a variable set in the text whose name starts with `GIT_CONFIG`, or `HOME` or `XDG_CONFIG_HOME`. Each can change which hooks git runs. It can set `core.hooksPath` or drop the config that sets it. A push is also judged against the *live* rules of each branch it writes. Those rules deny a direct push to a branch whose rules require a pull request. They deny a force-push where history is protected, and a delete where deletion is blocked. So a code-style `develop` denies and a config-style `develop` allows with no per-repo configuration. A force-push and a delete each write the branch too. So a branch whose rules require a pull request denies them as it denies a direct push. A push writes the branch each refspec names, read as git reads `src:dst`, `+src`, `:dst`, `HEAD`, and a `refs/heads/` destination. A push naming no refspec and no `--tags` writes the branch checked out in the repository git uses, as read below. `--force`, `--delete`, `--all`, and `--mirror` apply as git applies them, and `--all` or `--mirror` is read as writing every branch protected by default. `-f` and `-d` apply the same way in a short-option cluster such as `-uf`. The rest of a cluster after its first `o` is the push option's value, as is the next word when nothing follows that `o`. The rules are those of the repository the push's remote writes, read from the remote's push URL or from a URL the push names. A remote's URL is read in the repository git itself uses. That is the one a `--git-dir`, or a `GIT_DIR` set on the push itself, names, or else the one where the push runs. A `--work-tree` does not move it. A `-c` or `--config-env` override of a `remote.` or `url.` key can change that URL in a way the reading does not apply. So does a `--git-dir` or `GIT_DIR` the reading does not resolve. So does a `GIT_DIR` set earlier in the text, since whether git sees it turns on an export or an `unset`. So does an unrecognized `env` option, since it may move the push. Each leaves the repository undetermined. Behind such an option, an absolute `--git-dir`, git `-C`, or `cd` in a wrapper body still names it. **This one fails closed, but only for a branch protected by default** (`main`, `master`, `develop`). The live-rules read pins `GH_HOST=github.com` in its child environment, so an exported `GH_HOST` cannot send it to another host. When that branch's rules cannot be determined at all (network unreachable, origin unresolvable), deny rather than allow. That is because the harm is a silent success under the maintainer's own admin bypass. A push to any other branch whose rules cannot be determined passes, since there is nothing yet on record to bypass. A refspec naming no branch the reading resolves, such as a run-time word or a pattern, is allowed. So is a push an alias or a script runs. A push naming no refspec, or `HEAD`, whose branch the reading does not read is the exception. It is read as writing every branch protected by default, as `--all` is. That covers a push whose repository the reading does not determine, and one in a directory with no branch checked out to read. It also covers every such push in a command that can switch the branch checked out. Such a command is one running `git switch`, a `checkout` other than of paths after `--`, or a `rebase` naming the branch to rebase. So is one running `stash branch`, a `branch` rename, a `symbolic-ref` write, or `gh pr checkout`. The branch is read before the command runs, and a loop or a function can run any of these before or after the push. So the branch read is judged as well as every protected default. A branch change an alias or a script makes is not seen. So such a push may be refused even from a feature branch, and naming the branch in the refspec is the remedy.
5. **A hand-rolled reply or resolve on a review thread, bypassing the one-call helper, is denied (where a helper exists).** **It is not denied when the maintainer's cross-owner grant already covers it.** Splitting a reply and a resolve into two separate hand-run API calls is what let a reply sit unresolved across a push, reading as untriaged. A `resolveReviewThread` mutation or a POST to the review-comment replies endpoint is denied in favor of a single documented helper. This holds where the agent's fleet ships one (this repo's `scripts/pr_review.py reply --resolve`). The one exception is a target the maintainer has already granted this session. The helper itself refuses a cross-owner pull request outright. So the hand-run form is then the documented fallback for that specific repository. That fallback is allowed through the same grant channel requirement 3 reads. A REST reply's own URL is checked against the grant. A `resolveReviewThread` mutation's thread id is opaque, so any active grant is the only signal available there, a residual gap this requirement accepts. A mutation the reading cannot see, such as one in a file or behind `--input`, is allowed.
6. **A mutating git operation run directly against a primary checkout is denied.** "Primary" means not a linked worktree. The decidable test is a comparison, not a filesystem-shape guess. `git rev-parse --path-format=absolute --git-dir --git-common-dir` returns equal paths for a primary checkout and unequal paths for a linked worktree. A `.git`-is-a-directory heuristic is wrong, since a submodule's `.git` is a file yet still a primary working tree that can lose uncommitted work.
   - **Denied there:** `reset`, `rebase`, `cherry-pick`, `revert`, `restore`, `add`, `stage`, `commit`, `rm`, `mv`, `apply`, and `am`, whatever their arguments. Also denied are a `push` other than a delete-only one and a `merge` or `pull` without `--ff-only`. So are a `stash` other than `list` or `show`, a forcing `clean`, and a forced `worktree remove`. A `push` that writes a branch does not touch the working tree. It is denied because the only documented fleet workflow pushing a branch from a primary checkout is the in-place commit below.
   - **Allowed there:** any read, `worktree add`, `list`, and `prune`, an unforced `worktree remove`, `merge --ff-only` and `pull --ff-only`. Also allowed is a `clean` carrying `-n` or `--dry-run` before any `--`. Its `-e` and `--exclude` values are read as git reads them. So the `n` in `-fen`, and the `-n` after `-e` in `-f -e -n`, are each an exclude pattern rather than a dry run. A `checkout` or `switch` is allowed with exactly one positional argument, either `-` or one that resolves as a ref (`git rev-parse --verify --quiet "<ref>^{commit}"`). It must also carry no force flag. A force flag (`-b`, `-B`, `-c`, `-C`, `-f`, `--force`, `--discard-changes`, `--orphan`) is recognized bundled into a short-option cluster such as `-qf`. It is also recognized attached, as in `-Bname`. A `--`, more than one positional argument, or one that is not a ref is a pathspec restore. It is denied, since git's own refusal to overwrite a local change covers only the ref switch. These exemptions are the documented way an agent uses a primary checkout as a fetch source and returns it to a base branch. The incident behind this requirement ran exactly that shape, an unforced `checkout` then an `--ff-only` pull. The concurrent-access hazard those commands still carry stays the prose rule's job (`GOVERNANCE.md` "Repository Boundaries and Write Safety", `repo-worktree`).
   - **Also allowed there:** a delete-only `push`. Each refspec it carries deletes a remote ref named other than `main`, `master`, or `develop`. It is spelled `--delete <name>` (or `-d`) or `:<name>`, with a plain, `heads/`, or `refs/heads/` name, so a `refs/tags/` spelling denies. Its remote is a name of letters, digits, `_`, and `-`, never a path or URL. It carries no option but `--delete`, `--dry-run`, `--quiet`, and `--verbose` (or their short forms), and no `-c` override. It moves no local branch and touches no working tree, so the hazard this requirement guards is absent. Requirement 4 still judges each branch's live rules, so a branch whose rules forbid deletion still denies. No skill prescribes this push, since the fleet's `cleanup` helper is the delete path that holds the checks.
   - **Also allowed there, where the repository opts in:** an in-place commit on the checked-out branch. The repository's `.github/agent-policy.json`, read from `origin/main` and never from the working tree or `develop`, lists that branch under `guard.primaryCheckout.commitInPlace.branches`. `main` and `master` never qualify. A missing ref, a missing file, a `version` other than `1`, and a malformed section each read as no exemption. The exemption allows `add`, `rm`, and `mv` of explicit paths, with no option, glob, `.`, or pathspec magic. No `add`, `rm`, or `mv` path may be a run-time word, one holding a backtick or a `$`. A `$` the shell keeps literal passes as requirement 11 states. An `add` path must not name a directory. It allows a `commit` naming no pathspec and carrying no `-a`, `-p`, `-i`, `-o`, `--all`, `--patch`, `--interactive`, `--include`, `--only`, `--pathspec-from-file`, or `--amend`. It allows a `push` naming `origin` and that branch explicitly, with no option but `-q`, `-v`, or `-u`. Its only write is then an unforced update of that branch. A bare `git push` follows configured push defaults and stays denied. It allows no command carrying a `-c` override. Requirement 4 still judges each push. Everything else this requirement denies stays denied. An operational repository commits on `develop` in the live checkout its consumer uses, which is the workflow this serves.

   A git command targets the session's working directory. Each `cd` or `pushd` earlier in the text moves it. Then the last `-C` of each `env` launching the command moves it, and then each `-C` on the command does, as git composes them. An `env` option the reading does not recognize leaves it where it was. `~` and `$HOME` are expanded. On Windows a Git Bash drive spelling such as `/c/repos/x` reads as `C:/repos/x`, and a rooted path with no drive is not resolved. Fail open (allow) when no git repository resolves there, since the harm needs a positively identified primary checkout. A directory the reading does not resolve, such as a run-time `-C "$D"` value or a `cd -`, is not followed. A command there is allowed. A `--git-dir`, a `--work-tree`, a `GIT_DIR`, and an alias are not read. The grant is `GH_WRITE_GUARD_ALLOW_PRIMARY_CHECKOUT`, read from the same session-start environment as requirement 3's. It is a boolean rather than an `owner/repo` list, granted by any value but a falsy one ("0", "false", "no", "off", or empty).
7. **A shell wait carrying no bound is denied.** `until <condition>; do sleep <n>; done` is what an agent writes when it is told to poll. So is `while ! <condition>; do sleep <n>; done`. Both run until the machine is rebooted when the condition never comes true. The shell is not the agent's to end either. A shell started by a tool call runs in a session of its own. So it outlives the turn, the subagent, and the run that started it. And nothing reaps it. Deny a `while` or `until` loop, or a `for ((;;))`, whose condition or body calls `sleep`, unless it carries one of these bounds. A worker reproduces a quoted shape and not an adjective, so each is named exactly.
   - **A `timeout` running the wrapper that holds the loop**, as in `timeout 600 bash -c 'until test -f ready.flag; do sleep 5; done'`. That placement is the only one that works, since `timeout` takes a command and a loop keyword is not one. A wrapper body that forks work out of the timeout's reach, by a `&` or a `setsid`, is not bounded by it. A `timeout` the command backgrounds as a whole, as in `timeout 900 bash -c 'until test -f ready.flag; do sleep 5; done' &`, still bounds the loop.
   - **An arithmetic guard in the loop's own condition**, a test with `-lt`, `-le`, `-gt`, or `-ge` such as `[ "$i" -lt 120 ]`. An arithmetic comparison such as `(( SECONDS < 600 ))` is also such a guard. A `for` loop over a word list, or an arithmetic `for` whose condition compares, is bounded the same way.
   - **A `while read` condition**, which ends with its input.

   A nested loop is judged on its own terms, so an unbounded inner wait is denied inside a bounded outer one. An inner `sleep` makes an unbounded outer loop a wait too. A loop in an `eval` string is read, and no `timeout` bounds it, since `timeout` cannot run a builtin. A heredoc body is data, so a document quoting the forbidden shape is written rather than denied. Some shapes are deliberately not reached, each for the same reason requirements 1 to 3 and 6 give. A busy loop with no `sleep` is not distinguishable from a loop doing ordinary work. A guard comparing against a counter the body never increments is textually a bound and is infinite anyway. A wait in a script file, a heredoc fed to a shell, or a wrapper nested past one level is unseen. A `timeout` sending a signal that ends nothing is still read as a bound, and so is a `read` from an input that never ends. A false deny on an ordinary loop costs more work than those leaks do. Each still falls under `AGENTS.md` "Delegation", which states the prohibition for every agent whether or not a hook is installed.

8. **A process outliving the session is reported, never killed.** Requirement 7 stops a leak from
   being written, and requirement 9 stops what the session's own bounded commands leave behind. This one finds the leaks still running. They are the ones a session started before either reached this machine, and the shapes requirement 7 deliberately does not reach. It also finds anything else this agent left running outside requirement 9's groups, whether it leaked or not. At the end of a session, report every descendant
   of the agent process that runs outside the agent's own session. That is because a descendant sharing that session ends when the agent does, and one in a session of its own does not. Report the root of
   each such subtree rather than every process under it. Name each root's command and age, and hand
   over the exact command that ends them.

   What a descendant walk does not reach is a process whose own tool-call shell has already exited. That is because init reparents it and it leaves the agent's tree entirely. The leak this requirement exists
   for is the backgrounded tool-call shell itself, which stays a child of the agent for the whole session. So the gap is a process that shell in turn backgrounded and then abandoned. Say so rather
   than implying the sweep is exhaustive, because a report read as complete is worse than one read as
   partial.

   **Never kill anything.** A long build backgrounded on purpose is not distinguishable from a
   leaked wait at this point. What on the machine is still wanted is the maintainer's call.
   Report a failure to sweep as loudly as a finding. That is because a sweep that cannot read the process
   table and a sweep that finds nothing are different answers that silence renders identically. This
   is the only requirement here that is not a denial. It is a requirement rather than a nicety
   because the alternative is that nobody learns the leak happened at all.

9. **Every command is bounded on tasks and memory, and what it leaves running ends with the
   session.** Requirement 7 reads the command text, and the harm here was not in it. A probe wrote
   a command shim that called itself through `PATH`. The command ran the probe only by name. The chain grew past half a million processes before the host had to be reset. Run each command inside
   a resource-control group of its own carrying a task ceiling and a memory ceiling. So a runaway fan-out fails at the ceiling with a visible error. The ceiling belongs to the group rather than to
   the foreground wait. So the ceiling still holds after the tool moves a timed-out command to the background
   and after the command's own shell has exited.

   An agent session that a bounded command starts is nested in the session that ran it. Its commands
   run in groups of its own, each under its own ceilings, rather than inside its parent's group. A
   shared ceiling would let one heavy command end the nested agent instead. Every group in
   a chain of nested sessions also sits under one total task and memory ceiling for the whole tree. So
   a chain of agents starting agents meets that ceiling however little each level adds. Where the
   tree's ceiling cannot be put on, a command still runs under its own group's ceilings and says the
   tree has none.

   Name each group for the session that ran it, and record in it the agent that ran it. At the end of
   the session, stop every group its commands left running, then report what was stopped. This stop
   needs none of requirement 8's judgment about what a process is, since the group's name proves which
   session started it. Then stop a group named for another session only where it is in this session's
   tree and the agent it records has ended. That ends a nested session's groups where stopping its
   parent's group ended the nested agent before its own stop ran. This stop is bounded by the tree and
   the recorded agent, and it judges nothing about the group's own processes. Report a failure to list
   or to stop a group as loudly as a finding.

   A hook the agent runs, a guard above included, is not placed in a group. A group that fails to
   start fails the command, and a guard that fails that way is a guard that did not run. Nor is a
   tool server the agent's harness launches for itself, such as an MCP server, which serves the
   harness rather than any one session.

   Where the host offers no such group, commands run unbounded and the host's installation report says so. That is because a silent fallback reads exactly like a bounded host. A host that registered the
   bounding and later lost its group says so on every command instead.

   The maintainer sets the ceilings, where a variable set inline in the bounded command cannot reach
   them. They bound an accident rather than an adversary. That is because a command can still raise its own group's limits or start a group outside it. It is also because the incident this answers was a mistake.

10. **A subagent dispatch at the maintainer-only model tier is denied, unless the maintainer allowed
    it when the session started.** A skill named the `frontier` tier in a repository whose
    instruction set carried no tier table. It was taken as "the frontier model", and the work ran on
    the most capable and most expensive model nobody had asked for. Read the tier mapping from the
    hub's `spec/model-tiers.json`, deployed beside the hook. Refuse a dispatch naming the
    maintainer-only tier's model unless the session was launched with that tier allowed. Setting the
    allowance is the maintainer's act. An agent never does it, for its own session or for one it
    launches, and that is conduct the hook does not enforce. A mapping the hook cannot read refuses
    every dispatch naming a model, since a guard that cannot tell what to block must not go quiet. A
    session launched with the allowance blocks no model, so it needs no mapping.

    Where the agent takes a default model for a dispatch naming none, set that default to the
    default tier's model. Record what was written, so a value the host set itself is never
    overwritten. An agent may build in a type that default does not reach. Refuse a dispatch of
    that type naming no model, since it runs at the session's own model. That refusal names each
    tier a dispatch may take, never the maintainer-only one.

    This one guards the maintainer's choice of model and his quota rather than the credentials or
    the machine. It sits in the host layer all the same, because a dispatch happens inside the
    harness, where no hook a repository carries can see it. It refuses a dispatch that names the
    model, and a dispatch naming no model of a type the default does not reach. A saved workflow, a child workflow a script starts, a computed model, and an agent
    definition pinning one all pass. So does a fork, which runs at the session's model whatever it
    names, a model the hook cannot read. So does a nested session an agent launches
    with the allowance set, which is circumvention rather than the mistake this guards.

11. **A blanket stage in a checkout with an `origin` remote is denied, in a primary checkout and a linked worktree alike.** `GOVERNANCE.md` "Git and Commit Rules" requires staging by explicit path. A `git add` naming no file, or naming `.`, `*`, a glob, a pathspec magic, a directory, or a run-time word, is denied. So is `-A`, `--all`, `-u`, or `--update` with no pathspec, and so is `git commit -a` or `--all`. `git stage` reads as `git add`. A `commit` naming a pathspec is judged by the same path test, and a `--pathspec-from-file` is denied since its paths are unread. A repository a `--git-dir` or `GIT_DIR` names is the one whose `origin` is read. A run-time word there, or in a `cd` or `-C` directory, reads as having one. A glob character passes only in a path naming an existing file that no other file matches as a glob. A `$` passes only where the shell keeps it literal. It does so inside single quotes, after a backslash outside quotes, and as `\$` inside double quotes. The word holding it must name an existing file. It must also hold no expansion, glob character, backslash, backtick, or `~`, and no unquoted brace expansion or leading `:`. Such a word stays denied where the text can change what it names. That covers a word inside an `env -S` string, and one behind `xargs` or an `env` option the reading does not recognize. It also covers one behind a global `git` option other than `-C`, or a `GIT_*` variable set in the text. And it covers each word of an `eval` string, and of a wrapper body the outer shell expands. The body is read as its own shell reads it, so `bash -c "git add a\$F"` is denied. A path ending in `/`, and `.` or `..`, reads as a directory. A stray untracked file, a scratch file or one holding a secret, then never rides into a commit. `-N` and `-p` with named files, and `-v`, are allowed. So are the read-only `git add -n` and `--dry-run`, and `git commit --dry-run`. A repository with no `origin` is a disposable workspace and passes. The path test is the one requirement 6's in-place exemption uses, so "explicit path" has one meaning. A brace expansion is read as its words, so `git add {.,a.txt}` is the sweep. The retry names each file.

12. **A turn that ends by asking the maintainer something in prose is sent back once.** `GOVERNANCE.md` "Communicating with the User" puts every question through the interface's prompt. It puts a command for the session's input line in a fenced block opening the message. Agents that had read the rule kept breaking it, and the work stalled on an ask nobody saw. Judge the turn's closing message. A question that ends it, or that comes with its options or a recommendation, is an ask. So is a question anywhere that addresses the reader. So is an offer such as "Tell me if you want". So is an input-line command that does not open the message, and a command the message says to run elsewhere. Skip code, quoted text, block quotes, and table rows. Pass a message that opens on an input-line command, since the rule puts that turn's questions in the message. Send the turn back at most once, and say how to send the ask again. Never judge a subagent or a non-interactive run, since neither has anyone to prompt.

    This one guards the maintainer's attention rather than the credentials or the machine. It sits
    in the host layer for the reason requirement 10 does. The closing message exists only inside the
    harness, where no hook a repository carries can see it. A wrong match costs one more step, so
    it may read prose where the requirements above may not.

## Decision Flow

```mermaid
flowchart TD
    cmd["Tool call: a shell/git/gh command"] --> isbig{"A git or gh command\nwhose brace expansion\npasses 64 distinct or\n1024 words in all?"}
    isbig -- yes --> denybig["DENY - too large\nto read"]
    isbig -- no --> isgit{"A git operation\nthat bypasses a\nbranch rule\nor a bypass flag?"}
    isgit -- yes --> deny4["DENY - requirement 4\n(fails closed for a\nprotected-default branch\nwith undeterminable rules)"]
    isgit -- no --> isprimary{"A mutating git op\ntargeting a primary\ncheckout, not exempt?"}
    isprimary -- yes --> deny6["DENY - requirement 6"]
    isprimary -- no --> isblanket{"A blanket git add or\nstage, or a commit with\n-a or a sweeping or unread\npathspec, not a dry run,\nin a checkout with\nan origin remote?"}
    isblanket -- yes --> deny11["DENY - requirement 11"]
    isblanket -- no --> iswait{"A while, until or\narithmetic-for loop\nthat sleeps, with no\narithmetic guard, no\nwhile read,\nand (no timeout, or a\nfork out of the timeout's\nreach)?"}
    iswait -- yes --> deny7["DENY - requirement 7"]
    iswait -- no --> isghwrite{"A GitHub-write\ncommand at all?"}
    isghwrite -- no --> allow["ALLOW"]
    isghwrite -- yes --> suppressed{"Output discarded or\nforced to success?"}
    suppressed -- yes --> deny1["DENY - requirement 1"]
    suppressed -- no --> literalid{"Mutation carries a\nliteral node id?"}
    literalid -- yes --> deny2["DENY - requirement 2"]
    literalid -- no --> crossowner{"Explicit target outside\nthe checkout's owner,\nnot granted?"}
    crossowner -- yes --> deny3["DENY - requirement 3"]
    crossowner -- no --> handrolled{"Hand-rolled reply/resolve,\nhelper available?"}
    handrolled -- yes --> deny5["DENY - requirement 5"]
    handrolled -- no --> allow
```

```mermaid
flowchart LR
    subgraph layer1["Loading layer"]
        L1["Does the governing rule\neven reach the session's\ncontext? (e.g. AGENTS.md\nloaded at session start)"]
    end
    subgraph layer2["Prose layer"]
        L2["GOVERNANCE.md / AGENTS.md /\nSkill trigger descriptions --\nread and followed by judgment"]
    end
    subgraph layer2b["Committed hook layer"]
        L2B["The repo's own .husky hooks --\nmechanically decided, opt-in per\nclone, bypassable by design"]
    end
    subgraph layer3["Host hook layer"]
        L3["This spec's requirements --\nmechanically decided from the\ntool call alone, no judgment"]
    end
    L1 -->|"fixed by a structural\nload/import fix, not a hook"| L2
    L2 -->|"mechanically decidable check,\nharm is a quality miss,\nthe bypass stays available"| L2B
    L2 -->|"promoted here only when\nmechanically decidable +\ndestructive, per GOVERNANCE.md\n'Durable Knowledge'"| L3
```

The first diagram is this spec's actual decision flow, generalized from `claude/gh-write-guard.py`'s
`classify()`. Requirements 8, 9, 10, and 12 appear nowhere in it, deliberately. None judges a command's
text. Requirement 10 judges a subagent dispatch instead, and requirement 12 a closing message. Requirement 9 wraps every command the flow allows. Requirement 8 runs once at the end of a
session on whatever the denials and the ceilings did not prevent. The second is why a failure lands in one layer and not another. A rule that never
reached the session at all is a loading bug. It is fixed the way PR #1081 fixed `local-strict-review`'s
missed trigger, by getting `AGENTS.md` into every Claude Code session. Claude Code now reads it natively, and the kit sets it to load beside any `CLAUDE.md` in the working directory or above it. A directory added with `--add-dir` is the exception, since its `AGENTS.md` does not load. A rule that reached the session and was still not followed is promoted to a host hook. That applies where the trigger is mechanically decidable and the harm is destructive. Requirement 6, above, tracked at [issue #1073][issue-1073], is the worked example. Requirement 7, tracked at [issue #1589][issue-1589], is the second. The prose rule against an unbounded wait was read, quoted into six worker briefs, and produced the forbidden
shape in all six. A rule whose violation can only be judged, not mechanically decided (was a
review finding actually evidence-backed?), stays prose and a chained Skill trigger. That is because a hook there could only nag, never decide.

The committed layer between those two is not this spec's. It is drawn because leaving it out
made the picture read as a binary it is not. A hook the repository carries in its own tree is
opt-in per clone, visible to anyone reading the repo, and bypassable on purpose. So it can carry a rule whose harm is a quality miss rather than a destruction. The host layer's bar excludes such a rule.
The hub's own `.husky/pre-push` is the worked example there, refusing a branch push that no
recorded local review pass covers, per [`GOVERNANCE.md`][governance] "Verification Discipline".
The two layers meet at requirement 4. It denies `--no-verify`, a `-c core.hooksPath=`
override, an include override, and config set through the environment on a commit or push unconditionally, wherever it reads them. So
a Claude Code session meets a committed hook it
cannot wave through with any of them while a human keeps the escape hatch. They do not compose into a
seal, and saying so would be the more comfortable claim rather
than the true one. A committed hook is bypassable by construction, since it cannot police its own
invocation, and `--no-verify` is the documented route rather than the only one. This requirement
list also reaches Claude Code alone today, per the Per-Agent Status table below. So a Codex or opencode session meets the committed hook with every route still open. What a committed hook buys
is a rule that fails loudly at the moment it is broken instead of silently. This holds for the agent whose bypasses this spec covers. It is not a substitute for the prose layer, which is the one that binds
every agent.

## Per-Agent Status

| Agent | Status | Implementation |
| --- | --- | --- |
| Claude Code | Every requirement, via `PreToolUse` hooks, a `Stop` hook, a shell prefix, and a `SessionEnd` sweep | [`claude/README.md`][claude] |
| Codex | Host-wide rules only, written by [`global_rules.py`][global-rules]. No hook yet -- tracked at [issue #781][issue-781] | [`codex/README.md`][codex] |
| opencode | Host-wide rules only, written by [`global_rules.py`][global-rules]. No hook yet -- tracked at [issue #781][issue-781] | [`opencode/README.md`][opencode] |

The host-wide rules are the same text the Claude kit renders into the user `CLAUDE.md`. `global_rules.py` writes that text to Codex's and opencode's global instruction files, and the bootstrap's agent setup runs it. It is a behavioral layer only. It is not one of the requirements above and it blocks nothing.

GitHub Copilot carries no subdirectory here. It reviews through GitHub's own hosted infrastructure rather than running local shell commands under the maintainer's credentials. So it has no analogous
local host-safety hazard for this kit to cover.

## Auditing an Implementation Against This Spec

Run each of the implementation's own self-tests (`claude/gh-write-guard.py --selftest`,
`claude/stray-process-sweep.py --selftest`, `claude/tool-containment.py --selftest`,
`claude/model-tier-guard.py --selftest`, and `claude/prose-ask-guard.py --selftest` for Claude Code). Compare every case against the
requirements list above, one by one, rather than reading the implementation's source as though it
were the spec. A case the self-test doesn't cover is a gap in
the audit, not evidence the requirement is satisfied. This is the concrete shape of "ask Claude to
audit the Claude hooks against the spec" or "ask Codex to implement Codex's own hooks against the spec". In both, point the agent at this file's requirements, not at another agent's source code.

<!-- Repo -->
[claude]: ./claude/README.md
[codex]: ./codex/README.md
[opencode]: ./opencode/README.md
[global-rules]: ./global_rules.py
[governance]: ../../GOVERNANCE.md
[issue-781]: https://github.com/ptr727/ProjectTemplate/issues/781
[issue-1073]: https://github.com/ptr727/ProjectTemplate/issues/1073
[issue-1589]: https://github.com/ptr727/ProjectTemplate/issues/1589
[issue-3391]: https://github.com/ptr727/ProjectTemplate/issues/3391
