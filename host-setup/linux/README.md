# Linux Host Setup

The tooling that makes a Debian or Ubuntu based host satisfy the contract in [`docs/host-setup.md`][host-setup], Proxmox and WSL included. That document is the contract, meaning which tools a host must provide and why each floor exists. This directory is how a Linux host comes to satisfy it.

## What Is Here

- [`install-tools.sh`][install-tools] installs and upgrades the host tools. It reports what each is installed at, what upstream carries, where it comes from, and its status. Its `--sudo-timestamp` action is the one thing it does that is about the host rather than a tool.
- [`upgrade-host.sh`][upgrade-host] upgrades the packages of the current release. Moving to the next release is a separate action behind its own flag.
- [`setup-github.sh`][setup-github] configures the SSH key, git, and commit signing. It checks both key registrations against what GitHub publishes.
- [`install-agents.sh`][install-agents] keeps this user's coding-agent tools current through each tool's own updater, touching only the ones already installed. A tool a package manager owns is upgraded through that manager for that one package: Homebrew or mise. A tool npm or bun owns is reported to upgrade by hand and not run. apt is left to `upgrade-host.sh`, a snap is refreshed by snapd, and Nix is declarative, so each is reported and not run. Nothing here uses sudo. The script installs a tool only when that tool is named. claude, codex, and opencode each keep one managed copy from their own installer. These are `~/.local/bin/claude`, `codex` in `CODEX_INSTALL_DIR` or else `~/.local/bin`, and `~/.opencode/bin/opencode`. A copy from any other source found first on PATH is reported. An npm or Homebrew copy is one. The report says how to remove it and then `--install`. Such a copy is never removed or upgraded here, even where no managed copy exists. A claude copy behind the native one, such as a Homebrew or apt package, is reported too. The report names the copy this run's PATH reaches, and how to remove the other. It gives a command where one removes only that copy. Under WSL, the script passes over every PATH entry on a Windows drive, under `/mnt` or wherever the `[automount]` root in `wsl.conf` puts it. So a Windows copy is never managed, upgraded, or removed here. Where a Windows copy comes first on PATH and a Linux copy is installed, the script says so. Putting the Linux folder ahead of the Windows ones fixes it. A copy behind the native one stops no upgrade or install, and is left in place. A run without `~/.local/bin` on PATH, such as a `runuser` or systemd run, can see another copy first, and then skips the native one. Claude Code carries a fleet floor, which the report notes. An upgrade or install fails it where the updater, package manager, or installer it runs leaves it below.
- [`install-skills.sh`][install-skills] drives the hub's skills installer at [`scripts/skills_install.py`][skills-install] from this tree.
- [`install-safety-kit.sh`][install-safety-kit] drives the Claude Code safety kit installer at [`host-setup/agent-safety/claude/install.sh`][kit-install] from this tree. It skips a host where Claude Code is not installed for this user.
- [`install-global-rules.sh`][install-global-rules] writes the host-wide agent rules to the global instruction file of each installed Codex or opencode, by running [`global_rules.py`][global-rules] from this tree.
- [`restore-secrets.sh`][restore-secrets] pulls the named secret buckets into this user's home, by running [`scripts/secrets_sync.py`][secrets-sync] from this tree. It pulls only the buckets it is given. It refuses root and needs `op`, which `install-tools.sh --install op` provides.

Each runs on its own, and each takes `--help`. Each exits 64 when it refuses one of its own arguments, and no other failure exits 64. An argument a script passes on to the program it runs, which that program refuses, keeps that program's status. A caller can therefore tell a refusal, which changed nothing, from a run that started and failed.

```shell
host-setup/linux/install-tools.sh          # report
host-setup/linux/install-tools.sh --install
host-setup/linux/upgrade-host.sh --status
host-setup/linux/setup-github.sh --status
host-setup/linux/install-skills.sh --report
host-setup/linux/install-safety-kit.sh --report
host-setup/linux/install-global-rules.sh --report
host-setup/linux/install-agents.sh --upgrade
```

Each script is LF with a shebang, and its executable bit is tracked in git. A fresh checkout therefore runs each without a `bash` prefix. That is the Linux form of "this will run", and [`tests/test_bootstrap.py`][test-bootstrap] asserts both.

## Requirements

