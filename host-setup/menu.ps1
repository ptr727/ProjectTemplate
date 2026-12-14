# A human-facing front end over the scripts this fleet otherwise authors for an agent following instructions.
# The scripts are:
#   - the host tooling in host-setup\windows\
#   - the repo-level tools in scripts\ and spec\ that ptr727/ProjectTemplate hosts and every other repo reaches rather than carries
# Menu options rather than a command a human has to already know, and a forcing function on the tools it fronts.
# A task with no discoverable menu entry is a gap in the tools themselves.
#
# Fetchable on its own, like bootstrap.ps1.
# Run it from a hub checkout directly, or download this one file into a downstream repo and it clones the hub itself.
# Where bootstrap.ps1 stands a host up and stops, this loops so a human answers more than one question in a sitting.
# This menu knows the difference between "the hub" and "a repo this host happens to be sitting in".
# So this menu can offer each their own tasks.
#
# Runs under Windows PowerShell 5.1, the one shell a fresh Windows host guarantees.
# This script hands off to PowerShell 7 the same way bootstrap.ps1 does, since every host-setup\windows script it drives requires that version.

[CmdletBinding()]
param(
    [Alias('n')][switch]$DryRun,
    [Alias('y')][switch]$Yes,
    [string]$Ref,
    [string]$Dir,
    [switch]$Keep,
    [Alias('h')][switch]$Help
)

# Captured before anything else touches scope, so the pwsh handoff below can rebuild the argument list this process was bound with.
# This avoids reaching for an automatic variable from inside a nested function.
$SCRIPT_BOUND_PARAMETERS = $PSBoundParameters

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
# A non-zero exit from git or a driven script is an answer here rather than a failure.
$PSNativeCommandUseErrorActionPreference = $false

$HUB_REPO = 'ptr727/ProjectTemplate'
$HUB_URL = "https://github.com/$HUB_REPO"
$DEFAULT_REF = 'main'

# Every parameter is read into a variable here rather than from inside a function, matching bootstrap.ps1.
# A script parameter reached only from a nested scope reads as declared and never used.
# That is a finding on each one, and it hides a parameter that genuinely is unused.
$DRY_RUN = [bool]$DryRun
$ASSUME_YES = [bool]$Yes
$REF = if ($Ref) { $Ref } else { $DEFAULT_REF }
$KEEP = [bool]$Keep
$WANT_HELP = [bool]$Help

# No placeholder for $DIR here, matching bootstrap.ps1.
# PowerShell variable names are case-insensitive, so $DIR and the -Dir parameter $Dir are the same variable.
# Resolve-Directory's own assignment in main is what gives that variable its resolved value.
$HUB_ROOT = ''
$HUB_FETCHED = $false
$HUB_FETCH_TOKEN = ''
$IS_HUB_CHECKOUT = $false
$DOWNSTREAM_ROOT = ''
$DOWNSTREAM_NAME = ''
$PWSH_PATH = ''
$HUB_LOCK = $null
$QUIT = $false
$BAD_CHOICE = $false

# --- Output ---

function log { param([string]$Message = '') Write-Host $Message }
function info { param([string]$Message) Write-Host "  $Message" }
function step { param([string]$Message) Write-Host "`n==> $Message" }
function warn { param([string]$Message) [Console]::Error.WriteLine("WARNING: $Message") }
function die { param([string]$Message) [Console]::Error.WriteLine("ERROR: $Message"); exit 1 }
# Reports a task-time error without ending the process, unlike die.
# A dispatched action's failure returns to the menu, and only a startup failure (bad arguments, no git) is fatal.
function fail { param([string]$Message) [Console]::Error.WriteLine("ERROR: $Message") }

function usage {
    # The closing marker of a here-string has to sit at column 0, so this block is deliberately unindented.
    Write-Host @'
Usage: menu.ps1 [options]

An interactive menu over this fleet's host and repo tooling: update the host tools, upgrade the
OS packages, bring the coding agents current (tools, skills, safety kit, global rules), audit a
cataloged repo, and pull the hub's verbatim-owned files, or just the verbatim rule sections inside a
mixed file, into a downstream repo's own worktree. Run from a hub checkout or from any other repo.
Only the tasks that apply to that checkout are shown.

Options:
  -y, -Yes          Pass -Yes to each tool this menu runs, so a tool does not prompt. The menu's
                    own choice, confirmation, and repo-name prompts still ask.
  -n, -DryRun       Print what each step would run, change nothing
      -Ref REF      Hub branch, tag, pull request ref, or commit to run from, default main
      -Dir PATH     Where a fetched hub checkout is cloned, default %LOCALAPPDATA%\host-setup
      -Keep         Leave a fetched hub checkout in place, which is removed by default
  -h, -Help         Show this help

With no console to ask on, this prints the same reminder bootstrap.ps1 does and exits, since a
redirected run is not a place to answer a menu.
'@
}

# --- pwsh handoff ---
#
# Everything above this point, and the functions below, run under Windows PowerShell 5.1.
# That means no ternary or null-coalescing operator, no multi-argument Join-Path, nothing newer than that runtime parses.
# Everything past the handoff may use whatever pwsh 7 accepts, though it mostly does not need to.
# Identical in shape to bootstrap.ps1's own handoff, kept as a separate copy rather than a shared module.
# A script fetched alone would otherwise fail on a missing sibling file.

