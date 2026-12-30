# Keeps the coding-agent tools a user installed current, and installs one only when it is named.
# These tools live in the user's own profile and each carries its own updater, so this script runs as that user, never elevated.
# For the same reason it drives each tool's updater rather than replacing it.
# An upgrade touches only a tool already present, so a host where nobody installed codex never gets codex from a scheduled run.
#
# A tool installed through a package manager is never given its own updater, which would fight the manager for the same files.
# An upgrade runs that manager's own upgrade for that one package instead: npm and scoop.
# The winget packages are already upgraded by upgrade-host.ps1, so winget is not repeated here.
# A choco package needs an elevated shell and this script never elevates, so it is reported with its command and nothing is run.
# The same holds for an npm prefix under Program Files or ProgramData that a normal user cannot write, once a link there is followed.
# The npm on PATH owns a tool only where the prefix it reports holds it, rather than where a path merely looks like npm's.
# The package name is a per-tool record in this file (Get-NpmPackage), because a manager's shim does not always carry it.
# An npm or bun package must own the tool's files, so a fork providing the same command is reported and not replaced or removed.
# A herdr upgraded by a manager gets the same integration and restart step the self-updater path runs.
# The scoop roots come from SCOOP and SCOOP_GLOBAL, else from scoop's own config.json, else from the defaults.
# A Node runtime is never upgraded for an agent inside it, and a global scoop app needs an elevated shell, so each is reported.
# The scoop app is read from under the scoop root's own apps directory, and the choco name from the choco lib directory.
# A tool recording a Managed copy is managed through that copy, and another copy ahead of it is reported for a fix by hand.
# A claude copy behind the managed one is reported the same way, and stops nothing.
# Every step is idempotent, and a tool that fails is reported while the rest still run.