**A Debian or Ubuntu based host, identified from `/etc/os-release`.** A distribution that is neither but declares `ID_LIKE` debian is treated as Debian, with a warning that it is untested. Proxmox reports itself as its Debian base, so it needs no case of its own. `install-tools.sh` and `upgrade-host.sh` refuse anything else. `setup-github.sh` runs anywhere, and stops only when a missing prerequisite needs apt to install it.

**Root or sudo.** Nothing here elevates wholesale. Each script runs as the caller and puts `sudo` in front of only the commands that change the host. Every read and all file staging stay unprivileged. A run that is not root and finds no `sudo` refuses up front rather than failing partway.

**A terminal, or `--yes`.** A run with no terminal on standard input and no `--yes` refuses to change the host. A scheduled run therefore cannot hang on a prompt nobody answers. On `upgrade-host.sh`, `--yes` also keeps the installed configuration file on a packaging conflict. An unattended run has nobody to answer dpkg's prompt, and a replaced config is the harder half to notice afterwards.

`curl` is not a requirement, it is a managed prerequisite. A minimal image carries none, so every upstream read is guarded. An install run puts `ca-certificates`, `curl`, `gnupg`, and `gpgv` in place before the first tool.

**A download waits out a short outage of its server.** Each script here that downloads with `curl` retries for up to about a minute. It retries a timeout, a failed name lookup, and an error answer such as 503. Past that it tries no more, and the download fails. A transfer that stops moving for about 30 seconds is cut off and retried as a timeout. The minute bounds the retries, not a transfer still moving, so a slow one can take longer. A file cut off part way is never installed. A server that outlasts the minute gets one try for each later download, so its outage costs that minute once. An installed `jq`, `uv`, or `git-restore-mtime` is left alone with a warning where its available version cannot be read. The run does not fail for that. [`tests/test_download_retry.py`][test-download-retry] drives the downloads against a local server that refuses or stalls.

## Why There Are Three Kinds of Source

The Windows registry has one source because `winget` tracks upstream. Here the distro package trails upstream on `gh`, on `node`, and on `uv`, so a tool comes from whichever source keeps up:

- **The distro**, for `git`, `python`, Ripgrep, and `mc`, where apt's own package is current enough.
- **An upstream apt repository**, for `gh`, `node`, `docker`, `powershell`, and `op`, and for `dotnet` as a fallback, where upstream publishes one.
- **A released binary into `/usr/local/bin`**, for `jq`, `uv`, and `git-restore-mtime`, where upstream publishes no repository.

No version is written into the script. Each upstream is asked what it carries now, so the script does not go stale between releases. Every step is idempotent, so a keyring or sources file is written only when its content differs. A re-run repairs drift rather than assuming a clean host.

**A keyring is proved, not trusted.** Before a fetched signing key is installed, `gpgv` checks that it signs the repository's own `InRelease` metadata. An upstream that rotates or adds a key breaks a pinned fingerprint list but not this check. A host with no `gpgv` stops rather than trusting the download. A released binary is checked against the sha256 list its upstream publishes beside it, for the same reason.

**Keyrings land in `/etc/apt/keyrings`, and sources land as deb822 files in `/etc/apt/sources.list.d`.** apt refuses two entries for one repository that name different keyrings, and that refusal stops every apt call on the host. So a vendor's one-line source, such as `github-cli.list` beside the script's `github-cli.sources`, is reported with the command that removes it. Until it is gone, an install or upgrade that would write the source fails that tool and writes nothing. That holds for `gh`, `node`, `docker`, and `op`. Only a file of that name is looked for.

## PATH and Shadowing

`/usr/local/bin` precedes `/usr/bin`, which is why the distro's `jq` can stay installed and stay shadowed. The upstream binary wins without removing a package something else may depend on.

An `rg` that no apt package owns, found first on `PATH`, keeps answering ahead of the apt package. The report names it with its version and how to remove it by hand. An install or upgrade puts the package beside the copy, which stays, and then names the copy. So the package is in place before you remove anything. Where the package is not installed yet, the message says to install it before removing the copy. Where the package comes first on `PATH` once installed, that run still names the copy, and a later report does not. A copy below a declared version floor still fails the host gate. An `op` download at `/usr/local/bin/op` and a `pwsh` that apt did not install are treated the same way, as their paragraphs below say.

One case skips the package, before anything is written. That is where installing it would overwrite a file no package owns. It is an `rg`, `op`, or `pwsh` in `/usr/bin`, or a `pwsh` unpacked in the package's own `/opt/microsoft/powershell/7`. The message names what would be overwritten, how to remove it by hand, and the install to run next. It says that until the install succeeds, the tool works only if another copy of it stays.