function Resolve-Pwsh {
    $command = Get-Command pwsh -ErrorAction SilentlyContinue
    if ($command) { return $command.Source }
    $candidates = @((Join-Path $env:ProgramFiles 'PowerShell\7\pwsh.exe'))
    if (${env:ProgramFiles(x86)}) { $candidates += (Join-Path ${env:ProgramFiles(x86)} 'PowerShell\7\pwsh.exe') }
    $candidates += (Join-Path $env:LOCALAPPDATA 'Microsoft\WindowsApps\pwsh.exe')
    foreach ($candidate in $candidates) {
        if (Test-Path -LiteralPath $candidate) { return $candidate }
    }
    return $null
}

function Add-WingetAliasPath {
    if (Get-Command winget -ErrorAction SilentlyContinue) { return }
    $aliases = Join-Path $env:LOCALAPPDATA 'Microsoft\WindowsApps'
    if (-not (Test-Path -LiteralPath (Join-Path $aliases 'winget.exe'))) { return }
    $env:Path = "$env:Path;$aliases"
    info "winget is reached through $aliases, which is not on Path, so this run adds it to its own Path."
}

# PowerShell 7 is deliberately not a managed host tool: a host that cannot run these scripts cannot be repaired by them.
function Install-Pwsh {
    Add-WingetAliasPath
    if (-not (Get-Command winget -ErrorAction SilentlyContinue)) {
        die 'pwsh (PowerShell 7) is not installed, and winget is not on this host to install it. Install "App Installer" from the Microsoft Store, or install PowerShell 7 directly from https://aka.ms/PSWindows, then run this again.'
    }
    step 'Installing PowerShell 7'
    & winget install --id Microsoft.PowerShell --exact --source winget --accept-source-agreements --accept-package-agreements --silent --disable-interactivity | Out-Host
    $wingetExit = $LASTEXITCODE
    $found = Resolve-Pwsh
    $registrationDeadline = (Get-Date).AddSeconds(60)
    while (-not $found -and $wingetExit -eq 0 -and (Get-Date) -lt $registrationDeadline) {
        Start-Sleep -Seconds 2
        $found = Resolve-Pwsh
    }
    if (-not $found) {
        die "winget exited $wingetExit installing PowerShell 7, and pwsh could still not be found. Close this console and paste the setup lines again, or install it from https://aka.ms/PSWindows."
    }
    return $found
}

# Rebuilds the arguments this process was bound with, since a param() bound script has no raw $args left to forward.
function Get-ForwardedArgument {
    $forward = @()
    foreach ($key in $script:SCRIPT_BOUND_PARAMETERS.Keys) {
        $value = $script:SCRIPT_BOUND_PARAMETERS[$key]
        if ($value -is [switch]) {
            if ($value.IsPresent) { $forward += "-$key" }
        } else {
            $forward += "-$key"
            $forward += "$value"
        }
    }
    return , $forward
}

# The same parameters Get-ForwardedArgument forwards, rendered as one pasteable command-line string rather than split into argv elements.
# Classified by SCRIPT_BOUND_PARAMETERS's own type rather than by a value's shape.
# A value that happens to look like a flag (-Ref '-Yes') would otherwise print unquoted and bind as its own switch when pasted.
# That is exactly the bug guessing from shape produced here before.
function Format-ForwardedArgumentForDisplay {
    $parts = foreach ($key in $script:SCRIPT_BOUND_PARAMETERS.Keys) {
        $value = $script:SCRIPT_BOUND_PARAMETERS[$key]
        if ($value -is [switch]) {
            if ($value.IsPresent) { "-$key" }
        } else {
            "-$key"
            "'" + ("$value" -replace "'", "''") + "'"
        }
    }
    return ($parts -join ' ')
}

function Invoke-PwshHandoff {
    $pwshPath = Resolve-Pwsh
    if (-not $pwshPath) { $pwshPath = Install-Pwsh }
    $forward = Get-ForwardedArgument
    & $pwshPath -NoProfile -ExecutionPolicy Bypass -File $PSCommandPath @forward
    exit $LASTEXITCODE
}

# --- Hub resolution ---

# The owner/name from a remote.origin.url in any of the shapes git or the GitHub UI hand out.
# Empty where the checkout carries no origin at all.
function Get-OriginSlug {
    param([Parameter(Mandatory)][string]$Root)
    $url = (& git -C $Root config --get remote.origin.url 2>$null)
    if ($LASTEXITCODE -ne 0 -or -not $url) { return '' }
    $slug = "$url".Trim()
    $slug = $slug -replace '^git@github\.com:', ''
    $slug = $slug -replace '^ssh://git@github\.com/', ''
    $slug = $slug -replace '^https://github\.com/', ''
    $slug = $slug -replace '\.git$', ''
    return $slug
}

# A marker sitting beside the clone rather than inside it.
# So a -Dir pointed at a directory this run does not own is never the one removed on exit.
function Get-MarkerPath { Join-Path $script:DIR 'hub.owned' }

# Answers whether an existing $DIR\hub may be removed: absent, or created by this run.
function Test-HubRemovable {
    $hubPath = Join-Path $script:DIR 'hub'
    if (-not (Test-Path -LiteralPath $hubPath)) { return $true }
    if (Test-Path -LiteralPath (Get-MarkerPath)) { return $true }
    fail "$hubPath exists and this run did not create it, so it will not be removed. Pass -Dir to choose another cache location."
    return $false
}

