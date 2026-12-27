# Stands a host up from nothing, by fetching this repository and handing control to the host tooling inside it.
# It is the one file fetched on its own, because a host with no git and no checkout is what it exists to fix.
# It reads no payload, no table, and no sibling module: it obtains a tree and runs one entry point inside that tree.
#
# It fetches a tarball rather than a clone, for these reasons:
#   - A clone needs git on a host that may not have it.
#   - A tarball of a resolved commit cannot be stale.
# The commit it resolved is printed before anything runs, so a run says which revision of the fleet's tooling it used.
#
# A run that installs the skills keeps its tree rather than removing it, because the Claude Code marketplace it registers loads that directory in place.
# That covers the agent setup, which installs the skills as one of its steps.
# The bootstrap still needs no git and modifies no checkout of anyone's, because of the following.
#   - That tree is replaced whole by the next such run.
#   - That tree is never a git checkout.
#
# An unverified loader is worse than none, which is why this one does more than its Linux peer before it trusts anything.
# It does the following:
#   - It pins TLS 1.2 itself rather than assume a fresh host's default reaches GitHub.
#   - It checks a fetched tree for the marker it wrote before removing anything under -Dir.
#   - It hands off to PowerShell 7 explicitly rather than assume the console it started in already carries it.
#
# Windows PowerShell 5.1 is the one shell a fresh Windows host guarantees, the way bash is guaranteed on a fresh Debian host.
# Everything up to and including finding or installing PowerShell 7 is therefore written to run under it.
# Once pwsh is confirmed, this file hands the rest of the run to itself under pwsh.
# Every script under host-setup/windows that this file goes on to drive requires PowerShell 7 too.

# The Host action binds to StandUpHost rather than Host, because:
#   - Host is PowerShell's own automatic variable for the host program ($Host.Name, $Host.UI).
#   - A parameter named Host would shadow that variable and fail PSAvoidAssignmentToAutomaticVariable.
# The alias keeps -Host as the spelling a caller types, while leaving the automatic variable free for the console-detection checks below.
[CmdletBinding()]
param(
    [Alias('r')][switch]$Report,
    [Alias('Host')][switch]$StandUpHost,
    [switch]$Dev,
    [switch]$Upgrade,
    [switch]$Tools,
    [switch]$Github,
    [switch]$Skills,
    [switch]$AgentSetup,
    [switch]$AgentStatus,
    [Alias('w')][switch]$Wsl,
    [Alias('n')][switch]$DryRun,
    [Alias('y')][switch]$Yes,
    [string]$Ref,
    [string]$Dir,
    # Declared after -Ref and -Dir, so the positions those two had before it existed stay theirs.
    [string[]]$Agents,
    [switch]$Keep,
    # Named FromTree rather than Tree, since PowerShell variable names are case-insensitive and $TREE is the fetched tree below.
    [string]$FromTree,
    [string[]]$Secrets,
    [Alias('h')][switch]$Help
)

# Captured before anything else touches scope.
# The pwsh handoff below can therefore rebuild the argument list this process was bound with.
# It does so rather than reaching for an automatic variable from inside a nested function.
$SCRIPT_BOUND_PARAMETERS = $PSBoundParameters

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
# A non-zero exit from winget, tar or a driven script is an answer here rather than a failure.
# Setting this keeps a profile that turned it on from turning every read into a terminating error.
$PSNativeCommandUseErrorActionPreference = $false