The hazard runs the other way too. A copy of `jq`, `uv`, or `git-restore-mtime` sitting earlier on `PATH` keeps answering after this script installs a newer one. That reads as an upgrade that did not take, so the report names such a shadow. An install or upgrade removes no such copy. It installs the managed copy beside it, working from the managed copy's own version. It then warns with both paths and versions, says which one a call reaches, and says how to remove the other one. Which to keep is left to you. Where no managed copy is in place, as after a failed download, the warning says so and names no removal. For a file a distro package owns, the remedy named is the `PATH` order itself, because deleting it would desync dpkg's database from the filesystem. `PATH` can stack more than one shadow ahead of `/usr/local/bin`, and only the first is named, so the next run names the next one. A relative `PATH` entry is never trusted as a shadow at all.

A copy ahead that runs is a warning. One that does not run is a failed tool, even where the managed one is installed and current. The command a caller reaches is then broken whatever this script manages. A caller such as `bootstrap.sh --secrets` therefore stops there rather than going on with a broken `op`. An architecture with no `powershell` or `op` package is the exception. The script skips the tool there, and does not judge a `pwsh` or `op` already in place.

The message names a removal command outright only where a direct download lands. That is `/usr/local/bin`, PowerShell's `/opt/microsoft/powershell/7`, or a link to the `pwsh` there. dpkg cannot say whether Homebrew, cargo, pipx, or another package manager installed a copy found anywhere else. So the message there says to remove it through the manager that installed it, and gives the command only for a copy that none did.

## What the Report Says

A report changes nothing and reads the apt cache as it stands. An available version is therefore as current as the last `apt update`. Versions compare like with like: apt versions for an apt managed tool, upstream versions for a standalone binary. `docker` is read from the CLI rather than from the `docker-ce` package. On a WSL distribution, Docker Desktop's integration is a working `docker` with no apt package behind it. Its target is stripped of the epoch and packaging revision for the same like-with-like reason. A copy of `jq`, `uv`, or `git-restore-mtime` can stand on `PATH` ahead of `/usr/local/bin`. The row then reads the managed copy there, so `installed` and `status` describe the copy an `--upgrade` works on. A note names the copy ahead. With a copy ahead and no managed copy, the row carries no installed version. A copy only behind `/usr/local/bin` is still the one the row reads.

`unmanaged` means the tool is installed while its source file is absent, for `gh`, `node`, `op`, and `powershell`. The package then came from the distro, a vendor's one-line source, or a `.deb` installed by hand. The one thing the report must not say is that such a tool is current against whatever apt already has. An `--install` run configures the repository for an unmanaged `gh`, `op`, or `powershell` and leaves the installed version, so the log says `--upgrade` moves it. An `--upgrade` run moves it. Neither happens while a vendor's one-line source stops the tool. The Windows report uses the same word for a different mechanism, a tool on `PATH` that `winget` knows no package for. `dotnet` and `powershell` also read `unmanaged` where nothing is installed and Microsoft's feed is not configured. The tool is not behind an unconfigured source. An install adds the feed and installs from it, so a program reading only the structured fields would otherwise see nothing to install. For `powershell` that is any `amd64` host, and for `dotnet` an `amd64` host whose apt cache shows no SDK. It is read from the cache as it stands. An install refreshes the lists first, so it skips the feed where they then show a distro SDK. It fails the tool where Microsoft publishes no feed for the release. A host on another architecture stays `unavailable`, and an installed `dotnet` keeps its own status.

`--json` writes the same report as one JSON object, for a program to read instead of the table. It carries a `schema` number, the `platform`, a `tools` list, and a top-level `notes` list for what belongs to no tool. Each entry in `tools` carries `tool`, `installed`, `available`, `source`, `mechanism`, `status`, and that tool's own `notes`, and a version that was not read is `null`. Like `source`, `mechanism` names how this script manages the tool rather than where the installed copy came from. It is `apt` for a tool any apt upgrade moves, and `binary` for a released binary in `/usr/local/bin` that only this script moves. Inside a WSL distribution, `docker` reads `docker-desktop`, since this script leaves it to Docker Desktop. A change to what a field means raises `schema`. It is 3 because `installed` and `status` read the managed copy where another copy stands ahead of it on `PATH`.