function Test-HubFetchedHere {
    if (-not $script:HUB_FETCH_TOKEN) { return $false }
    $recorded = Get-Content -LiteralPath (Get-MarkerPath) -Raw -ErrorAction SilentlyContinue
    return ("$recorded".Trim() -eq $script:HUB_FETCH_TOKEN)
}

function Get-HubLockPath { Join-Path $script:DIR 'hub.lock' }

# The file menu.sh locks, held with FileShare.None.
# On Linux, .NET implements FileShare.None as an exclusive flock, and on Windows FileShare.None refuses any other open handle.
# So the two menus sharing one -Dir serialize against each other.
# A session that dies releases it, and the file stays in place, matching menu.sh.
# That is because removing it while held would let a third session lock a new file under the same name.
function Lock-Hub {
    $lock = Get-HubLockPath
    try {
        New-Item -ItemType Directory -Path $script:DIR -Force | Out-Null
    } catch {
        fail "Could not create $script:DIR for its lock file: $($_.Exception.Message)"
        return $null
    }
    $waited = $false
    while ($true) {
        try {
            return [IO.File]::Open($lock, 'OpenOrCreate', 'ReadWrite', 'None')
        } catch [System.Management.Automation.MethodInvocationException] {
            # A held lock is a sharing or lock violation on Windows and the flock's EWOULDBLOCK on Linux, each carried in the HResult.
            # A full disk or a read-only mount is a plain IOException too, and would otherwise be waited on forever.
            # The open does not block on either platform, so a held lock is waited out by retrying it.
            $reason = $_.Exception.InnerException
            $code = $reason.HResult -band 0xFFFF
            $held = if ($IsWindows) { $code -in 32, 33 } else { $code -eq 11 }
            if (-not $held) {
                fail "Could not open $lock for locking. Check that $script:DIR is writable: $($reason.Message)"
                return $null
            }
        }
        if (-not $waited) {
            info "Waiting for another session using $script:DIR\hub..."
            $waited = $true
        }
        Start-Sleep -Milliseconds 250
    }
}

function Invoke-WithHubLock {
    # The single lock over $script:DIR\hub, shared by every writer (Invoke-FetchHub, Invoke-Cleanup) and every reader (Invoke-HostTool, and each action's Confirm-HubRoot-then-Invoke-HubUvScript span) alike.
    # Unlike menu.sh, which gives readers a genuine shared mode, every caller here takes the same exclusive lock.
    # This trades reader concurrency for a locking scheme simple enough to get right.
    # That trade is not always brief.
    # Invoke-HostTool holds this lock for its entire spawned tool run, which can be a long OS package upgrade.
    # So a second session waiting here can wait as long as that run takes, not just for a quick read.
    # This locking scheme still closes the actual TOCTOU.
    # A concurrent Invoke-FetchHub's Remove-Item can no longer land between a reader confirming $HUB_ROOT is fresh and that reader actually using it.
    # That is because both the reader and the fetch now hold this same lock for that whole span.
    # The lock is not held just around the read's own final call.
    # A span already holding the lock runs the scriptblock as it is.
    # That is because of the following.
    #   - Invoke-FetchHub is reached from inside such a span through Confirm-HubRoot.
    #   - A second open of the file would wait on this session's own lock forever.
    # -DryRun runs it unlocked too, matching menu.sh, since a dry run never fetches or reads $DIR\hub.
    # That is also because a dry run must not create $DIR or a lock file where neither existed.
    # A lock that cannot be taken at all returns $Failed without running the scriptblock.
    # That is the value each caller already returns for its own task failing.
    # That is the caller's own value rather than a fixed $false.
    # The reason is that a $false would read as exit code 0 to a caller comparing it with -eq.
    # ArgumentList is forwarded to the scriptblock positionally (its own param() block names them), rather than relying on the scriptblock closing over the caller's variables directly.
    # Passed this way, PSScriptAnalyzer's PSReviewUnusedParameter sees the caller's own parameters referenced at the call site.
    # A bare closure reads as an unused parameter to that rule instead.
    # That is because the rule does not trace a variable read inside a nested scriptblock back to the enclosing function's own param() block.
    param([Parameter(Mandatory)][scriptblock]$ScriptBlock, [object[]]$ArgumentList = @(), [object]$Failed = 1)
    if ($script:HUB_LOCK -or $script:DRY_RUN) { return (& $ScriptBlock @ArgumentList) }
    $script:HUB_LOCK = Lock-Hub
    if (-not $script:HUB_LOCK) { return $Failed }
    try {
        & $ScriptBlock @ArgumentList
    } finally {
        $script:HUB_LOCK.Dispose()
        $script:HUB_LOCK = $null
    }
}

function Invoke-FetchHub {
    # -DryRun promises to change nothing, and fetching is the one real change this whole script makes to the host.
    if ($script:DRY_RUN) {
        fail "This task needs a fetched hub checkout, and fetching one is itself a change -DryRun does not make. Run without -DryRun, or from inside a hub checkout already on $script:DEFAULT_REF."
        return $false
    }
    # Held for the fetch's own span rather than for the rest of this session.
    # Invoke-InteractiveMenu's loop keeps a session alive well past its one fetch.
    # Holding the lock that long would block every other menu sharing this -Dir until this session quits.
    # A second session starting its own fetch while this one is still reading the tree it just cloned is not a residual race.
    # That is because every read (Invoke-HostTool, and each action's Confirm-HubRoot-then-Invoke-HubUvScript span) takes this same lock itself, via Invoke-WithHubLock, for its own whole span.
    return (Invoke-WithHubLock -Failed $false -ScriptBlock { Invoke-FetchHubLocked })
}

