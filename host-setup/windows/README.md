# Windows Host Setup

The tooling that makes a native Windows host satisfy the contract in [`docs/host-setup.md`][host-setup], through `winget` and PowerShell 7. That document is the contract, meaning which tools a host must provide and why each floor exists. This directory is how a Windows host comes to satisfy it.

## What Is Here

- [`install-tools.ps1`][install-tools] installs and upgrades the host tools. It reports what each one is installed at, where it came from, and which scope it sits in. Installing, upgrading or reinstalling `docker` also brings the WSL platform up to Docker Desktop's own floor where it is behind.
- [`upgrade-host.ps1`][upgrade-host] upgrades the packages `winget` manages and updates the WSL platform. Its `-CleanPath` action removes dead, duplicate and empty `Path` entries.
- [`setup-github.ps1`][setup-github] configures the SSH key, git, and commit signing.
- [`setup-wsl.ps1`][setup-wsl] installs a WSL distribution and reports how Docker Desktop is integrated with the ones this host runs.
- [`install-agents.ps1`][install-agents] keeps this user's coding-agent tools current through each tool's own updater, touching only the ones already installed. A tool a package manager owns is upgraded through that manager for that one package: npm or scoop. winget is left to `upgrade-host.ps1`, and choco, which needs an elevated shell, is reported with its command and not run. cswap is the exception to each tool's own updater, going through `uv tool upgrade` since its updater cannot replace its own running launcher on Windows. `uv` cannot replace a running launcher either, so the upgrade skips cswap while one runs and says so. The script installs a tool only when that tool is named. A tool winget owns is left to `upgrade-host.ps1`. It refuses an elevated session, since the tools live in the user's profile. claude, codex, and opencode each keep one managed copy. claude and codex keep the copy their own installer writes. That is `~\.local\bin` for claude, and `CODEX_INSTALL_DIR` or else `%LOCALAPPDATA%\Programs\OpenAI\Codex\bin` for codex. opencode keeps the npm package `@opencode/cli`. A copy from any other source found first on PATH is reported. An npm copy is one. The report says how to remove it and then `-Install`. Such a copy is never removed or upgraded here, even where no managed copy exists. For Claude Code the native installer is the one supported source, because its copy updates itself. So a claude copy behind the native one is reported too, such as a winget `Anthropic.ClaudeCode` package, which does not update itself. The report names the copy this run's PATH reaches, and how to remove the other. It gives a command where one removes only that copy. A copy behind the native one stops no upgrade or install, and is left in place. A run without `~\.local\bin` on PATH, as a scheduled task can be, can see another copy first, and then skips the native one. Where npm cannot report its prefix, only an npm copy whose shim names `opencode-ai` is told from the managed opencode package. Claude Code carries a fleet floor, which the report notes. An upgrade or install fails it where the updater, package manager, or installer it runs leaves it below.
- [`install-safety-kit.ps1`][install-safety-kit] drives the Claude Code safety kit installer at `host-setup\agent-safety\claude\install.ps1` from this tree. It skips a host where Claude Code is not installed for this user.
- [`install-global-rules.ps1`][install-global-rules] writes the host-wide agent rules to the global file of each installed Codex or opencode, by running `host-setup\agent-safety\global_rules.py` from this tree.
- [`restore-secrets.ps1`][restore-secrets] pulls the named secret buckets into this user's profile, by running [`scripts/secrets_sync.py`][secrets-sync] from this tree. It pulls only the buckets it is given. It refuses an elevated session and needs `op`, which `install-tools.ps1 -Install op` provides.

Each runs on its own, and each takes `-Help`.

```powershell
host-setup\windows\install-tools.ps1            # report
host-setup\windows\install-tools.ps1 -Install
host-setup\windows\upgrade-host.ps1 -Status
host-setup\windows\setup-github.ps1 -Status
host-setup\windows\setup-wsl.ps1 -Status
host-setup\windows\install-agents.ps1 -Upgrade
```

`setup-github.ps1` reports gh's github.com git protocol and `-Configure` alone leaves it as found, since rewriting a working authentication setup is the operator's call. `-Configure -GhSshProtocol` sets it to ssh. It warns and sets nothing where gh is not installed or not logged in. A protocol set before a login leaves a tokenless entry that gh reports as a failed login. Where gh is logged in with the `admin:public_key` and `admin:ssh_signing_key` scopes, `-Configure` also registers the key through `gh ssh-key add`, the authentication key first. A refused authentication add skips the signing add. `gh auth refresh -h github.com -s admin:public_key,admin:ssh_signing_key` adds the scopes. GitHub's own refusal is the guard against a key that belongs to another account. GitHub holds an authentication key on one account only. So it refuses the authentication add for a key already in use elsewhere, and the warning names that cause. A host that reaches GitHub only through its ssh config therefore registers through gh like any other. Without gh, the script stops at each registration and prints the key to paste. A login missing scopes ends there too. So does a host whose existing ssh identity answers as an account other than `gh`'s active one. That is because `gh` can hold several accounts, and its active one may not be the account the host is meant for. The warning names both accounts. The host cannot detect a key registered on another account as a signing key only, so `gh` may register it on its own account.

## Requirements

**PowerShell 7 or later**, which is `pwsh` rather than the `powershell.exe` that ships with Windows. Every script here requires it. `install-tools.ps1`, `install-agents.ps1`, `restore-secrets.ps1`, `setup-github.ps1`, and `upgrade-host.ps1` refuse an older one and print `winget install --id Microsoft.PowerShell --exact --source winget` as the remedy. `pwsh` is deliberately not a managed tool: a host that cannot run these scripts cannot be repaired by them.