An install or upgrade collects a tool whose install fails and carries on, so one failure does not strand the rest of the run. A refusal is different and ends the run. An unverifiable keyring, a checksum mismatch, or a declined prompt stops everything, because continuing past one would install something nobody vouched for. A failed keyring, sources, or Microsoft feed write stops everything too, since the step after it installs from what it configures. A key, `InRelease`, or Node.js release index that cannot be downloaded is a failed tool, not a refusal, and the old source and keyring stay. A host Microsoft publishes no feed config for is a failed tool too. So `dotnet` or `powershell` is collected as failed and the run carries on. A vendor's one-line apt source fails its tool the same way until it is removed by hand. An `rg`, `op`, or `pwsh` the package would overwrite skips the package. That alone is no failure while a call to the command reaches a copy that runs. Otherwise the tool fails, except on the architectures "PATH and Shadowing" above names.

## Docker, node, dotnet, powershell, and op

**Inside a WSL distribution, docker comes only from Docker Desktop's own WSL integration, never from installing `docker-ce`.** A native install would run a second engine beside Desktop's. `--install` and `--upgrade` therefore always skip it there and point at Docker Desktop's settings instead. The skip counts as success only where `docker` already answers, so a run cannot exit clean having found nothing working. On a native host, the conflicting packages Docker's own uninstall list names are removed first. Non-root use (`usermod -aG docker`) is left to the operator, as a group choice rather than a question of presence.

**Installing `node` displaces distro packages.** The upstream package carries `npm` itself and conflicts with the distro's `npm` and `nodejs-doc`. The script asks apt what it would remove and puts that list in front of the operator first. Asking apt beats naming the conflicts here, because the conflict set belongs to the upstream package and changes without notice. The major line installed is whatever upstream currently marks LTS, read from its release index at run time.

**For `dotnet`, the distro feed is the default and Microsoft's feed is the fallback.** The fallback is added only where the distro carries no SDK at all, because mixing the two feeds is what breaks a host. Microsoft's feed carries amd64 only, so any other architecture without a distro SDK is a named skip. The default set is the fleet's SDK line and the newest line the feed carries, one package where the two are the same. The fleet's line is the default the hub's `global.json` baseline selects, and a repository may select another. A host holding only a newer line builds no repository on the default. The script names that line in `DOTNET_FLEET_LINE` rather than reading it from the hub's `catalog/snippets/configs/global.json` baseline, so it still runs fetched on its own. `tests/test_install_tools.py` fails while the two differ, so a move of that baseline edits both, and the Windows installer's major with them. A feed carrying no package for the fleet's line still gets the newest line, and the run carries on so a stand-up completes. A warning and the report both name the missing line. `--optional` with `dotnet` named, as `install-tools.sh --install --optional dotnet`, adds every other line, for a host that builds against more than one. During a major move, that is where the old line comes from for a repository not yet moved. `--optional` alone, which a `--dev` stand-up passes, leaves those lines out, since a development host builds against the default set.

**`powershell` is optional and comes from Microsoft's feed, the same one `dotnet` falls back to.** The distro never carries a package, so there is no distro version to prefer and no mixing concern to weigh. It joins the default selection only under `--optional`, and naming it on the command line selects it either way. Like `dotnet`, the feed carries amd64 only, so any other architecture is a named skip. It is not part of the fleet contract, which is why it stays optional. A repository that needs `pwsh` opts in rather than every host carrying it. PowerShell's direct download shares `/opt/microsoft/powershell/7` with the package. So a `pwsh` that apt did not install there skips the package before the feed is configured, and the message says how to remove it. "PATH and Shadowing" above says what happens to one anywhere else.

**`mc` is optional and comes from the distro.** Midnight Commander is a console file manager a development host is commonly used with. It joins the default selection only under `--optional`, which a `--dev` stand-up passes, and `upgrade-host.sh --packages` keeps it current like any other apt package. No repository procedure needs it, so [`spec/host-tools.json`][host-tools-spec] does not declare it.