# A fresh Windows host's default TLS floor can predate 1.2, which raw.githubusercontent.com and the GitHub API both require.
# Set once, unconditionally, since it is a no-op where the runtime already defaults higher.
[Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12

$REPO = 'ptr727/ProjectTemplate'
$DEFAULT_REF = 'main'

# --- Output ---

function log { param([string]$Message = '') Write-Host $Message }
function info { param([string]$Message) Write-Host "  $Message" }
function step { param([string]$Message) Write-Host "`n==> $Message" }
function warn { param([string]$Message) [Console]::Error.WriteLine("WARNING: $Message") }
function die { param([string]$Message) [Console]::Error.WriteLine("ERROR: $Message"); exit 1 }

# Every parameter is read into a variable here rather than from inside a function.
# A script parameter reached only from a nested scope reads as declared and never used.
# That is a finding on each one, and it hides a parameter that genuinely is unused.
$ACTIONS = [ordered]@{
    report  = [bool]$Report
    upgrade = [bool]$Upgrade
    agents  = [bool]$Agents
    tools   = [bool]$Tools
    github  = [bool]$Github
    skills  = [bool]$Skills
    'agent-setup'  = [bool]$AgentSetup
    'agent-status' = [bool]$AgentStatus
    wsl     = [bool]$Wsl
    host    = [bool]$StandUpHost
    dev     = [bool]$Dev
}
# Names arrive as separate words or as one comma separated word, since -File hands a comma list over as a single string.
$AGENT_NAMES = @($Agents | ForEach-Object { $_ -split ',' } | Where-Object { $_ })
# Whether -Secrets was given at all, so an empty list is refused rather than read as no action.
$SECRETS_GIVEN = $PSBoundParameters.ContainsKey('Secrets')
$SECRET_NAMES = @($Secrets | ForEach-Object { $_ -split ',' } | Where-Object { $_ })
$WANT_HELP = [bool]$Help
$DRY_RUN = [bool]$DryRun
$ASSUME_YES = [bool]$Yes
$KEEP = [bool]$Keep
$FROM_TREE = $FromTree
$REF = if ($Ref) { $Ref } else { $DEFAULT_REF }

$MODE = ''
# No placeholder for $DIR here, unlike the lines around it.
# PowerShell variable names are case-insensitive, so $DIR and the -Dir parameter $Dir are the same variable.
# Resetting $DIR here would silently discard whatever -Dir the caller passed before Resolve-Directory ever reads it.
$RESOLVED = ''
$RETRY_SPENT = 0
$TREE = ''
$PWSH_PATH = ''
$LOCK = $null

function usage {
    # The closing marker of a here-string has to sit at column 0, so this block is deliberately unindented.
    Write-Host @'
Usage: bootstrap.ps1 [action] [options]

Stands a host up: upgrades its packages, installs the host tools, and configures git and GitHub.
Fetches this repository and runs the tooling from that tree, so the tools and the rules that
describe them come from one revision rather than from whatever a host happens to hold.

Actions, name one, default -Report:
  -r, -Report       Report what each tool would do, change nothing
      -Host         Upgrade packages, install the tools, configure git and GitHub, set up the coding
                    agents as -AgentSetup does
      -Dev          As -Host, and add the optional host tools, the older dotnet majors aside,
                    and the claude, herdr, and cswap coding-agent tools where they are missing
      -Upgrade      Upgrade the packages winget manages, and this user's coding-agent tools
                    that are already installed
      -Agents LIST  Install the named coding-agent tools for this user only, LIST being names
                    separated by commas (claude, codex, opencode, herdr, cswap) or 'all'
      -Secrets LIST Install op and the interpreter, then restore the named secret buckets into this user's profile,
                    LIST being bucket names separated by commas. With -Host or -Dev it is not an
                    action of its own: it runs after the tools step and before the GitHub step,
                    so a restored SSH key is the one that step keeps. Refused with any other action.
      -Tools        Install the host tools, only
      -Github       Configure git, the SSH key, and commit signing, only
      -Skills       Install the fleet skills for the current user, only
      -AgentSetup   Bring this user's coding agents fully current: upgrade the agent tools already
                    installed, install the fleet skills, install the Claude Code safety kit where
                    Claude Code is present, and write the host-wide rules for Codex and opencode
      -AgentStatus  Report each step of -AgentSetup, in the same order. It changes nothing in the
                    agent setup, though any action first installs PowerShell 7 where it is missing
  -w, -Wsl          Report the WSL platform and the distributions installed, only
  -h, -Help         Show this help

Options:
  -y, -Yes          Do not prompt, and pass the same to each tool
  -n, -DryRun       Print what each step would run, change nothing
      -Ref REF      Branch, tag, pull request ref, or commit to run from, default main
      -Dir PATH     Where the tree is extracted, default %LOCALAPPDATA%\host-setup
      -Keep         Leave the extracted tree in place, which is removed by default
      -FromTree PATH
                    With -AgentSetup or -AgentStatus only: run from this tree, a hub checkout for
                    one, instead of fetching one. Nothing is fetched, swapped, or removed.

-Host, -Dev, -Skills, and -AgentSetup keep their tree, at skills-tree under that directory,
because the Claude Code plugin they register loads it in place. The next such run replaces it, and a
-DryRun leaves it.

With no action on a console, the menu asks. With no action and no console, the report runs, since a
redirected run is not a place to answer a question.

This runs under Windows PowerShell 5.1, the version every fresh Windows host guarantees, and hands
control to PowerShell 7 once it has found or installed it: every script under host-setup\windows
requires it.

Examples:
  bootstrap.ps1                        Ask what to do
  bootstrap.ps1 -Report                Report only
  bootstrap.ps1 -Host -Yes             Stand a host up unattended
  bootstrap.ps1 -Ref develop -Report   Report using the tooling on develop
  bootstrap.ps1 -Tools -DryRun         Show what installing the tools would run
  bootstrap.ps1 -Agents herdr,cswap    Install two coding-agent tools
  bootstrap.ps1 -Secrets alpha,beta    Restore two secret buckets into this profile
  bootstrap.ps1 -Host -Secrets alpha   Stand a host up, restoring a bucket before the GitHub step
  bootstrap.ps1 -AgentSetup            Bring this user's coding agents fully current
  bootstrap.ps1 -AgentStatus           Report whether they are
'@
}

# --- pwsh handoff ---
#
# Everything above this point, and the functions below, run under Windows PowerShell 5.1, which means:
#   - No ternary or null-coalescing operator.
#   - No multi-argument Join-Path.
#   - Nothing newer than that runtime parses.
# Everything past the handoff may use whatever pwsh 7 accepts, though it mostly does not need to.

function Resolve-Pwsh {
    $command = Get-Command pwsh -ErrorAction SilentlyContinue
    if ($command) { return $command.Source }
    # ProgramFiles(x86) carries no value on a host with no WOW64 layer.
    # Join-Path on a null path is a terminating error under Set-StrictMode, not an empty match to fall through.
    $candidates = @((Join-Path $env:ProgramFiles 'PowerShell\7\pwsh.exe'))
    if (${env:ProgramFiles(x86)}) { $candidates += (Join-Path ${env:ProgramFiles(x86)} 'PowerShell\7\pwsh.exe') }
    $candidates += (Join-Path $env:LOCALAPPDATA 'Microsoft\WindowsApps\pwsh.exe')
    foreach ($candidate in $candidates) {
        if (Test-Path -LiteralPath $candidate) { return $candidate }
    }
    return $null
}

function Resolve-Winget {
    if (Get-Command winget -ErrorAction SilentlyContinue) { return 'winget' }
    $alias = Join-Path $env:LOCALAPPDATA 'Microsoft\WindowsApps\winget.exe'
    if (Test-Path -LiteralPath $alias) { return $alias }
    return $null
}

# This is the one place that install-tools.ps1's own rule does not hold.
# The pwsh runtime is deliberately not part of any tool registry, because a host that cannot run these scripts cannot be repaired by them.
# Standing up pwsh is the whole reason this file exists rather than starting from a checkout.
function Install-Pwsh {
    $winget = Resolve-Winget
    if (-not $winget) {
        die 'pwsh (PowerShell 7) is not installed, and winget is not on this host to install it. Install "App Installer" from the Microsoft Store, or install PowerShell 7 directly from https://aka.ms/PSWindows, then run this again.'
    }
    if ($winget -ne 'winget') { info "winget is reached through $winget, since its directory is not on Path." }
    step 'Installing PowerShell 7'
    & $winget install --id Microsoft.PowerShell --exact --source winget --accept-source-agreements --accept-package-agreements --silent --disable-interactivity | Out-Host
    $wingetExit = $LASTEXITCODE
    $found = Resolve-Pwsh
    $registrationDeadline = (Get-Date).AddSeconds(60)
    while (-not $found -and $wingetExit -eq 0 -and (Get-Date) -lt $registrationDeadline) {
        Start-Sleep -Seconds 2
        $found = Resolve-Pwsh
    }
    if (-not $found) {
        # This names winget's own exit code even though pwsh's absence, not the code, is what decides this die.
        # A non-zero code explains why, where "reported installing" alone does not.
        # That winget answers 0 while pwsh is still missing is worth saying too.
        die "winget exited $wingetExit installing PowerShell 7, and pwsh could still not be found. Close this console and paste the setup lines again, or install it from https://aka.ms/PSWindows."
    }
    return $found
}

# Rebuilds the arguments this process was bound with, since a param() bound script has no raw $args left to forward.
# -Report arrives as $Report = $true, not as a string in a list.
function Get-ForwardedArgument {
    $forward = @()
    foreach ($key in $script:SCRIPT_BOUND_PARAMETERS.Keys) {
        $value = $script:SCRIPT_BOUND_PARAMETERS[$key]
        if ($value -is [switch]) {
            if ($value.IsPresent) { $forward += "-$key" }
        } else {
            $forward += "-$key"
            $forward += ($value -join ',')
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
            "'" + (($value -join ',') -replace "'", "''") + "'"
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

# --- Fetch ---

# The variables that hand a resolved commit to the installers, which a persistent console would otherwise keep after the run.
function Save-SourceCommitEnv {
    $saved = @{}
    foreach ($name in 'SKILLS_SOURCE_COMMIT', 'AGENT_SAFETY_SOURCE_COMMIT') {
        $saved[$name] = [Environment]::GetEnvironmentVariable($name)
    }
    return $saved
}

# A variable unset before the run is removed again rather than left empty.
function Restore-SourceCommitEnv {
    param([hashtable]$Saved)
    foreach ($name in $Saved.Keys) {
        if ($null -eq $Saved[$name]) {
            Remove-Item -LiteralPath "Env:$name" -ErrorAction SilentlyContinue
        } else {
            [Environment]::SetEnvironmentVariable($name, $Saved[$name])
        }
    }
}

# One download or read, tried again after a timeout, a failed connection or name lookup, or a status below.
# -OutFile names the file the request writes, removed after a failed try so part of a file is never taken for the whole.
# Each script that downloads is fetched or run alone, so each carries this function, and a test holds the copies identical.
function Invoke-WithRetry {
    param(
        [Parameter(Mandatory)][scriptblock]$Request,
        [string]$OutFile,
        [int]$Budget = 60,
        [scriptblock]$Wait = { param($Seconds) Start-Sleep -Seconds $Seconds }
    )
    $PSDefaultParameterValues = @{} + $PSDefaultParameterValues
    foreach ($name in 'Invoke-WebRequest', 'Invoke-RestMethod') {
        if ((Get-Command -Name "Microsoft.PowerShell.Utility\$name").Parameters.ContainsKey('OperationTimeoutSeconds')) {
            $PSDefaultParameterValues["${name}:OperationTimeoutSeconds"] = 15
        }
    }
    $clock = [Diagnostics.Stopwatch]::StartNew()
    $delay = 1
    for ($retry = 0; ; $retry++) {
        try {
            & $Request
            return
        } catch {
            if ($OutFile) { Remove-Item -LiteralPath $OutFile -Force -ErrorAction SilentlyContinue }
            $transient = $false
            $after = 0
            $property = $_.Exception.PSObject.Properties['Response']
            $response = if ($property) { $property.Value } else { $null }
            if ($response -and [int]$response.StatusCode -ge 300) {
                $transient = [int]$response.StatusCode -in 408, 429, 500, 502, 503, 504
                $header = [string]$response.Headers.RetryAfter
                $date = [DateTimeOffset]::MinValue
                if ($header -match '^\d+$') {
                    $after = [double]$header
                } elseif ([DateTimeOffset]::TryParse($header, [Globalization.CultureInfo]::InvariantCulture, [Globalization.DateTimeStyles]::None, [ref]$date)) {
                    $after = ($date - [DateTimeOffset]::UtcNow).TotalSeconds
                }
            } else {
                $outer = $null
                for ($cause = $_.Exception; $cause; $cause = $cause.InnerException) {
                    if ($cause -is [Net.Sockets.SocketException]) {
                        $transient = $transient -or "$($cause.SocketErrorCode)" -in 'ConnectionRefused', 'ConnectionReset', 'ConnectionAborted', 'TimedOut', 'HostNotFound', 'TryAgain'
                    } elseif ($cause -is [TimeoutException] -or $cause -is [OperationCanceledException] -or $cause.GetType().Name -eq 'HttpIOException') {
                        $transient = $true
                    } elseif ($cause -is [IO.IOException] -and $outer -is [Net.Http.HttpRequestException]) {
                        # A cut TLS handshake is a plain IOException here, and one outside a request is a local failure such as a full disk.
                        $transient = $true
                    }
                    $outer = $cause
                }
            }
            $left = $Budget - $clock.Elapsed.TotalSeconds
            if (-not $transient -or $retry -ge 6 -or $left -le 0 -or $after -gt $left) { throw }
            if ($response -is [IDisposable]) { $response.Dispose() }
            & $Wait ([int][Math]::Max($delay, [Math]::Ceiling($after)))
            $delay *= 2
        }
    }
}

# Resolve the ref to the commit it names, so the run reports a revision rather than a moving name.
# The plain-text accept header returns the commit alone, which keeps this free of a JSON parser on a host that has none.
function Resolve-Ref {
    $clock = [Diagnostics.Stopwatch]::StartNew()
    try {
        # The lookup only names the run, so it takes half the retry limit and leaves the download the rest.
        $sha = Invoke-WithRetry -Budget 30 -Request { Invoke-RestMethod -Uri "https://api.github.com/repos/$script:REPO/commits/$script:REF" -Headers @{ Accept = 'application/vnd.github.sha' } -TimeoutSec 15 }
    } catch {
        $sha = $null
    }
    $script:RETRY_SPENT = $clock.Elapsed.TotalSeconds
    if ($sha) {
        $script:RESOLVED = "$sha".Trim()
        return
    }
    # An unauthenticated request is rate limited per address, so a busy network can lose the lookup while the download itself is fine.
    warn "Could not resolve $script:REF to a commit, so this run cannot be attributed to one"
    $script:RESOLVED = ''
}

# The actions that install the skills register a Claude Code marketplace that loads their tree in place, so that tree is kept.
# A dry run changes nothing, so it takes a transient tree like any other action rather than replacing the one the plugin loads.
function Test-KeepsTree {
    if ($script:DRY_RUN) { return $false }
    return $script:MODE -in @('host', 'dev', 'skills', 'agent-setup')
}

# The paths this loader creates under DIR, named in one place so the cleanup and the download agree.
# DIR itself is never removed, since -Dir may name a directory the caller owns and put other things in.
# A kept tree and a transient one take different names.
# A report run sharing a -Dir with a host run therefore never removes the tree Claude Code loads.
function Get-TreeName { if (Test-KeepsTree) { 'skills-tree' } else { 'tree' } }
function Get-TreePath { Join-Path $script:DIR (Get-TreeName) }
function Get-StagingPath { Join-Path $script:DIR "$(Get-TreeName).new" }
function Get-RetiredPath { Join-Path $script:DIR "$(Get-TreeName).old" }
function Get-ArchivePath { Join-Path $script:DIR "$(Get-TreeName).tar.gz" }
function Get-LockPath { Join-Path $script:DIR "$(Get-TreeName).lock" }
function Get-TarPath { Join-Path $env:SystemRoot 'System32\tar.exe' }

# A tree carries a marker this loader wrote, and a tree without one is somebody else's.
# DIR is a caller-supplied path, so a tree under it is not necessarily ours.
# Pointing -Dir at a directory that already holds one would otherwise have this remove it, both before extracting and again on exit.
function Test-Ownership {
    param([string]$Path)
    $item = Get-Item -LiteralPath $Path -Force -ErrorAction SilentlyContinue
    if ($item -and ($item.Attributes -band [IO.FileAttributes]::ReparsePoint)) { return $false }
    if (-not ($item -and $item.PSIsContainer)) { return $false }
    # An empty directory counts as ours for two reasons.
    #   - It holds nothing to lose.
    #   - No live run can be filling it while this one holds the lock.
    # It is what a removal leaves where clearing the tree worked and removing the directory itself did not, the marker having gone with the contents.
    # A directory that cannot be read is not known to be either, so it stays somebody else's.
    # On Linux, that case includes the marker check itself throwing.
    try {
        if (Test-Path -LiteralPath (Join-Path $Path '.bootstrap-owned')) { return $true }
        return -not (Get-ChildItem -LiteralPath $Path -Force | Select-Object -First 1)
    } catch {
        return $false
    }
}

# Two runs sharing a -Dir use the same fixed names.
# So without this lock, one run's removal of its staging tree, or its cleanup, can delete a tree the other is still extracting into.
# The lock is the file system's rather than a file whose presence is the lock, so a run that dies releases it.
# FileShare.None is the share mode .NET implements as a flock on Linux.
# That flock is the lock bootstrap.sh takes on the same file.
# The file is left in place.
# That is because removing it while another run holds it open would let a third run lock a new file under the same name.
function Lock-Directory {
    $lock = Get-LockPath
    New-Item -ItemType Directory -Path $script:DIR -Force | Out-Null
    try {
        $script:LOCK = [IO.File]::Open($lock, 'OpenOrCreate', 'ReadWrite', 'None')
    } catch [System.Management.Automation.MethodInvocationException] {
        # A sharing violation, and its Linux flock equivalent, is a plain IOException.
        # By contrast, a path or permission failure is one of its subclasses or another type.
        # A file system error .NET maps to no subclass, a read-only mount or a full disk, is a plain IOException too.
        # The message therefore names the reason rather than asserting the cause.
        $reason = $_.Exception.InnerException
        if ($reason.GetType() -eq [IO.IOException]) {
            die "Could not lock ${lock}: $($reason.Message) Another bootstrap run using $script:DIR is the usual cause, so let it finish, then run this again."
        }
        die "Could not open $lock for locking. Check that $script:DIR is writable: $($reason.Message)"
    }
}

# A run typed at an interactive prompt runs in the caller's process.
# A lock left for that process to release outlives the run and refuses the next one in the same session.
function Unlock-Directory {
    if (-not $script:LOCK) { return }
    $script:LOCK.Dispose()
    $script:LOCK = $null
}

# Refuses to remove a tree this run did not create, rather than trusting the name.
function Remove-Owned {
    param([string]$Path)
    if (-not (Test-Path -LiteralPath $Path)) { return }
    if (-not (Test-Ownership -Path $Path)) { die "$Path exists and this loader did not create it, so it will not be removed. Choose another -Dir." }
    Remove-Tree -Path $Path
}

function Get-Tree {
    $archive = Get-ArchivePath
    $want = if ($script:RESOLVED) { $script:RESOLVED } else { $script:REF }

    step "Fetching $script:REPO at $script:REF"
    if ($script:RESOLVED) { info "Commit: $script:RESOLVED" }

    New-Item -ItemType Directory -Path $script:DIR -Force | Out-Null
    try {
        # -TimeoutSec bounds the wait for an answer to start and not the body, so it is short enough for a second try.
        Invoke-WithRetry -OutFile $archive -Budget (60 - $script:RETRY_SPENT) -Request { Invoke-WebRequest -UseBasicParsing -Uri "https://codeload.github.com/$script:REPO/tar.gz/$want" -OutFile $archive -TimeoutSec 20 }
    } catch {
        die "Could not download $script:REPO at $script:REF. Check the ref exists and that this host reaches codeload.github.com."
    }

    # The archive holds one top-level directory named for the repository and the revision.
    # It is extracted beside the tree rather than over it.
    # A failed download or extract therefore leaves a kept tree, and the plugin loading it, as they were.
    $staging = Get-StagingPath
    Remove-Owned -Path $staging
    New-Item -ItemType Directory -Path $staging -Force | Out-Null
    New-Item -ItemType File -Path (Join-Path $staging '.bootstrap-owned') -Force | Out-Null
    & (Get-TarPath) -xzf $archive -C $staging --strip-components=1
    if ($LASTEXITCODE -ne 0) { die 'Could not extract the downloaded archive' }
    Remove-Item -LiteralPath $archive -Force -ErrorAction SilentlyContinue
    # The commit a later report reads for this tree, since a tarball has no .git to answer for it.
    if ($script:RESOLVED) { Set-Content -LiteralPath (Join-Path $staging '.bootstrap-commit') -Value $script:RESOLVED -Encoding ascii }

    $script:TREE = $staging
    # A kept tree is swapped in by the skills step itself, so a stand-up failing before it leaves the plugin loading what it loaded before.
    if (-not (Test-KeepsTree)) { Invoke-SwapIn }
}

# Removes the ownership marker last.
# A removal that stops part way, on a file another process holds open, therefore leaves a directory the next run still recognizes as its own.
function Remove-Tree {
    param([string]$Path)
    Get-ChildItem -LiteralPath $Path -Force | Where-Object { $_.Name -ne '.bootstrap-owned' } | Remove-Item -Recurse -Force
    Remove-Item -LiteralPath $Path -Recurse -Force
}

# Renames a tree whole or not at all, which Move-Item does not.
# Where a held file stops the rename, Move-Item moves the tree entry by entry instead, marker included.
function Move-Tree {
    param([string]$Path, [string]$Destination)
    try {
        [IO.Directory]::Move($Path, $Destination)
    } catch [System.Management.Automation.MethodInvocationException] {
        throw $_.Exception.InnerException
    }
}

# Moves the old tree aside before the new one takes its name, and removes it only after.
# No failure part way therefore leaves the name empty or half-deleted.
# A rename of a directory in use fails whole on Windows, where a delete fails part way.
# That is why the old tree is renamed rather than deleted in place.
function Invoke-SwapIn {
    $staging = Get-StagingPath
    $tree = Get-TreePath
    $retired = Get-RetiredPath
    $moved = $false

    if (Test-Path -LiteralPath $tree) {
        if (-not (Test-Ownership -Path $tree)) { die "$tree exists and this loader did not create it, so it will not be replaced. Choose another -Dir." }
        if (Test-Path -LiteralPath $retired) {
            if (-not (Test-Ownership -Path $retired)) { die "$retired exists and this loader did not create it, so it will not be removed. Choose another -Dir." }
            try {
                Remove-Tree -Path $retired
            } catch {
                die "Could not remove the previous tree at $retired, which a process holding a file in it causes. Close it and run this again: $($_.Exception.Message)"
            }
        }
        try {
            Move-Tree -Path $tree -Destination $retired
            $moved = $true
        } catch {
            die "Could not move the previous tree at $tree aside, which a process holding a file in it causes: $($_.Exception.Message)"
        }
    }
    try {
        Move-Tree -Path $staging -Destination $tree
    } catch {
        $reason = $_.Exception.Message
        if ($moved) {
            try {
                Move-Tree -Path $retired -Destination $tree
            } catch {
                die "Could not move the extracted tree into place at ${tree} ($reason), and could not put the previous tree back from ${retired}: $($_.Exception.Message)"
            }
        }
        die "Could not move the extracted tree into place at ${tree}: $reason"
    }
    if (Test-Ownership -Path $retired) {
        try {
            Remove-Tree -Path $retired
        } catch {
            warn "Could not remove the previous tree at $retired, and a later run removes it once nothing holds a file in it: $($_.Exception.Message)"
        }
    }

    $script:TREE = $tree
    info "Extracted to $script:TREE"
}

# Removes each path this run can create by its fixed name.
# It does not go through TREE, since a failed extract leaves an archive and a part-written staging tree before TREE names anything.
# A path that is not ours was already refused where it mattered, at the download.
# Refusing again from here would print the same error a second time, after the one that actually stopped the run.
# The old tree is restored before the staging tree is removed, since the lock that failed the swap's rename can fail that removal too.
function Invoke-Cleanup {
    Remove-Item -LiteralPath (Get-ArchivePath) -Force -ErrorAction SilentlyContinue
    # A swap stopped between its two renames leaves the old tree aside and nothing at the name.
    # The old tree therefore goes back rather than away.
    $retired = Get-RetiredPath
    if (Test-Ownership -Path $retired) {
        if (-not (Test-Path -LiteralPath (Get-TreePath))) {
            try {
                Move-Tree -Path $retired -Destination (Get-TreePath)
            } catch {
                if (Test-KeepsTree) { warn "Could not put the previous tree back from $retired, so move it to $(Get-TreePath) by hand: $($_.Exception.Message)" }
            }
        } elseif (Test-Ownership -Path (Get-TreePath)) {
            try { Remove-Tree -Path $retired } catch { warn "Could not remove the previous tree at $retired, and a later run removes it once nothing holds a file in it" }
        }
    }
    $staging = Get-StagingPath
    if (Test-Ownership -Path $staging) {
        try { Remove-Tree -Path $staging } catch { warn "Could not remove the extracted tree at $staging, and a later run removes it once nothing holds a file in it" }
    }
    if ($script:KEEP -or (Test-KeepsTree)) { return }
    $tree = Get-TreePath
    if (Test-Ownership -Path $tree) {
        try { Remove-Tree -Path $tree } catch { warn "Could not remove the fetched tree at ${tree}: $($_.Exception.Message)" }
    }
}

# --- Handoff ---

# Every tool runs from inside the fetched tree, and this is the only place a path inside it is named.
# Written as one interpolated, forward-slashed string against the bare $TREE rather than $script:TREE or Join-Path.
# That form makes this loader's one entry point into the tree read as the literal pattern the Linux loader is checked by.
# That form also keeps the entry point checkable by that same pattern.
# A read resolves $TREE up to script scope on its own, and only a write needs the script: prefix.
# That is why the assignment in Get-Tree still carries it.
function Invoke-Tool {
    param([Parameter(Mandatory)][string]$Tool, [switch]$ToleratesFailure, [Parameter(ValueFromRemainingArguments)][string[]]$Arguments)

    $path = "$TREE/host-setup/windows/$Tool"
    if (-not (Test-Path -LiteralPath $path)) {
        die "The fetched tree carries no $Tool at host-setup/windows, so this ref is not one to bootstrap from"
    }

    $flags = @()
    if ($script:ASSUME_YES) { $flags += '-Yes' }
    if ($script:DRY_RUN) { $flags += '-DryRun' }

    & $script:PWSH_PATH -NoProfile -ExecutionPolicy Bypass -File $path @Arguments @flags
    if ($LASTEXITCODE -ne 0 -and -not $ToleratesFailure) { die "$Tool exited $LASTEXITCODE" }
}

function Show-Report {
    Invoke-Tool -Tool 'upgrade-host.ps1' -Arguments '-Status'
    Invoke-Tool -Tool 'install-tools.ps1' -Arguments '-Report'
    Invoke-Tool -Tool 'setup-github.ps1' -Arguments '-Status'
    # The agent half is tolerated step by step inside Invoke-AgentStatus.
    # A missing install is a finding to name and not a reason to stop naming the rest.
    Invoke-AgentStatus
}

function Test-Elevated {
    $IsWindows -and ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
}

# The agent tools live in a user's profile, and an administrator's holds none on a host where a person uses them.
# An elevated run therefore skips them and says so.
function Test-AgentsUser {
    if (Test-Elevated) {
        info "Running elevated, so no user's coding-agent tools are read, run this as that user to include them"
        return $false
    }
    return $true
}

# Packages first, then the agent tools, which need no elevation and so keep the package step's prompt apart from them.
# Only the tools already installed are touched, so an upgrade never adds one.
function Invoke-Upgrade {
    Invoke-Tool -Tool 'upgrade-host.ps1' -Arguments '-Packages'
    if (Test-AgentsUser) {
        Invoke-Tool -Tool 'install-agents.ps1' -Arguments '-Upgrade'
    }
}

# Installs only what is named, since the agent tools are never installed as a set nobody chose.
function Invoke-AgentsInstall {
    if ($script:AGENT_NAMES.Count -eq 0) { die "-Agents takes the tools to install, separated by commas, or 'all'" }
    foreach ($name in $script:AGENT_NAMES) {
        if ($name -match '^[-\u2013\u2014\u2015]') { die "-Agents takes tool names, and '$name' starts with a dash" }
    }
    if ($script:AGENT_NAMES -ccontains 'all') {
        if ($script:AGENT_NAMES.Count -gt 1) { die "-Agents takes 'all' alone, or a list of tool names" }
        Invoke-Tool -Tool 'install-agents.ps1' -Arguments '-Install', '-All'
        return
    }
    Invoke-Tool -Tool 'install-agents.ps1' -Arguments (@('-Install') + $script:AGENT_NAMES)
}

# Only the buckets named are pulled.
function Invoke-SecretRestore {
    Invoke-Tool -Tool 'restore-secrets.ps1' -Arguments '-Bucket', ($script:SECRET_NAMES -join ',')
}

# The order is fixed rather than chosen.
# Packages come first so install-tools.ps1 and setup-github.ps1 act on a host winget has just brought current.
# GitHub comes after the tools, because install-tools.ps1 provides the gh it registers the key through.
# It is also the only step that can need a person in a browser, to paste a key and then run it again.
# It needs one only where gh cannot register the key, which includes no gh login.
# The agent setup runs after the tools, because install-tools.ps1 provides the interpreter it needs.
function Invoke-StandUp {
    # Named Kind rather than Profile, which is PowerShell's own automatic variable for the current user's profile script.
    param([string]$Kind)

    Invoke-Tool -Tool 'upgrade-host.ps1' -Arguments '-Packages'
    if ($Kind -eq 'dev') {
        Invoke-Tool -Tool 'install-tools.ps1' -Arguments '-Install', '-Optional'
    } else {
        Invoke-Tool -Tool 'install-tools.ps1' -Arguments '-Install'
    }
    # Before the GitHub step, so a restored SSH key is the one setup-github.ps1 keeps rather than a new one.
    if ($script:SECRETS_GIVEN) {
        # Only op is missing here, since -Dev installs the optional tools and both profiles install the interpreter.
        if ($Kind -eq 'host') { Invoke-Tool -Tool 'install-tools.ps1' -Arguments '-Install', 'op' }
        Invoke-SecretRestore
    }
    Invoke-Tool -Tool 'setup-github.ps1' -Arguments '-Configure'
    if ($Kind -eq 'dev') {
        Invoke-AgentSetup -Install 'claude', 'herdr', 'cswap'
    } else {
        Invoke-AgentSetup
    }
}

# The installer registers the directory it runs from, so the kept tree has to hold its name before it runs.
function Invoke-SkillsInstall {
    # A given tree is already where it runs from, so there is nothing to swap into place.
    if ((Test-KeepsTree) -and -not $script:FROM_TREE) { Invoke-SwapIn }
    Invoke-Tool -Tool 'install-skills.ps1'
}

# Everything this host installs for coding agents, in one action.
# The tools come first, so the steps after them find the CLIs they act on current.
# The skills come before the kit and the rules, because the kept tree has to hold its name before the skills installer registers it.
# The kit and the rules each skip an agent that is not installed.
# The whole action is therefore safe on a host with any of them.
function Invoke-AgentSetup {
    param([string[]]$Install = @())
    $toolsFailed = $false
    if (Test-AgentsUser) {
        $runs = @(, @('-Upgrade'))
        if ($Install.Count -gt 0) { $runs += , (@('-Install') + $Install) }
        foreach ($arguments in $runs) {
            Invoke-Tool -Tool 'install-agents.ps1' -ToleratesFailure -Arguments $arguments
            if ($LASTEXITCODE -eq 3) {
                $toolsFailed = $true
            } elseif ($LASTEXITCODE -ne 0) {
                die "install-agents.ps1 exited $LASTEXITCODE"
            }
        }
        # The skills step registers the Claude Code marketplace only where claude answers on PATH.
        # This session's PATH lacks ~\.local\bin where the claude installer has just created it.
        $localBin = Join-Path (Join-Path $HOME '.local') 'bin'
        $separator = [IO.Path]::PathSeparator
        if ($Install.Count -gt 0 -and (Test-Path -LiteralPath $localBin -PathType Container) -and (@($env:PATH -split [regex]::Escape($separator)) -notcontains $localBin)) {
            $env:PATH = "$env:PATH$separator$localBin"
        }
    }
    Invoke-SkillsInstall
    Invoke-Tool -Tool 'install-safety-kit.ps1'
    Invoke-Tool -Tool 'install-global-rules.ps1'
    if ($toolsFailed) {
        info 'Not current: agent tools (an upgrade or install failed, see above)'
        die 'The agent tools step failed, and the steps after it still ran'
    }
}

# The counterpart of Invoke-AgentSetup that changes nothing in the agent setup, one report per step in the same order.
# A step that is not current is a finding to name and not a reason to stop naming the rest, as Show-Report does.
# The names are collected and said again at the end, so a long report does not bury them.
function Invoke-AgentStatus {
    $behind = @()
    $skipped = @()
    # The agent tools report is an inventory, so its outcome is tracked apart from the steps that can be not current.
    $toolsOutcome = 'skipped'
    # A report is read-only, so it runs for real under -DryRun rather than printing that it would.
    $wasDryRun = $script:DRY_RUN
    $script:DRY_RUN = $false
    try {
        if (Test-AgentsUser) {
            Invoke-Tool -Tool 'install-agents.ps1' -ToleratesFailure -Arguments '-Report'
            if ($LASTEXITCODE -ne 0) {
                info 'The agent tools step did not report, and the output above says why'
                $toolsOutcome = 'failed'
            } else {
                $toolsOutcome = 'listed'
            }
        } else {
            $skipped += 'agent tools (running elevated)'
        }
        Invoke-Tool -Tool 'install-skills.ps1' -ToleratesFailure -Arguments '-Report'
        if ($LASTEXITCODE -ne 0) {
            info 'The fleet skills step did not report a current copy, and the output above says why'
            $behind += 'fleet skills'
        }
        Invoke-Tool -Tool 'install-safety-kit.ps1' -ToleratesFailure -Arguments '-Report'
        if ($LASTEXITCODE -ne 0) {
            info 'The Claude Code safety kit step did not report current, and the output above says why'
            $behind += 'Claude Code safety kit'
        }
        Invoke-Tool -Tool 'install-global-rules.ps1' -ToleratesFailure -Arguments '-Report'
        if ($LASTEXITCODE -ne 0) {
            info 'The host-wide rules step did not report current, and the output above says why'
            $behind += 'host-wide rules'
        }
        if ($behind.Count -gt 0) {
            info "Not current: $($behind -join ', ')"
        }
        if ($skipped.Count -gt 0) {
            info "Not checked: $($skipped -join ', ')"
        }
        # The listing shows versions without comparing them to upstream, so it is never called current.
        if ($toolsOutcome -eq 'listed') {
            info 'Agent tools: listed above, versions not compared with upstream'
        } elseif ($toolsOutcome -eq 'failed') {
            info 'Agent tools: the report failed'
        }
        if ($behind.Count -eq 0) {
            info 'Every other agent setup step reports current'
        }
    } finally {
        $script:DRY_RUN = $wasDryRun
    }
}

# Names the host in the menu heading.
function Get-HostDescription {
    try {
        return (Get-CimInstance Win32_OperatingSystem -ErrorAction Stop).Caption
    } catch {
        return 'this host'
    }
}

# Both are checked because a scheduled task reports one and not the other, and either alone misses a case.
# The ISE is checked apart, because it answers both of those as interactive and then blocks on a Read-Host it does not render usably.
function Test-Interactive {
    if (-not [Environment]::UserInteractive -or [Console]::IsInputRedirected) { return $false }
    if ($Host.Name -eq 'Windows PowerShell ISE Host') { return $false }
    return $true
}

function Show-Menu {
    log "Standing up $(Get-HostDescription)"
    log ''
    log '  1  Report only, change nothing'
    log '  2  Upgrade the packages winget manages, and the agent tools already installed'
    log '  3  Install the host tools'
    log '  4  Configure git and GitHub'
    log '  5  Set up the coding agents (agent tools, skills, safety kit, global rules)'
    log '  6  Report the WSL platform and the distributions installed'
    log '  7  All of the above but WSL, which is a host stood up'
    log '  8  All of the above but WSL, plus the development tools'
    log '  q  Quit'
    log ''

    $choice = Read-Host 'Choose'
    switch ($choice) {
        '1' { $script:MODE = 'report' }
        '2' { $script:MODE = 'upgrade' }
        '3' { $script:MODE = 'tools' }
        '4' { $script:MODE = 'github' }
        '5' { $script:MODE = 'agent-setup' }
        '6' { $script:MODE = 'wsl' }
        '7' { $script:MODE = 'host' }
        '8' { $script:MODE = 'dev' }
        'q' { exit 0 }
        'Q' { exit 0 }
        default { die 'Not one of the choices' }
    }
}

# --- Entry ---

# Windows has shipped tar.exe under %SystemRoot%\System32 since Windows 10 1803 and Windows Server 2019, and it reads a .tar.gz archive directly.
# That is why this loader does not reach for Expand-Archive, which cannot.
function Test-Prerequisite {
    if (-not (Test-Path -LiteralPath (Get-TarPath) -PathType Leaf)) {
        die 'tar.exe not found under %SystemRoot%\System32. This assumes Windows 10 1803, Windows Server 2019, or later, all of which ship it.'
    }
}

# An absolute path, and never a drive root, since everything below it is created and removed under it.
function Resolve-Directory {
    if (-not $script:Dir) { return (Join-Path $env:LOCALAPPDATA 'host-setup') }
    if (-not [IO.Path]::IsPathFullyQualified($script:Dir)) { die "-Dir takes an absolute path, and `"$($script:Dir)`" is relative" }
    $trimmed = $script:Dir.TrimEnd('\', '/')
    if ((-not $trimmed) -or ($trimmed -match '^[A-Za-z]:$')) { die '-Dir may not be a drive root' }
    return $trimmed
}

# PowerShell records which switches were given and not the order they came in, so two actions is a refusal rather than the last one winning.
# Unlike the scripts this loader drives, zero given is not this loader's own default.
# The main function tells the menu and the piped-in report apart, the way bootstrap.sh's own entry point does.
function Resolve-Mode {
    $given = @($script:ACTIONS.Keys | Where-Object { $script:ACTIONS[$_] })
    if ($script:SECRETS_GIVEN) {
        if ($script:SECRET_NAMES.Count -eq 0) { die '-Secrets takes the buckets to restore, separated by commas' }
        foreach ($name in $script:SECRET_NAMES) {
            if ($name -cnotmatch '^[a-z0-9][a-z0-9-]*$') { die "-Secrets takes bucket names of lowercase letters, digits, and hyphens that start with a letter or digit, and '$name' is not one" }
        }
        # The restore sets up the stand-up's own key, so it elevated would restore into the wrong profile.
        if (Test-Elevated) { die '-Secrets restores into the running user''s profile, so run this as that user and not elevated' }
        # Beside -Host or -Dev the restore is a step of that stand-up, and alone it is the action.
        $others = @($given | Where-Object { $_ -notin @('host', 'dev') })
        if ($others.Count -gt 0) { die "-Secrets runs alone or with -Host or -Dev, and was given with another action ($($others -join ', '))" }
        if ($given.Count -eq 0) { $given = @('secrets') }
    }
    if ($given.Count -gt 1) { die "More than one action given ($($given -join ', ')), name one" }
    # A given tree is never fetched, swapped, or removed, so only the actions that read or install from a tree in place accept one.
    # No action given is refused too, since the menu or the report it falls back to would then run from that tree.
    if ($script:FROM_TREE -and ($given.Count -eq 0 -or $given[0] -notin @('agent-setup', 'agent-status'))) { die '-FromTree is accepted with -AgentSetup or -AgentStatus only' }
    if ($given.Count -eq 0) { return '' }
    return $given[0]
}

# The lines a piped-in run is told to paste instead, shared by both places that print them.
# The handoff below needs a real file to hand off to pwsh.
# Test-Interactive needs a real console to ask on.
# A run with neither reaches these lines the same way.
function Show-DownloadAndRunRemedy {
    info '  [Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12'
    info "  Invoke-WebRequest -UseBasicParsing -Uri https://raw.githubusercontent.com/$script:REPO/$script:DEFAULT_REF/host-setup/bootstrap.ps1 -OutFile bootstrap.ps1"
    # Reuses Format-ForwardedArgumentForDisplay rather than a second implementation.
    # The original invocation's own action and flags belong on the re-run this remedy is telling the caller to make.
    $forwarded = Format-ForwardedArgumentForDisplay
    $suffix = if ($forwarded) { " $forwarded" } else { '' }
    info "  powershell -ExecutionPolicy Bypass -File bootstrap.ps1$suffix"
}

# The action the run was given, dispatched once the tree it acts on is in place.
function Invoke-Mode {
    switch ($script:MODE) {
        'report' { Show-Report }
        'upgrade' { Invoke-Upgrade }
        'agents' { Invoke-AgentsInstall }
        'tools' { Invoke-Tool -Tool 'install-tools.ps1' -Arguments '-Install' }
        'secrets' {
            Invoke-Tool -Tool 'install-tools.ps1' -Arguments '-Install', 'op', 'python'
            Invoke-SecretRestore
        }
        'github' { Invoke-Tool -Tool 'setup-github.ps1' -Arguments '-Configure' }
        'skills' { Invoke-SkillsInstall }
        'agent-setup' { Invoke-AgentSetup }
        'agent-status' { Invoke-AgentStatus }
        # Only setup-wsl.ps1's -Status runs here.
        # Its -Install needs a distribution name, which no flag here collects.
        # Choosing a default distro nobody asked for is therefore exactly what -Wsl staying out of -Host and -Dev already exists to avoid.
        # Installing one by name is a checkout away, once this run has fetched it.
        'wsl' { Invoke-Tool -Tool 'setup-wsl.ps1' -Arguments '-Status' }
        'host' { Invoke-StandUp -Kind 'host' }
        'dev' { Invoke-StandUp -Kind 'dev' }
    }
}

# --- Console encoding ---

function Test-OutputToConsole {
    return (-not [Console]::IsOutputRedirected)
}

# Runs the script with the console in UTF-8, since a tool's UTF-8 output otherwise reads as the console's OEM code page.
# Redirected output is left alone, since PowerShell keeps writing it in the encoding it started with and the switch would lose characters.
# A process with no console refuses the switch, which is not a failure.
function Invoke-WithUtf8Console {
    param([Parameter(Mandatory)][scriptblock]$Body)
    $previous = [Console]::OutputEncoding
    $switched = $false
    if (Test-OutputToConsole) {
        try {
            [Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)
            $switched = $true
        } catch {
            $switched = $false
        }
    }
    try {
        & $Body
    } finally {
        if ($switched) { [Console]::OutputEncoding = $previous }
    }
}

function main {
    if ($script:WANT_HELP) { usage; exit 0 }

    if ($PSVersionTable.PSVersion.Major -lt 7) {
        # $PSCommandPath is empty for a script read through Invoke-Expression or a similar pipe.
        # The handoff below needs a real path to re-invoke under pwsh.
        # This check therefore cannot wait for Test-Interactive to say the same thing for a different reason.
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
    $script:MODE = Resolve-Mode

    # A run with no action and no console reports rather than guessing, which is what a redirected run is.
    # The remedy is printed rather than assumed, since somebody reaching this has just pasted a one-line install.
    if (-not $script:MODE) {
        if (Test-Interactive) {
            Show-Menu
        } else {
            $script:MODE = 'report'
            warn 'No action given and no console to ask on, so this is a report'
            info 'Download the file and run it, rather than piping it, to reach the menu:'
            Show-DownloadAndRunRemedy
        }
    }

    # A given tree is run from in place, so there is nothing to lock, fetch, or clean up.
    if ($script:FROM_TREE) {
        $resolved = Resolve-Path -LiteralPath $script:FROM_TREE -ErrorAction SilentlyContinue
        if (-not $resolved) { die "-FromTree $($script:FROM_TREE) is not a directory" }
        $script:TREE = $resolved.Path.TrimEnd('\', '/')
        if (-not (Test-Path -LiteralPath (Join-Path $script:TREE 'host-setup\windows'))) { die "-FromTree $script:TREE holds no host-setup\windows, so it is not a tree to run from" }
        step "Running from $script:TREE"
        Invoke-Mode
        step 'Done'
        info "Ran from $script:TREE, which this run left as it was"
        return
    }

    # A given tree fetches nothing, so tar.exe is needed only from here on.
    Test-Prerequisite

    # Taken before the try, so a run refused here never reaches the cleanup that would remove the trees of the run holding the lock.
    Lock-Directory
    $savedCommitEnv = Save-SourceCommitEnv
    try {
        Resolve-Ref
        # The commit the resolve produced is handed to the skills installer, since the tarball tree it runs from has no .git to answer for it.
        $env:SKILLS_SOURCE_COMMIT = $script:RESOLVED
        # And to the safety kit installer, for the same reason.
        $env:AGENT_SAFETY_SOURCE_COMMIT = $script:RESOLVED
        Get-Tree
        Invoke-Mode
    } finally {
        # Released after the cleanup, so the cleanup still runs under the lock, and on die's exit too, which runs this finally on its way out.
        try { Invoke-Cleanup } finally { try { Unlock-Directory } finally { Restore-SourceCommitEnv -Saved $savedCommitEnv } }
    }

    step 'Done'
    if (Test-KeepsTree) {
        info "The fleet skills tree is kept at $script:TREE"
    } elseif ($script:KEEP) {
        info "The fetched tree is at $script:TREE"
    }
}

Invoke-WithUtf8Console { main }