**winget**, which arrives with App Installer from the Microsoft Store.

**Script execution.** A `git clone` carries no mark of the web, so these run under the default `RemoteSigned` policy. A browser-downloaded zip does carry one, and is blocked until `Unblock-File` clears the mark. The `.\` prefix is required when running a script from the current directory, exactly as it is for [`agent-safety/claude/install.ps1`][agent-safety].

`pwsh -File .\install-tools.ps1` answers the `.\` rule and **not** the policy, which still applies to it. On a marked file under `RemoteSigned` it fails with a `SecurityError` naming the file as unsigned. The form that gets past the mark is `pwsh -ExecutionPolicy Bypass -File .\install-tools.ps1`, the same shape [`agent-safety/claude/README.md`][agent-safety-claude-readme] gives for the host-safety installer. `-ExecutionPolicy Bypass` sets only the process scope, which a machine- or user-level policy set by Group Policy still overrides. Prefer clearing the mark with `Unblock-File` over bypassing, since the bypass covers every script that the run touches and does not universally guarantee the run.

## Why winget Is the Only Source

Every tool the contract names has a winget package, so nothing here carries a fallback. That is the whole difference from the Linux script. The Linux script needs three kinds of source because the distribution's package trails upstream on `gh`, on `node` and on `uv`. Where `winget` tracks upstream, the machinery that exists to work around a stale feed has nothing to do.

Ripgrep uses the upstream project's documented `BurntSushi.ripgrep.MSVC` package. It provides the `rg` command used for repository searches and `rg --files` discovery.

The 1Password CLI uses `AgileBits.1Password.CLI`, which provides `op`. It is an optional tool, for a repository that reads its secrets from a 1Password vault. It joins the default selection only under `-Optional`, the same as on Linux, and naming it selects it either way. `-List` shows it either way and marks it `(optional tool)`.

A tool that turns out to have no winget package is a finding to raise rather than a second source to add quietly. This is because the moment one tool comes from somewhere else, this directory stops being one program and becomes two.

## Elevation and Scope

**Run these unelevated.** No `--scope` is passed unless `-Scope` names one. So `winget` acts on the copy it finds, and an installer that needs administrator raises its own prompt. That is the path with the fewest failures, for three reasons that point the same way. Forcing user scope installs a second copy beside a working machine wide one rather than upgrading it. Some installers fail outright when launched from an already elevated process. A user scope install made from an elevated process lands in the administrator's profile rather than the caller's.

Nothing here elevates itself. A run that is already elevated says so and carries on, since that is a caution rather than a refusal.

**Scope is measured, not assumed.** `winget list --scope user` and `--scope machine` answer separately, so the report names where each tool actually sits. The report thereby catches the case worth catching, which is a tool installed in **both** scopes with one copy shadowing the other on `PATH`.

**`-Reinstall` is the only action that removes a tool**, and it always asks first. An `-Upgrade` whose `-Scope` disagrees with the installed copy refuses and names how to remove it, rather than upgrading or adding a second copy.

**A state that could not be read is never reported as an absence.** Where `winget` does not answer what is installed, the tool reports `unreadable` rather than `missing`. In that case an install or upgrade skips it and collects it as a failure. Installing against a state nobody measured is how a second copy lands beside a first one that was there all along.

**What provenance can and cannot be detected.** Scope is solid, and so is a tool that answers on `PATH` while `winget` knows no package for it, which reports as `unmanaged`. Whether a package was installed *by* winget is not solid and is not claimed. For an `exe` or an `msi`, winget runs the vendor's own installer. The resulting uninstall entry is therefore identical whether winget invoked it or a person did. The one positive marker is the uninstall key winget writes for itself on a portable or archive package. The report names it where it is present and says nothing about where it is absent.

**A newer `dotnet` SDK from outside the managed package is named rather than compared.** The `dotnet` row reads the one winget package the fleet manages, `Microsoft.DotNet.SDK.10` today. Its major, `$DOTNET_MAJOR`, is the fleet's default line, the one the hub's `global.json` baseline selects. The script names it rather than reading the hub's `catalog/snippets/configs/global.json` baseline, so it still runs fetched on its own. `tests/test_install_tools.py` fails while the two differ, so a move of that baseline edits both. Visual Studio lands its own SDKs, previews included, in the same directory, and so does another winget SDK package such as the preview one. The `dotnet` status still compares the managed package alone. `dotnet` runs the newest SDK it holds wherever no `global.json` pins another. So the report names in a note the newest one above the managed SDK's version in `dotnet --list-sdks`. It leaves out a major that `winget` lists under an optional id.

**The optional set is the major above the managed one and the two majors below it.** They install only under `-Optional` with `dotnet` named, as `install-tools.ps1 -Install -Optional dotnet`. `-Optional` alone, which a `-Dev` stand-up passes, leaves them out. Once they are selected, each is read on its own. An absent one is installed, except by `-Reinstall` where the managed SDK reads `unmanaged`. One that `winget` answers it does not carry is named and skipped. `-Install` and `-Reinstall` leave an installed one at its version, and `-Upgrade` upgrades one that is behind and names one it leaves alone. One whose install or upgrade fails counts as a failure of the tool, and the rest are still tried. Where the managed SDK's own install or upgrade fails, none of them is tried.

**Another major does not stand in for the managed SDK.** Where `winget` lists one of the optional ids and not the managed SDK, the row reads as not installed. So `-Install`, `-Upgrade`, and `-Reinstall` each install the managed SDK beside it, with or without `-Optional`. Where `dotnet` answers and `winget` lists none of those ids, the row reads `unmanaged` and the managed SDK is not installed. An SDK that Visual Studio landed reads so, since `winget` knows no package for it. So does one under any other id, such as the preview package. Installing the optional set on such a host makes `winget` list one of those ids, so the next `-Install` or `-Upgrade` installs the managed SDK. Where `dotnet` answers, and `winget` lists none of them and did not answer for one, the row reads `unreadable`.

## Self-Updating Packages

Some applications update themselves and never rewrite the version recorded at install time. `winget` reports them as permanently behind, and its manifest marks them as requiring explicit targeting so an upgrade of everything leaves them alone.

These are listed apart, left alone, and printed with **no command beside them**. Offering one invites a full reinstall over a working, already current copy in pursuit of a number that will not move. `MSYS2` is the worked example. It upgrades through `pacman` from inside the msys shell, and the version `winget` shows is the installer's rather than the one it runs. `install-tools.ps1` reports such a tool as `self-updating` rather than `outdated` for the same reason.

## Upgrading PowerShell

`upgrade-host.ps1` runs inside the PowerShell 7 it would upgrade, and Windows will not replace files a running process holds. So it never upgrades `Microsoft.PowerShell` in process. It hands the package to a helper. The helper starts only after every other action of the run has ended, so the re-link and the WSL update finish first. The helper is a Windows PowerShell 5.1 script started with `powershell.exe -NoProfile -ExecutionPolicy Bypass -File` in a window of its own.

The helper text is carried inside `upgrade-host.ps1` and written to the temp directory at launch. The reason is that the script is distributed alone, so a second file would be one that could be missing. The helper deletes its copy when it ends. Its window then stays open until Enter is pressed. Nobody can answer a prompt in a run with redirected input or in a service session. Such a run starts the helper with `-NoPause`, so it ends by itself. A run under `-DryRun` prints the plan and starts nothing.

Each wait in the helper lasts up to 15 minutes for the PowerShell 7 processes to exit. An older MSIX that must be replaced adds a second wait. While it waits, the helper's window lists each `pwsh` process it waits on. Each line gives the process id, its start time, the process that started it, and its command line, each where it could be read. That names a windowless `pwsh`, such as one a terminal multiplexer or an editor keeps, which no window shows. The list is shown again whenever it changes. In an interactive window, Y is offered where a listed process shows a start time, and pressing it stops those processes. One whose start time could not be read is left running, since nothing confirms its id still names it. The list is keyed on each process's id and start time. So a list that has changed is shown again, and a Y pressed before it appeared is dropped. A parent is named only where it started before the process listed, so a parent id reused since reads as exited. A wait that runs out names the processes still running in its outcome, so the next run's report says what held it. The move can take longer than the waits add up to, since winget's own steps and any administrator prompt are outside them. Close every PowerShell 7 window, the one that started it included, once the run that started it has ended. A bootstrap or menu run around that run has to end first too. What it does next depends on where the running PowerShell is installed.

- **An MSI install**, which hosts set up earlier have, since winget's package is MSIX-only from 7.7.0. An offer below 7.7.0 is not handed off, and the run says that PowerShell is left alone. An MSI is not moved while `winget` holds a pin on the package or on the installed copy. `winget` leaves most pinned packages out of its offers, so the run then does not mention PowerShell. Where the pin allows the offered version, `winget` still offers it, and the run says that a pin holds the MSI. Pins that cannot be read count as a pin. The helper first runs `winget install --id Microsoft.PowerShell --exact --source winget --version "<offered>" --force`. The version is the one winget offered. The `--force` makes winget search its source only. So the installed MSI is not seen. The install is then not turned into an upgrade that refuses the change. The MSIX installs under `Program Files\WindowsApps`, apart from the MSI's `Program Files\PowerShell\7`, so the two coexist. It then checks that the MSIX `pwsh` starts and reports a version. Only then does it wait for the MSI's `pwsh` processes to exit and probe the MSIX `pwsh` once more. That probe must report a version that parses and is at or above the offered one, and anything else keeps the MSI with outcome `partial`. It removes the MSI by its product code through `msiexec.exe /x <product code> /passive /norestart MSIRESTARTMANAGERCONTROL=Disable`. That is the uninstall Windows registered for the MSI. `winget uninstall --product-code` is not used. Once winget correlates the MSI to the MSIX's id, that finds no package and exits `0x8A150014`. Windows Installer may raise its own administrator prompt for that removal, since the MSI is installed for the whole machine. Restart Manager is turned off, so Windows Installer closes no process itself, and a file still in use is removed at the next restart. The outcome comes from whether the MSI's uninstall entry is still registered, not from the exit code alone. A declined prompt (1602) and another installation running (1618) are each named. An exit of 3010 is a move that asks for a restart. A failure at any step leaves the MSI installed. That is the ordering that avoids losing the host's PowerShell, as the uninstall-first pattern does.
- **An MSI install with the MSIX registered by a move that did not finish.** The running PowerShell is the MSI build here. The helper's log is what shows such a move. Before the helper installs the MSIX, it records the product code of the MSI it is about to replace, with the machine and the user. It clears the product code in the same write that reports the move as done. A failed install puts the earlier value back, and a later MSIX upgrade keeps it. The record ends with the MSI, so one you remove by hand is not carried into the next log. The next run finishes the move only where the log names the MSI that is installed now, on this machine and for this user. Two cases are not told apart from an unfinished move, so the next run removes the MSI. In one, you remove the MSI and install the same version again before any helper runs. In the other, you back out of an unfinished move by removing the MSIX, and later install it again to keep both. Before you do either, delete `%LOCALAPPDATA%\upgrade-host\powershell-helper.json` while no helper runs. An MSIX older than the offered version is replaced first, after its `pwsh` processes exit. The MSI is removed only if the registered MSIX then reaches that version. When a registered MSIX is at or above the offered version, `-Packages` and `-All` hand off to the helper in a finish mode. Where winget offers nothing, the MSIX must be above the MSI's version instead. Winget then correlates the package to the MSIX and lists no upgrade, so the hand-off happens without one. A pinned package is not moved, and an offer below 7.7.0 is left alone, both as above. Where winget offers nothing, a registered MSIX below 7.7.0 is not taken for a half-done move either. The hand-off and the `-Status` line also need exactly one MSI product code, and without it neither appears. In the finish mode the helper skips the install and probes the MSIX `pwsh`. It waits for the MSI's `pwsh` processes to exit within the wait above, probes again, and removes the MSI by its product code. `-Status` reports the state as "MSI and MSIX both installed; the next run finishes the move", and `-DryRun` prints the plan.
- **An MSI install beside an MSIX with no such record.** Someone may keep both on purpose, so the MSI is never removed, and this is not a failure. Where winget's offer is for the MSIX, the helper upgrades the MSIX alone. Otherwise nothing is upgraded. Either way the run prints the text below. So does `-Status` where no pin is held and the MSIX is at the version `winget` offers or a later one. Where `winget` offers nothing, both print it only for an unpinned MSIX of 7.7.0 or later that is ahead of the MSI. Two hosts that moved by themselves before now get it instead. One has an unrelated older MSIX beside its MSI. The other was left half done by a version of this script that recorded no product code. The versions and the product code here are examples.

  ```text
  Microsoft.PowerShell is not upgraded. The MSI 7.6.1 and the MSIX build 7.7.1.0 are both installed, and this script has no record of starting to replace this MSI, so the MSI is left alone. winget has no MSI of 7.7.0 or later, so upgrade it where it came from. To keep only the MSIX, check that "%LOCALAPPDATA%\Microsoft\WindowsApps\pwsh.exe" starts, close every other PowerShell 7 window, and run in it: msiexec.exe /x "{11111111-2222-3333-4444-555555555555}"
  ```

  The path is printed expanded. An upgrade of the MSIX alone opens with "Only the MSIX is upgraded." instead. Where the MSIX is behind an offer the helper does not take, a `winget install` command for the MSIX follows.

- **An MSIX install** waits for its `pwsh` processes to exit, then runs `winget upgrade --id Microsoft.PowerShell --exact --source winget`.

After the install the helper waits for the registration, because winget can return while the MSIX is still registering. It polls `Get-AppxPackage -Name Microsoft.PowerShell` every 2 seconds for up to 60 seconds. It stops once the package reports a version that parses and is at or above the offered one. When the wait runs out, the outcome is `failed` for the MSI move and `partial` for an MSIX upgrade. It records the version string actually observed, or says that no package was registered. A version that cannot be read as a version is reported as such, apart from one that is older. For the MSI move, the MSI stays in place either way.

The MSIX is registered for one user, and the MSI served every account. So after a move, other accounts and services that call `Program Files\PowerShell\7\pwsh.exe` by path no longer find it. A PowerShell that is neither, such as a zip extract, is left alone and said so.

The helper writes its outcome to `%LOCALAPPDATA%\upgrade-host\powershell-helper.json`. `-Status` reports it without starting an upgrade, and so does an upgrade run in `packages` or `all` mode. `-Wsl` and `-CleanPath` do not read it. Where `%LOCALAPPDATA%\Microsoft\WindowsApps` is not on `Path`, a move also says where the MSIX `pwsh` is reached. A `pwsh` command typed in a console finds it only through that directory. `bootstrap.ps1` and `menu.ps1` look in that directory themselves. winget is an alias in that directory too. Where it is not on `Path`, each script that needs winget calls it there and says so, and leaves `Path` as it was. A winget command a script prints for you to type still needs that directory on `Path`. After a move the helper lists Windows Terminal and VS Code settings files that still name `Program Files\PowerShell\7`. A file it could not read is listed too, marked as not checked. It only lists them and changes nothing.

A row winget lists as upgradable whose exact-id upgrade returns `0x8A150014` gets a hint. Winget cannot target the installed copy by id, usually because the new version uses a different install technology. Run `winget show --id "<Id>"` to check.

## The Path Length Warning

`install-tools.ps1` and `upgrade-host.ps1` warn when the machine and user `Path` together expand past 3700 characters. `install-tools.ps1` checks in its report and after an apply. `upgrade-host.ps1` checks in `-Status` and after an upgrade. Neither upgrade nor install edits `Path`. `upgrade-host.ps1 -CleanPath` is the one action that does, and it removes only the entries "Cleaning Path" below names. Which live entry to drop beyond those stays the operator's call.

The failure this warns ahead of reports nothing itself. Past about 4095 expanded characters, Explorer's rebuild of its environment keeps the machine entries and drops the user half of `Path`. Whatever Explorer launches inherits that. So an editor opened from the Start menu stops finding per-user tools, while a new Windows Terminal tab still finds them.

3700 is a margin chosen below that limit. The check reads the length alone, without asking Explorer what it did. No run of these scripts has pushed a `Path` over the limit, so the limit is as reported rather than as tested here.

The usual route there is `winget`. The [`winget` issue tracker explains][winget-path] that it adds one long `Path` entry per portable package when it cannot create symlinks. That happens when Developer Mode is off and it runs unelevated. Otherwise it links them through a single directory.

`install-tools.ps1` therefore turns Developer Mode on before an install, upgrade or reinstall. It checks `HKLM\SOFTWARE\Microsoft\Windows\CurrentVersion\AppModelUnlock` `AllowDevelopmentWithoutDevLicense` and, where it is not 1, writes it through a `reg.exe` child. That child raises its own UAC prompt, so the script itself still never elevates. A declined prompt or a failed write is reported as a note with its code, and the run goes on. A policy that overrides the value is not read here. A run that cannot show a prompt reports instead of hanging. The report shows the state as a note only where it is off. The note names `-Upgrade` (or `-Install`) as the switch that turns it on. `upgrade-host.ps1 -Status` shows it as `Dev Mode`.

With Developer Mode on, `upgrade-host.ps1 -Packages` and `-All` re-link each portable package already on the user `Path` as a folder under `WinGet\Packages`, with the exceptions below. The id is read from the folder name. A new shortcut can run ahead of another copy of the same command installed elsewhere. `winget` may also keep the package's folder on `Path` or drop it, depending on its version. Either can change the program a new shell starts. So each `.exe` in the package's `Path` folders is first looked up by name on the stored `Path`, machine half first. Each folder is searched for the name with `.ps1` and then each extension in the stored `PATHEXT`, in order. The package's own folders, and a `WinGet\Links` shortcut leading anywhere into the package, are the package itself. A `WinGet\Links` directory that is not on `Path` counts as at its end, where `winget` appends it. A package is not reinstalled where another copy is ahead of its folder or of `WinGet\Links`. A copy behind both changes nothing. One such program skips the whole package. It is listed under "another copy of a command", with both paths and `winget uninstall --id "<Id>" --exact` for removing the `winget` copy. That removes the whole package, so check first that the other copy works. The list names the programs for which no other copy was found. A package is also skipped where a re-link would replace something in `WinGet\Links` that is not its own, under a program's own file name. Where that is another package's shortcut, two packages provide the same command and you decide which to keep. No uninstall command is printed for it, since uninstalling the skipped package would fail on that shortcut, or with `--force` delete it. A folder between the package's folder and `WinGet\Links` may not be readable. This includes one on a drive or share that does not answer, and an entry holding a variable that changed after the terminal started. The package is then skipped and listed apart, with what to do. `-Status` counts both apart from the packages a run reinstalls. The lookup cannot know what `winget` will link without the package's manifest. So a shortcut under a name other than the program's own is not looked up. Neither is a program in a folder of the package that is not on `Path`. Before each reinstall, the package is checked for changes. `winget download --id "<Id>" --exact --version "<installed version>" --source winget --scope user` fetches the same version into a temporary directory, and a zip is extracted there. Every file that exists both in that package and, at the same relative path, in the install folder is compared by SHA256. A file only in the install folder was added by the user and does not count. A package whose installer is not a zip, such as a single program, cannot be compared and is left alone. Any difference means the package is modified. Winget's own guard against replacing changed files is overridden by `--force`, so this check stands in for it. A modified package is not reinstalled. It is listed apart, under "modified since winget installed it, so a reinstall would overwrite its changed files". The list gives the relative paths that differ and the manual `winget install --id "<Id>" --exact --source winget --scope user --force --version "<installed version>"`. The check fails closed. A failed download, an installer that cannot be compared, a failed extraction, or no file in common leaves the package alone. The reason is printed. Every temporary directory is removed afterwards. `-DryRun` downloads nothing and says the check runs before each reinstall. Only a clean comparison is followed by the reinstall with `winget install --id "<Id>" --exact --source winget --scope user --version "<installed version>" --force`. `--force` makes winget search only its source. So the installed copy is not seen. The install is then not converted into an upgrade. An upgrade has nothing to do at the same version. The files are replaced in place and nothing is uninstalled first. `--version` keeps `--force` from moving a pinned package. `install-tools.ps1` holds a portable tool back the same way, before it calls winget, and lists the holders with the `Stop-Process` and rerun commands. A held tool is counted as held back and not as failed. A package with a process running from it is held back, as in an upgrade. A package the same run just upgraded is not reinstalled. It is listed as upgraded but still not linked where its folder stays on `Path`. One whose installed version cannot be read is left alone. So is one whose installer type winget would pick for the reinstall is neither `portable` nor `zip`. One that is reinstalled but still has no link is reported apart. A manifest that keeps its folder on `Path` by design never links, so the package's id and installed version are recorded in `%LOCALAPPDATA%\upgrade-host\relink-no-link.json`. A later run does not reinstall it while that version stays installed, and lists it as not re-linked. A new version, after an upgrade, gets one more reinstall. A reinstall can also stay unlinked for a reason on the host, such as a policy holding Developer Mode off. Once that is fixed, removing a package's entry from that file lets the next run reinstall it. The run and `-Status` both name the file. A package that a reinstall does link is dropped from the record. A record that is missing or cannot be read counts as empty, which costs at most one more reinstall per package. `-Status` reports how many portable packages are on `Path` as a folder with no link, and counts the recorded ones apart. A reinstall tries to fix that and may not. One residual risk remains. A reinstall can fail after it started writing. Winget's own cleanup of a failed fresh install then removes the package. Each failure is reported by its code.

To recover, remove entries, then sign out and back in. Shortening an entry with a variable such as `%LOCALAPPDATA%` shrinks the stored value and leaves the expanded length the same.

## Cleaning Path

`upgrade-host.ps1 -CleanPath` removes the entries below from `Path`, and `-Status` lists them without removing anything.

- **A duplicate.** Entries are compared after expanding variables, folding case, removing surrounding quotes, and trimming a trailing `\` or `\.`. The first in effective order is kept, machine before user. So a user entry repeating a machine one is removed from the user half.
- **A dead entry**, whose directory does not exist, or which names a file rather than a directory. An entry is dead only when its drive or share root answers and the directory does not. An entry under an unmounted drive or an offline share is listed and kept. So is one holding a variable that does not expand, and one that is not a full path. So too is one holding a variable whose stored value changed after the terminal started, since this process would expand it to the old directory. A state that could not be read is never reported as an absence.
- **An empty entry**, from a doubled or trailing `;`, or one holding nothing but quotes.
- **A redundant package entry**, a folder under `WinGet\Packages`. The entry may end in `\` or `\.`. It is redundant where every `.exe` in it has a shortcut in `WinGet\Links`. The shortcut has the same file name and leads to that program. A re-link can leave such an entry behind. A shortcut under another name does not count, since a script naming the program by its own name would find nothing. A machine `Path` entry is judged only against the machine `WinGet\Links` directory. A user's `WinGet\Links` never justifies removing one. These folders are kept. One holding a `.dll`, since a tool loading DLLs from its own folder may still need it on `Path`. One holding a command that is not an `.exe`, which is a script or any extension in the host's `PATHEXT`. One with no `.exe`, one whose files could not be read, and one with an `.exe` that has no shortcut. So is one whose `WinGet\Links` directory is not on `Path` or could not be read. The folder may then be the only route to its commands. So is one where another copy of one of its commands is ahead of its shortcut. That copy runs today, or would run once the entry left `Path`. The commands are looked up as a re-link looks them up, and a machine entry on the machine `Path` alone. The run lists the kept entry with both paths, which of the two cases it is, and `winget uninstall --id "<Id>" --exact`, with the same warning as a re-link. It names the programs with no other copy, from all of the package's `Path` folders. For a machine entry the machine `Path` alone is searched, and the line says so. A copy behind the shortcut does not keep the entry. A folder that cannot be read keeps it only where it sits between the entry and `WinGet\Links`, in that order. `-Status` reports the redundant count apart from the rest.

It reads and writes each half's raw registry value, keeping its `REG_EXPAND_SZ` kind and every kept entry's unexpanded text and place. Writing the expanded `Path` back would freeze `%USERPROFILE%` and its like into literal paths. It asks first unless `-Yes` was given, and `-DryRun` prints the value it would write instead. After the prompt it reads both halves again and writes neither where either changed, so it never reverts a change an install made meanwhile. Where the second write fails after the first succeeded, it says which half was written and still broadcasts the change. Before each write it prints the previous value, so a cleanup can be undone by hand. After writing it broadcasts the environment change, so a program started afterwards sees the new `Path` without a sign-out.

**Elevation is detected and never required.** Unelevated, it cleans the user half, lists the machine findings, and exits successfully. It names an elevated run, such as the same command under `gsudo`, as the way to remove them. Elevated, it cleans both halves. It raises no UAC prompt of its own and refuses no run for its elevation state, which keeps "Elevation and Scope" above.

An elevation as another account opens that account's user `Path` rather than the signed-in user's, the same hazard "Elevation and Scope" names for a user-scope install. So an elevated run writes the user half only when it runs as the owner of its session's Explorer. Otherwise it cleans the machine half and lists the user findings with the reason. `gsudo` elevates the same user by default, so its runs clean both halves.

It does not find an entry fully shadowed by earlier ones. Removing one can drop a DLL or a script that something else loads from it. It also does not ask Explorer whether it dropped the user half.

## Why There Is No Linter Category

Neither this tooling nor its Linux sibling installs `markdownlint`, `cspell`, `actionlint`, `editorconfig-checker`, `shellcheck`, `shfmt`, `PSScriptAnalyzer`, `check-jsonschema` or `ruff`. That is a decision rather than a gap.

Each of those runs as a pinned container image or through `uvx`, which is what keeps a local run and CI the same check. The image tag fixes the version. Installing native copies through `winget` would put a second, unpinned version of each on the host. A local run would then differ from CI, which is the exact property the pinned images exist to guarantee. The only host requirements any of it creates are `docker` and `uv`, and both are already in the registry.

## bootstrap.ps1

[`bootstrap.ps1`][bootstrap-ps1] is a fifth script, and the odd one out. It sits beside [`bootstrap.sh`][bootstrap] at the top of [`host-setup/`][host-setup-readme] rather than here. This is because it is the same concern as that file rather than a fifth member of this registry. It exists to stand up a host that has no git and no checkout, the same problem `bootstrap.sh` solves on Linux.

An unverified loader is worse than none, and that is why this one does more than fetch a tarball. It runs under Windows PowerShell 5.1, the one shell a fresh Windows host guarantees. It hands off to `pwsh` only once it has found or installed it through `winget`. That is because every script in this directory requires PowerShell 7. It pins TLS 1.2 itself rather than assume a fresh console's default reaches GitHub. And it checks a fetched tree for the marker it wrote before removing anything under `-Dir`, the same rule `bootstrap.sh` follows on Linux. None of that verifies the tooling it goes on to run, which stays exactly as unverified against a genuinely fresh host as it always was. It verifies the one step earlier this loader adds, standing up the interpreter everything past it depends on.

```powershell
pwsh -NoProfile -File ..\bootstrap.ps1 -Help
..\bootstrap.ps1 -Report -DryRun
```

## menu.ps1

[`menu.ps1`][menu-ps1] sits beside [`menu.sh`][menu] at the top of [`host-setup/`][host-setup-readme] for the same reason `bootstrap.ps1` sits beside `bootstrap.sh`. That reason is that `menu.ps1` fronts this registry's scripts rather than joining it. [`host-setup/README.md`][host-setup-readme] "The Human Menu" carries `menu.ps1`'s full contract. `menu.ps1` shares `bootstrap.ps1`'s PowerShell 5.1 to `pwsh` handoff, and it adds entries with no Linux peer, since each is a Windows-side concern: `setup-wsl.ps1 -Status` and `upgrade-host.ps1 -CleanPath`.

```powershell
pwsh -NoProfile -File ..\menu.ps1 -Help
..\menu.ps1 -DryRun
```

## Docker Desktop and WSL

`setup-wsl.ps1` **reports** the Docker Desktop integration and never writes it. Docker holds those settings in memory and rewrites its settings file from that copy while it runs. An edit made here is therefore discarded at Docker's next save. An edit made while it is stopped is likewise undone by the next start. Change it in Docker Desktop under Settings, Resources, WSL integration.

`upgrade-host.ps1 -Wsl` **refuses while Docker Desktop is running**, because Docker holds the WSL service open and the update then fails part way rather than declining. Quit Docker from its tray icon first, since pausing it is not enough. The refusal fires under `-DryRun` too, so a dry run reports the truth rather than printing a command that would not have worked.

Docker's own `docker-desktop` distribution is excluded from every distribution listing, since it is Docker's rather than one an operator installed.

`install-tools.ps1` checks, before installing or upgrading `docker`, that `wsl.exe` is present and reports a WSL version at or above `2.1.5`. That is Docker Desktop's own documented floor for the platform it depends on. Where `wsl.exe` is missing entirely it skips `docker` and names the remedy (`wsl --install --no-distribution`), the one case this still leaves to a person. Standing up WSL from nothing is a different action from bringing an existing platform current. That is the same reasoning that keeps a distribution *install* in `setup-wsl.ps1` rather than folded in here. The same check surfaces as a note under `-Report`, read-only, before a caller ever runs `-Install`.

Where WSL is present but behind the floor, or `docker` itself is about to change version, `install-tools.ps1` drives the fix itself. It does so rather than only naming it, asking first unless `-Yes` was given. Where Docker Desktop is running, it stops it through its own CLI (`docker desktop stop`, not the tray icon) rather than leave it up through the change. It runs `wsl --update` where the floor is not met. Once the `docker` package itself is also settled, it shuts every WSL distribution down with `wsl --shutdown` and starts Docker Desktop again (`docker desktop start`). A run that finds Docker Desktop already stopped has nothing to restore, so it stops there too: neither the shutdown nor the restart runs.

This moved a boundary the tool used to hold. WSL used to be read-only here, and `upgrade-host.ps1 -Wsl` was the only thing that ever ran `wsl --update`. The reasoning was that an update restarts every distribution and that does not belong as a side effect of installing a different tool. Two things moved it. Docker Desktop's own per-distro WSL integration goes stale across an engine bump often enough to have a name on Docker's own tracker (`WSL integration with distro '<name>' unexpectedly stopped`). The dialog's own "Restart the WSL integration" button does not clear it. This is because it retries the proxy inside the distro that is already running against the same stale state. A full stop, `wsl --shutdown`, start cycle does clear it. And once a `docker` version bump already needed that exact stop-then-restart window to recover its own integration, updating WSL in that window costs nothing extra. Updating WSL in that window also skips the `upgrade-host.ps1 -Wsl` refusal a Docker Desktop already running would otherwise walk straight into.

`wsl --update` installs through its own MSI and raises a UAC prompt when this `pwsh` is not itself elevated. That is the state the rest of this tooling deliberately stays in. Nothing can answer that prompt unattended. So where the process is neither elevated nor at an interactive console, `install-tools.ps1` refuses to start the update rather than hang. In that case it restores Docker Desktop to how it found it first.

## Differences From the Linux Tooling

| Linux | Windows | Why |
| --- | --- | --- |
| `upgrade-host.sh --release` moves to the next distribution release | no peer | Windows Update owns a feature update, and an action pretending to drive one is the one thing this must not carry |
| `install-tools.sh` carries several functions per tool | `install-tools.ps1` carries one registry record per tool | Every source is `winget`, so the per-tool variation those functions exist for does not arise |
| `git-restore-mtime` is managed | not managed | The spec declares it not applicable on Windows, since it serves a Linux deploy path |
| `powershell` is an optional tool, selected under `--optional` | no peer | `pwsh` runs every script here, so on Windows it is a prerequisite rather than a managed tool |
| `mc` is an optional tool from the distro, selected under `--optional` | no peer | Midnight Commander is a console file manager for a Linux development host, and a Windows host keeps its own file manager |
| `op` comes from 1Password's own apt repository, on `amd64`, `arm64`, and `armhf` only | `op` comes from `winget` as `AgileBits.1Password.CLI` | No distro packages it, while `winget` carries the vendor's own build |
| `install-tools.sh` refuses docker entirely inside a WSL *distribution* | `install-tools.ps1` checks the WSL *platform* version before installing docker | A WSL distribution takes docker only from Docker Desktop's own WSL integration, and Windows needs WSL2 present for Docker Desktop's own backend |
| `sudo` re-runs a command as root | nothing elevates | `winget` raises UAC per installer, which is the path with the fewest failures |
| `install-tools.sh --sudo-timestamp` shares one sudo credential cache across a user's terminals | no peer | Nothing here elevates on Windows, so there is no cached credential to share |
| `unmanaged` means the upstream repository is unconfigured, or, for `dotnet` and `powershell` with nothing installed, that Microsoft's feed is absent. The [Linux README][linux-readme] gives the full condition | `unmanaged` means the tool is on `PATH` and winget knows no package for it | A related question, by a different mechanism |
| `--json` reports `mechanism` as `apt`, `binary`, or `docker-desktop` | `-Json` reports `mechanism` as `winget`, `source` as the winget package id, and adds each tool's `scope` list | `winget` is the one package manager here, and scope is the one column Linux has no peer for. The report's shape is otherwise the one the [Linux README][linux-readme] describes. Linux `--json` reports `schema` 2 and Windows `-Json` still reports `schema` 1. A `multiple` row's `installed` is `null`, its note naming the versions |
| `python-is-python3` supplies the `python` name, under `--optional` | `install-tools.ps1` supplies the `python3` name itself, always | Debian packages the alias and Windows does not, so the one platform installs a package and the other writes the file. A Microsoft Store placeholder alias that holds the name is reported, with the Settings page that turns it off, and nothing is deleted |
| `credential.helper cache --timeout=3600` | `credential.helper manager`, and only where unset | Git Credential Manager ships with Git for Windows |
| `ssh-agent` is a socket, started per shell | `ssh-agent` is a Windows service, reported and not started | Starting it needs administrator, and nothing here elevates |
| no WSL script | `setup-wsl.ps1` | WSL is a Windows-side concern with no Linux-side peer |

The scripts here share no file with each other. The roughly thirty duplicated lines of logging, the dry-run wrapper and the confirmation prompt are identical rather than merely similar. That is the same rule the Linux scripts follow, for the same reason, and it is stated in [`host-setup/README.md`][host-setup-readme]. Do not factor them out. `install-tools.ps1` and `upgrade-host.ps1` each carry the `Path` length functions under the same rule, and a test holds the two copies equal.

## Verification

Read-only first, and nothing below changes the host.

```powershell
pwsh -NoProfile -File host-setup\windows\install-tools.ps1 -Help
host-setup\windows\install-tools.ps1 -List
host-setup\windows\install-tools.ps1 -Report
host-setup\windows\upgrade-host.ps1 -Status
host-setup\windows\setup-github.ps1 -Status
host-setup\windows\setup-wsl.ps1 -Status
host-setup\bootstrap.ps1 -Report -DryRun
```

Then the dry runs, which print what each action would do:

```powershell
host-setup\windows\install-tools.ps1 -Upgrade -DryRun
host-setup\windows\install-tools.ps1 -Install -Repo C:\path\to\repository -DryRun
host-setup\windows\upgrade-host.ps1 -Packages -DryRun
host-setup\windows\upgrade-host.ps1 -CleanPath -DryRun
host-setup\windows\setup-github.ps1 -Configure -DryRun
host-setup\windows\setup-wsl.ps1 -Install Debian -DryRun
```

`-Repo` adds the repository's `install.windows` entries to the report or action. Only `winget` package IDs are accepted. The script does not execute the declaration's `remedy` text.

Two of those are guards rather than previews, and each prints a refusal rather than a command. They are `upgrade-host.ps1 -Wsl -DryRun` on a host running Docker Desktop, and an `-Upgrade` whose `-Scope` disagrees with the installed copy. A `[dry run]` line from either means the guard sits in the wrong place.

The scripts are checked by `PSScriptAnalyzer`, which runs in CI as the peer of the `shellcheck` step and locally through the invocation in [`GOVERNANCE.md`][governance]. [`tests/test_bootstrap.py`][test-bootstrap] asserts that every tool the spec requires is one this registry carries, and that every name its `$OPTIONAL_TOOLS` list holds is one too. It also asserts that no script here opens with a shebang.

<!-- Repo -->

[agent-safety]: ../agent-safety/claude/install.ps1
[agent-safety-claude-readme]: ../agent-safety/claude/README.md
[bootstrap]: ../bootstrap.sh
[bootstrap-ps1]: ../bootstrap.ps1
[governance]: ../../GOVERNANCE.md
[host-setup]: ../../docs/host-setup.md
[host-setup-readme]: ../README.md
[install-agents]: ./install-agents.ps1
[install-global-rules]: ./install-global-rules.ps1
[install-safety-kit]: ./install-safety-kit.ps1
[install-tools]: ./install-tools.ps1
[linux-readme]: ../linux/README.md
[menu]: ../menu.sh
[menu-ps1]: ../menu.ps1
[restore-secrets]: ./restore-secrets.ps1
[secrets-sync]: ../../scripts/secrets_sync.py
[setup-github]: ./setup-github.ps1
[setup-wsl]: ./setup-wsl.ps1
[test-bootstrap]: ../../tests/test_bootstrap.py
[upgrade-host]: ./upgrade-host.ps1
[winget-path]: https://github.com/microsoft/winget-cli/issues/3601