**`op` is optional too and comes from 1Password's own apt repository, as the `1password-cli` package.** No distro carries it, so `unmanaged` here means a package installed without `1password.sources` behind it, through the vendor's one-line `1password.list` or by hand. It joins the default selection only under `--optional`, the same as `powershell`. The repository carries `amd64`, `arm64`, and `armhf` builds, and any other architecture is a named skip that leaves an existing copy alone. The vendor's optional debsig policy step is not taken, since the signed repository is the trust path. 1Password's manual install puts the binary in `/usr/local/bin`, where it shadows the package's `/usr/bin/op`. An install or upgrade puts the package beside that copy and reports the copy with the command that removes it. `restore-secrets.sh` uses the copy while it is there. `bootstrap.sh --secrets` first installs the package where it is missing. A failed install stops it before the restore, even where the copy works, and a leftover `1password.list` fails the install. Correct what the warning names and run it again, or run `restore-secrets.sh` from a checkout to restore with the copy. An unowned `op` in `/usr/bin` itself skips the package, as "PATH and Shadowing" above says. One anywhere else can be a wrapper or a version manager's shim, so it is reported without a command. It stops nothing while it runs. One that does not run can be a wrapper waiting for the package, and the warning says so where that does not fail the tool.

**The sources file is `1password.sources`, the name the 1Password desktop app's package also writes on each of its installs.** That package rewrites the file to name its own keyring under `/usr/share/keyrings`, and the next run here that installs or upgrades `op` writes it back. A run finding `op` current leaves the file as the desktop app wrote it. Either way apt reads one source for the repository rather than two that disagree on `Signed-By`, which apt refuses. The vendor's documented one-line `1password.list` is reported for the same reason, as "Why There Are Three Kinds of Source" above says. The package itself adds an `onepassword-cli` group and makes `/usr/bin/op` set-group-ID to it, which its own install script does rather than this one.

## The Sudo Credential Cache

`install-tools.sh --sudo-timestamp` shares one sudo credential cache across the invoking user's terminals. Sudo's default is one cache per terminal, so a `sudo -v` answered in one terminal does nothing for a program started in another. The action installs no tool and reports on none. It sits here because a host stand-up already runs this script.

**The drop-in is scoped to one user.** It lands at `/etc/sudoers.d/90-host-setup-sudo-timestamp` and names the invoking user, so every other account keeps the per-terminal default. Under `sudo` the invoking user is `$SUDO_USER` rather than root, since widening root's cache leaves the caller prompted exactly as before. A run as root with no invoking user to name is refused.

**Writing to `/etc/sudoers.d` is the one change here that can lock a host out.** A parse error in any file sudo reads makes every `sudo` on that host fail, and the remedy then needs a root shell. So the whole set is proved to parse before anything is added to it. The new content then lands under a name sudo skips, since sudo ignores a file name holding a dot. It is proved again where sudo will read it, and only then is renamed over. A rename is atomic and a copy into place is not.

**A re-run that would write the same bytes changes nothing.** A drop-in carrying something else is replaced, and a timestamp option set in another file is named rather than merged into. Which of the two wins is the order sudo reads them in, not something this can decide. Where that other file sets it for the same user, the run changes nothing and names the command that corrects the file by hand.

**Ubuntu 25.10 and later ship `sudo-rs` as the default `sudo`, and it carries no `timestamp_type` setting at all.** Nothing there shares a cache across terminals. The action therefore asks each installed implementation's own `visudo` whether it parses the drop-in, rather than reading a version number. Where the active one does not, the run offers to point the `sudo` alternative at one that does. That changes which sudo every user on the host runs, so it is stated before the prompt, and `update-alternatives --auto sudo` puts it back. A host where no installed sudo parses the setting is refused, naming `apt-get install sudo` as the remedy.

The cache stays valid for 60 minutes, from `SUDO_TIMESTAMP_TIMEOUT` in the script. Removing the drop-in undoes the sharing. Where the run also switched the sudo alternative, `update-alternatives --auto sudo` is what undoes that half.

## An Unattended apt-get Call Is Retried Once

**An unattended run retries a failed `apt-get` list read, install, or upgrade once.** A third party repository republishing a nightly channel can serve files that disagree with its own index for a while. apt then drops the whole transaction, and every other pending upgrade goes with the one bad package. apt's own fetch retries, on by default since apt 2.3.2, read that same stale index. So `upgrade-host.sh --yes` waits 90 seconds, runs `apt-get update` again, and retries the call. The installs it runs are retried the same way, since they fetch from the same mirrors. A failed `apt-get update` is retried too, after the same wait and with no extra list read. The same window can serve index files that fail their size or hash check. The retry's own list read, and the release upgrade's, pass `-o APT::Update::Error-Mode=any`. Under apt's default mode a DNS or connection failure on a list read only warns and exits 0, so no retry would follow. The option needs apt 2.1.16 or newer, and an older apt ignores it and keeps the default mode. A routine list read keeps the default, since one unreachable third party source must not abort an upgrade. A second failure stops the run with apt's own status, so a fault that persists still surfaces. That includes the list read inside a retry, which is not retried again. An attended run does not retry, because a declined prompt also exits non-zero and the operator is there to see the error. [`tests/test_upgrade_host_linux.py`][test-upgrade-host-linux] drives the retry against a stubbed `apt-get`.