function Invoke-FetchHubLocked {
    step "Fetching $script:HUB_REPO at $script:REF"
    if (-not (Test-HubRemovable)) { return $false }
    $hubPath = Join-Path $script:DIR 'hub'
    if (Test-Path -LiteralPath $hubPath) {
        try {
            Remove-Item -LiteralPath $hubPath -Recurse -Force
        } catch {
            fail "Could not remove $hubPath to fetch it again. Check that nothing holds a file under it: $($_.Exception.Message)"
            return $false
        }
    }
    # Marked as ours before git can create anything under $hubPath, not only once the clone also succeeds.
    # Git can leave a partial directory behind on a failed or interrupted clone.
    # An unmarked one would then block every retry until removed by hand.
    $token = [guid]::NewGuid().ToString('N')
    try {
        Set-Content -LiteralPath (Get-MarkerPath) -Value $token
    } catch {
        fail "Could not write $(Get-MarkerPath). Check that $script:DIR is writable: $($_.Exception.Message)"
        return $false
    }
    $script:HUB_FETCH_TOKEN = $token
    # A full clone of the default branch first, whatever -Ref names.
    # That is because of the following.
    #   - spec\audit.py walks the hub's own history to judge whether a carried copy is trailing the file it was copied from.
    #   - A shallow clone would read every file as changed at the truncation boundary.
    # Piped to Out-Host rather than left bare.
    # An unassigned native call's stdout otherwise joins this function's own return value.
    # The return $true/$false below would then be appended to that value instead of replacing it.
    & git clone --quiet --branch $script:DEFAULT_REF --single-branch $script:HUB_URL $hubPath | Out-Host
    if ($LASTEXITCODE -ne 0) {
        fail "Could not clone $script:HUB_REPO. Check that this host reaches github.com."
        # The marker goes with the directory it marked.
        # An orphaned one left behind would grant false ownership to whatever unrelated directory a person later puts at this same path.
        Remove-Item -LiteralPath $hubPath -Recurse -Force -ErrorAction SilentlyContinue
        Remove-Item -LiteralPath (Get-MarkerPath) -Force -ErrorAction SilentlyContinue
        return $false
    }
    # Set the moment the clone lands, whatever -Ref still has to do.
    # Invoke-Cleanup is gated on this flag, and a later ref-specific failure below must still remove the tree this step already created.
    $script:HUB_FETCHED = $true
    if ($script:REF -ne $script:DEFAULT_REF) {
        & git -C $hubPath fetch --quiet origin $script:REF | Out-Host
        if ($LASTEXITCODE -ne 0) {
            fail "Could not fetch $script:REF from $script:HUB_REPO. Check the ref exists."
            return $false
        }
        & git -C $hubPath checkout --quiet FETCH_HEAD | Out-Host
        if ($LASTEXITCODE -ne 0) {
            fail "Could not check out $script:REF"
            return $false
        }
    }
    $script:HUB_ROOT = $hubPath
    info "Cloned to $script:HUB_ROOT"
    return $true
}

# Whether the current checkout is the hub, by origin identity alone, independent of -Ref or of whether that checkout is fresh enough to reuse.
function Test-HubCheckout {
    $top = (& git rev-parse --show-toplevel 2>$null)
    if ($LASTEXITCODE -ne 0 -or -not $top) { return }
    $top = "$top".Trim()
    if ((Get-OriginSlug $top) -ne $script:HUB_REPO) { return }
    $script:IS_HUB_CHECKOUT = $true
    # Only for the default ref: naming any other -Ref always fetches fresh, even from inside the hub itself.
    if ($script:REF -eq $script:DEFAULT_REF) { $script:HUB_ROOT = $top }
}

function Test-HubClean {
    $status = & git -C $script:HUB_ROOT status --porcelain --untracked-files=all
    return ($LASTEXITCODE -eq 0 -and -not $status)
}

# Whether HUB_ROOT is clean and sitting on $DEFAULT_REF, with no assumption that it agrees with origin.
# A failed git call must never read the same as its emptiest possible success.
# So $LASTEXITCODE is checked after each one rather than only its output.
function Test-HubCleanOnDefaultRef {
    if (-not (Test-HubClean)) { return $false }
    $branch = & git -C $script:HUB_ROOT rev-parse --abbrev-ref HEAD
    if ($LASTEXITCODE -ne 0) { return $false }
    return ("$branch".Trim() -eq $script:DEFAULT_REF)
}

function Get-HubRefCommit {
    if ($script:REF -eq $script:DEFAULT_REF) {
        & git -C $script:HUB_ROOT fetch --quiet origin $script:DEFAULT_REF | Out-Host
        $resolve = "origin/$script:DEFAULT_REF"
    } else {
        & git -C $script:HUB_ROOT fetch --quiet origin "+$($script:REF):refs/menu/$($script:REF)" | Out-Host
        $resolve = "refs/menu/$($script:REF)^{commit}"
    }
    if ($LASTEXITCODE -ne 0) { return $null }
    $commit = & git -C $script:HUB_ROOT rev-parse $resolve
    if ($LASTEXITCODE -ne 0) { return $null }
    return "$commit".Trim()
}

