# Host Setup

What a machine needs before it can be worked in, and the tooling that puts it there. [`docs/host-setup.md`][host-setup] is the contract, meaning which tools a host must provide and why each floor exists. This directory is how a host comes to satisfy it.

## What Is Here

- [`bootstrap.sh`][bootstrap] stands a Debian or Ubuntu host up from nothing. It is the one file fetched on its own, because a host with no git and no checkout is what it exists to fix. It fetches this repository and runs the tooling from that tree.
- [`bootstrap.ps1`][bootstrap-ps1] does the same for native Windows. It runs under Windows PowerShell 5.1, the version every fresh Windows host guarantees. It hands off to PowerShell 7 once it has found or installed it, since every script it drives requires that version.
- [`menu.sh`][menu] is a human-facing front end over this repository's tooling: the host actions above, plus the repo-level tools ([`spec/audit.py`][audit-runner], [`scripts/carry.py`][carry], [`scripts/build_dist.py`][build-dist]). Those tools are of the kind most of this repository authors for an agent following instructions rather than for a person choosing from a menu.
- [`menu.ps1`][menu-ps1] is the same front end for native Windows, over `host-setup\windows\` instead. It runs under Windows PowerShell 5.1 and hands off to PowerShell 7 the same way `bootstrap.ps1` does. It adds menu entries with no Linux peer, such as reporting the WSL platform through `setup-wsl.ps1` and cleaning `Path` through `upgrade-host.ps1 -CleanPath`.
- [`linux/`][linux] holds the tooling itself, for Debian and Ubuntu based hosts, Proxmox and WSL included. `install-tools.sh` installs and upgrades the host tools, and `upgrade-host.sh` upgrades the packages of the current release or moves to the next one. `setup-github.sh` configures the SSH key, git, and commit signing. `install-agents.sh` keeps the user's installed coding-agent tools current, and `install-skills.sh` drives the hub's skills installer from the same tree. `install-safety-kit.sh` drives the Claude Code safety kit installer from that tree, and `install-global-rules.sh` writes the host-wide rules for Codex and opencode. `restore-secrets.sh` pulls named secret buckets into the user's home.
- [`windows/`][windows] holds the tooling for native Windows, through `winget` and PowerShell 7. `install-tools.ps1` installs and upgrades the host tools, and `upgrade-host.ps1` upgrades the winget packages, updates the WSL platform, and removes dead and duplicate `Path` entries. `setup-github.ps1` configures the SSH key, git, and commit signing. `setup-wsl.ps1` installs a WSL distribution and reports the Docker Desktop integration. `install-agents.ps1` keeps the user's installed coding-agent tools current, and `install-skills.ps1` drives the hub's skills installer from the same tree. `install-safety-kit.ps1` drives the Claude Code safety kit installer from that tree, and `install-global-rules.ps1` writes the host-wide rules for Codex and opencode. `restore-secrets.ps1` pulls named secret buckets into the user's profile.
- [`agent-safety/`][agent-safety] holds the host-safety guards, deployed per machine and per account.

## Standing a Host Up

Three lines, on a Debian or Ubuntu host that has nothing:

```shell
sudo apt-get update && sudo apt-get install -y curl ca-certificates tar
curl -fsSLo bootstrap.sh https://raw.githubusercontent.com/ptr727/ProjectTemplate/main/host-setup/bootstrap.sh
bash bootstrap.sh
```

Downloaded and run rather than piped into a shell, for three reasons. Standard input stays a terminal, so the menu can ask. The file is readable before it runs anything with root's authority, which matters more here than anywhere else in this repository. And a re-run on a console reached over IPMI costs one line rather than a re-paste.

Piping it is still detected: with no action and no terminal it reports rather than guessing, and prints the three lines above as the remedy.

A Debian host installed with a root password may have no `sudo`, and its first account is left outside the `sudo` group. The first line stops on such a host. Give the account `sudo` once with one root step. Then log out and back in so the new group takes effect. Start again from the first line. The login form `su -l` is needed, since plain `su` keeps the account's `PATH` and `usermod` is then not found. Replace `<account>` with the login name of the account that will do the work:

```shell
su -l root -c 'apt-get update && apt-get install -y sudo curl ca-certificates tar && usermod -aG sudo "<account>"'
```

Run the bootstrap as that account rather than as root, since it sets up git and GitHub for whichever account runs it.

```shell
./bootstrap.sh --report                 # what each tool would do, changing nothing
./bootstrap.sh --host --yes             # sudo cache, packages, tools, git and GitHub, unattended
./bootstrap.sh --ref develop --report   # run the tooling as it is on develop
./bootstrap.sh --help                   # every action and option
```

Three lines as well, on a native Windows host that has nothing, pasted into a stock `powershell.exe` console:

```powershell
[Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12
Invoke-WebRequest -UseBasicParsing -Uri https://raw.githubusercontent.com/ptr727/ProjectTemplate/main/host-setup/bootstrap.ps1 -OutFile bootstrap.ps1
powershell -ExecutionPolicy Bypass -File bootstrap.ps1
```

The first line is the Windows counterpart of installing `curl`. A fresh console's default TLS floor can predate 1.2, which every host this fetches from requires. The third runs under the `powershell.exe` a fresh host guarantees rather than `pwsh`. That is because `bootstrap.ps1` finds or installs PowerShell 7 itself and hands the rest of the run to it. `-ExecutionPolicy Bypass` clears both the default `Restricted` policy and the mark of the web `Invoke-WebRequest` leaves on the file, in one flag.

```powershell
.\bootstrap.ps1 -Report                # what each tool would do, changing nothing
.\bootstrap.ps1 -Host -Yes              # packages, tools, git and GitHub, unattended
.\bootstrap.ps1 -Ref develop -Report    # run the tooling as it is on develop
.\bootstrap.ps1 -Help                   # every action and option
```

One action brings a host's coding agents fully current, and one reports whether they are. The setup upgrades the agent tools already installed and installs the fleet skills. It installs the Claude Code safety kit where Claude Code is present. It writes the host-wide rules to the global instruction file of each of Codex and opencode that is installed. `--host` and `--dev` end with the same setup. `--dev` also installs `claude`, `herdr`, and `cswap` where they are missing, right after the upgrade and before the skills step. The skills step then finds `claude` and registers its marketplace. `--dev` also adds the optional host tools, `mc` among them on Linux, though not the older .NET SDK lines. Those install only when `dotnet` is named, as `install-tools.sh --install --optional dotnet`. Codex and opencode get rules but no hooks yet, since their hook installers are not built.

```shell
./bootstrap.sh --agent-setup            # upgrade the agent tools, install skills, the safety kit, and the rules
./bootstrap.sh --agent-status           # read-only: which of those steps is not current
./bootstrap.sh --agent-setup --dry-run  # what the setup would run, changing nothing
```

```powershell
.\bootstrap.ps1 -AgentSetup
.\bootstrap.ps1 -AgentStatus
```

A running agent session keeps the rules it started with. Restart agent sessions after a setup to load the new hooks and rules. The menu offers the same two actions as "Report agent setup" and "Update agent setup". Either action also takes `--from-tree PATH` (`-FromTree` on Windows) from a hub checkout. That runs from the tree in place instead of fetching one. `--agent-setup` then registers the checkout rather than the kept tree, and `--agent-status` only reports and registers nothing. Where Claude Code already holds a registration for another existing directory, the skills installer leaves it. It prints the command that moves it, so run that to point the plugin at the checkout.

A rebuilt host can restore its secret files before it is stood up. `--secrets LIST` (`-Secrets` on Windows) takes bucket names separated by commas, each of lowercase letters, digits, and hyphens that start with a letter or digit. On its own it installs `op` and the interpreter, and pulls exactly the named buckets into the home directory, through [`scripts/secrets_sync.py`][secrets-sync] from the fetched tree. Nothing is derived from the host name or a file prefix. Given with `--host` or `--dev`, it is a step of that stand-up rather than a second action. It runs after the tools step and before the GitHub step. A restored `~/.ssh/id_ed25519` is then the key `setup-github.sh` keeps, so a key already registered with GitHub needs no paste. With any other action it is refused, and so it is as root, since the sync refuses root. The sync prompts and needs a terminal on stdin to write, so `--yes` answers its confirmation and does not replace the terminal. `--dry-run` prints what each step would run. The restore hands it to the sync, which still signs in to `op` to read the vaults. With `op` installed and no account configured it refuses, since enrolling one would change the host. A dry-run stand-up then ends at the restore step. The sync's own `status` shows what a bucket holds before a restore.

```shell
./bootstrap.sh --secrets alpha,beta           # install op, pull two buckets into this home
./bootstrap.sh --host --secrets alpha         # restore a bucket before the GitHub step of a stand-up
```

```powershell
.\bootstrap.ps1 -Secrets alpha,beta
.\bootstrap.ps1 -Host -Secrets alpha
```

Each tool also runs on its own, on a host that already has a checkout:

```shell
host-setup/linux/install-tools.sh          # report
host-setup/linux/install-tools.sh --install
host-setup/linux/upgrade-host.sh --status
host-setup/linux/setup-github.sh --status
```

On native Windows, in PowerShell 7:

```powershell
host-setup\windows\install-tools.ps1          # report
host-setup\windows\install-tools.ps1 -Install
host-setup\windows\upgrade-host.ps1 -Status
host-setup\windows\setup-github.ps1 -Status
host-setup\windows\setup-wsl.ps1 -Status
```

## The Human Menu

`menu.sh` is fetchable on its own too, the same three-line shape as `bootstrap.sh`, and it also runs directly from a checkout that already has one:

```shell
curl -fsSLo menu.sh https://raw.githubusercontent.com/ptr727/ProjectTemplate/main/host-setup/menu.sh
bash menu.sh
host-setup/menu.sh   # from a checkout of this repository, or of any other repo in the fleet
```

`menu.ps1` is its Windows counterpart, fetchable the same way and pasted into a stock `powershell.exe` console:

```powershell
[Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12
Invoke-WebRequest -UseBasicParsing -Uri https://raw.githubusercontent.com/ptr727/ProjectTemplate/main/host-setup/menu.ps1 -OutFile menu.ps1
powershell -ExecutionPolicy Bypass -File menu.ps1
host-setup\menu.ps1   # from a checkout of this repository, or of any other repo in the fleet
```

It answers a different question than `bootstrap.sh`/`bootstrap.ps1` do. Those stand a host up and stop. The menu loops, because a person sitting down with it usually wants more than one thing done in a sitting. It also tells the hub apart from whichever repo it happens to be run from. A checkout of `ptr727/ProjectTemplate` gets the hub tasks (audit a cataloged repo, check the generated Skills distributions). A checkout of any other repo gets the downstream tasks too. These check or pull the hub's verbatim-owned files into that repo's own worktree. They do the same pair again for the verbatim rule sections inside a file that repo also owns the rest of. Both are per [`scripts/carry.py`][carry]. Every run gets the host tasks this directory's `linux/` or `windows/` tooling already provides. Only the downstream tasks need a repo to run from. The hub tasks fetch the hub themselves when there is no local checkout to reuse. They therefore still show and still work when the menu is run entirely standalone, off no checkout at all.

Reaching `spec/audit.py` and `scripts/carry.py` from outside a hub checkout means fetching one, the same "hosted and reached, never carried" model [`scripts/README.md`][scripts-readme] states for those tools generally. The menu clones fresh rather than reusing the bootstrap loader's tarball. This is because `scripts/carry.py` itself checks that its hub argument is a real git checkout with no local changes. For a promoted registry entry, that checkout is on a freshly fetched `origin/main`. The menu carries from `main` only. A repository whose registry entry has merged to `develop` but not yet reached `main` is the exception. It is carried by running `scripts/carry.py` from a `develop` checkout, per [`scripts/README.md`][scripts-readme]. The clone is also a full one rather than a shallow one. This is because `spec/audit.py` walks the hub's own commit history to judge whether a carried copy is trailing the file it was copied from. Run from inside the hub itself, that same freshness is confirmed against the local checkout before a hub task uses it. Run from inside the hub itself, the menu also falls back to a fresh clone when the local checkout has moved on. An audit or a Skills-distribution check therefore never silently reads a stale or feature-branch tree. Installing the skills from a fresh clone hands off to that clone's own `bootstrap.sh --skills` or `bootstrap.ps1 -Skills` instead of running the installer there. The installer registers the directory it runs from as a Claude Code marketplace loaded in place. The menu removes its clone on exit, which would leave that registration naming nothing. The bootstrap's kept tree is the one that outlives the run.

## Which Revision a Run Used

`bootstrap.sh` resolves the ref it was given to the commit it names, prints that commit, and downloads that exact revision. A run therefore says which revision of the tooling it used, and a second run of the same ref cannot silently be a different tree. Where the resolve fails, which an unauthenticated rate limit can cause, the run says it cannot attribute itself and continues. This is because the download itself is unaffected.

**A download waits out a short outage of its server.** `bootstrap.sh` and `bootstrap.ps1` retry a timeout, a failed name lookup, and an error answer such as 503. `bootstrap.ps1` also retries a lost or refused connection. The commit lookup and the tree download share a limit of about a minute for that. The lookup takes about half of it at most. A `Retry-After` longer than what is left of it fails that request at once. On PowerShell 7.4 and later, `bootstrap.ps1`, `install-agents.ps1`, and `setup-github.ps1` also end a web request that stalls partway, and retry it. On PowerShell 7.0 to 7.3, such a stall has no time limit.

`--ref` takes a branch, a tag, a pull request ref, or a commit. It is not only for testing an unmerged change. [`AUDIT.md`][audit] and the sync procedure both tell an agent to fetch this repository immediately before reading it. A loader that could only reach `main` could not support a repository testing a change before it promotes.

## Where the Tree Lives

This paragraph covers a run that fetches its tree. A run given `--from-tree` uses that tree in place, so it takes no lock and keeps, extracts, or removes nothing. A run that installs the skills keeps its tree. Those are `--host`, `--dev`, `--skills`, and `--agent-setup`. This is because the Claude Code plugin it registers loads that directory in place rather than copying it. Removing the tree would leave the plugin registered against a directory that no longer exists. The kept tree sits at `skills-tree` under `${XDG_DATA_HOME:-~/.local/share}/host-setup` on Linux and under `%LOCALAPPDATA%\host-setup` on Windows, or under `--dir` where one is given. It carries the commit the run resolved, which is what `skills_install.py --report` names for it, since a tarball has no git to ask. The next such run extracts beside it and swaps the new tree in immediately before the skills step. It moves the old one aside first and removes it last. A run that fails before that step, a failed download or a failed `install-tools` step alike, therefore leaves the plugin loading what it loaded before. Every other action, and a dry run of any of these, extracts a transient tree under another name. It removes that tree on exit unless `--keep` is given. A run holds a lock on a `.lock` file named for its tree until it ends. A second run against the same directory then stops rather than replace a tree the first is still extracting. Both loaders take the same lock, and the operating system releases it however a run ends. A removal can clear a tree and still fail on the directory itself. The empty directory it leaves at a tree name is removed rather than refused. The installer never moves a registration whose directory still exists, so a host whose plugin already names a hub checkout keeps that checkout. `skills_install.py --report` names the directory the plugin actually loads.

The kept tree is never a git checkout, which is what keeps the loader's two properties. The loader needs no git, and it never modifies a checkout that belongs to somebody else.

## Three Rules This Directory Follows

**Group by whichever axis has one member.** `linux/` is three concerns on one platform, so it is a platform directory. Windows host tooling therefore sits at `windows/` rather than beside the Linux scripts. This is because the `winget` equivalent of `install-tools.sh` is a different program rather than a translation of one. It carries one registry record per tool where the Linux script carries several functions. This is because every Windows source is `winget`, and the per-tool variation those functions exist for does not arise. `windows/` also carries a script with no Linux peer, because WSL is a Windows-side concern. The loader and the menu are one concern, two platforms. So `bootstrap.ps1` sits beside `bootstrap.sh`, and `menu.ps1` beside `menu.sh`, at the top level rather than inside `windows/`. `agent-safety/` follows the same platform-grouping shape one level down. It holds one concern (host-safety guards) implemented per *agent* rather than per OS. So `claude/`, `codex/`, and `opencode/` sit beside each other the way `linux/` and `windows/` do, each holding that one agent's own files. For example, a Claude Code implementation carries its own `install.sh`/`install.ps1` pair inside `claude/`, the same platform variation `linux/`/`windows/` carry at the top level. The pair is just nested one directory deeper because the outer axis here is the agent, not the OS. The `agent-safety/` root `README.md` is the agent-agnostic spec those per-agent directories each implement, not a concern directory of its own.

**Nothing here needs Python to stand a host up, and neither loader needs an interpreter to fetch what it drives.** [`docs/host-setup.md`][host-setup] carries that as part of the contract, with the reasoning. `bootstrap.sh` needs only `curl`, `tar`, and `flock`, the last from the `util-linux` package every Debian-family base install carries. `bootstrap.ps1` needs only `tar.exe`, which has shipped with Windows since 1803, and installs its one further dependency, `pwsh`, itself through `winget`. The exceptions are the `install-skills`, `install-safety-kit`, `install-global-rules`, and `restore-secrets` pairs, which drive Python programs. The agent setup runs last in a stand-up for exactly that reason, and the restore follows the tools step directly. It needs Python 3.11: `install-tools` has provided an interpreter by then, though not always a new one. The skills installer needs Python 3.7. The safety kit installer needs 3.11 and runs only where Claude Code is present. The rules writer runs on any Python 3 and asks for 3.11 only where Codex or opencode is present. The wrappers for the skills and the rules name the tools step where they find no interpreter. The kit installer names its own 3.11 need instead. The menu needs `git` to fetch the hub, and it checks for `uv` the same lazy way. Only the tasks that run a hub Python tool ask for it, and every host task still works without one. Installing the skills from a clone the menu fetched also needs what the bootstrap it hands off to needs. That is `curl`, `tar`, and `flock` on Linux, and a host that reaches `codeload.github.com` as well as `github.com`. Reaching `api.github.com` too lets the install record which commit it holds. Neither loader runs a gate as a closing step. [`scripts/host_gate.py`][host-gate] measures a host against the floors and is not called from here, and nothing here is called from it. A host set up by hand years ago is an ordinary host. The gate therefore reports what it is missing, and running this tooling is a remedy a person chooses. The two are joined at code time instead, by [`tests/test_bootstrap.py`][test-bootstrap] asserting that every tool the spec requires is one this tooling can provide.

**The scripts under `linux/` and `windows/` share no file, and the duplication is deliberate.** Each is independently fetchable and runnable on its own, which is the property that lets a host with no checkout use one without the others. A shared helper file would take that away. The moment one script sources a sibling, fetching it alone yields a script that dies on a missing file. What is duplicated is about thirty lines each of logging, the dry-run wrapper, the confirmation prompt, a temporary directory, and the installed-package check. The Windows scripts also each carry the switch that runs them with the console in UTF-8. Those copies are identical rather than merely similar. Do not factor them out. `bootstrap.ps1` and `menu.ps1` exercise the same fetchability argument their `.sh` counterparts always have, rather than merely being written to allow for it. The `install-skills`, `install-safety-kit`, `install-global-rules`, and `restore-secrets` pairs are the recorded exceptions to independent fetchability. Each drives a program elsewhere in the tree, `scripts/skills_install.py`, the two under `host-setup/agent-safety/`, and `scripts/secrets_sync.py`. A copy fetched alone therefore has nothing to drive, and the property cannot apply to them.

<!-- Repo -->

[agent-safety]: ./agent-safety/
[audit]: ../AUDIT.md
[audit-runner]: ../spec/audit.py
[bootstrap]: ./bootstrap.sh
[bootstrap-ps1]: ./bootstrap.ps1
[build-dist]: ../scripts/build_dist.py
[carry]: ../scripts/carry.py
[host-gate]: ../scripts/host_gate.py
[host-setup]: ../docs/host-setup.md
[linux]: ./linux/
[menu]: ./menu.sh
[menu-ps1]: ./menu.ps1
[scripts-readme]: ../scripts/README.md
[secrets-sync]: ../scripts/secrets_sync.py
[test-bootstrap]: ../tests/test_bootstrap.py
[windows]: ./windows/