`install-tools.sh --yes` retries its own list reads and installs the same way, after the same 90 second wait. It reads the lists across the third party repositories it adds, so it meets the same window. Every list read passes `-o APT::Update::Error-Mode=any`, so a DNS or connection failure counts as failed and is retried. That needs apt 2.1.16 or newer, and an older apt keeps the default mode. A list read that fails twice is warned about, and tools then install from the lists already on disk. A tool installing from a repository the script adds first asks apt whether the lists hold an index read from that repository. Where they do not, the tool fails rather than installing the distro's package in its place. The answer comes from apt's own state, so it holds across runs and for the Microsoft feed dotnet and powershell share. Unless a later list read succeeds, the run still exits non-zero, naming `apt-get update` among its failures. An install that fails twice, including at the list read inside its retry, returns apt's own status to its caller. For a managed tool's own packages that fails the tool. For the prerequisites every tool shares, or a package `--repo` declares, it ends the run. An attended run does not retry there either, since the operator is there to see the error. The removal of a conflicting Docker package reads nothing from a mirror and is not retried. [`tests/test_install_tools.py`][test-install-tools] drives the retry against a stubbed root command.

## Release Upgrades

`upgrade-host.sh` splits the routine from the rare. `--packages` upgrades within the current release, and `--release` is its own action because the release upgrade is where hosts differ.

**A release upgrade is refused where this script cannot carry it safely.** Proxmox major upgrades are a documented procedure with their own preconditions, currently the [Proxmox upgrade guide][proxmox-upgrade], and the refusal points there. A distribution that is neither Debian nor Ubuntu is refused too, since the sources rewrite below has no meaning there. Refusing is the point of running this rather than apt by hand.

**One release at a time.** Both distributions support exactly that, so a host two releases behind is upgraded by running this twice.

**Debian is carried by rewriting the codename in its apt sources, and only in sources that point at Debian's own mirrors.** A third party repository may have no suite for the new release yet. It is therefore named and left alone, and what to do about it is the operator's call. The sources are backed up to `/var/backups/upgrade-host` first. A backup that cannot be taken stops the upgrade, since it is the only way back. A host on a mirror outside `debian.org`, or one tracking `stable` rather than a codename, is refused. The refusal says to move such a host by editing its sources itself.

**Ubuntu is carried by `do-release-upgrade`**, which handles its own sources. Whether an LTS or every release is offered is the host's own policy in `/etc/update-manager/release-upgrades`, deliberately not decided here.

**Preconditions run before the point of no return.** Held packages, half-configured packages from a dpkg audit, and low free space on `/var` are each surfaced first. A release upgrade failing partway is the worst place to find any of them.

## Restarts, Kernels, and WSL

A WSL distribution runs the kernel Windows gives it. A restart there is `wsl --shutdown` from Windows followed by a relaunch, and the script says exactly that instead of suggesting `reboot`. Debian does not always write `/var/run/reboot-required`, so the newest kernel in `/boot` is also compared against `uname -r`. A host with no `/boot`, which a container and a WSL distribution both are, has no kernel of its own to compare.

## GitHub Setup

The public key is registered once as an authentication key and again as a signing key. Where `gh` is already logged in with the `admin:public_key` and `admin:ssh_signing_key` scopes, `setup-github.sh --configure` registers whichever is missing through `gh ssh-key add`, the authentication key first. A refused authentication add skips the signing add. Logging `gh` in stays interactive and is never run by the script, and `gh auth refresh -h github.com -s admin:public_key,admin:ssh_signing_key` adds the scopes. GitHub's own refusal is the guard against a key that belongs to another account. GitHub holds an authentication key on one account only. So it refuses the authentication add for a key already in use elsewhere, and the warning names that cause. A host that reaches GitHub only through its ssh config therefore registers through `gh` like any other. A login missing scopes ends at the paste. So does a host whose existing ssh identity answers as an account other than `gh`'s active one. That is because `gh` can hold several accounts, and its active one may not be the account the host is meant for. The warning names both accounts. Where `gh` cannot register the key, `--configure` stops at each registration, prints the key, and says where to paste it. The host cannot detect a key registered on another account as a signing key only. So `gh` may register it on its own account. It then checks that the registration took. Where `gh` listed or added the signing key this run, and the host also answers as `gh`'s account, it reads `gh`'s own key lists. Those are current right after an add. Otherwise it reads the key lists GitHub publishes for the account, which need no token. A check that could not reach GitHub is reported apart from a key that is not registered. Sending someone to register a key that is already there is the wrong remedy.