# Confirms a tentative HUB_ROOT is clean and still on the commit this session's own $REF resolves to on origin before any tool reads it.
# A local checkout that has moved on falls back to a real fetch rather than being trusted.
function Confirm-HubRoot {
    if ($script:HUB_ROOT) {
        if ($script:DRY_RUN) {
            # No network call, since confirming freshness against origin means fetching, which -DryRun does not do.
            # This still confirms the checkout is clean and actually on main.
            # That is because Test-HubCheckout checked only origin identity, and a dirty or feature-branch checkout must not be read as the hub's main either.
            if (Test-HubCleanOnDefaultRef) { return $true }
            $script:HUB_ROOT = ''
        } else {
            $refHead = Get-HubRefCommit
            if ($refHead -and (Test-HubClean)) {
                $head = & git -C $script:HUB_ROOT rev-parse HEAD
                if ($LASTEXITCODE -eq 0 -and "$head".Trim() -eq $refHead) { return $true }
            }
            $script:HUB_ROOT = ''
        }
    }
    if ($script:DRY_RUN) {
        fail "This task needs a fetched hub checkout, and fetching one is itself a change -DryRun does not make. Run without -DryRun, or from inside a clean hub checkout already on $script:DEFAULT_REF."
        return $false
    }
    return (Invoke-FetchHub)
}

# A downstream repo is whatever git repo the menu is run from, when that repo is not the hub itself.
# Gated on IS_HUB_CHECKOUT rather than HUB_ROOT: the hub is never a downstream repo, even when -Ref left HUB_ROOT unset.
function Test-DownstreamCheckout {
    if ($script:IS_HUB_CHECKOUT) { return }
    $top = (& git rev-parse --show-toplevel 2>$null)
    if ($LASTEXITCODE -ne 0 -or -not $top) { return }
    $top = "$top".Trim()
    $script:DOWNSTREAM_ROOT = $top
    $slug = Get-OriginSlug $top
    # A checkout with no origin falls back to its own directory name, more useful than an empty slug's basename.
    $script:DOWNSTREAM_NAME = if ($slug) { Split-Path -Leaf $slug } else { Split-Path -Leaf $top }
}

function Invoke-Cleanup {
    if ($script:KEEP -or -not $script:HUB_FETCHED) { return }
    if (-not (Test-Path -LiteralPath (Get-MarkerPath))) { return }
    # Same exclusive lock every reader and writer takes, via Invoke-WithHubLock.
    # So this waits out another session still mid-use rather than deleting the tree out from under it.
    # No -ArgumentList needed.
    # The scriptblock only reads script-scoped state ($script:DIR, Get-MarkerPath), not a local parameter of this function.
    # So there is nothing for PSReviewUnusedParameter to flag here the way Invoke-HostTool's own $Tool/$Arguments needed forwarding.
    Invoke-WithHubLock -ScriptBlock {
        if (-not (Test-HubFetchedHere)) { return }
        $hubPath = Join-Path $script:DIR 'hub'
        # The marker is removed only once the directory it marks is actually gone, rather than unconditionally alongside it.
        # A suppressed removal failure must not leave a leftover hub with no marker to explain it.
        Remove-Item -LiteralPath $hubPath -Recurse -Force -ErrorAction SilentlyContinue
        if (-not (Test-Path -LiteralPath $hubPath)) { Remove-Item -LiteralPath (Get-MarkerPath) -Force -ErrorAction SilentlyContinue }
    }
}

# --- Running a tool ---

# Every host tool runs from inside the hub tree, and this is the only place a path inside it is named.
# Spawned as its own pwsh process rather than dot-sourced.
# That is because every host-setup\windows script ends its own main with exit, which would otherwise end this menu too.
function Invoke-HostTool {
    param([Parameter(Mandatory)][string]$Tool, [Parameter(ValueFromRemainingArguments)][string[]]$Arguments)
    # The whole body runs inside Invoke-WithHubLock, Confirm-HubRoot included, not just the final invocation.
    # That is because locking only around the last call would still leave Confirm-HubRoot's own reads unlocked, the same gap menu.sh's equivalent fix closes.
    return (Invoke-WithHubLock -ArgumentList @($Tool, $Arguments) -ScriptBlock {
            param($Tool, $Arguments)
            if (-not (Confirm-HubRoot)) { return 1 }
            return (Invoke-InHub -Directory 'host-setup\windows' -Tool $Tool -Arguments $Arguments)
        })
}

function Invoke-InHub {
    param([Parameter(Mandatory)][string]$Directory, [Parameter(Mandatory)][string]$Tool, [string[]]$Arguments = @())
    $path = Join-Path $script:HUB_ROOT $Directory | Join-Path -ChildPath $Tool
    if (-not (Test-Path -LiteralPath $path)) {
        fail "$script:HUB_ROOT carries no $Tool at $Directory, so this ref is not one to run tasks from"
        return 1
    }
    $flags = @()
    if ($script:ASSUME_YES) { $flags += '-Yes' }
    if ($script:DRY_RUN) { $flags += '-DryRun' }
    # Out-Host again, for the same reason as the git calls above: bare, this would join the exit code below into one leaked return value.
    & $script:PWSH_PATH -NoProfile -ExecutionPolicy Bypass -File $path @Arguments @flags | Out-Host
    return $LASTEXITCODE
}