# CmdletBinding with an explicit position on the tool list is what keeps every other parameter named only.
# Without it a stray word binds to the first parameter that takes a value, and a mistyped tool name is reported against an option instead.
[CmdletBinding()]
param(
    [Alias('r')][switch]$Report,
    [Alias('u')][switch]$Upgrade,
    [Alias('i')][switch]$Install,
    [Alias('l')][switch]$List,
    [Alias('a')][switch]$All,
    [Alias('j')][switch]$Json,
    [Alias('n')][switch]$DryRun,
    [Alias('y')][switch]$Yes,
    [Alias('h')][switch]$Help,
    [Parameter(Position = 0, ValueFromRemainingArguments)][string[]]$Name
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
# A non-zero exit from a tool is an answer here rather than a failure.
$PSNativeCommandUseErrorActionPreference = $false

# Seconds one updater or installer may run before it is treated as hung.
# The limit is long enough for a slow download and short enough that a scheduled run ends.
$STEP_TIMEOUT = 900
$READ_TIMEOUT = 30

# Every parameter is read into a variable here rather than from inside a function.
# A script parameter reached only from a nested scope reads as declared and never used.
# That is a finding on each one, and it hides a parameter that genuinely is unused.
$ACTIONS = [ordered]@{
    report  = [bool]$Report
    upgrade = [bool]$Upgrade
    install = [bool]$Install
    list    = [bool]$List
}
$WANT_HELP = [bool]$Help
$INSTALL_ALL = [bool]$All
$JSON_OUTPUT = [bool]$Json
$DRY_RUN = [bool]$DryRun
$ASSUME_YES = [bool]$Yes
$WANT_TOOLS = @($Name | Where-Object { $_ })

$MODE = 'report'
$SELECTED = @()
$NOTES = [System.Collections.Generic.List[string]]::new()
$NOTE_TEXTS = [System.Collections.Generic.List[string]]::new()
$FAILED = [System.Collections.Generic.List[string]]::new()
$CHANGED = [System.Collections.Generic.List[string]]::new()
# The version Add-VersionChange last read, so the floor check judges the reading the change list shows.
$NOW_VERSION = ''
$TMP_DIR = ''
$NPM_PREFIX = $null

# --- Output ---

function log { param([string]$Message = '') Write-Host $Message }
function info { param([string]$Message) Write-Host "  $Message" }
function warn { param([string]$Message) [Console]::Error.WriteLine("WARNING: $Message") }
function die { param([string]$Message) [Console]::Error.WriteLine("ERROR: $Message"); exit 1 }

function note {
    param([string]$Tool, [string]$Text)
    $script:NOTES.Add("${Tool}: $Text")
    $script:NOTE_TEXTS.Add($Text)
}

function Hide-Home {
    param([string]$Path)
    if (-not $Path -or -not $HOME) { return $Path }
    # The match ends at a path component, so a sibling profile such as the same name with a suffix is shown as it is.
    $profileRoot = $HOME.TrimEnd('\', '/')
    if ($Path -ieq $profileRoot -or $Path.StartsWith("$profileRoot\", [StringComparison]::OrdinalIgnoreCase) -or $Path.StartsWith("$profileRoot/", [StringComparison]::OrdinalIgnoreCase)) {
        return '%USERPROFILE%' + $Path.Substring($profileRoot.Length)
    }
    return $Path
}

function usage {
    # The closing marker of a here-string has to sit at column 0, so this block is deliberately unindented.
    Write-Host @'
Usage: install-agents.ps1 [options] [tool ...]

Keeps the coding-agent tools this user installed current, through each tool's own updater, and
installs a tool only when it is named. Runs as the user who owns the tools, never elevated.

Actions, name one, default -Report:
  -r, -Report       Report each tool, where it lives, and what manages it, change nothing
  -u, -Upgrade      Upgrade each tool already installed, and install nothing
  -i, -Install      Install the named tools that are missing, leave an installed one alone
  -l, -List         List the managed tools and where each installs from
  -h, -Help         Show this help

Options:
  -a, -All          With -Install, name every managed tool
  -j, -Json         Write the report as JSON rather than a table, for a program to read
  -n, -DryRun       Print the commands instead of running them
  -y, -Yes          Do not prompt before changing anything

With no tool named, -Report and -Upgrade select every managed tool, while -Install selects
none, so an install always names what it installs, or says -All.

A tool reads as "self" when no package manager owns it, so this script runs its update, and as
the name of a package manager when one owns it. -Upgrade then runs that manager's upgrade for
that one package: npm installs the latest tag, and scoop updates the app. bun is not run, since no tool's managed copy comes from it. An npm install
also allows that one package's install scripts, which npm 12 otherwise skips. winget is
upgraded by upgrade-host.ps1. choco needs an elevated shell and an npm directory under Program
Files or ProgramData needs one too, so each is reported with its command and nothing is run. herdr's
agent integrations are reinstalled after an upgrade wherever herdr reports one outdated, and a
herdr server still running the previous binary is left running and reported as needing a
restart, since stopping it would end every pane inside it.

claude, codex, and opencode each have a managed copy, since each ships from several sources. claude
and codex keep the copy their own installer writes, claude in ~\.local\bin and codex in
CODEX_INSTALL_DIR or else %LOCALAPPDATA%\Programs\OpenAI\Codex\bin. opencode keeps the npm package
@opencode/cli, since opencode 2 replaced opencode 1's npm package and its installer script is bash
only. A copy from any other source that PATH reaches first, an npm opencode-ai or an npm codex
among them, is reported with how to remove it and then -Install, and is never removed
here, nor upgraded, even where no managed copy exists. -Upgrade and -Install leave the tool alone
while one is first on PATH, and act on the managed copy once none is. A claude copy behind the
managed one is reported too, with the copy this run's PATH reaches and how to remove the other,
and it stops nothing. Where npm cannot report its
prefix, only an npm copy whose shim names opencode-ai is told from the managed opencode package, and
any other npm opencode copy is handled as any npm copy is.

claude carries a fleet floor, recorded once in this script. -Report notes a copy below it, and -Upgrade or -Install
fails that tool where the updater, package manager, or installer it runs leaves it below.

-Json writes one object: "schema" (1), "platform" ("windows"), "tools", one entry per tool with
"tool", "installed", "path", "manager", "status" ("present" or "absent"), "restart_pending" (true,
false, or null where the tool cannot say) and that tool's own "notes", and a top-level "notes".

It exits 0 on success, 3 where a tool failed or was refused while the others still ran, and 1 where the run itself refused or stopped.

Examples:
  install-agents.ps1                        Report on every tool
  install-agents.ps1 -Upgrade -Yes          Upgrade every tool already installed, no prompt
  install-agents.ps1 -Upgrade herdr         Upgrade herdr, if it is installed
  install-agents.ps1 -Install herdr cswap   Install two tools
  install-agents.ps1 -Install -All          Install every tool that is missing
'@
}

# --- Execution ---

# Runs one command with standard input closed and the time bounded.
# An updater that stops to ask a question therefore fails rather than hanging a scheduled run.
# A read used to decide what to do and a change both go through this, and only Invoke-Step honors -DryRun.
function Invoke-Captured {
    param([Parameter(Mandatory)][string]$Command, [string[]]$Arguments = @(), [int]$TimeoutSec = 30)
    $resolved = $Command
    if (-not [IO.Path]::IsPathRooted($Command)) {
        $found = Get-Command -Name $Command -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1
        if (-not $found) { return [pscustomobject]@{ ExitCode = 127; Output = "$Command not found"; TimedOut = $false } }
        $resolved = $found.Source
    }
    # A batch shim, the form npm installs a command as, cannot be started directly, so cmd.exe runs it.
    # So does PowerShell, which writes in its console's code page, and CreateNoWindow gives it a new console at the OEM default.
    # So cmd.exe first sets that console to the code page this script decodes by.
    if ($IsWindows -and $resolved -match '(\.(cmd|bat)|\\(pwsh|powershell)\.exe)$') {
        $psi = [Diagnostics.ProcessStartInfo]::new($(if ($env:ComSpec) { $env:ComSpec } else { 'cmd.exe' }))
        $page = [string][Console]::OutputEncoding.CodePage
        foreach ($argument in @('/d', '/c', 'chcp', $page, '>nul', '&', $resolved)) { $psi.ArgumentList.Add($argument) }
    } else {
        $psi = [Diagnostics.ProcessStartInfo]::new($resolved)
    }
    foreach ($argument in $Arguments) { $psi.ArgumentList.Add($argument) }
    $psi.UseShellExecute = $false
    $psi.CreateNoWindow = $true
    $psi.RedirectStandardInput = $true
    $psi.RedirectStandardOutput = $true
    $psi.RedirectStandardError = $true
    try {
        $process = [Diagnostics.Process]::Start($psi)
    } catch {
        return [pscustomobject]@{ ExitCode = 127; Output = $_.Exception.Message; TimedOut = $false }
    }
    $process.StandardInput.Close()
    # Both streams are read asynchronously, since a full pipe on one would block the tool while this waits on the other.
    $outTask = $process.StandardOutput.ReadToEndAsync()
    $errTask = $process.StandardError.ReadToEndAsync()
    $timedOut = -not $process.WaitForExit($TimeoutSec * 1000)
    if ($timedOut) {
        try { $process.Kill($true) } catch { warn "Could not stop $resolved after its time ran out: $($_.Exception.Message)" }
        $null = $process.WaitForExit(5000)
    }
    $text = ''
    $stderr = ''
    if ($outTask.Wait(5000)) { $text = $outTask.Result }
    if ($errTask.Wait(5000)) { $stderr = $errTask.Result }
    $code = if ($timedOut) { 124 } else { $process.ExitCode }
    return [pscustomobject]@{ ExitCode = $code; Output = $text; Error = $stderr; TimedOut = $timedOut }
}

# Run a changing command, or print it under -DryRun, and return its exit code.
function Invoke-Step {
    param([Parameter(Mandatory)][string]$Command, [string[]]$Arguments = @())
    if ($script:DRY_RUN) {
        Write-Host "  [dry run] $Command $($Arguments -join ' ')"
        return 0
    }
    $result = Invoke-Captured -Command $Command -Arguments $Arguments -TimeoutSec $script:STEP_TIMEOUT
    if ($result.Output) { Write-Host $result.Output.TrimEnd() }
    if ($result.PSObject.Properties['Error'] -and $result.Error) { [Console]::Error.WriteLine($result.Error.TrimEnd()) }
    if ($result.TimedOut) { warn "$Command ran past $script:STEP_TIMEOUT seconds and was stopped" }
    return $result.ExitCode
}

function confirm {
    param([Parameter(Mandatory)][string]$Question)
    if ($script:ASSUME_YES -or $script:DRY_RUN) { return $true }
    # Both are checked because a scheduled task reports one and not the other, and either alone misses a case.
    if (-not [Environment]::UserInteractive -or [Console]::IsInputRedirected) {
        die 'Not a terminal and -Yes was not given, refusing to change anything unattended'
    }
    return ((Read-Host "$Question [y/N]") -match '^(y|yes)$')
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

# Fetches an installer to a file and runs it from there rather than piping it into a shell.
# A truncated download then fails before it runs rather than part way through.
function Invoke-Installer {
    param([Parameter(Mandatory)][string]$Url)
    $pwsh = (Get-Process -Id $PID).Path
    if ($script:DRY_RUN) {
        Write-Host "  [dry run] download $Url and run it with $pwsh -File"
        return 0
    }
    $file = Join-Path $script:TMP_DIR (([Uri]$Url).Host + '.installer.ps1')
    try {
        # -TimeoutSec bounds the wait for an answer to start and not the body, so it is short enough for a second try.
        Invoke-WithRetry -OutFile $file -Request { Invoke-WebRequest -UseBasicParsing -Uri $Url -OutFile $file -TimeoutSec 20 }
    } catch {
        warn "Could not fetch ${Url}: $($_.Exception.Message)"
        return 1
    }
    return (Invoke-Step -Command $pwsh -Arguments @('-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', $file))
}

# A scheduled run starts with the PATH its account was given.
# That PATH lacks the per-user directories these installers write to and any change an installer just made to the user PATH.
# Each is appended rather than prepended, so a caller whose PATH already orders them keeps its own order.
function Update-SessionPath {
    $separator = [IO.Path]::PathSeparator
    $present = @($env:PATH -split [regex]::Escape($separator))
    $wanted = @(Join-Path $HOME '.local/bin')
    if ($IsWindows) { $wanted += @([Environment]::GetEnvironmentVariable('Path', 'User') -split ';') }
    foreach ($dir in $wanted) {
        if ($dir -and (Test-Path -LiteralPath $dir -PathType Container) -and ($present -notcontains $dir)) {
            $env:PATH = "$env:PATH$separator$dir"
            $present += $dir
        }
    }
}

# --- Detection ---

function Get-ToolPath {
    param([string]$Tool)
    $found = Get-Command -Name $Tool -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1
    if ($found) { return $found.Source }
    return ''
}

# The first dotted version in the tool's own banner, since each prints it with different words around it.
function Get-ToolVersion {
    param([string]$Path)
    $result = Invoke-Captured -Command $Path -Arguments @('--version') -TimeoutSec $script:READ_TIMEOUT
    if ($result.Output -match '([0-9]+\.[0-9]+\.[0-9]+[0-9A-Za-z.+-]*)') { return $Matches[1] }
    return ''
}

# Read by key, since strict mode refuses a missing one.
function Get-ToolMinimum {
    param([string]$ToolName)
    $tool = Get-Tool $ToolName
    if ($tool -and $tool.ContainsKey('Minimum')) { return $tool.Minimum }
    return ''
}

# Copied from install-tools.ps1, since each script is fetched and run on its own, and a test holds the two copies equal.
function Get-VersionKey {
    param([string]$Version)
    $parts = @()
    foreach ($part in ($Version -split '[._-]')) {
        if ($part -match '^\d+$') { $parts += [int]$part } else { break }
    }
    if ($parts.Count -eq 0) { return , @(0) }
    return , $parts
}

function Compare-HostVersion {
    param([string]$Left, [string]$Right)
    $a = Get-VersionKey $Left
    $b = Get-VersionKey $Right
    for ($i = 0; $i -lt [Math]::Max($a.Count, $b.Count); $i++) {
        $x = if ($i -lt $a.Count) { $a[$i] } else { 0 }
        $y = if ($i -lt $b.Count) { $b[$i] } else { 0 }
        if ($x -lt $y) { return -1 }
        if ($x -gt $y) { return 1 }
    }
    return 0
}

function Add-FloorNote {
    param([string]$ToolName, [string]$Installed, [bool]$Upgrades)
    $minimum = Get-ToolMinimum $ToolName
    if (-not $minimum) { return }
    if (-not $Installed) {
        note $ToolName "its version could not be read, so it is not known to meet the fleet floor $minimum"
    } elseif ((Compare-HostVersion $Installed $minimum) -lt 0) {
        if ($Upgrades) {
            note $ToolName "at $Installed, below the fleet floor $minimum, -Upgrade updates it"
        } else {
            note $ToolName "at $Installed, below the fleet floor $minimum, which -Upgrade does not fix here, per the note above"
        }
    }
}

# An updater, package manager, or installer that exits cleanly and leaves the tool below its floor has not done what the run needed.
# So the run fails.
# A version unreadable afterwards is warned about rather than failed, as an unreadable one is everywhere else here.
function Test-Floor {
    param([string]$ToolName, [string]$Now)
    if ($script:DRY_RUN) { return }
    $minimum = Get-ToolMinimum $ToolName
    if (-not $minimum) { return }
    if (-not $Now) {
        warn "${ToolName}: its version could not be read after the run, so it is not known to meet the fleet floor $minimum"
    } elseif ((Compare-HostVersion $Now $minimum) -lt 0) {
        warn "${ToolName}: at $Now after the run, still below the fleet floor $minimum"
        $script:FAILED.Add($ToolName)
    }
}

# The npm registry name of a tool, which npm installs and which a stray bun copy's removal names, or nothing where none is recorded.
# These are the names each tool's own documentation gives, and herdr and cswap are not published there.
function Get-NpmPackage {
    param([string]$Tool)
    switch ($Tool) {
        'claude' { return '@anthropic-ai/claude-code' }
        'codex' { return '@openai/codex' }
        'opencode' { return '@opencode/cli' }
    }
    return $null
}

# From npm 12 on, a global install skips a package's install scripts unless allow-scripts names it, and opencode then cannot start.
function Get-NpmInstallArgument {
    param([string]$Package, [string]$Spec)
    return @('install', '-g', "--allow-scripts=$Package", $Spec)
}

# Every npm registry name a tool has shipped under, current first.
# A copy under an earlier name is still that tool's, so its removal is named by that name, as opencode 1's opencode-ai is.
function Get-KnownNpmPackage {
    param([string]$Tool)
    $names = @()
    $current = Get-NpmPackage -Tool $Tool
    if ($current) { $names += $current }
    if ($Tool -eq 'opencode') { $names += 'opencode-ai' }
    return , $names
}

# A path with every link along it followed to its final target, or the path as given where it cannot be read.
# Each component is resolved, since a link can sit above the last one, as scoop's current junction does.
# It is the one link resolver here, so ownership, writability, and the manager read all see the same real path.
function Resolve-FinalPath {
    param([string]$Path)
    $item = Get-Item -LiteralPath $Path -Force -ErrorAction SilentlyContinue
    if (-not $item) { return $Path }
    if ($item.LinkTarget) {
        $target = $item.ResolveLinkTarget($true)
        if ($target) { return Resolve-FinalPath -Path $target.FullName }
    }
    $parent = Split-Path -Parent $item.FullName
    if (-not $parent -or $parent -eq $item.FullName) { return $item.FullName }
    return Join-Path (Resolve-FinalPath -Path $parent) $item.Name
}

# Whether a path is the root or sits under it, with both sides read with either separator and without a trailing one.
# The match ends at a path component, so a sibling such as Program FilesPortable is not read as under Program Files.
# Below leaves out the root itself, for a caller that needs something inside it.
function Test-PathUnder {
    param([string]$Path, [string]$Root, [switch]$Below)
    $where = ($Path -replace '/', '\').TrimEnd('\')
    $base = ($Root -replace '/', '\').TrimEnd('\')
    if (-not $base) { return $false }
    if (-not $Below -and $where -ieq $base) { return $true }
    return $where.StartsWith("$base\", [StringComparison]::OrdinalIgnoreCase)
}

# Whether a directory sits under one of the roots a normal user cannot write.
function Test-ProtectedPath {
    param([string]$Directory, [string[]]$Roots)
    foreach ($root in ($Roots | Where-Object { $_ })) {
        if (Test-PathUnder -Path $Directory -Root $root) { return $true }
    }
    return $false
}

# Whether this user can write a directory, without elevating to find out.
# Windows keeps a per-user directory writable, and one under Program Files or ProgramData needs an elevated shell.
# The nvm-windows install points C:\Program Files\nodejs into a user-writable directory, so the link target decides, not the link.
function Test-DirectoryWritable {
    param([string]$Directory)
    $real = Resolve-FinalPath -Path $Directory
    if ($IsWindows) {
        return -not (Test-ProtectedPath -Directory $real -Roots @($env:ProgramFiles, ${env:ProgramFiles(x86)}, $env:ProgramData))
    }
    & test -w $real
    return ($LASTEXITCODE -eq 0)
}

# The prefix the npm on PATH installs global packages and their shims into, or nothing where npm cannot say.
function Get-NpmPrefix {
    if ($null -eq $script:NPM_PREFIX) {
        $script:NPM_PREFIX = ''
        if (Get-Command npm -CommandType Application -ErrorAction SilentlyContinue) {
            $result = Invoke-Captured -Command 'npm' -Arguments @('prefix', '-g') -TimeoutSec $script:READ_TIMEOUT
            if ($result.ExitCode -eq 0 -and $result.Output) { $script:NPM_PREFIX = $result.Output.Trim() }
        }
    }
    return $script:NPM_PREFIX
}

# Whether a tool's files sit where the npm on PATH installs: its shims directly in the prefix, or the package under the prefix's node_modules.
function Test-NpmOwnership {
    param([string]$Path)
    $prefix = Get-NpmPrefix
    if (-not $prefix) { return $false }
    # Both sides are resolved through every link first, since a manager can put a linked path on PATH.
    # Scoop's Node, for one, lists apps\nodejs\current\bin, which leads to the persist directory npm names as its prefix.
    $prefix = (Resolve-FinalPath -Path $prefix) -replace '/', '\'
    $prefix = $prefix.TrimEnd('\')
    $parent = Split-Path -Parent $Path
    $leaf = Split-Path -Leaf $Path
    $resolved = if ($parent) { Join-Path (Resolve-FinalPath -Path $parent) $leaf } else { $Path }
    $where = ($resolved -replace '/', '\')
    $cut = $where.LastIndexOf('\')
    $directory = if ($cut -gt 0) { $where.Substring(0, $cut).TrimEnd('\') } else { '' }
    return (($directory -and (Test-SameDirectory -Directory $directory -Other $prefix)) -or (Test-PathUnder -Path $where -Root "$prefix\node_modules" -Below))
}

# The scoop roots this script knows, the user's and the global one.
# SCOOP else the profile's scoop, and SCOOP_GLOBAL else the scoop under ProgramData.
function Get-ScoopRoot {
    # Scoop's own config names the roots when the environment does not, as the scoop command itself reads it.
    $config = $null
    $configHome = if ($env:XDG_CONFIG_HOME) { $env:XDG_CONFIG_HOME } else { Join-Path $HOME '.config' }
    $configFile = Join-Path (Join-Path $configHome 'scoop') 'config.json'
    if (Test-Path -LiteralPath $configFile -PathType Leaf) {
        try { $config = Get-Content -LiteralPath $configFile -Raw | ConvertFrom-Json } catch { $config = $null }
    }
    $fromConfig = {
        param([string]$Key)
        if ($config -and $config.PSObject.Properties[$Key] -and $config.$Key -is [string] -and $config.$Key) { return $config.$Key }
        return $null
    }
    $user = if ($env:SCOOP) { $env:SCOOP } elseif (& $fromConfig 'root_path') { & $fromConfig 'root_path' } else { Join-Path $HOME 'scoop' }
    $roots = @([pscustomobject]@{ Root = $user; Global = $false })
    $global = if ($env:SCOOP_GLOBAL) { $env:SCOOP_GLOBAL } elseif (& $fromConfig 'global_path') { & $fromConfig 'global_path' } elseif ($env:ProgramData) { Join-Path $env:ProgramData 'scoop' } else { $null }
    if ($global) { $roots += [pscustomobject]@{ Root = $global; Global = $true } }
    return $roots
}

# Whether a path sits under the shims or apps directory of a scoop root this script knows.
function Test-UnderScoop {
    param([string]$Path)
    foreach ($entry in (Get-ScoopRoot)) {
        foreach ($sub in 'shims', 'apps') {
            # Joined as text rather than with Join-Path, which fails for a root on a drive that is not present.
            # The root's trailing separator is trimmed first, as Get-ScoopApp does, so a root written as D:\Tools\ still matches.
            $base = ($entry.Root -replace '/', '\').TrimEnd('\')
            if (Test-PathUnder -Path $Path -Root "$base\$sub" -Below) { return $true }
        }
    }
    return $false
}

# The scoop app a path belongs to, read from directly under a scoop root's own apps directory, or nothing for any other path.
# A first apps segment anywhere in the path would take a directory a user happened to name Apps.
# Global says whether the app sits under the global root, which needs an elevated shell to update.
function Get-ScoopApp {
    param([string]$Path)
    # Scoop prints a per-user path with a leading tilde, so it is expanded to the profile before the roots are compared.
    if ($Path -match '^~[\\/]') { $Path = Join-Path $HOME $Path.Substring(2) }
    $where = $Path -replace '/', '\'
    foreach ($entry in (Get-ScoopRoot)) {
        $apps = (($entry.Root -replace '/', '\').TrimEnd('\')) + '\apps\'
        if (Test-PathUnder -Path $where -Root $apps -Below) {
            $name = ($where.Substring($apps.Length) -split '\\')[0]
            if ($name) { return [pscustomobject]@{ App = $name; Global = $entry.Global } }
        }
    }
    return $null
}

# The directory an npm package installs into under the prefix of the npm on PATH, or nothing where npm cannot say.
function Get-NpmPackageDirectory {
    param([string]$Package)
    $prefix = Get-NpmPrefix
    if (-not $prefix) { return $null }
    $prefix = (Resolve-FinalPath -Path $prefix).TrimEnd('\', '/')
    return (Join-Path (Join-Path $prefix 'node_modules') ($Package -replace '/', [IO.Path]::DirectorySeparatorChar))
}

# Whether the npm package a tool is recorded under is the one that owns its files.
# The package must be installed under the prefix, and the file must sit in it or a shim must name its directory.
# This keeps a fork that provides the same command from being replaced by the recorded package.
function Test-NpmPackageOwnership {
    param([string]$Path, [string]$Package)
    $directory = Get-NpmPackageDirectory -Package $Package
    if (-not $directory -or -not (Test-Path -LiteralPath (Join-Path $directory 'package.json') -PathType Leaf)) { return $false }
    $resolved = (Resolve-FinalPath -Path $Path) -replace '/', '\'
    if (Test-PathUnder -Path $resolved -Root $directory -Below) { return $true }
    # A shim is a script beside the package rather than a link into it, so its text must name the package's directory.
    return (Test-NpmShimName -Path $Path -Package $Package)
}

# Whether text, a path or a shim's content, names an npm package's directory.
function Test-NamesNpmPackage {
    param([string]$Text, [string]$Package)
    $needle = 'node_modules\' + ($Package -replace '/', '\') + '\'
    return (($Text -replace '/', '\').IndexOf($needle, [StringComparison]::OrdinalIgnoreCase) -ge 0)
}

# Whether a shim's text names an npm package's directory.
function Test-NpmShimName {
    param([string]$Path, [string]$Package)
    $text = Get-Content -LiteralPath $Path -Raw -ErrorAction SilentlyContinue
    if (-not $text) { return $false }
    return (Test-NamesNpmPackage -Text $text -Package $Package)
}

# Whether the tool is bun's global install of the recorded package.
# On Windows bun copies a shim into its bin directory rather than linking into the package, so the shim alone names no package.
# There the shim must sit in bun's bin directory, and the recorded package must be the only one bun installed globally that provides its command.
# The .bunx file beside the shim records the target, but its format is undocumented, so it is not read.
# Bun's bin directory, where its copied shims sit, and its global package directory, each resolved and without a trailing separator.
# BUN_INSTALL and BUN_INSTALL_GLOBAL_DIR are honored, and the install.globalDir in bunfig.toml is not read.
function Get-BunDirectory {
    $bun = if ($env:BUN_INSTALL) { $env:BUN_INSTALL } else { Join-Path $HOME '.bun' }
    $globalDir = if ($env:BUN_INSTALL_GLOBAL_DIR) { $env:BUN_INSTALL_GLOBAL_DIR } else { Join-Path (Join-Path $bun 'install') 'global' }
    return [pscustomobject]@{
        Bin    = ((Resolve-FinalPath -Path (Join-Path $bun 'bin')) -replace '/', '\').TrimEnd('\')
        Global = ((Resolve-FinalPath -Path $globalDir) -replace '/', '\').TrimEnd('\')
    }
}

function Test-BunPackageOwnership {
    param([string]$Path, [string]$Package)
    $bun = Get-BunDirectory
    $directory = Join-Path (Join-Path $bun.Global 'node_modules') ($Package -replace '/', '\')
    $resolved = (Resolve-FinalPath -Path $Path) -replace '/', '\'
    $inside = (Resolve-FinalPath -Path $directory) -replace '/', '\'
    if (Test-PathUnder -Path $resolved -Root $inside -Below) { return $true }
    $bin = $bun.Bin
    $cut = $resolved.LastIndexOf('\')
    $shimDirectory = if ($cut -gt 0) { $resolved.Substring(0, $cut) } else { '' }
    if ($shimDirectory -ine $bin) { return $false }
    try { $providers = @(Get-BunCommandPackage -Command ([IO.Path]::GetFileNameWithoutExtension($Path))) } catch { return $false }
    return ($providers.Count -eq 1 -and $providers[0] -ieq $Package)
}

# The packages bun installed globally that provide a command, throwing where a manifest cannot be read, since the answer is then not known.
# Bun links the commands of the packages its global manifest lists, and none of a package installed only for another.
function Get-BunCommandPackage {
    param([string]$Command)
    $global = (Get-BunDirectory).Global
    $read = { param([string]$File) Get-Content -LiteralPath $File -Raw -ErrorAction Stop | ConvertFrom-Json -AsHashtable }
    foreach ($name in (& $read (Join-Path $global 'package.json'))['dependencies'].Keys) {
        $provided = (& $read (Join-Path (Join-Path (Join-Path $global 'node_modules') $name) 'package.json'))['bin']
        # A bin given as one path is a command named after the package, without its scope.
        $commands = if ($provided -is [string]) { @(($name -split '/')[-1]) } elseif ($provided) { @($provided.Keys) } else { @() }
        if ($Command -in $commands) { $name }
    }
}

# The package among the given npm names that owns a tool's files under a manager, npm or bun, or nothing where none does.
function Get-OwningNpmPackage {
    param([string[]]$Names, [string]$Path, [string]$Manager)
    foreach ($pkg in $Names) {
        $owned = if ($Manager -eq 'npm') { Test-NpmPackageOwnership -Path $Path -Package $pkg } else { Test-BunPackageOwnership -Path $Path -Package $pkg }
        if ($owned) { return $pkg }
    }
    return $null
}

# Which of a tool's npm names, current or earlier, its path or its shim's text shows, read without asking npm, or nothing where neither does.
function Get-NamedNpmPackage {
    param([string]$Tool, [string]$Path)
    $resolved = (Resolve-FinalPath -Path $Path) -replace '/', '\'
    foreach ($pkg in (Get-KnownNpmPackage -Tool $Tool)) {
        if ((Test-NamesNpmPackage -Text $resolved -Package $pkg) -or (Test-NpmShimName -Path $Path -Package $pkg)) { return $pkg }
    }
    return $null
}

# The npm package a copy belongs to, whatever its name, or nothing where its path, or else its shim's text, does not show exactly one.
# The outermost package on a path is the one npm installed, so the tool's package nested inside a fork does not count.
function Get-ShownNpmPackage {
    param([string]$Path)
    $pattern = '(?<![\w.-])node_modules[\\/]((?:@[^\\/\s"]+[\\/])?[^\\/\s"@.][^\\/\s"]*)[\\/][^\s"]*'
    foreach ($text in (Resolve-FinalPath -Path $Path), (Get-Content -LiteralPath $Path -Raw -ErrorAction SilentlyContinue)) {
        $names = @([regex]::Matches("$text", $pattern) | ForEach-Object { $_.Groups[1].Value -replace '\\', '/' } | Sort-Object -Unique)
        if ($names.Count -eq 1) { return $names[0] }
        if ($names.Count -gt 1) { return $null }
    }
    return $null
}

# Whether a copy sits in a project's own node_modules, which npm uninstall -g does not reach.
# Npm links a project's commands in .bin and a global one's beside node_modules, and only a project keeps a package.json there.
function Test-ProjectCopy {
    param([string]$Path)
    foreach ($candidate in $Path, (Resolve-FinalPath -Path $Path)) {
        $where = $candidate -replace '/', '\'
        if ($where -like '*\node_modules\.bin\*') { return $true }
        if ($where -match '^(.*?)\\node_modules\\' -and (Test-Path -LiteralPath (Join-Path $Matches[1] 'package.json') -PathType Leaf)) { return $true }
    }
    return $false
}

# What an npm step or a bun removal runs for the package owning a tool's files, as Command and Arguments, or Why none runs.
# An upgrade and a stray's removal share it.
# An npm upgrade matches only the recorded package, while a removal also matches a name the tool shipped under earlier.
# The matched name must own the files, so a fork providing the same command is never replaced or removed.
function Get-PackageStep {
    param([string]$Step, [string]$Tool, [string]$Path, [string]$Manager)
    $plan = [pscustomobject]@{ Command = $null; Arguments = @(); Why = '' }
    $action = if ($Step -eq 'upgrade') { 'upgrade' } else { 'remove' }
    $recorded = Get-NpmPackage -Tool $Tool
    if (-not $recorded) {
        $plan.Why = "no $Manager package name is recorded for $Tool, so $action it with $Manager by hand"
        return $plan
    }
    # An upgrade under an earlier name would reinstall the version that name replaced.
    $names = if ($Step -eq 'upgrade') { @($recorded) } else { Get-KnownNpmPackage -Tool $Tool }
    $pkg = Get-OwningNpmPackage -Names $names -Path $Path -Manager $Manager
    $name = if ($pkg) { $pkg } else { $recorded }
    if ($Step -eq 'remove' -and $Manager -eq 'npm') {
        # A removal names only the package the copy itself shows, whether or not npm can say where it installs.
        $shownPackage = Get-ShownNpmPackage -Path $Path
        $name = $names | Where-Object { $_ -ieq $shownPackage } | Select-Object -First 1
        if (-not (Get-NpmPrefix) -and (Test-ProjectCopy -Path $Path)) { $name = $null }
        if ($pkg -ne $name) { $pkg = $null }
    } elseif ($Step -eq 'remove') {
        $name = $pkg
    }
    # Installing the latest tag rather than npm update, which keeps a global package inside the range it was installed at.
    $arguments = if ($Step -eq 'upgrade') { Get-NpmInstallArgument -Package $name -Spec "$name@latest" } elseif ($Manager -eq 'bun') { @('remove', '-g', $name) } else { @('uninstall', '-g', $name) }
    $shown = "$Manager $($arguments -join ' ')"
    if (-not $name -and $Manager -eq 'npm' -and -not (Get-NpmPrefix)) {
        $plan.Why = "its files at $(Hide-Home -Path $Path) could not be read as a global npm package of $Tool, so remove it where it was installed"
    } elseif ($name -and -not (Get-Command $Manager -CommandType Application -ErrorAction SilentlyContinue)) {
        $plan.Why = "$Manager is not on PATH, so run: $shown"
    } elseif ($Step -eq 'remove' -and $Manager -eq 'npm' -and -not (Get-NpmPrefix)) {
        $plan.Why = "the npm on PATH did not report its prefix, so run: $shown"
    } elseif ($Manager -eq 'npm' -and -not (Test-NpmOwnership -Path $Path)) {
        $plan.Why = "its files at $(Hide-Home -Path $Path) are not under the prefix of the npm on PATH, so that npm does not own it, $action it where it was installed"
    } elseif ($Manager -eq 'npm' -and -not $pkg) {
        $plan.Why = "its files at $(Hide-Home -Path $Path) are not the npm package $recorded, so that package does not own it, $action it where it was installed"
    } elseif ($Manager -eq 'bun' -and -not $pkg) {
        $plan.Why = "its files at $(Hide-Home -Path $Path) could not be read as bun's global package $recorded, so $action it where it was installed"
    } elseif ($Manager -eq 'npm' -and -not (Test-DirectoryWritable -Directory (Get-NpmPrefix))) {
        $plan.Why = "the npm prefix $(Hide-Home -Path (Get-NpmPrefix)) is not writable by this user, so run in an elevated shell: $shown"
    } else {
        $plan.Command = $Manager
        $plan.Arguments = $arguments
    }
    return $plan
}

# What a scoop step, update or uninstall, runs for a tool's app, as Command and Arguments, or Why none runs.
# An upgrade and a stray's removal share it, so both leave scoop's Node and a global app alone.
# A removal names an app only where the tool's record lists it, so it never removes a runtime the copy sits in.
# A removal passes the copy's path, and reads the app from that path or its .shim file.
# It asks scoop which about the first copy on PATH alone, since that is the one scoop names.
function Get-ScoopStep {
    param([string]$Tool, [string]$Verb, [string]$Path)
    $plan = [pscustomobject]@{ Command = $null; Arguments = @(); Why = '' }
    $action = if ($Verb -eq 'update') { 'upgrade' } else { 'remove' }
    $app = $null
    if ($Path) {
        $shim = [IO.Path]::ChangeExtension($Path, '.shim')
        $target = if ((Test-Path -LiteralPath $shim -PathType Leaf) -and (Get-Content -LiteralPath $shim -Raw) -match '(?m)^\s*path\s*=\s*"?([^"\r\n]+)') { $Matches[1].Trim() } else { $Path }
        $app = Get-ScoopApp -Path $target
    }
    if (-not $app -and (-not $Path -or $Path -eq (Get-ToolPath $Tool)) -and (Get-Command scoop -CommandType Application -ErrorAction SilentlyContinue)) {
        $which = Invoke-Captured -Command 'scoop' -Arguments @('which', $Tool) -TimeoutSec $script:READ_TIMEOUT
        if ($which.ExitCode -eq 0) { $app = Get-ScoopApp -Path $which.Output.Trim() }
    }
    $removing = $Verb -eq 'uninstall'
    if ($removing -and $app -and $app.App -notin (Get-Tool $Tool).ScoopApps) {
        $plan.Why = "its file $(Hide-Home -Path $Path) belongs to scoop's app $($app.App), which is not the package of $Tool, so remove it where it was installed"
    } elseif ($removing -and -not $app) {
        $plan.Why = "the scoop app holding $(Hide-Home -Path $Path) could not be read, so remove it where it was installed"
    } elseif ($app -and $app.App -in 'nodejs', 'nodejs-lts') {
        $plan.Why = "it sits inside scoop's Node, and the npm on PATH does not own it, so $action it where it was installed"
    } elseif ($app -and $app.Global) {
        $plan.Why = "scoop's global apps need an elevated shell and this script never elevates, so run in one: scoop $Verb $($app.App) --global"
    } elseif ($app) {
        $plan.Command = 'scoop'
        $plan.Arguments = @($Verb, $app.App)
    } else {
        $plan.Why = "scoop's name for $Tool could not be read, so run scoop $Verb with it by hand"
    }
    return $plan
}

# The choco lib directory, or nothing where Chocolatey names none.
function Get-ChocoLibrary {
    if ($env:ChocolateyInstall) { return (Join-Path $env:ChocolateyInstall 'lib') }
    return $null
}

# Each choco package holding a tool's exe, read from the choco lib directory.
function Get-ChocoHolder {
    param([string]$Tool)
    $lib = Get-ChocoLibrary
    if (-not $lib -or -not (Test-Path -LiteralPath $lib -PathType Container)) { return }
    Get-ChildItem -LiteralPath $lib -Recurse -Filter "$Tool.exe" -File -ErrorAction SilentlyContinue |
        ForEach-Object { ($_.FullName.Substring($lib.Length).TrimStart('\', '/') -split '[\\/]')[0] } | Select-Object -Unique
}

# The choco package an upgrade names, or a placeholder where none can be read.
function Get-ChocoPackage {
    param([string]$Tool)
    $first = Get-ChocoHolder -Tool $Tool | Select-Object -First 1
    if ($first) { return $first }
    return '<package>'
}

# The choco package one copy belongs to, or nothing where it cannot be told.
# A copy under lib sits in its package's folder.
# A shim in choco's bin names no package, so its owner is read only where one package alone holds the tool.
function Get-ChocoOwner {
    param([string]$Tool, [string]$Path)
    $lib = Get-ChocoLibrary
    if (-not $lib) { return $null }
    $root = (Resolve-FinalPath -Path $lib) -replace '/', '\'
    $final = (Resolve-FinalPath -Path $Path) -replace '/', '\'
    if (Test-PathUnder -Path $final -Root $root -Below) { return ($final.Substring($root.TrimEnd('\').Length + 1) -split '\\')[0] }
    if (-not (Test-SameDirectory -Directory (Split-Path -Parent $Path) -Other (Join-Path $env:ChocolateyInstall 'bin'))) { return $null }
    $holders = @(Get-ChocoHolder -Tool $Tool)
    if ($holders.Count -eq 1) { return $holders[0] }
    return $null
}

# What an upgrade does for a tool a package manager owns.
# Command and Arguments hold the command to run, or Why holds the reason none runs, and never both.
# The reason names the command where one exists, so the person can run it where this script may not.
function Get-ManagerPlan {
    param([string]$Tool, [string]$Path, [string]$Manager)
    $plan = [pscustomobject]@{ Command = $null; Arguments = @(); Why = '' }
    switch ($Manager) {
        'winget' { $plan.Why = 'winget owns it and upgrade-host upgrades it' }
        'npm' { $plan = Get-PackageStep -Step 'upgrade' -Tool $Tool -Path $Path -Manager $Manager }
        'bun' { $plan.Why = "no managed tool is upgraded through bun, so upgrade $Tool with bun by hand" }
        'scoop' { $plan = Get-ScoopStep -Tool $Tool -Verb 'update' }
        'choco' { $plan.Why = "choco needs an elevated shell and this script never elevates, so run in one: choco upgrade $(Get-ChocoPackage -Tool $Tool) -y" }
    }
    return $plan
}

# What owns the installed copy, read from where the command resolves to rather than from how it was meant to be installed.
function Get-ToolManager {
    param([string]$Path)
    # Separators are unified so one set of patterns reads a Windows path and the stub path of a test on another host alike.
    $p = $Path -replace '/', '\'
    $item = Get-Item -LiteralPath $Path -ErrorAction SilentlyContinue
    if ($item) {
        $final = Resolve-FinalPath -Path $Path
        if ($final -ne $Path) { $p = "$p`n" + ($final -replace '/', '\') }
    }
    foreach ($candidate in ($p -split "`n")) {
        # The npm on PATH is asked first where it installs, since its shims sit directly in the prefix, as in Program Files\nodejs.
        # It comes before every path shape, because a Node that scoop, choco, or winget installed puts npm's prefix under that manager's tree.
        # Read by shape there, an npm global would upgrade Node itself rather than the tool.
        # The path shape stays as a fallback so a copy npm cannot confirm is still never given the tool's own updater.
        if (Test-NpmOwnership -Path $candidate) { return 'npm' }
        if ($candidate -like '*\WinGet\Packages\*' -or $candidate -like '*\Microsoft\WinGet\Links\*') { return 'winget' }
        if ((Test-UnderScoop -Path $candidate) -or $candidate -like '*\scoop\*') { return 'scoop' }
        if ($candidate -like '*\chocolatey\*') { return 'choco' }
        # On Windows bun's shim is a copy in its bin directory, so bun is recognized by that directory and its global one.
        # A relocated bun carries no .bun segment, so BUN_INSTALL and BUN_INSTALL_GLOBAL_DIR name them.
        $bunDirectory = Get-BunDirectory
        $where = $candidate -replace '/', '\'
        foreach ($bunRoot in @($bunDirectory.Bin, $bunDirectory.Global)) {
            if (Test-PathUnder -Path $where -Root $bunRoot -Below) { return 'bun' }
        }
        # A bun global package also sits under a node_modules, so bun is read first, as on Linux.
        if ($candidate -like '*\.bun\*') { return 'bun' }
        if ($candidate -like '*\node_modules\*' -or $candidate -like '*\npm\*') { return 'npm' }
    }
    return 'self'
}

# --- herdr ---

# The integrations herdr reports outdated, or $null where the status could not be read.
function Get-HerdrOutdated {
    $result = Invoke-Captured -Command 'herdr' -Arguments @('integration', 'status', '--outdated-only') -TimeoutSec $script:READ_TIMEOUT
    if ($result.ExitCode -ne 0) { return $null }
    $names = @()
    foreach ($line in ($result.Output -split "`r?`n")) {
        if ($line -match '^([A-Za-z0-9_-]+):\s') { $names += $Matches[1] }
    }
    return , $names
}

# Read from herdr's own status rather than from whether a session is open.
# This is because a session on the current binary needs no restart however many panes it holds.
# True, false, or $null where herdr could not say.
function Get-HerdrRestartPending {
    $result = Invoke-Captured -Command 'herdr' -Arguments @('status', '--json') -TimeoutSec $script:READ_TIMEOUT
    if ($result.ExitCode -ne 0) { return $null }
    try {
        $status = $result.Output | ConvertFrom-Json
    } catch {
        return $null
    }
    if ($status -isnot [pscustomobject] -or -not $status.PSObject.Properties['update']) { return $null }
    $update = $status.update
    if ($update -isnot [pscustomobject] -or -not $update.PSObject.Properties['restart_needed']) { return $null }
    if ($update.restart_needed -is [bool]) { return $update.restart_needed }
    return $null
}

function Invoke-HerdrPost {
    $names = Get-HerdrOutdated
    if ($null -eq $names) {
        warn 'herdr: could not read the integration status'
        return 1
    }
    $failed = 0
    foreach ($integration in $names) {
        log "herdr: reinstalling the outdated $integration integration"
        if ((Invoke-Step -Command 'herdr' -Arguments @('integration', 'install', $integration)) -ne 0) { $failed = 1 }
    }
    return $failed
}

function Add-HerdrNote {
    $names = Get-HerdrOutdated
    if ($null -eq $names) {
        note 'herdr' 'could not read the integration status'
    } elseif ($names.Count -gt 0) {
        note 'herdr' "integrations outdated: $($names -join ' '), -Upgrade reinstalls them"
    }
    $pending = Get-HerdrRestartPending
    if ($pending -eq $true) {
        note 'herdr' 'a running server is on the previous binary, restart it when no pane needs it: herdr server stop'
    } elseif ($null -eq $pending) {
        note 'herdr' 'could not read whether a running server needs a restart'
    }
}

# --- The tools ---

# Each tool names where it installs from, how it updates, and how it installs.
# A tool can record a Managed copy, the one this script installs and upgrades.
# The opencode tool records one, since it ships from several sources and opencode 2 replaced opencode 1's npm package.
# Its installer script is bash only, so on Windows the managed copy is its documented npm package.
$TOOLS = @(
    @{
        Name    = 'claude'
        Source  = 'https://claude.ai/install.ps1'
        # The fleet's rules load from AGENTS.md, which every Claude Code session reads natively from 2.1.281.
        # Below it, a session on Amazon Bedrock or with telemetry off reads CLAUDE.md alone.
        Minimum = '2.1.281'
        # The native installer links the binary into ~\.local\bin.
        ManagedDirectory = { Join-Path (Join-Path $HOME '.local') 'bin' }
        # The scoop apps and choco packages that hold this tool alone, so a removal command may name one.
        ScoopApps = @('claude-code')
        ChocoPackages = @('claude-code')
        # Another copy behind the managed one is reported too, since which one claude starts depends on PATH order alone.
        ReportsCopiesBehind = $true
        WingetId = 'Anthropic.ClaudeCode'
        Upgrade = { Invoke-Step -Command 'claude' -Arguments @('update') }
        Install = { Invoke-Installer -Url 'https://claude.ai/install.ps1' }
    }
    @{
        Name    = 'codex'
        Source  = 'https://chatgpt.com/codex/install.ps1'
        ScoopApps = @('codex')
        ChocoPackages = @('codex')
        # The native installer writes to CODEX_INSTALL_DIR, else under the local app data.
        ManagedDirectory = {
            if ($env:CODEX_INSTALL_DIR) { return $env:CODEX_INSTALL_DIR }
            $base = if ($env:LOCALAPPDATA) { $env:LOCALAPPDATA } else { Join-Path (Join-Path $HOME 'AppData') 'Local' }
            return (Join-Path (Join-Path (Join-Path (Join-Path $base 'Programs') 'OpenAI') 'Codex') 'bin')
        }
        Upgrade = { Invoke-Step -Command 'codex' -Arguments @('update') }
        Install = { Invoke-Installer -Url 'https://chatgpt.com/codex/install.ps1' }
    }
    @{
        Name    = 'opencode'
        Source  = "npm $((Get-NpmInstallArgument -Package (Get-NpmPackage -Tool 'opencode') -Spec (Get-NpmPackage -Tool 'opencode')) -join ' ')"
        ScoopApps = @('opencode', 'opencode1', 'opencode2')
        ChocoPackages = @('opencode', 'opencode2')
        # The managed copy is the npm package Get-NpmPackage records, upgraded through npm's plan, so no Upgrade of its own runs.
        Managed = $true
        Install = {
            if (-not $script:DRY_RUN -and -not (Get-ToolPath 'npm')) {
                warn "opencode installs on Windows as the npm package $(Get-NpmPackage -Tool 'opencode'), and npm is not installed (https://opencode.ai/docs/)"
                return 1
            }
            $package = Get-NpmPackage -Tool 'opencode'
            return (Invoke-Step -Command 'npm' -Arguments (Get-NpmInstallArgument -Package $package -Spec $package))
        }
    }
    @{
        Name    = 'herdr'
        Source  = 'https://herdr.dev/install.ps1'
        # A plain update rather than a handoff, so a live server keeps its panes on the old binary until someone restarts it.
        Upgrade = { Invoke-Step -Command 'herdr' -Arguments @('update') }
        Install = { Invoke-Installer -Url 'https://herdr.dev/install.ps1' }
    }
    @{
        Name    = 'cswap'
        Source  = 'uv tool install claude-swap'
        # Run through uv directly, because cswap upgrade on Windows only prints this command, its launcher being locked while it runs.
        Upgrade = { Invoke-Step -Command 'uv' -Arguments @('tool', 'upgrade', 'claude-swap') }
        Install = {
            if (-not $script:DRY_RUN -and -not (Get-ToolPath 'uv')) {
                warn 'cswap installs as a uv tool, and uv is not installed, install-tools.ps1 installs it'
                return 1
            }
            return (Invoke-Step -Command 'uv' -Arguments @('tool', 'install', 'claude-swap'))
        }
    }
)

function Get-Tool {
    param([string]$ToolName)
    return ($script:TOOLS | Where-Object { $_.Name -ceq $ToolName } | Select-Object -First 1)
}

# --- Managed Copies ---

# A tool can record a Managed copy, the one this script installs and upgrades.
# Another copy PATH reaches first is reported with the commands that fix it, and never removed here, since the fix is a one-off.
# A tool that reports the copies behind the managed one says how to remove each, and removes none.

# Whether a tool records a managed copy, read by key since strict mode refuses a missing one.
function Test-ManagedTool {
    param([string]$ToolName)
    $tool = Get-Tool $ToolName
    return [bool]($tool -and (($tool.ContainsKey('Managed') -and $tool.Managed) -or $tool.ContainsKey('ManagedDirectory')))
}

# The directory its installer writes the managed copy to, or nothing for an npm package.
function Get-ManagedDirectory {
    param([string]$ToolName)
    $tool = Get-Tool $ToolName
    if ($tool -and $tool.ContainsKey('ManagedDirectory')) { return (& $tool.ManagedDirectory) }
    return ''
}

# How the managed copy reads in a message.
function Get-ManagedLabel {
    param([string]$ToolName)
    $directory = Get-ManagedDirectory -ToolName $ToolName
    if ($directory) { return "the managed copy in $(Hide-Home -Path $directory)" }
    return "the npm package $(Get-NpmPackage -Tool $ToolName)"
}

# Whether two directories are the same one, with every link followed.
function Test-SameDirectory {
    param([string]$Directory, [string]$Other)
    $left = Resolve-FinalPath -Path $Directory
    $right = Resolve-FinalPath -Path $Other
    return ((Test-PathUnder -Path $left -Root $right) -and (Test-PathUnder -Path $right -Root $left))
}

# Whether a copy PATH resolves to is another copy than the tool's managed one.
function Test-StrayCopy {
    param([string]$ToolName, [string]$Path)
    if (-not (Test-ManagedTool $ToolName)) { return $false }
    # A copy is the managed one where it sits in that directory and no package manager owns it.
    $directory = Get-ManagedDirectory -ToolName $ToolName
    if ($directory) {
        $parent = Split-Path -Parent $Path
        $here = $parent -and (Test-SameDirectory -Directory $parent -Other $directory)
        return -not ($here -and (Get-ToolManager $Path) -eq 'self')
    }
    if ((Get-ToolManager $Path) -ne 'npm') { return $true }
    # Where npm cannot say where it installs, only a shim naming another of the tool's packages is told from the managed one.
    if (-not (Get-NpmPrefix)) {
        $named = Get-NamedNpmPackage -Tool $ToolName -Path $Path
        return [bool]($named -and $named -ne (Get-NpmPackage -Tool $ToolName))
    }
    # The managed copy is the recorded package's shim inside the prefix of the npm on PATH, so a shim elsewhere naming it is a stray.
    return -not ((Test-NpmOwnership -Path $Path) -and (Test-NpmPackageOwnership -Path $Path -Package (Get-NpmPackage -Tool $ToolName)))
}

# The id of the winget package a copy sits in, or nothing where its path shows none.
# Winget keeps a package in a folder named by its id and its source, with an underscore between them.
function Get-WingetPackage {
    param([string]$Path)
    $final = (Resolve-FinalPath -Path $Path) -replace '/', '\'
    if ($final -match '\\WinGet\\Packages\\([^\\_]+)[^\\]*\\') { return $Matches[1] }
    return $null
}

# The command that removes a stray copy through whatever owns it, as Command and Arguments, or Why where no one command does.
function Get-StrayPlan {
    param([string]$ToolName, [string]$Path, [string]$Manager)
    $plan = [pscustomobject]@{ Command = $null; Arguments = @(); Why = '' }
    switch ($Manager) {
        { $_ -in 'npm', 'bun' } { $plan = Get-PackageStep -Step 'remove' -Tool $ToolName -Path $Path -Manager $Manager }
        'scoop' { $plan = Get-ScoopStep -Tool $ToolName -Verb 'uninstall' -Path $Path }
        'choco' {
            $package = Get-ChocoOwner -Tool $ToolName -Path $Path
            $plan.Why = if ($package -in (Get-Tool $ToolName).ChocoPackages) {
                "choco needs an elevated shell and this script never elevates, so run in one: choco uninstall $package -y"
            } elseif (-not $package) {
                "the choco package holding $(Hide-Home -Path $Path) could not be read, so remove it where it was installed"
            } else {
                "choco's package $package holds a $ToolName.exe and is not the package of $ToolName, so remove $(Hide-Home -Path $Path) where it was installed"
            }
        }
        'winget' {
            $tool = Get-Tool $ToolName
            $package = Get-WingetPackage -Path $Path
            $plan.Why = if (-not $tool.ContainsKey('WingetId')) {
                "winget owns it, so remove it by hand: winget uninstall $ToolName"
            } elseif ($package -eq $tool.WingetId) {
                "winget owns it, so remove it by hand: winget uninstall --id $package --exact"
            } elseif (-not $package) {
                "the winget package holding $(Hide-Home -Path $Path) could not be read, so remove it where it was installed"
            } else {
                "its file $(Hide-Home -Path $Path) belongs to winget's package $package, which is not the package of $ToolName, so remove it where it was installed"
            }
        }
        default { $plan.Why = "no package manager owns it, so delete $(Hide-Home -Path $Path) by hand" }
    }
    return $plan
}

# What removes a stray copy, as a command to run or the reason no one command does.
function Get-StrayRemoval {
    param([string]$ToolName, [string]$Path, [string]$Manager)
    $plan = Get-StrayPlan -ToolName $ToolName -Path $Path -Manager $Manager
    if ($plan.Command) { return "$($plan.Command) $($plan.Arguments -join ' ')" }
    return $plan.Why
}

# Whether a claude copy is the alias an older Claude Desktop registers, which updating the app removes, so it is never deleted.
function Test-DesktopAlias {
    param([string]$ToolName, [string]$Path)
    return ($ToolName -eq 'claude' -and ($Path -replace '/', '\') -like '*\Microsoft\WindowsApps\*')
}

# How to fix a stray copy by hand, naming its removal and then what makes the managed copy the one PATH reaches.
function Get-StrayFixup {
    param([string]$ToolName, [string]$Path)
    $shown = "$(Hide-Home -Path $Path), first on this run's PATH,"
    $then = "and then run: install-agents.ps1 -Install $ToolName"
    if (Test-DesktopAlias -ToolName $ToolName -Path $Path) {
        return "$shown is an older Claude Desktop's alias rather than $(Get-ManagedLabel $ToolName), so update Claude Desktop, $then"
    }
    $manager = Get-ToolManager $Path
    $removal = Get-StrayRemoval -ToolName $ToolName -Path $Path -Manager $manager
    return "$shown is the $manager copy rather than $(Get-ManagedLabel $ToolName), so remove it by hand: $removal, $then"
}

# One note for each other install on PATH behind the managed copy, for a tool that reports them.
# A link to a copy already seen, or a repeated PATH entry, is that same copy.
# A tool's files in one folder are one install, as npm's claude.cmd and claude are.
function Get-CopiesBehindNote {
    param([string]$ToolName, [string]$First)
    if (-not (Get-Tool $ToolName).ContainsKey('ReportsCopiesBehind')) { return }
    if (Test-StrayCopy -ToolName $ToolName -Path $First) { return }
    $files = [System.Collections.Generic.List[string]]::new()
    $folders = [System.Collections.Generic.List[string]]::new()
    $files.Add((Resolve-FinalPath -Path $First))
    $folders.Add((Split-Path -Parent $First))
    foreach ($copy in @(Get-Command -Name $ToolName -CommandType Application -All -ErrorAction SilentlyContinue | ForEach-Object { $_.Source })) {
        $final = Resolve-FinalPath -Path $copy
        $folder = Split-Path -Parent $copy
        $known = @($files | Where-Object { Test-SameDirectory -Directory $_ -Other $final }).Count -gt 0 -or
            @($folders | Where-Object { Test-SameDirectory -Directory $_ -Other $folder }).Count -gt 0
        $files.Add($final)
        $folders.Add($folder)
        if ($known) { continue }
        $reaches = "this run's PATH reaches $ToolName at $(Hide-Home -Path $First), and"
        if (Test-DesktopAlias -ToolName $ToolName -Path $copy) {
            "$reaches an older Claude Desktop's alias sits behind it at $(Hide-Home -Path $copy), so update Claude Desktop"
            continue
        }
        $manager = Get-ToolManager $copy
        $removal = Get-StrayRemoval -ToolName $ToolName -Path $copy -Manager $manager
        "$reaches a second copy sits behind it at $(Hide-Home -Path $copy), the $manager copy, so remove it by hand: $removal"
    }
}

# --- Report ---

function Get-RestartPending {
    param([string]$Tool)
    if ($Tool -ne 'herdr') { return $null }
    return (Get-HerdrRestartPending)
}

function Show-Report {
    $format = '{0,-10} {1,-16} {2,-8} {3}'
    $rows = @()
    if (-not $script:JSON_OUTPUT) { log ($format -f 'TOOL', 'INSTALLED', 'MANAGER', 'PATH') }

    foreach ($tool in $script:SELECTED) {
        $first = $script:NOTES.Count
        $path = Get-ToolPath $tool
        $installed = $null
        $manager = $null
        $status = 'absent'
        $restart = $null
        if ($path) {
            $version = Get-ToolVersion $path
            if ($version) { $installed = $version }
            $manager = Get-ToolManager $path
            $status = 'present'
            $upgrades = $true
            $stray = $false
            if (Test-StrayCopy -ToolName $tool -Path $path) {
                note $tool (Get-StrayFixup -ToolName $tool -Path $path)
                $stray = $true
                $upgrades = $false
            }
            foreach ($text in @(Get-CopiesBehindNote -ToolName $tool -First $path)) { note $tool $text }
            if (-not $stray -and $manager -ne 'self') {
                $plan = Get-ManagerPlan -Tool $tool -Path $path -Manager $manager
                if ($plan.Command) {
                    note $tool "installed through $manager, -Upgrade runs: $($plan.Command) $($plan.Arguments -join ' ')"
                } else {
                    note $tool "installed through $manager, -Upgrade does not run it: $($plan.Why)"
                    $upgrades = $false
                }
            }
            # The post step runs after the self-updater and after a manager upgrade alike, so the notes about it do too.
            # A manager that does not run leaves the post step unrun, so the notes would promise what -Upgrade does not do.
            if ($tool -eq 'herdr' -and $upgrades) { Add-HerdrNote }
            Add-FloorNote -ToolName $tool -Installed $installed -Upgrades $upgrades
            $restart = Get-RestartPending $tool
        }
        $shown = if ($path) { Hide-Home $path } else { $null }
        if ($script:JSON_OUTPUT) {
            $own = @()
            for ($i = $first; $i -lt $script:NOTE_TEXTS.Count; $i++) { $own += $script:NOTE_TEXTS[$i] }
            $rows += [ordered]@{
                tool            = $tool
                installed       = $installed
                path            = $shown
                manager         = $manager
                status          = $status
                restart_pending = $restart
                notes           = $own
            }
        } else {
            $v = if ($installed) { $installed } else { '-' }
            $m = if ($manager) { $manager } else { '-' }
            $s = if ($shown) { $shown } else { '-' }
            log ($format -f $tool, $v, $m, $s)
        }
    }

    if ($script:JSON_OUTPUT) {
        $document = [ordered]@{
            schema   = 1
            platform = 'windows'
            tools    = $rows
            notes    = @()
        }
        ConvertTo-Json -InputObject $document -Depth 6 -EscapeHandling EscapeNonAscii
        return
    }

    if ($script:NOTES.Count -eq 0) { return }
    log ''
    log 'Notes:'
    foreach ($entry in $script:NOTES) { info $entry }
}

# --- Apply ---

function Add-VersionChange {
    param([string]$ToolName, [string]$Installed)
    $path = Get-ToolPath $ToolName
    $now = if ($path) { Get-ToolVersion $path } else { '' }
    $script:NOW_VERSION = $now
    if ($now -eq $Installed) { return }
    $before = if ($Installed) { $Installed } else { '-' }
    $after = if ($now) { $now } else { '-' }
    $script:CHANGED.Add("$ToolName $before -> $after")
}

function Get-CswapLauncherHolder {
    param([string]$Path)
    $directory = Split-Path -Parent $Path
    $extension = [IO.Path]::GetExtension($Path)
    $launchers = @('cswap', 'claude-swap') | ForEach-Object { [IO.Path]::GetFullPath((Join-Path $directory "$_$extension")) }
    return @(Get-Process -ErrorAction SilentlyContinue | Where-Object {
            $running = $_.Path
            $running -and ($launchers | Where-Object { [string]::Equals($_, [IO.Path]::GetFullPath($running), [StringComparison]::OrdinalIgnoreCase) })
        } | ForEach-Object { $_.Id })
}

function Invoke-ToolUpgrade {
    param([string]$ToolName)
    $tool = Get-Tool $ToolName
    $path = Get-ToolPath $ToolName
    if (-not $path) {
        log "${ToolName}: not installed, leaving it absent"
        return
    }
    if (Test-StrayCopy -ToolName $ToolName -Path $path) {
        warn "${ToolName}: $(Get-StrayFixup -ToolName $ToolName -Path $path)"
        return
    }
    foreach ($text in @(Get-CopiesBehindNote -ToolName $ToolName -First $path)) { warn "${ToolName}: $text" }
    $manager = Get-ToolManager $path
    $installed = Get-ToolVersion $path
    $shownVersion = if ($installed) { $installed } else { 'an unreadable version' }
    if ($manager -ne 'self') {
        Invoke-ManagerUpgrade -ToolName $ToolName -Path $path -Manager $manager -Installed $installed
        return
    }

    # The herdr updater refuses to run from inside one of its own panes.
    # A run there therefore skips that one step rather than failing on a refusal it already knows is coming.
    if ($ToolName -eq 'herdr' -and $env:HERDR_PANE_ID) {
        log "herdr: at $shownVersion, and this run is inside a herdr pane, which herdr will not update from, run this outside herdr to update it"
        if ((Invoke-HerdrPost) -ne 0) { $script:FAILED.Add('herdr integrations') }
        return
    }

    if ($ToolName -eq 'cswap') {
        $holders = @(Get-CswapLauncherHolder $path)
        if ($holders.Count -gt 0) {
            log "cswap: at $shownVersion, and a running cswap (process $($holders -join ', ')) holds its launcher, which uv cannot replace while it runs, close it and run this again to update it"
            return
        }
    }

    log "${ToolName}: at $shownVersion, running its updater"
    if ((& $tool.Upgrade) -ne 0) {
        warn "${ToolName}: its updater failed"
        $script:FAILED.Add($ToolName)
        Add-VersionChange -ToolName $ToolName -Installed $installed
        return
    }
    Add-VersionChange -ToolName $ToolName -Installed $installed
    Test-Floor -ToolName $ToolName -Now $script:NOW_VERSION

    if ($ToolName -eq 'herdr') { Invoke-HerdrAfterUpgrade }
}

# Run whether or not the version moved, since an integration can be outdated against a herdr that was already current.
# One path for the self-updater and for a manager, so both reinstall the integrations and give the same restart guidance.
function Invoke-HerdrAfterUpgrade {
    if ((Invoke-HerdrPost) -ne 0) { $script:FAILED.Add('herdr integrations') }
    if (-not $script:DRY_RUN) {
        $pending = Get-HerdrRestartPending
        if ($pending -eq $true) {
            log 'herdr: a running server is on the previous binary and is left running, restart it when no pane needs it'
        } elseif ($null -eq $pending) {
            log 'herdr: could not read whether a running server needs a restart'
        }
    }
}

# Upgrades a tool through the package manager that owns it, or says why nothing runs.
# A failing manager is recorded and the other tools still run, as a failing updater is.
function Invoke-ManagerUpgrade {
    param([string]$ToolName, [string]$Path, [string]$Manager, [string]$Installed)
    $plan = Get-ManagerPlan -Tool $ToolName -Path $Path -Manager $Manager
    if (-not $plan.Command) {
        log "${ToolName}: installed through $Manager, not run here: $($plan.Why)"
        return
    }
    $shown = if ($Installed) { $Installed } else { 'an unreadable version' }
    log "${ToolName}: at $shown, installed through $Manager, running: $($plan.Command) $($plan.Arguments -join ' ')"
    if ((Invoke-Step -Command $plan.Command -Arguments $plan.Arguments) -ne 0) {
        warn "${ToolName}: $Manager failed to upgrade it"
        $script:FAILED.Add($ToolName)
        Add-VersionChange -ToolName $ToolName -Installed $Installed
        return
    }
    Add-VersionChange -ToolName $ToolName -Installed $Installed
    Test-Floor -ToolName $ToolName -Now $script:NOW_VERSION
    if ($ToolName -eq 'herdr') { Invoke-HerdrAfterUpgrade }
}

function Invoke-ToolInstall {
    param([string]$ToolName)
    $tool = Get-Tool $ToolName
    $path = Get-ToolPath $ToolName
    if ($path -and (Test-StrayCopy -ToolName $ToolName -Path $path)) {
        warn "${ToolName}: $(Get-StrayFixup -ToolName $ToolName -Path $path)"
        return
    }
    if ($path) {
        foreach ($text in @(Get-CopiesBehindNote -ToolName $ToolName -First $path)) { warn "${ToolName}: $text" }
        log "${ToolName}: already installed at $(Hide-Home $path), leaving it alone"
        return
    }
    log "${ToolName}: installing from $($tool.Source)"
    if ((& $tool.Install) -ne 0) {
        warn "${ToolName}: its installer failed"
        $script:FAILED.Add($ToolName)
        return
    }
    if ($script:DRY_RUN) { return }
    Update-SessionPath
    $path = Get-ToolPath $ToolName
    if (-not $path) {
        warn "${ToolName}: its installer finished, but no $ToolName is on PATH"
        $script:FAILED.Add($ToolName)
        return
    }
    $now = Get-ToolVersion $path
    $after = if ($now) { $now } else { '-' }
    $script:CHANGED.Add("$ToolName - -> $after")
    Test-Floor -ToolName $ToolName -Now $now
}

function Invoke-Apply {
    log "Selected: $($script:SELECTED -join ' ')"
    if ($script:DRY_RUN) { log "Mode: $script:MODE (dry run)" } else { log "Mode: $script:MODE" }
    log ''
    if (-not (confirm "Change the agent tools of $([Environment]::UserName)?")) { die 'Declined' }
    log ''

    foreach ($tool in $script:SELECTED) {
        if ($script:MODE -eq 'install') { Invoke-ToolInstall $tool } else { Invoke-ToolUpgrade $tool }
    }

    log ''
    if ($script:CHANGED.Count -gt 0) {
        log 'Changed:'
        foreach ($entry in $script:CHANGED) { info $entry }
        info 'A session already running keeps its version until it is restarted'
    } else {
        log 'Nothing changed'
    }

    if ($script:FAILED.Count -gt 0) {
        log ''
        warn "Failed: $($script:FAILED -join ' ')"
        return 3
    }
    return 0
}

function Show-List {
    log 'Managed agent tools:'
    foreach ($tool in $script:TOOLS) { log ('  {0,-10} {1}' -f $tool.Name, $tool.Source) }
}

# --- Entry ---

function Resolve-Selection {
    $names = @($script:TOOLS | ForEach-Object { $_.Name })
    foreach ($candidate in $script:WANT_TOOLS) {
        if ($names -cnotcontains $candidate) { die "Unknown tool `"$candidate`", -List names the managed tools" }
    }
    if ($script:WANT_TOOLS.Count -eq 0) {
        if ($script:MODE -eq 'install' -and -not $script:INSTALL_ALL) {
            die '-Install names the tools it installs, or takes -All, so nothing is installed by default'
        }
        return , $names
    }
    # Sorted into registry order rather than the order they were typed, so a run reads the same however it was asked for.
    return , @($names | Where-Object { $script:WANT_TOOLS -ccontains $_ })
}

# The order the actions were given is not a contract, so more than one is a refusal rather than the last one winning.
function Resolve-Mode {
    $given = @($script:ACTIONS.Keys | Where-Object { $script:ACTIONS[$_] })
    if ($given.Count -gt 1) { die "More than one action given ($($given -join ', ')), name one" }
    $mode = if ($given.Count -eq 0) { 'report' } else { $given[0] }
    if ($script:JSON_OUTPUT -and $mode -ne 'report') {
        die "-Json changes how a report is written, so it applies only to -Report, and the $mode action was given"
    }
    if ($script:INSTALL_ALL -and $mode -ne 'install') {
        die "-All names every tool for -Install, and the $mode action was given"
    }
    if ($script:INSTALL_ALL -and $script:WANT_TOOLS.Count -gt 0) {
        die '-All and a tool name were both given, name one or the other'
    }
    return $mode
}

# Agent tools live in the user's profile, so an elevated run would read an administrator's profile and install into the wrong one.
# Only Windows has the elevation the check reads, and a test host elsewhere has nothing to refuse.
function Test-Elevated {
    if (-not $IsWindows) { return $false }
    $identity = [Security.Principal.WindowsIdentity]::GetCurrent()
    return ([Security.Principal.WindowsPrincipal]$identity).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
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
    $unknown = @($script:WANT_TOOLS | Where-Object { $_ -like '-*' })
    if ($unknown.Count -gt 0) { die "Unknown option `"$($unknown[0])`", -Help lists the options" }
    if ($PSVersionTable.PSVersion.Major -lt 7) {
        die "This script needs PowerShell 7 or later, and this is $($PSVersionTable.PSVersion). Install it with: winget install --id Microsoft.PowerShell --exact --source winget"
    }
    $script:MODE = Resolve-Mode
    $script:SELECTED = Resolve-Selection

    if ($script:MODE -eq 'list') { Show-List; exit 0 }

    if (Test-Elevated) {
        die 'Agent tools live in a user profile, so this runs as that user and not elevated, run it from a normal PowerShell window'
    }
    if (-not $HOME -or -not (Test-Path -LiteralPath $HOME -PathType Container)) {
        die 'HOME is not set to a directory, so there is no user profile to read the tools from'
    }
    Update-SessionPath

    if ($script:MODE -eq 'report') { Show-Report; exit 0 }

    $script:TMP_DIR = Join-Path ([IO.Path]::GetTempPath()) ("install-agents-" + [guid]::NewGuid().ToString('N'))
    $null = New-Item -ItemType Directory -Path $script:TMP_DIR
    try {
        $code = Invoke-Apply
    } finally {
        Remove-Item -LiteralPath $script:TMP_DIR -Recurse -Force -ErrorAction SilentlyContinue
    }
    exit $code
}

Invoke-WithUtf8Console { main }