**`--status` is read-only end to end.** Its SSH probes run in batch mode, so a passphrase prompt cannot hang an unattended run. No probe ever enrolls github.com's host key behind the reader's back. Enrolling is `--configure`'s job, and the first enrollment is the one moment a substituted host key would be accepted for good. The offered key is therefore checked against the fingerprints GitHub publishes at `api.github.com/meta` before it is recorded. A check that cannot run is a refusal.

**The identity comes from the flags, then from what the host already carries, then from the maintainer's default, in that order.** Reading the host first keeps a machine configured for somebody else from being quietly rewritten by a repeatable run.

**The managed key is probed on its own**, with the host's ssh config and agent excluded. A default identity file or an agent key can authenticate as a different account. A host that reaches GitHub with some other key is working but not managed. The run says so rather than ending in "Done" with the managed key registered nowhere. A host that reaches GitHub only through its ssh config may still use the managed key there. So the run first reads the keys GitHub publishes for the account the host answers as. A key listed there needs no paste. A list that cannot be read is reported as unknown rather than as a key registered nowhere.

**Signing is proved end to end**, by signing and verifying a commit in a throwaway repository. Reading the settings back cannot catch a wrong `allowed_signers` entry: that reads as correct and fails only when a signature is checked.

**The key path settings are written in tilde form** (`~/.ssh/id_ed25519.pub`), because git expands the tilde. The hosts configured by hand already hold that form, so writing it leaves an already configured host untouched.

**`--shared-checkout` exists because `safe.directory` and `core.sharedRepository` are relaxations, not defaults.** They are applied only for a path the caller names, and a host one account uses needs neither. `*` is accepted but called out as turning the ownership check off everywhere.

**`--gh-ssh-protocol` exists because rewriting a working authentication setup is the operator's call.** A plain run reports gh's github.com git protocol and `--configure` alone leaves it as found. `--configure --gh-ssh-protocol` sets it to ssh. It warns and sets nothing where gh is not installed or not logged in. A protocol set before a login leaves a tokenless entry that gh reports as a failed login.

## install-agents.sh Runs as the User

The agent tools install into the user's home, so this script refuses root rather than reporting root's empty home as every tool absent. A scheduled run that starts as root reaches it through `runuser -u "<user>" --`. It appends `~/.local/bin` and `~/.opencode/bin` to `PATH`, since such a run carries none of the per-user directories these installers write to.

`--upgrade` runs each installed tool's own updater with standard input closed and a time bound. An updater that stops to ask therefore fails rather than hanging the run. `--install` takes tool names or `--all`, and with neither it refuses, so nothing is installed by default. herdr refuses to update from inside one of its own panes, so a run there skips that one step and still refreshes the integrations. [`docs/host-setup.md`][host-setup] "Agent Tool Updates" states why the set is opt-in.

## install-skills.sh Is the Exception

The sibling scripts are independently fetchable, and this one deliberately is not. It drives `scripts/skills_install.py` at the tree root, and the skills content lives in the tree, so a copy fetched alone has nothing to install. Python 3.7 or later is its one dependency, which is why the bootstrap runs it inside the agent setup, the last step of a stand-up. Run on a host without one, it stops and names the tools step as its prerequisite. `install-safety-kit.sh` and `install-global-rules.sh` are exceptions for the same reason. The kit installer needs Python 3.11 or later and runs only where Claude Code is present. The rules writer runs on any Python 3 and asks for 3.11 only where Codex or opencode is present. `restore-secrets.sh` is one more, driving `scripts/secrets_sync.py`, and it needs Python 3.11 or later.

## Why There Is No Linter Category

Neither this tooling nor its Windows sibling installs `markdownlint`, `cspell`, `actionlint`, `editorconfig-checker`, `shellcheck`, `shfmt`, `PSScriptAnalyzer`, `check-jsonschema` or `ruff`. That is a decision rather than a gap. Each runs as a pinned container image or through `uvx`, which is what keeps a local run and CI the same check. Installing native copies would put a second, unpinned version of each on the host. The only host requirements any of it creates are `docker` and `uv`, and both are already managed here. The [Windows README][windows-readme] states the same decision from its side.