# The agent setup and its report, which are one bootstrap action each.
# The report registers nothing, so it always reads the tree the menu already holds, a checkout or a fetched clone.
# The setup installs the skills, and the skills installer registers the directory it runs from.
# A fetched clone is removed on exit, so the setup is handed to the bootstrap, which keeps a tree of its own.
# A hub checkout the menu runs from is registered in place, as installing the skills there always did.
function Invoke-AgentSetup {
    param([Parameter(Mandatory)][string]$Action)
    return (Invoke-WithHubLock -ArgumentList @($Action) -ScriptBlock {
            param($Action)
            if (-not (Confirm-HubRoot)) { return 1 }
            if ($script:HUB_FETCHED -and $Action -ne '-AgentStatus') {
                return (Invoke-InHub -Directory 'host-setup' -Tool 'bootstrap.ps1' -Arguments $Action, '-Ref', $script:REF)
            }
            return (Invoke-InHub -Directory 'host-setup' -Tool 'bootstrap.ps1' -Arguments $Action, '-FromTree', $script:HUB_ROOT)
        })
}

# Asks which tools to install, since the agent tools are installed only by name and never as a set someone did not choose.
function Invoke-AgentsInstall {
    $names = Read-Host 'Agent tools to install, separated by spaces (claude codex opencode herdr cswap)'
    $words = @($names -split '\s+' | Where-Object { $_ })
    if ($words.Count -eq 0) { return 0 }
    return (Invoke-HostTool -Tool 'install-agents.ps1' -Arguments (@('-Install') + $words))
}

# The Python tools under scripts\ and spec\ resolve their own root from __file__ rather than the working directory.
# So they are called by absolute path from wherever this script runs.
# Checked here rather than upfront in main, since a host with no uv yet can still use every host action.
# Only the actions that need uv name it as their own prerequisite.
# Every hub tool a task runs declares its libraries inline, so uv runs each one rather than a bare Python, which has none of them.
function Invoke-HubUvScript {
    param([Parameter(Mandatory)][string]$ScriptPath, [Parameter(ValueFromRemainingArguments)][string[]]$Arguments)
    if (-not (Get-Command uv -ErrorAction SilentlyContinue)) {
        fail 'uv is required for this task. host-setup\windows\install-tools.ps1 provides it.'
        return 127
    }
    & uv run --no-project --script (Join-Path $script:HUB_ROOT $ScriptPath) @Arguments | Out-Host
    return $LASTEXITCODE
}

# --- Actions ---

function Invoke-AuditRepo {
    $default = if ($script:DOWNSTREAM_NAME) { $script:DOWNSTREAM_NAME } else { $script:HUB_REPO }
    $default = $default.Split('/')[-1]
    $name = Read-Host "Repo to audit [$default]"
    if (-not $name) { $name = $default }
    # Confirm-HubRoot and the Invoke-HubUvScript call it gates both run inside the same Invoke-WithHubLock span, matching Invoke-HostTool, so nothing reads $HUB_ROOT unlocked.
    return (Invoke-WithHubLock {
            if (-not (Confirm-HubRoot)) { return 1 }
            return (Invoke-HubUvScript -ScriptPath 'spec/audit.py' -Arguments $name)
        })
}

function Invoke-CheckSkillsDist {
    $rc = Invoke-WithHubLock -Failed 2 -ScriptBlock {
        # 2, not 1: scripts\build_dist.py --check documents 1 as its own "stale" result, and the switch below reads that value as a genuine check outcome.
        # A Confirm-HubRoot failure must not collide with it.
        # Otherwise a failed confirmation reports as "stale" with exit code 0 instead of the failure it actually is.
        if (-not (Confirm-HubRoot)) { return 2 }
        return (Invoke-HubUvScript -ScriptPath 'scripts/build_dist.py' -Arguments '--check')
    }
    # Only 0 (clean) and 1 (stale) are outcomes scripts\build_dist.py --check documents for itself, so only those two read as a check result.
    # Anything else is this task failing to run rather than a finding, Confirm-HubRoot's own failure (2) included.
    switch ($rc) {
        0 { info 'Every generated Skills distribution matches .agents/skills/'; return 0 }
        1 { info 'A generated Skills distribution is stale. This menu does not regenerate it from a fetched checkout, since the result has to be committed in the hub itself.'; return 0 }
        default {
            fail "scripts/build_dist.py --check did not run to completion (exit $rc)"
            return 1
        }
    }
}

function Invoke-CarryAction {
    param([Parameter(Mandatory)][string]$Mode)
    if (-not $script:DOWNSTREAM_ROOT) {
        fail "No downstream repo checkout found. Run this menu from inside the target repo's own worktree."
        return 1
    }
    # The menu carries from origin/main only, its own policy rather than a scripts/carry.py limit.
    # A develop checkout is also accepted by scripts/carry.py for an entry not yet promoted, and that case runs outside the menu.
    # So a non-default -Ref is refused here, and the message names that case.
    if ($script:REF -ne $script:DEFAULT_REF) {
        fail "Pulling hub files needs the hub's $script:DEFAULT_REF branch, and this session was started with -Ref $script:REF. Run without -Ref, or start a separate session on $script:DEFAULT_REF for this task. A repository whose registry entry is on develop only is carried outside the menu, by running scripts/carry.py from a hub checkout at develop."
        return 1
    }
    $default = $script:DOWNSTREAM_NAME
    $name = Read-Host "Repo name as cataloged in registry/repos.json [$default]"
    if (-not $name) { $name = $default }
    return (Invoke-WithHubLock -ArgumentList @($Mode, $name) -ScriptBlock {
            param($Mode, $name)
            if (-not (Confirm-HubRoot)) { return 1 }
            return (Invoke-HubUvScript -ScriptPath 'scripts/carry.py' -Arguments $Mode, $name, '--target', $script:DOWNSTREAM_ROOT)
        })
}