## bootstrap.sh

[`bootstrap.sh`][bootstrap] sits beside [`bootstrap.ps1`][bootstrap-ps1] at the top of [`host-setup/`][host-setup-readme] rather than here. Standing up a host with no git and no checkout is one concern across two platforms, not a fifth member of this directory. It needs only `curl`, `tar`, and `flock`, fetches this repository, and runs the scripts here from that tree.

## Differences From the Windows Tooling

The comparison is tabulated once, in the [Windows README][windows-readme], so the two columns cannot drift apart. The short version: this side needs three kinds of source where `winget` needs one, and carries the release upgrade Windows Update owns over there. It elevates per command through `sudo` where `winget` raises UAC per installer. It also manages `git-restore-mtime`, which the spec declares not applicable on Windows, and the optional `mc`, which has no Windows peer.

## Verification

Read-only first, and nothing below changes the host.

```shell
host-setup/linux/install-tools.sh --help
host-setup/linux/install-tools.sh --list
host-setup/linux/install-tools.sh          # report
host-setup/linux/upgrade-host.sh --status
host-setup/linux/setup-github.sh --status
host-setup/linux/install-skills.sh --report
```

Then the dry runs, which print what each action would run:

```shell
host-setup/linux/install-tools.sh --upgrade --dry-run
host-setup/linux/install-tools.sh --install --repo /path/to/repository --dry-run
host-setup/linux/install-tools.sh --sudo-timestamp --dry-run
host-setup/linux/upgrade-host.sh --release --dry-run
host-setup/linux/setup-github.sh --configure --dry-run
```

Two of those are guards rather than previews. `--release --dry-run` on a Proxmox host prints the refusal, not the commands. A docker `--upgrade --dry-run` inside a WSL distribution prints the skip. A `[dry run]` line from either means the guard sits in the wrong place.

`--sudo-timestamp --dry-run` can ask for a sudo password. Only root reads `/etc/sudoers`, and what is already set there is what the run reports on. `setup-github.sh --configure --dry-run` can ask for an SSH key's passphrase, since it reads the key and probes github.com with it.

`--repo` adds the repository's `install.linux` entries to the report or action. Only `apt` package names are accepted. The script does not execute the declaration's `remedy` text. Reading the JSON needs `jq`, which the ordinary fleet install provides.

CI checks the scripts with `shellcheck` and `shfmt`. It runs both over every `.sh` file `git ls-files` returns, plus a tracked, extension-less file whose shebang names bash or sh. A local run uses the same `mirror.gcr.io/koalaman/shellcheck` and `mirror.gcr.io/mvdan/shfmt` images, at the digests `scripts/docker-lint-pins/Dockerfile` pins. [`tests/test_bootstrap.py`][test-bootstrap] asserts that every tool the spec requires on Linux is one `install-tools.sh` can provide, or a recorded exception. It also asserts each script here is tracked executable, so a fresh checkout can run it.

<!-- Repo -->

[bootstrap]: ../bootstrap.sh
[bootstrap-ps1]: ../bootstrap.ps1
[global-rules]: ../agent-safety/global_rules.py
[host-setup]: ../../docs/host-setup.md
[host-setup-readme]: ../README.md
[host-tools-spec]: ../../spec/host-tools.json
[install-agents]: ./install-agents.sh
[install-global-rules]: ./install-global-rules.sh
[install-safety-kit]: ./install-safety-kit.sh
[install-skills]: ./install-skills.sh
[install-tools]: ./install-tools.sh
[kit-install]: ../agent-safety/claude/install.sh
[restore-secrets]: ./restore-secrets.sh
[secrets-sync]: ../../scripts/secrets_sync.py
[setup-github]: ./setup-github.sh
[skills-install]: ../../scripts/skills_install.py
[test-bootstrap]: ../../tests/test_bootstrap.py
[test-download-retry]: ../../tests/test_download_retry.py
[test-install-tools]: ../../tests/test_install_tools.py
[test-upgrade-host-linux]: ../../tests/test_upgrade_host_linux.py
[upgrade-host]: ./upgrade-host.sh
[windows-readme]: ../windows/README.md

<!-- External -->

[proxmox-upgrade]: https://pve.proxmox.com/wiki/Upgrade_from_8_to_9