# --- Menu ---

function Show-MenuHeading {
    $hubSuffix = if ($script:HUB_ROOT) { " ($script:HUB_ROOT)" } else { '' }
    log "Hub:        $script:HUB_REPO$hubSuffix"
    if ($script:DOWNSTREAM_ROOT) {
        log "Downstream: $script:DOWNSTREAM_NAME ($script:DOWNSTREAM_ROOT)"
    } else {
        log "Downstream: none (run from inside a repo's own checkout for the pull-from-hub tasks)"
    }
}

function Show-Menu {
    log ''
    Show-MenuHeading
    log ''
    log 'Host, on this machine:'
    log '   1  Report installed host tools'
    log '   2  Install missing host tools'
    log '   3  Upgrade the host tools that trail upstream'
    log '   4  Report the host OS upgrade status'
    log '   5  Upgrade the host OS packages'
    log '   6  Remove dead and duplicate Path entries'
    log '   7  Report git and GitHub setup'
    log '   8  Configure git and GitHub'
    # Only setup-wsl.ps1's -Status runs here.
    # The -Install action of setup-wsl.ps1 needs a distribution name, which no menu entry collects.
    # Installing one nobody asked for is exactly what this stays out of.
    log '   9  Report the WSL platform and the distributions installed'
    log '  10  Report agent setup (agent tools, skills, safety kit, global rules)'
    log '  11  Update agent setup (agent tools, skills, safety kit, global rules)'
    log '  12  Install coding-agent tools by name'
    log ''
    log "Hub, $($script:HUB_REPO):"
    log '  13  Audit a cataloged repo'
    log '  14  Check the generated Skills distributions are current'
    # Also gated on REF, since the menu carries from the default ref only.
    if ($script:DOWNSTREAM_ROOT -and $script:REF -eq $script:DEFAULT_REF) {
        log ''
        log 'Downstream, the repo this menu is run from:'
        log '  15  Check what the hub would change here, change nothing'
        log "  16  Pull the hub's verbatim-owned files into this repo"
        log "  17  Check the hub's verbatim rule sections inside this repo's mixed files"
        log '  18  Pull those rule sections in, leaving every other section alone'
    }
    log ''
    log '   q  Quit'
    log ''
}

# A failing task is reported and returns to the menu rather than ending the session.
# So the dispatch return value cannot double as "quit".
# QUIT is a separate flag the q/Q case sets, read by the loop after every dispatch regardless of whether the task it ran succeeded.
function Invoke-Dispatch {
    param([string]$Choice)
    switch ($Choice) {
        '1' { return (Invoke-HostTool -Tool 'install-tools.ps1' -Arguments '-Report') }
        '2' { return (Invoke-HostTool -Tool 'install-tools.ps1' -Arguments '-Install') }
        '3' { return (Invoke-HostTool -Tool 'install-tools.ps1' -Arguments '-Upgrade') }
        '4' { return (Invoke-HostTool -Tool 'upgrade-host.ps1' -Arguments '-Status') }
        '5' { return (Invoke-HostTool -Tool 'upgrade-host.ps1' -Arguments '-Packages') }
        '6' { return (Invoke-HostTool -Tool 'upgrade-host.ps1' -Arguments '-CleanPath') }
        '7' { return (Invoke-HostTool -Tool 'setup-github.ps1' -Arguments '-Status') }
        '8' { return (Invoke-HostTool -Tool 'setup-github.ps1' -Arguments '-Configure') }
        '9' { return (Invoke-HostTool -Tool 'setup-wsl.ps1' -Arguments '-Status') }
        '10' { return (Invoke-AgentSetup -Action '-AgentStatus') }
        '11' { return (Invoke-AgentSetup -Action '-AgentSetup') }
        '12' { return (Invoke-AgentsInstall) }
        '13' { return (Invoke-AuditRepo) }
        '14' { return (Invoke-CheckSkillsDist) }
        '15' { return (Invoke-CarryAction 'check') }
        '16' {
            # -DryRun changes nothing, and scripts/carry.py itself has no dry-run mode.
            # So a dry-run apply reads as its own check instead of silently mutating the downstream worktree.
            if ($script:DRY_RUN) { return (Invoke-CarryAction 'check') }
            return (Invoke-CarryAction 'apply')
        }
        '17' { return (Invoke-CarryAction 'check-sections') }
        '18' {
            if ($script:DRY_RUN) { return (Invoke-CarryAction 'check-sections') }
            return (Invoke-CarryAction 'apply-sections')
        }
        { $_ -in @('q', 'Q') } { $script:QUIT = $true; return 0 }
        default {
            warn 'Not one of the choices'
            $script:BAD_CHOICE = $true
            return 0
        }
    }
}

function Invoke-InteractiveMenu {
    while ($true) {
        Show-Menu
        $choice = Read-Host 'Choose'
        $script:QUIT = $false
        $script:BAD_CHOICE = $false
        $rc = Invoke-Dispatch $choice
        if ($script:QUIT) { break }
        # A dedicated flag rather than a reserved return code.
        # Every dispatched task's own exit code passes through unchanged.
        # A tool that happens to exit 2 for its own reason (scripts/carry.py's "not uniquely registered", for one) must not be misread as an unrecognized choice.
        if ($script:BAD_CHOICE) { continue }
        if ($rc -eq 0) {
            step 'Done'
        } else {
            warn 'That task ended with an error'
        }
        Read-Host 'Press Enter to return to the menu' | Out-Null
    }
}

# --- Entry ---

# Both are checked because a scheduled task reports one and not the other, and either alone misses a case.
# The ISE is checked apart, because it answers both of those as interactive and then blocks on a Read-Host it does not render usably.
function Test-Interactive {
    if (-not [Environment]::UserInteractive -or [Console]::IsInputRedirected) { return $false }
    if ($Host.Name -eq 'Windows PowerShell ISE Host') { return $false }
    return $true
}

# An absolute path, and never a drive or UNC share root, since everything below it is created and removed under it.
function Resolve-Directory {
    if (-not $script:Dir) { return (Join-Path $env:LOCALAPPDATA 'host-setup') }
    if (-not [IO.Path]::IsPathRooted($script:Dir)) { die "-Dir takes an absolute path, and `"$($script:Dir)`" is relative" }
    # Canonicalized before the root check, since a lexically rooted "C:\temp\.." is not the string "C:\" but resolves to it the moment anything below opens a path under it, matching menu.sh's own readlink -m step.
    $canonical = [IO.Path]::GetFullPath($script:Dir)
    $trimmed = $canonical.TrimEnd('\', '/')
    if ((-not $trimmed) -or ($trimmed -match '^[A-Za-z]:$') -or ($trimmed -match '^\\\\[^\\]+\\[^\\]+$')) { die '-Dir may not be a drive or share root' }
    return $trimmed
}

# The lines a piped-in run is told to paste instead, shared by both places that print them.
# The handoff below needs a real file to hand off to pwsh.
# Test-Interactive needs a real console to ask on.
# A run with neither reaches this the same way.
function Show-DownloadAndRunRemedy {
    info '  [Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12'
    info "  Invoke-WebRequest -UseBasicParsing -Uri https://raw.githubusercontent.com/$script:HUB_REPO/$script:DEFAULT_REF/host-setup/menu.ps1 -OutFile menu.ps1"
    # Reuses Format-ForwardedArgumentForDisplay rather than a second implementation.
    # The original invocation's own flags (-DryRun among them) belong on the re-run this remedy is telling the caller to make.
    $forwarded = Format-ForwardedArgumentForDisplay
    $suffix = if ($forwarded) { " $forwarded" } else { '' }
    info "  powershell -ExecutionPolicy Bypass -File menu.ps1$suffix"
}

function main {
    if ($script:WANT_HELP) { usage; exit 0 }

    if ($PSVersionTable.PSVersion.Major -lt 7) {
        # $PSCommandPath is empty for a script read through Invoke-Expression or a similar pipe.
        # The handoff below needs a real path to re-invoke under pwsh.
        # So this cannot wait for Test-Interactive to say the same thing for a different reason.
        if (-not $PSCommandPath) {
            warn 'This needs a real file to hand off to PowerShell 7, and a piped-in script has none.'
            info 'Download the file and run it, rather than piping it:'
            Show-DownloadAndRunRemedy
            exit 0
        }
        Invoke-PwshHandoff
    }

    # Reached only under a confirmed pwsh 7, either started that way or handed off to above.
    $script:PWSH_PATH = (Get-Process -Id $PID).Path
    $script:DIR = Resolve-Directory

    if (-not (Test-Interactive)) {
        warn 'No console to ask on, so there is no menu to show'
        info 'Download the file and run it, rather than piping it, to reach the menu:'
        Show-DownloadAndRunRemedy
        exit 0
    }

    if (-not (Get-Command git -ErrorAction SilentlyContinue)) { die 'git is required' }

    # Every task runs in a child process piped through this one.
    # So its output passes through these steps:
    #   - decoded by the child reading a native tool
    #   - encoded again by the child writing to this pipe
    #   - decoded by this process reading it
    # Whatever a tool writes to stderr goes to the console and is rendered there.
    # Each of those follows the console's code page.
    # On an OEM default, a UTF-8 tool such as docker desktop prints its check mark as three unrelated characters.
    # So the console is switched to UTF-8 for the menu's lifetime, and put back on the way out.
    # A child pwsh inherits the UTF-8 console at startup.
    $previousEncoding = [Console]::OutputEncoding
    $switchedEncoding = $false
    if (-not [Console]::IsOutputRedirected) {
        try {
            [Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)
            $switchedEncoding = $true
        } catch {
            $switchedEncoding = $false
        }
    }

    try {
        Test-HubCheckout
        Test-DownstreamCheckout
        Invoke-InteractiveMenu
    } finally {
        Invoke-Cleanup
        if ($switchedEncoding) { [Console]::OutputEncoding = $previousEncoding }
    }
}

main
