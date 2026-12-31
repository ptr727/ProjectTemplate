# Upgrades this host, on native Windows.
# Two things are brought current:
#   - The packages winget manages, which is routine.
#   - The WSL platform itself, which is the Windows peer of a kernel and moves on its own release schedule.
# A third action removes the dead, duplicate and empty entries those installs leave in Path.
# With Developer Mode on, the package upgrade also re-links the portable packages winget put on Path as a folder.
#
# A WSL platform update is refused while Docker Desktop is running.
# The reason is that Docker holds the WSL service open, so the update then fails part way rather than declining.
# Refusing is the point of running this rather than the two commands by hand: each is one line, and the guard between them is not.
#
# There is no action for a Windows feature update, where the Linux peer moves a host to the next release.
# Windows Update owns that upgrade.
# It is not driven the way an apt sources rewrite is.
# An action that pretended otherwise would be the one thing this script must not carry.

[CmdletBinding()]
param(
    [Alias('s')][switch]$Status,
    [Alias('p')][switch]$Packages,
    [Alias('w')][switch]$Wsl,
    [Alias('a')][switch]$All,
    [Alias('c')][switch]$CleanPath,
    [Alias('n')][switch]$DryRun,
    [Alias('y')][switch]$Yes,
    [Alias('h')][switch]$Help
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
# A non-zero exit from winget or wsl is an answer here rather than a failure.
# Setting this keeps a profile that turned it on from turning every read into a terminating error.
$PSNativeCommandUseErrorActionPreference = $false

# The processes that mean Docker Desktop is up, and the reason each is here rather than the obvious alternative, is in Assert-DockerStopped.
$DOCKER_PROCESSES = @('Docker Desktop', 'com.docker.backend', 'com.docker.build')

# How long each of the PowerShell helper's waits for PowerShell 7 windows to close lasts before it gives up.
# A wait that ends the run early leaves the MSI installed, and the MSIX may already sit beside it.
$HELPER_WAIT_SECONDS = 900
$PENDING_HANDOFF = @()
# Ids the upgrade loop upgraded in this run, which the re-link step leaves alone.
$UPGRADED_IDS = @()
$WINGET = 'winget'

# Where a package that winget will not move is actually upgraded from.
# One line per package rather than a rule, because the answer is the application's own and nothing about it can be worked out from winget.
$SELF_UPDATE_NOTE = @{
    'MSYS2.MSYS2' = 'Upgraded from inside msys2 with pacman, not from here.'
}

# Every parameter is read into a variable here rather than from inside a function.
# A script parameter reached only from a nested scope reads as declared and never used.
# That is a finding on each one, and it hides a parameter that genuinely is unused.
$ACTIONS = [ordered]@{
    status   = [bool]$Status
    packages = [bool]$Packages
    wsl      = [bool]$Wsl
    all       = [bool]$All
    cleanpath = [bool]$CleanPath
}
$WANT_HELP = [bool]$Help

$MODE = 'packages'
$DRY_RUN = [bool]$DryRun
$ASSUME_YES = [bool]$Yes
$ELEVATED = $false

# --- Output ---

function log { param([string]$Message = '') Write-Host $Message }
function info { param([string]$Message) Write-Host "  $Message" }
function step { param([string]$Message) Write-Host "`n==> $Message" }
function warn { param([string]$Message) [Console]::Error.WriteLine("WARNING: $Message") }
function die { param([string]$Message) [Console]::Error.WriteLine("ERROR: $Message"); exit 1 }

function usage {
    # The closing marker of a here-string has to sit at column 0, so this block is deliberately unindented.
    Write-Host @'
Usage: upgrade-host.ps1 [options]

Upgrades this host: the packages winget manages, and the WSL platform. A Windows feature update is
Windows Update's to make and has no action here. -CleanPath removes the dead and duplicate Path
entries installs leave behind, and no other action edits Path.

Actions, name one, default -Packages:
  -s, -Status       Report the host, what is upgradable, and the WSL platform
  -p, -Packages     Upgrade each winget package that has an upgrade, one at a time, then
                    re-link portable packages that sit on Path as a folder, except one where
                    another copy of a command in its folder stands in the way
  -w, -Wsl          Update the WSL platform only
  -a, -All          Upgrade the packages, then update the WSL platform
  -c, -CleanPath    Remove dead, duplicate, empty and redundant Path entries, keeping a
                    package folder where another copy of a command is ahead of its shortcut
  -h, -Help         Show this help

Options:
  -n, -DryRun       Print the commands instead of running them
  -y, -Yes          Do not prompt before changing the host

A WSL platform update stops the WSL service, and Docker Desktop holds it open, so this refuses to
start one while Docker is running. Quit Docker from its tray icon first, since pausing it is not
enough. Updating WSL also restarts every distribution, so anything running inside one is stopped.

A portable package with a process running from its install is held back rather than tried, since
winget cannot replace a file in use. A process that an unelevated run cannot read the path of, such
as an elevated one, is not seen. Each holder is named with its process id and its parent, with
the Stop-Process and winget commands to run afterwards. Nothing is stopped for you. A package whose
installed version reads Unknown is listed apart with its own command and not upgraded, because
winget cannot tell an upgrade from a reinstall and a failed reinstall can lose the package. The run
ends with a summary of what was upgraded, held back, left alone and failed, with each failure's code
in hex. Three codes carry a hint, 0x80073D28 (rerun that package elevated), 0x80190193 (the
upstream refused the download, so retry later) and 0x8A150014 (winget cannot target the installed
copy by id, usually because the new version uses a different install technology).

PowerShell cannot be upgraded from inside the pwsh running this script. So Microsoft.PowerShell is
handed to a Windows PowerShell 5.1 helper, started last in a window of its own. Each of its waits
for PowerShell 7 processes to exit lasts up to 15 minutes. Its window names each process it waits
on, with the process that started it, and offers to stop them. From an MSI install the helper first
installs winget's MSIX build beside it. It checks that its pwsh starts and waits for the MSI's
processes to exit. Only then does it remove the MSI by its product code, through msiexec. After the
install it waits up to 60 seconds for the MSIX to register. Where an earlier helper run began the move and the MSI is still there, the next run
finishes it, even with no winget upgrade listed. Where both builds are installed and no such run is
on record, the MSI is left alone, an offer for the MSIX upgrades the MSIX, and the run says how to
remove the MSI. An MSI install that winget holds a pin on is not moved. A failure at any step leaves
the MSI installed. From an MSIX install it upgrades in place once its pwsh processes have exited.
The helper records its outcome in a log under %LOCALAPPDATA%\upgrade-host that the next run reports,
and after a move it lists Windows Terminal and VS Code settings files that still name Program
Files\PowerShell\7, or that it could not read to check, changing nothing. -DryRun prints the plan
and starts no helper.

A portable package that winget installed while Developer Mode was off sits on the user Path as its own
folder, under WinGet\Packages. With Developer Mode on, -Packages reinstalls each such package at the
version it already has, which makes winget create its shortcut in WinGet\Links, and holds back one
with a process running from it. Install-tools.ps1 turns Developer Mode on. With it off, nothing is
re-linked and -Status says so. The reinstall is winget install --force at the installed version, which
replaces the files in place and removes nothing first. A package that a reinstall still leaves on Path
as a folder is recorded, and is not reinstalled again until a new version of it is installed.

A new shortcut can run ahead of another copy of the same command installed elsewhere, and winget may
keep the folder on Path or drop it, depending on its version. So before a reinstall, each .exe in the
package's folders on Path is looked up on the stored Path, machine half first, under every PATHEXT
extension and .ps1. The package is skipped where another copy is ahead of its folder or of
WinGet\Links, whether that copy already runs today or would run after the change, and is listed with
both paths and the winget uninstall command for it. It is skipped, with no such command, where a
re-link would replace a shortcut or a file in WinGet\Links that is not its own. It is skipped too where a folder that
cannot be read sits where it could hold such a copy. A shortcut under another name, and a program
winget would link from a folder of the package that is not on Path, are not looked up.

Some packages report a version winget cannot move, because the application updates itself and the
version it was installed at is the one recorded. Those are listed apart and left alone, and the
report names where each is actually upgraded from.

-CleanPath removes an entry whose directory does not exist, an entry repeating an earlier one, an
empty entry, and a redundant WinGet\Packages entry, where every .exe in the folder has a shortcut in
WinGet\Links. Such an entry is kept where another copy of one of those commands is ahead of its
shortcut, or a folder between the entry and WinGet\Links, in that order, cannot be read, and the run
says which. An entry is also kept while its WinGet\Links directory is not on Path or could not be read. An entry whose folder holds a .dll is kept, since a tool may load it
from there. An entry whose drive or share does not answer is kept, since its state could not be
read. Run unelevated, it cleans the user Path and lists the machine findings, which an elevated run
such as the same command under gsudo removes. Run elevated, it cleans both. Either way it prints
each previous value before writing it, so a cleanup can be undone by hand. -Status lists what it
would remove.

Examples:
  upgrade-host.ps1                 Upgrade the winget packages
  upgrade-host.ps1 -Status         Report, change nothing
  upgrade-host.ps1 -Packages -Yes  Upgrade unattended
  upgrade-host.ps1 -All            Upgrade the packages, then the WSL platform
  upgrade-host.ps1 -Wsl -DryRun    Show what a WSL update would run
  upgrade-host.ps1 -CleanPath -DryRun
                                   Show what a Path cleanup would remove
  gsudo upgrade-host.ps1 -CleanPath
                                   Clean the machine Path too
'@
}

# --- Host ---

function Resolve-Winget {
    if (Get-Command winget -ErrorAction SilentlyContinue) { return 'winget' }
    $alias = Join-Path $env:LOCALAPPDATA 'Microsoft\WindowsApps\winget.exe'
    if (Test-Path -LiteralPath $alias) { return $alias }
    return $null
}

function Test-HostSupported {
    if ($PSVersionTable.PSVersion.Major -lt 7) {
        die "This script needs PowerShell 7 or later, and this is $($PSVersionTable.PSVersion). Install it with: winget install --id Microsoft.PowerShell --exact --source winget"
    }
    $winget = Resolve-Winget
    if (-not $winget) {
        die 'winget not found, and this script upgrades winget packages. Install App Installer from the Microsoft Store, then run this again.'
    }
    if ($winget -ne 'winget') {
        Set-Alias -Name winget -Value $winget -Scope Script
        $script:WINGET = $winget
        info "winget is reached through $winget, since its directory is not on Path. This run calls it there, and a winget command printed for you to type needs that directory on Path."
    }
    $identity = [Security.Principal.WindowsIdentity]::GetCurrent()
    $script:ELEVATED = ([Security.Principal.WindowsPrincipal]$identity).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
}

function Get-HostDescription {
    $caption = (Get-CimInstance Win32_OperatingSystem).Caption
    $wingetVersion = (& winget --version 2>&1 | Out-String).Trim()
    return "$caption $([Environment]::OSVersion.Version), pwsh $($PSVersionTable.PSVersion), winget $wingetVersion"
}

# --- Execution ---

# Run a command, or print it under -DryRun.
# A read used to decide what to do runs either way, and only a command that changes the host goes through here.
function run {
    param([Parameter(Mandatory)][string]$Command, [Parameter(ValueFromRemainingArguments)][string[]]$Arguments)
    if ($script:DRY_RUN) {
        Write-Host "  [dry run] $Command $($Arguments -join ' ')"
        return 0
    }
    # The command's own output goes to the console rather than down the pipeline.
    # A native command writes to this function's output stream.
    # So without this the caller receives every line the command printed with the exit code appended.
    # A check against 0 then compares against the first line of output.
    & $Command @Arguments | Out-Host
    return $LASTEXITCODE
}

# Whether a person is at the console to answer a prompt, the same check install-tools.ps1 makes.
# Both are checked because a scheduled task reports one and not the other, and either alone misses a case.
function Test-CanPrompt {
    return ([Environment]::UserInteractive -and -not [Console]::IsInputRedirected)
}

function confirm {
    param([Parameter(Mandatory)][string]$Question)
    if ($script:ASSUME_YES -or $script:DRY_RUN) { return $true }
    if (-not (Test-CanPrompt)) {
        die 'Not a terminal and -Yes was not given, refusing to change the host unattended'
    }
    return ((Read-Host "$Question [y/N]") -match '^(y|yes)$')
}

# --- winget ---

# What winget would upgrade, split into the packages it will move and the ones it will not.
# The ones it will not are of three kinds.
# They are the self-updating packages that require explicit targeting, the packages whose installed version reads Unknown, and the packages whose id winget shortened.
# A shortened id is any id ending in characters outside printable ASCII, since a console code page can turn the ellipsis into several characters.
# The groups are counted here rather than read off winget's own closing count.
# That count sums them and so reports a number that matches no list.
# --include-unknown stays, because without it the Unknown rows would not be listed at all.
# Each row is parsed by header offset, since a package name carries spaces and splitting on them moves the version into the name.
function Get-Upgradable {
    $result = @{ Ready = @(); Unknown = @(); Explicit = @(); Truncated = @() }
    $text = (& winget upgrade --include-unknown --disable-interactivity 2>&1 | Out-String -Width 500)
    if ($LASTEXITCODE -ne 0) { return $result }

    $marker = 'require explicit targeting for upgrade'
    $index = $text.IndexOf($marker)
    $ready = if ($index -ge 0) { $text.Substring(0, $index) } else { $text }
    $explicit = if ($index -ge 0) { $text.Substring($index) } else { '' }

    $allRows = Read-UpgradeTable -Text $ready
    $allExplicitRows = Read-UpgradeTable -Text $explicit
    $result.Truncated = @($allRows + $allExplicitRows | Where-Object { $_.Id -cmatch '[^\x21-\x7E]+$' } | Sort-Object { $_.Id })
    $rows = @($allRows | Where-Object { $_.Id -cnotmatch '[^\x21-\x7E]+$' })
    # An id listed twice, as a package installed in two scopes is, is one package here, and a ready row outranks an unknown one.
    $result.Ready = @($rows | Where-Object { $_.Version -ne 'Unknown' } | Sort-Object { $_.Id } -Unique)
    $readyIds = @($result.Ready | ForEach-Object { $_.Id })
    $explicitRows = @($allExplicitRows | Where-Object { $_.Id -cnotmatch '[^\x21-\x7E]+$' })
    $result.Explicit = @($explicitRows | Where-Object { $readyIds -notcontains $_.Id } | Sort-Object { $_.Id } -Unique)
    $explicitIds = @($result.Explicit | ForEach-Object { $_.Id })
    $result.Unknown = @($rows | Where-Object { $_.Version -eq 'Unknown' -and $readyIds -notcontains $_.Id -and $explicitIds -notcontains $_.Id } | Sort-Object { $_.Id } -Unique)
    return $result
}

function Read-UpgradeTable {
    param([string]$Text)
    $rows = @()
    if (-not $Text) { return , $rows }
    $lines = $Text -split "`r?`n"
    $header = $lines | Where-Object { $_ -match '^Name\s+Id\s+Version\s+Available' } | Select-Object -First 1
    if (-not $header) { return , $rows }
    $idColumn = $header.IndexOf('Id')
    $versionColumn = $header.IndexOf('Version')
    $availableColumn = $header.IndexOf('Available')
    foreach ($line in $lines) {
        if ($line.Length -le $availableColumn) { continue }
        if ($line -match '^Name\s+Id\s+Version') { continue }
        if ($line -match '^-+$') { continue }
        $id = ($line.Substring($idColumn, $versionColumn - $idColumn)).Trim()
        # A row whose id column is blank is wrapped output or a progress line rather than a package.
        if (-not $id -or $id -notmatch '^\S+$') { continue }
        $rows += @{
            Id        = $id
            Version   = ($line.Substring($versionColumn, $availableColumn - $versionColumn)).Trim()
            Available = (($line.Substring($availableColumn) -split '\s+')[0]).Trim()
            Source    = ($line.Substring($availableColumn) -replace '^\s*\S+\s*', '').Trim()
        }
    }
    return , $rows
}

# The running processes that have an executable path, read in one place so a test can stand in for the host.
# An unelevated run cannot read the path of an elevated process, and no other call can, so such a holder is not seen.
function Get-RunningProcess {
    return , @(Get-Process -ErrorAction SilentlyContinue | Where-Object { $_.Path })
}

# The name of the process that started this one, or unknown where it has exited.
# A parent that started after its child is a process id reused since, so it is not the parent.
# Both start times come from the process table, since the process object hides some from an unelevated run.
function Get-ParentProcessName {
    param([Parameter(Mandatory)][int]$ProcessId)
    $child = Get-CimInstance Win32_Process -Filter "ProcessId = $ProcessId" -ErrorAction SilentlyContinue
    if (-not $child) { return 'unknown' }
    $parent = Get-CimInstance Win32_Process -Filter "ProcessId = $($child.ParentProcessId)" -ErrorAction SilentlyContinue
    if (-not $parent -or $parent.CreationDate -gt $child.CreationDate) { return 'unknown' }
    return [IO.Path]::GetFileNameWithoutExtension($parent.Name)
}

# The running processes whose executable sits inside one portable package's install, which is what stops winget replacing it.
# Only winget's default portable roots are read, and a root moved by a winget setting is not.
# A portable package is unzipped into a directory of its own, which is why a process under it holds the package.
# An installer-based package handles files in use itself, so a process under its install holds back nothing here.
# The id is matched with the underscore that begins the source suffix.
# So a package whose id begins with another's is not mistaken for it.
function Get-PortableHolder {
    param([Parameter(Mandatory)][string]$Id)
    $prefixes = @(foreach ($location in (Get-PackageLocation)) { "$($location.Packages)\${Id}_" })
    $holders = @()
    $running = Get-RunningProcess
    foreach ($process in $running) {
        $path = [string]$process.Path
        # A portable command started through its shim in a Links directory reports the shim as its path.
# So the shim is followed to the executable it names.
        if ($path -match '\\WinGet\\Links\\') {
            $item = Get-Item -LiteralPath $path -ErrorAction SilentlyContinue
            $target = if ($item) { Get-LinkItemTarget -Item $item }
            if ($target) { $path = $target }
        }
        foreach ($prefix in $prefixes) {
            if ($path.StartsWith($prefix, [StringComparison]::OrdinalIgnoreCase)) {
                $holders += [pscustomobject]@{ Name = $process.ProcessName; Id = $process.Id; Parent = Get-ParentProcessName -ProcessId $process.Id }
                break
            }
        }
    }
    return , @($holders)
}

# The hex form of a winget code, which is the form winget documents its codes under, since the signed decimal matches nothing a search finds.
function Format-ExitCode {
    param([Parameter(Mandatory)][int]$Code)
    return '0x{0:X8}' -f $Code
}

# The --source argument for a command printed to be pasted, quoted when a source name holds a space.
function Get-SourceSuffix {
    param([string]$Source)
    if (-not $Source) { return '' }
    if ($Source -match '\s') { return " --source '$Source'" }
    return " --source $Source"
}

# What a failure's code says to do, for the three codes whose cause and remedy are known.
# Every other code gets no explanation, because a guessed one sends the reader after the wrong thing.
function Get-UpgradeHint {
    param([Parameter(Mandatory)][string]$Id, [Parameter(Mandatory)][int]$Code, [string]$Source)
    switch (Format-ExitCode -Code $Code) {
        '0x80073D28' { return "rerun it elevated: gsudo winget upgrade --id $Id --exact$(Get-SourceSuffix -Source $Source)" }
        '0x80190193' { return 'the upstream refused the download, so retry later' }
        '0x8A150014' { return "winget cannot target the installed copy by id, usually because the new version uses a different install technology, so check: winget show --id $Id" }
    }
    return $null
}

# --- WSL ---

# Every wsl.exe call goes through here, because wsl.exe emits UTF-16 by default and its output then reads as NUL separated characters.
# WSL_UTF8 changes what wsl.exe emits.
# Setting the console encoding to UTF-16 instead would only change how this process decodes it, and would corrupt in-distribution output that is already UTF-8.
# A host whose WSL predates WSL_UTF8 still answers in UTF-16, so a result carrying a NUL is stripped rather than reported as unreadable.
function Invoke-Wsl {
    param([Parameter(ValueFromRemainingArguments)][string[]]$Arguments)
    $previous = $env:WSL_UTF8
    try {
        $env:WSL_UTF8 = '1'
        $text = (& wsl.exe @Arguments 2>&1 | Out-String -Width 500)
        if ($text.Contains([char]0)) { $text = $text -replace "`0", '' }
        return $text
    } finally {
        if ($null -eq $previous) { Remove-Item Env:\WSL_UTF8 -ErrorAction SilentlyContinue }
        else { $env:WSL_UTF8 = $previous }
    }
}

function Get-WslVersion {
    if (-not (Get-Command wsl.exe -ErrorAction SilentlyContinue)) { return $null }
    $text = Invoke-Wsl '--version'
    if ($LASTEXITCODE -ne 0) { return $null }
    $parts = @()
    foreach ($label in 'WSL version', 'Kernel version', 'WSLg version') {
        if ($text -match "(?m)^$label`:\s*(\S+)\s*$") { $parts += "$label $($Matches[1])" }
    }
    if ($parts.Count -eq 0) { return $null }
    return ($parts -join ', ')
}

# --- Docker ---

# Whether Docker Desktop is running, which is what blocks a WSL platform update.
# The service is not the probe.
# The com.docker.service entry reads Stopped on a host with Docker Desktop plainly running, since it is the elevated helper rather than the engine.
# Neither wslservice nor vmmemWSL is the probe either, since both run for any distribution and would report Docker on a host that has none.
function Get-DockerProcess {
    return , @(Get-Process -Name $script:DOCKER_PROCESSES -ErrorAction SilentlyContinue)
}

# A WSL platform update stops and restarts the WSL service, and Docker Desktop holds it open, so the update fails part way rather than declining.
# The guard runs under -DryRun too, because of the following.
#   - It is a read that decides what to do rather than a change to the host.
#   - A dry run that printed the command would say the update was available when it is not.
function Assert-DockerStopped {
    $running = Get-DockerProcess
    if ($running.Count -eq 0) { return }
    info "Running: $((($running | ForEach-Object { $_.Name }) | Sort-Object -Unique) -join ', ')"
    die 'Docker Desktop is running, and a WSL platform update fails part way while it holds the WSL service open. Quit Docker Desktop from its tray icon and wait for it to report that it has stopped, then run this again. Pausing it is not enough.'
}

# --- Actions ---

# The expanded length of the machine and user Path together, which is the length Explorer's rebuild of its environment measures.
# Reading each scope from the registry rather than $env:Path matters, because this process may have inherited a Path that was already rebuilt.
function Get-HostPathLength {
    $machine = [Environment]::GetEnvironmentVariable('Path', 'Machine')
    $user = [Environment]::GetEnvironmentVariable('Path', 'User')
    return "$machine;$user".Length
}

# The warning for a Path this long, or nothing below the margin.
# Past about 4095 characters Explorer drops the user half of Path and reports no error.
# So the warning has to come from the install that grows it, because nothing else on the host says so.
function Get-PathLengthWarning {
    param([int]$Length)
    $margin = 3700
    if ($Length -le $margin) { return $null }
    return "the machine and user Path together expand to $Length characters, above the warning margin of $margin. Past about 4095, Explorer silently drops the user half of Path from everything it launches, so an editor stops finding per-user tools while a new terminal tab still finds them. Remove entries, since shortening one with a variable leaves its expanded length the same, then sign out and back in."
}

function Write-PathLengthWarning {
    $warning = Get-PathLengthWarning -Length (Get-HostPathLength)
    if ($warning) { warn $warning }
}

# --- Path cleanup ---

# Each half of Path is read and written as the registry stores it rather than through [Environment]::GetEnvironmentVariable.
# That call expands the value, and writing an expanded value back freezes %USERPROFILE% and its like into literal paths.
function Open-PathKey {
    param([Parameter(Mandatory)][ValidateSet('Machine', 'User')][string]$Scope, [bool]$Writable = $false)
    if ($Scope -eq 'Machine') {
        return [Microsoft.Win32.Registry]::LocalMachine.OpenSubKey('SYSTEM\CurrentControlSet\Control\Session Manager\Environment', $Writable)
    }
    return [Microsoft.Win32.Registry]::CurrentUser.OpenSubKey('Environment', $Writable)
}

# One half of Path as stored, its variables unexpanded, with the value's registry kind so a write can keep it.
# A half with no Path value reads as empty, which a cleanup leaves alone.
function Read-PathScope {
    param([Parameter(Mandatory)][ValidateSet('Machine', 'User')][string]$Scope)
    $none = @{ Raw = ''; Kind = $null }
    $key = Open-PathKey -Scope $Scope
    if ($null -eq $key) { return $none }
    try {
        if ($key.GetValueNames() -notcontains 'Path') { return $none }
        return @{
            Raw  = [string]$key.GetValue('Path', '', [Microsoft.Win32.RegistryValueOptions]::DoNotExpandEnvironmentNames)
            Kind = $key.GetValueKind('Path')
        }
    } finally {
        $key.Dispose()
    }
}

function Write-PathScope {
    param(
        [Parameter(Mandatory)][ValidateSet('Machine', 'User')][string]$Scope,
        [Parameter(Mandatory)][AllowEmptyString()][string]$Value,
        [Parameter(Mandatory)][Microsoft.Win32.RegistryValueKind]$Kind
    )
    $key = Open-PathKey -Scope $Scope -Writable $true
    if ($null -eq $key) { throw "the $($Scope.ToLower()) Path key could not be opened for writing" }
    try { $key.SetValue('Path', $Value, $Kind) } finally { $key.Dispose() }
}

# Tells running programs the environment changed, so a process started after the cleanup sees it without a sign-out.
# This is the broadcast the System Properties dialog sends after an edit.
function Send-EnvironmentChange {
    if (-not ('UpgradeHost.NativeMethods' -as [type])) {
        # The closing marker of a here-string has to sit at column 0, so this block is deliberately unindented.
        Add-Type -Namespace UpgradeHost -Name NativeMethods -MemberDefinition @'
[DllImport("user32.dll", SetLastError = true, CharSet = CharSet.Unicode)]
public static extern IntPtr SendMessageTimeout(IntPtr hWnd, uint Msg, UIntPtr wParam, string lParam, uint fuFlags, uint uTimeout, out UIntPtr lpdwResult);
'@
    }
    $HWND_BROADCAST = [IntPtr]0xffff
    $WM_SETTINGCHANGE = 0x1A
    $SMTO_ABORTIFHUNG = 2
    $answer = [UIntPtr]::Zero
    $sent = [UpgradeHost.NativeMethods]::SendMessageTimeout($HWND_BROADCAST, $WM_SETTINGCHANGE, [UIntPtr]::Zero, 'Environment', $SMTO_ABORTIFHUNG, 5000, [ref]$answer)
    return ($sent -ne [IntPtr]::Zero)
}

# The directory an entry names, expanded and without the quotes cmd accepts around one holding a space.
# Both matter, because Test-Path on the quoted or unexpanded text reads a working entry as missing.
function Get-PathEntryTarget {
    param([Parameter(Mandatory)][string]$Entry)
    $text = $Entry.Trim()
    if ($text.Length -ge 2 -and $text.StartsWith('"') -and $text.EndsWith('"')) { $text = $text.Substring(1, $text.Length - 2) }
    return [Environment]::ExpandEnvironmentVariables($text)
}

# Returns the key that duplicate detection compares, which is the target without a trailing \ or \., since those name the same directory.
# A drive root keeps its \, since C: alone names the current directory on that drive rather than its root.
function Get-PathEntryKey {
    param([Parameter(Mandatory)][string]$Target)
    $key = $Target -replace '(\\\.?)+$', ''
    if ($key -match '^[A-Za-z]:$' -and $Target.Length -gt 2) { $key += '\' }
    return $key
}

# The folder an entry names, as a full path with no trailing separator or dot segment.
# It is what an entry is compared with a package folder by.
# Variables are expanded by the caller.
# GetFullPath resolves dot segments where this host reads a drive letter as one.
# An entry it cannot resolve keeps its own text.
# The removal never uses this, since it removes the entry exactly as written.
function Get-NormalizedFolder {
    param([Parameter(Mandatory)][string]$Target)
    $text = $Target
    if ([IO.Path]::DirectorySeparatorChar -eq [char]'\') {
        try { $text = [IO.Path]::GetFullPath($Target) } catch { $text = $Target }
    }
    return (Get-PathEntryKey -Target $text).TrimEnd('\')
}

# Whether a directory is there, missing, a file instead, or could not be read.
# Only a not-found answer is missing.
# Anything else, such as a drive that is not ready or a share that refuses, is unreadable.
# A state that could not be read is never reported as an absence.
function Get-DirectoryState {
    param([Parameter(Mandatory)][string]$Path)
    try {
        $attributes = [IO.File]::GetAttributes($Path)
        if ($attributes.HasFlag([IO.FileAttributes]::Directory)) { return 'present' }
        return 'file'
    } catch [IO.FileNotFoundException], [IO.DirectoryNotFoundException] {
        return 'missing'
    } catch {
        return 'unreadable'
    }
}

# Whether an entry is present, dead, or one this cleanup does not judge.
# An entry is dead only when its drive or share root answers and the directory does not.
# A root that does not answer is an unmounted drive or an offline share, and the entry may well come back with it.
# The root is matched by shape rather than with [IO.Path].
# Off Windows that reads a drive letter as relative, and so would misjudge every entry under a test there.
function Get-PathEntryState {
    param([Parameter(Mandatory)][string]$Target)
    # The check looks for a whole %NAME% token rather than any %, since a directory name may hold a literal one.
    if ($Target -match '%[^%\\]+%') { return 'unexpanded' }
    $root = if ($Target -match '^[A-Za-z]:\\') { $Target.Substring(0, 3) }
    elseif ($Target -match '^\\\\[^\\]+\\[^\\]+') { $Matches[0] }
    else { $null }
    if (-not $root) { return 'relative' }
    if ((Get-DirectoryState -Path $root) -ne 'present') { return 'root' }
    switch (Get-DirectoryState -Path $Target) {
        'present' { return 'present' }
        'missing' { return 'dead' }
        'file' { return 'file' }
        default { return 'unreadable' }
    }
}

# A variable's value as the registry stores it, expanded, or nothing where neither scope stores it.
# The user scope is read first, since it overrides the machine one.
function Read-StoredVariable {
    param([Parameter(Mandatory)][string]$Name)
    foreach ($scope in 'User', 'Machine') {
        $key = Open-PathKey -Scope $scope
        if ($null -eq $key) { continue }
        try {
            $value = $key.GetValue($Name, $null, [Microsoft.Win32.RegistryValueOptions]::DoNotExpandEnvironmentNames)
        } finally {
            $key.Dispose()
        }
        if ($null -ne $value) { return [Environment]::ExpandEnvironmentVariables([string]$value) }
    }
    return $null
}

# Whether a variable an entry names now stores a value other than the one this process inherited.
# An install that repoints a variable, such as a JDK upgrade moving JAVA_HOME, leaves a running terminal on the old value.
# Judging the entry by that value would read a live entry as dead.
function Test-StaleVariable {
    param([Parameter(Mandatory)][string]$Entry)
    foreach ($match in [regex]::Matches($Entry, '%([^%;]+)%')) {
        $name = $match.Groups[1].Value
        $stored = Read-StoredVariable -Name $name
        if ($null -ne $stored -and $stored -ne [Environment]::GetEnvironmentVariable($name)) { return $true }
    }
    return $false
}

# Why an entry that was judged redundant is removed.
$PATH_REDUNDANT_REASON = 'every program in it has a shortcut in WinGet\Links, so the folder no longer needs to be on Path'

# Why an entry that was not judged is kept, by its state.
$PATH_KEPT_REASON = @{
    stale      = 'a variable in it changed after this terminal started, so it was not judged. Run this again from a new terminal'
    unexpanded = 'a variable in it does not expand here, so it was not judged'
    relative   = 'it is not a full path, so it was not judged'
    root       = 'its drive or share did not answer, so it was not judged'
    unreadable = 'its directory could not be read, so it was not judged'
}

# Where winget keeps portable packages, and the Links directory that holds their shortcuts, for each scope.
# Only winget's default roots are read, and a root moved by a winget setting is not.
function Get-PackageLocation {
    $locations = @()
    $local = [Environment]::GetEnvironmentVariable('LOCALAPPDATA')
    if ($local) { $locations += @{ Packages = "$local\Microsoft\WinGet\Packages"; Links = "$local\Microsoft\WinGet\Links"; Scope = 'user' } }
    foreach ($name in 'ProgramFiles', 'ProgramFiles(x86)') {
        $root = [Environment]::GetEnvironmentVariable($name)
        if ($root) { $locations += @{ Packages = "$root\WinGet\Packages"; Links = "$root\WinGet\Links"; Scope = 'machine' } }
    }
    return , $locations
}

# The names of the files directly inside a directory, or nothing where it could not be read.
# A function of its own so a test can stand in for the host.
function Get-FolderFile {
    param([Parameter(Mandatory)][string]$Path)
    try {
        return , @([IO.Directory]::GetFiles($Path) | ForEach-Object { [IO.Path]::GetFileName($_) })
    } catch {
        return $null
    }
}

# A variable as one target holds it: this process, or the stored user or machine scope.
# A function of its own so a test can stand in for the host.
function Get-TargetVariable {
    param([Parameter(Mandatory)][string]$Name, [Parameter(Mandatory)][ValidateSet('Process', 'User', 'Machine')][string]$Target)
    return [Environment]::GetEnvironmentVariable($Name, $Target)
}

# Whether a file in a package folder is one that keeps its folder on Path.
# That is a DLL, a PowerShell script, or any command the host's own PATHEXT names other than an .exe.
# PATHEXT is read rather than listed, since a host adds its own, such as a Python install adding .py.
function Test-KeepFile {
    param([Parameter(Mandatory)][string]$Name)
    $extensions = @('.dll', '.ps1', '.com', '.bat', '.cmd', '.vbs', '.vbe', '.js', '.jse', '.wsf', '.wsh', '.msc', '.cpl')
    foreach ($target in @('Process', 'User', 'Machine')) {
        $extensions += @(((Get-TargetVariable -Name 'PATHEXT' -Target $target) -split ';') | Where-Object { $_ })
    }
    return (@($extensions | Where-Object { $_ -ine '.exe' -and $_ -ieq [IO.Path]::GetExtension($Name) }).Count -gt 0)
}

# The extensions a command search tries for a name, in order.
# PowerShell takes a .ps1 ahead of PATHEXT.
# The stored PATHEXT is what a new shell reads, and the user scope's replaces the machine one.
function Get-CommandExtension {
    $stored = $null
    foreach ($target in 'User', 'Machine', 'Process') {
        $stored = Get-TargetVariable -Name 'PATHEXT' -Target $target
        if ($stored) { break }
    }
    if (-not $stored) { $stored = '.COM;.EXE;.BAT;.CMD' }
    return , @(@('.ps1') + @($stored -split ';' | Where-Object { $_ }) + '.exe')
}

# The package id in the name of a folder winget made, <id>_<source>_<suffix>, or nothing where it is not named that way.
function Get-PackageFolderId {
    param([Parameter(Mandatory)][string]$Name)
    if ($Name -cmatch '^(?<id>.+)_Microsoft\.Winget\.Source_[0-9a-z]+$') { return $Matches['id'] }
    return $null
}

# Finds what stands in the way of adding a package's WinGet\Links shortcuts, or of dropping its folder from Path.
# Returns nothing, or the other copy, or a shortcut in Links that is not the package's, or the Problem that leaves this unknown.
# Each command has three places in the searched entries, in their order.
#   - The first of the package's own folders on Path that holds it.
#   - The Links directory, which winget appends at the end where it is not on Path.
#   - The first other copy.
# A re-link fills the Links place, and winget may keep the folder entry or drop it, depending on its version.
# So a re-link is held back by another copy ahead of either place, one ahead of both included, since that one already runs today.
# A cleanup drops the folder entry, so only a copy ahead of the Links shortcut counts.
# A folder that could not be read counts only between those two places, since anywhere else it cannot change the answer.
# A cleanup counts it only where the folder comes first, since a shortcut already ahead of it wins.
function Find-OtherCopy {
    param([string[]]$Program, [string[]]$SearchEntry, [Parameter(Mandatory)][string]$Root, [Parameter(Mandatory)][string]$Links, [switch]$Cleanup, [string[]]$Listed = @())
    # A command may be named keys or count, so these tables are read only by index and method, never by property.
    $own = @{}
    foreach ($path in $Program) {
        $name = $path.Split('\')[-1] -replace '\.exe$', ''
        if (-not $own.ContainsKey($name)) { $own[$name] = $path }
    }
    # Program is what is judged, and Listed the rest of the package, which is only reported as having no other copy.
    $judged = @($own.get_Keys() | Sort-Object)
    foreach ($path in $Listed) {
        $name = $path.Split('\')[-1] -replace '\.exe$', ''
        if (-not $own.ContainsKey($name)) { $own[$name] = $path }
    }
    $names = @($own.get_Keys() | Sort-Object)
    $extensions = Get-CommandExtension
    $linksFolder = Get-NormalizedFolder -Target $Links
    $inventory = Get-LinkEntryList -Links $linksFolder
    $shortcuts = @($inventory | Where-Object { $_ })
    # A shortcut leading anywhere into the package is the package's own, a broken one included.
    $mine = @($shortcuts | Where-Object { $_.Target.StartsWith("$Root\", [StringComparison]::OrdinalIgnoreCase) } | ForEach-Object { $_.Name })
    # A re-link replaces whatever holds a program's own name in Links, so anything else there stops it wherever Links sits.
    $held = Get-FolderFile -Path $linksFolder
    foreach ($name in $judged) {
        if ("$name.exe" -iin $mine) { continue }
        $shortcut = @($shortcuts | Where-Object { $_.Name -ieq "$name.exe" }) | Select-Object -First 1
        if ($shortcut -or "$name.exe" -iin @($held | ForEach-Object { $_ })) {
            return @{ Problem = $null; Name = $name; Shortcut = "$linksFolder\$name.exe"; Target = $(if ($shortcut) { $shortcut.Target }) }
        }
    }
    $linksAt = [int]::MaxValue
    $packageAt = @{}
    $copyAt = @{}
    $copy = @{}
    $unread = @()
    $at = -1
    foreach ($entry in $SearchEntry) {
        $at++
        if (-not $entry.Trim()) { continue }
        $target = Get-PathEntryTarget -Entry $entry
        # An entry of nothing but quotes names no folder.
        if (-not $target.Trim()) { continue }
        $folder = Get-NormalizedFolder -Target $target
        $inPackage = "$folder\".StartsWith("$Root\", [StringComparison]::OrdinalIgnoreCase)
        if (-not $inPackage -and (Test-StaleVariable -Entry $entry)) {
            $unread += @{ At = $at; Text = "a variable in the Path entry $entry changed after this terminal started, so run this again from a new terminal" }
            continue
        }
        if ($folder -ieq $linksFolder -and $at -lt $linksAt) { $linksAt = $at }
        $state = Get-PathEntryState -Target $target
        if ($state -in 'dead', 'file', 'relative', 'unexpanded') { continue }
        $files = if ($state -eq 'present') { Get-FolderFile -Path $(if ($folder.EndsWith(':')) { "$folder\" } else { $folder }) }
        if ($null -eq $files) {
            $unread += @{ At = $at; Text = "the Path folder $target could not be read. Make it readable, or remove that Path entry if it is stale, and run this again" }
            continue
        }
        $present = @{}
        foreach ($file in $files) { $present[$file] = $file }
        foreach ($name in $names) {
            $found = $null
            foreach ($extension in $extensions) {
                if ($present.ContainsKey("$name$extension")) { $found = $present["$name$extension"]; break }
            }
            if (-not $found) { continue }
            if ($inPackage) {
                if (-not $packageAt.ContainsKey($name)) { $packageAt[$name] = $at }
                continue
            }
            if ($folder -ieq $linksFolder -and $found -iin $mine) { continue }
            if (-not $copyAt.ContainsKey($name)) { $copyAt[$name] = $at; $copy[$name] = "$folder\$found" }
        }
    }
    $places = @{}
    foreach ($name in $names) {
        $package = if ($packageAt.ContainsKey($name)) { $packageAt[$name] } else { [int]::MaxValue }
        $places[$name] = @{
            Package = $package
            From    = [Math]::Min($package, $linksAt)
            To      = if ($Cleanup) { $linksAt } else { [Math]::Max($package, $linksAt) }
        }
    }
    foreach ($name in $judged) {
        # A copy in the Links directory itself is one the shortcut does not run ahead of.
        if ($copyAt.ContainsKey($name) -and $copyAt[$name] -le $places[$name].To) {
            $only = @($names | Where-Object { -not $copyAt.ContainsKey($_) })
            return @{ Problem = $null; Shortcut = $null; Name = $name; Other = $copy[$name]; Own = $own[$name]; RunsToday = ($copyAt[$name] -lt $places[$name].Package); Only = $only }
        }
    }
    foreach ($name in $judged) {
        foreach ($doubt in $unread) {
            if ($doubt.At -gt $places[$name].From -and $doubt.At -lt $places[$name].To) { return @{ Problem = $doubt.Text } }
        }
    }
    return $null
}

# What to say about removing the winget copy of a package that another copy stands in the way of.
function Get-CopyAdvice {
    param([Parameter(Mandatory)]$Copy, [string]$Searched = 'Path')
    "To remove the winget copy: winget uninstall --id $($Copy.Id) --exact"
    'That removes the whole package, so first check that the other copy works'
    if (@($Copy.Only).Count -gt 0) { "No other copy was found on $Searched for: $($Copy.Only -join ', ')" }
}

# Whether a directory under winget's package root has every one of its programs linked, so its Path entry has nothing left to do.
# A directory with no program in it proves nothing and is not judged redundant.
# A directory holding a .dll or a command that is not an .exe is kept, since the default PATHEXT and PowerShell scripts are commands too.
# A tool that loads DLLs from its own folder may still need it on Path.
# A directory that could not be read is kept, since a state that could not be read is never reported as an absence.
# The paired Links directory has to be on Path too, since otherwise the folder is the only route to its commands.
# A machine entry is judged only against the machine Links directory, since other accounts read the machine Path and never see a user's links.
# Each program needs a link of its own file name that leads to it.
# Otherwise a script naming the program by that name finds nothing to run.
# A folder is also kept where another copy of one of those commands runs today or would run once it left Path.
# Shadow then says which.
function Test-LinkedPackageEntry {
    param([Parameter(Mandatory)][string]$Target, [string[]]$PathTarget = @(), [string]$Scope = 'User', [string[]]$SearchEntry = @(), [ref]$Shadow)
    $folder = Get-NormalizedFolder -Target $Target
    foreach ($location in (Get-PackageLocation)) {
        if (-not $folder.StartsWith("$($location.Packages)\", [StringComparison]::OrdinalIgnoreCase)) { continue }
        if ($Scope -eq 'Machine' -and $location.Scope -ne 'machine') { continue }
        $files = Get-FolderFile -Path $folder
        if ($null -eq $files) { return $false }
        # A command winget does not link, such as a script, would stop resolving once the folder left Path.
        if (@($files | Where-Object { Test-KeepFile -Name $_ }).Count -gt 0) { return $false }
        $programs = @($files | Where-Object { $_ -like '*.exe' })
        if ($programs.Count -eq 0) { return $false }
        $linksKey = Get-PathEntryKey -Target $location.Links
        if (@($PathTarget | Where-Object { (Get-PathEntryKey -Target $_) -ieq $linksKey }).Count -eq 0) { return $false }
        $links = Get-LinkEntryList -Links $location.Links
        if ($null -eq $links) { return $false }
        foreach ($program in $programs) {
            if (@($links | Where-Object { $_.Name -ieq $program -and $_.Target -ieq "$folder\$program" }).Count -eq 0) { return $false }
        }
        $package = $folder.Substring($location.Packages.Length + 1).Split('\')[0]
        $root = "$($location.Packages)\$package"
        $listed = @(foreach ($entry in $SearchEntry) {
                $target = if ($entry.Trim()) { Get-PathEntryTarget -Entry $entry }
                if (-not "$target".Trim()) { continue }
                $each = Get-NormalizedFolder -Target $target
                if (-not "$each\".StartsWith("$root\", [StringComparison]::OrdinalIgnoreCase)) { continue }
                $held = Get-FolderFile -Path $each
                $held | Where-Object { $_ -like '*.exe' } | ForEach-Object { "$each\$_" }
            })
        $copy = Find-OtherCopy -Program @($programs | ForEach-Object { "$folder\$_" }) -SearchEntry $SearchEntry -Root $root -Links $location.Links -Cleanup -Listed $listed
        if ($copy) {
            $copy.Id = Get-PackageFolderId -Name $package
            if ($Shadow) { $Shadow.Value = $copy }
            return $false
        }
        return $true
    }
    return $false
}

# What a cleanup would remove from each half, and what it keeps without judging.
# Machine entries come first because that is the order of the effective Path.
# So of two equal entries the machine one is kept, and a user entry repeating a machine one is removed from the user half.
# Entries compare after expansion, case folding, and trimming a trailing \ or \., which name the same directory.
# Every kept entry keeps its stored text, unexpanded, and its place.
function Get-PathCleanup {
    param([AllowEmptyString()][string]$Machine, [AllowEmptyString()][string]$User)
    $seen = [Collections.Generic.HashSet[string]]::new([StringComparer]::OrdinalIgnoreCase)
    # Every entry of both halves as a directory, read once, for the check that a Links directory is itself on Path.
    # An entry whose variable changed since this terminal started is left out.
    # Its old expansion could name a Links directory that the stored value no longer does.
    # A machine entry is judged against the machine half alone, since other accounts never read the user half.
    $halfTargets = @{}
    foreach ($name in 'Machine', 'User') {
        $half = if ($name -eq 'Machine') { $Machine } else { $User }
        $halfTargets[$name] = @(if ($half) { foreach ($each in ($half -split ';')) { if ($each.Trim() -notin '', '""' -and -not (Test-StaleVariable -Entry $each)) { Get-PathEntryTarget -Entry $each } } })
    }
    $pathTargets = @($halfTargets.Machine) + @($halfTargets.User)
    $plan = [ordered]@{}
    foreach ($scope in 'Machine', 'User') {
        $raw = if ($scope -eq 'Machine') { $Machine } else { $User }
        $kept = [Collections.Generic.List[string]]::new()
        $removed = [Collections.Generic.List[object]]::new()
        $unjudged = [Collections.Generic.List[object]]::new()
        $entries = if ($raw) { $raw -split ';' } else { @() }
        foreach ($entry in $entries) {
            if ($entry.Trim() -in '', '""') {
                $removed.Add(@{ Entry = $entry; Reason = $(if ($entry.Trim()) { 'holds nothing but quotes' } else { 'from a doubled or trailing ;' }) })
                continue
            }
            # Kept out of the duplicate keys too, since its stale expansion could match an entry it does not name.
            if (Test-StaleVariable -Entry $entry) {
                $kept.Add($entry)
                $unjudged.Add(@{ Entry = $entry; Reason = $script:PATH_KEPT_REASON.stale })
                continue
            }
            $target = Get-PathEntryTarget -Entry $entry
            if (-not $seen.Add((Get-PathEntryKey -Target $target))) {
                $removed.Add(@{ Entry = $entry; Reason = 'repeats an earlier entry' })
                continue
            }
            $state = Get-PathEntryState -Target $target
            if ($state -eq 'dead') {
                $removed.Add(@{ Entry = $entry; Reason = 'does not exist' })
                continue
            }
            # A command search looks inside each entry as a directory, so an entry naming a file never finds anything.
            if ($state -eq 'file') {
                $removed.Add(@{ Entry = $entry; Reason = 'names a file rather than a directory' })
                continue
            }
            # Judged only for an entry that is there, since the checks above own a missing one.
            $shadow = $null
            $search = if ($scope -eq 'Machine') { @($Machine -split ';') } else { @($Machine -split ';') + @($User -split ';') }
            if ($state -eq 'present' -and (Test-LinkedPackageEntry -Target $target -PathTarget $(if ($scope -eq 'Machine') { $halfTargets.Machine } else { $pathTargets }) -Scope $scope -SearchEntry $search -Shadow ([ref]$shadow))) {
                $removed.Add(@{ Entry = $entry; Reason = $script:PATH_REDUNDANT_REASON })
                continue
            }
            $kept.Add($entry)
            if ($shadow) {
                $searched = if ($scope -eq 'Machine') { 'the machine Path' } else { 'Path' }
                $reason = if ($shadow.Problem) {
                    "another copy of one of its commands could not be ruled out, since $($shadow.Problem)"
                } else {
                    $lead = if ($shadow.RunsToday) { "another copy of $($shadow.Name) already runs today" } else { "another copy of $($shadow.Name) would run without this entry" }
                    $advice = if ($shadow.Id) { ". $((Get-CopyAdvice -Copy $shadow -Searched $searched) -join '. ')" }
                    "${lead}: $($shadow.Other), in place of $($shadow.Own)$advice"
                }
                $unjudged.Add(@{ Entry = $entry; Reason = $reason })
            }
            if ($state -ne 'present') { $unjudged.Add(@{ Entry = $entry; Reason = $script:PATH_KEPT_REASON[$state] }) }
        }
        $plan[$scope] = @{ Value = ($kept -join ';'); Removed = $removed.ToArray(); Unjudged = $unjudged.ToArray() }
    }
    return $plan
}

# Whether this process runs as the user signed in to its session: same, other, or unknown.
# An elevation as another account opens that account's HKCU, so its user Path is not the signed-in user's.
# The owner of this session's explorer.exe is the signed-in user.
# A session with no Explorer, such as one over SSH, has no answer.
function Get-SessionUserMatch {
    $self = [Security.Principal.WindowsIdentity]::GetCurrent().User.Value
    $session = (Get-Process -Id $PID).SessionId
    $shells = @(Get-CimInstance Win32_Process -Filter "Name = 'explorer.exe' AND SessionId = $session" -ErrorAction SilentlyContinue)
    if ($shells.Count -eq 0) { return 'unknown' }
    foreach ($shell in $shells) {
        $owner = Invoke-CimMethod -InputObject $shell -MethodName GetOwnerSid -ErrorAction SilentlyContinue
        if ($owner -and $owner.Sid -eq $self) { return 'same' }
    }
    return 'other'
}

# Which halves this run may write, and why a half it may not is left alone.
# Elevation is detected and never required, so neither answer is a refusal.
function Get-PathWriteScope {
    if (-not $script:ELEVATED) {
        return @{
            Machine = $false
            User    = $true
            Reason  = @{ Machine = 'Removing the machine entries needs an elevated run, such as this same command under gsudo.' }
        }
    }
    $match = Get-SessionUserMatch
    if ($match -eq 'same') { return @{ Machine = $true; User = $true; Reason = @{} } }
    $reason = switch ($match) {
        'other' { 'This elevated process does not run as the user signed in to this session, so the user Path it reads is another account''s and is left alone. Run unelevated to clean the signed-in user''s.' }
        default { 'No Explorer runs in this session to name its signed-in user, so this elevated run cannot tell whose user Path it reads and leaves it alone. Remove the user entries listed above by hand, or run this from a desktop session.' }
    }
    return @{ Machine = $true; User = $false; Reason = @{ User = $reason } }
}

function Show-PathFinding {
    param([Parameter(Mandatory)]$Plan, [Parameter(Mandatory)]$Write)
    foreach ($scope in 'Machine', 'User') {
        $half = $Plan[$scope]
        $label = $scope.ToLower()
        if ($half.Removed.Count -eq 0 -and $half.Unjudged.Count -eq 0) {
            info "$label Path: nothing to remove"
            continue
        }
        info "$label Path: $($half.Removed.Count) to remove"
        foreach ($row in $half.Removed) {
            $shown = if ($row.Entry.Trim()) { $row.Entry } else { '(empty)' }
            info "  remove  $shown  ($($row.Reason))"
        }
        foreach ($row in $half.Unjudged) { info "  keep    $($row.Entry)  ($($row.Reason))" }
        if ($half.Removed.Count -gt 0 -and -not $Write[$scope]) { info "  $($Write.Reason[$scope])" }
    }
}

function Invoke-PathCleanup {
    log "Host: $(Get-HostDescription)"
    log "Mode: $($script:MODE)$(if ($script:DRY_RUN) { ' (dry run)' })"
    $stored = @{ Machine = Read-PathScope -Scope Machine; User = Read-PathScope -Scope User }
    $plan = Get-PathCleanup -Machine $stored.Machine.Raw -User $stored.User.Raw
    $write = Get-PathWriteScope

    step 'Path cleanup'
    Show-PathFinding -Plan $plan -Write $write
    $scopes = @('Machine', 'User' | Where-Object { $write[$_] -and $plan[$_].Removed.Count -gt 0 })
    if ($scopes.Count -eq 0) {
        info 'Nothing this run can remove'
        step 'Done'
        return
    }

    if (-not (confirm "Remove these entries from the $(($scopes | ForEach-Object { $_.ToLower() }) -join ' and ') Path?")) { die 'Declined' }

    # Read both halves again after the prompt, which can wait indefinitely.
    # Writing the plan over a Path an install changed meanwhile would silently revert that change.
    # The half not written is checked too, since the user half's duplicates are judged against the machine half.
    foreach ($scope in 'Machine', 'User') {
        $now = Read-PathScope -Scope $scope
        if ($now.Raw -cne $stored[$scope].Raw -or "$($now.Kind)" -ne "$($stored[$scope].Kind)") {
            die "The $($scope.ToLower()) Path changed after it was read, so nothing was written. Run this again."
        }
    }

    $written = @()
    foreach ($scope in $scopes) {
        $label = $scope.ToLower()
        # Printed before the write rather than after, so a cleanup that goes wrong can still be undone by hand.
        info "Previous $label Path, to restore by hand: $($stored[$scope].Raw)"
        if ($script:DRY_RUN) {
            info "[dry run] write the $label Path as: $($plan[$scope].Value)"
            continue
        }
        try {
            Write-PathScope -Scope $scope -Value $plan[$scope].Value -Kind $stored[$scope].Kind
        } catch {
            $failure = $_.Exception.Message
            if ($written.Count -eq 0) { die "Writing the $label Path failed, so nothing was written: $failure" }
            # The half already written stays written, so it is still announced.
            $null = Send-EnvironmentChange
            die "Writing the $label Path failed, and it is as it was, but the $($written -join ' and ') Path was already written: $failure"
        }
        $written += $label
        info "Wrote the $label Path"
    }

    if (-not $script:DRY_RUN -and -not (Send-EnvironmentChange)) {
        warn 'The environment change was not broadcast, so a program started from Explorer sees the new Path only after a sign-out'
    }

    Write-PathLengthWarning
    step 'Done'
}

function Show-Status {
    log "Host      : $(Get-HostDescription)"
    if ($script:ELEVATED) {
        log 'Elevation : elevated, and an unelevated run is the one to prefer'
    } else {
        log 'Elevation : not elevated, which is the state to prefer'
    }

    $upgradable = Get-Upgradable
    log "Upgradable: $($upgradable.Ready.Count) package(s)"
    if ($upgradable.Unknown.Count -gt 0) {
        log "Unknown version: $($upgradable.Unknown.Count) package(s), which an upgrade leaves alone"
    }
    if ($upgradable.Truncated.Count -gt 0) {
        log "Shortened id: $($upgradable.Truncated.Count) package(s), which an upgrade leaves alone"
    }
    if ($upgradable.Explicit.Count -gt 0) {
        log "Self-updating: $($upgradable.Explicit.Count) package(s), which winget does not move"
    }

    log "PowerShell: $($PSVersionTable.PSVersion), installed as $(Get-PowerShellInstallKind)"
    $powershellRow = @($upgradable.Ready | Where-Object { $_.Id -ceq 'Microsoft.PowerShell' }) | Select-Object -First 1
    $finishRow = if ((Get-PowerShellInstallKind) -eq 'msi') { Get-MsiFinishRow -Row $powershellRow }
    if ($finishRow) {
        $refusal = Get-HandoffRefusal -Row $finishRow
        log "PowerShell: $(if ($refusal) { $refusal } else { 'MSI and MSIX both installed; the next run finishes the move' })"
    }
    Show-HelperOutcome

    $wslVersion = Get-WslVersion
    log "WSL       : $(if ($wslVersion) { $wslVersion } else { 'not installed, or its version could not be read' })"

    $docker = Get-DockerProcess
    if ($docker.Count -gt 0) {
        $names = (($docker | ForEach-Object { $_.Name }) | Sort-Object -Unique) -join ', '
        log "Docker    : running ($names), so a WSL platform update is refused"
    } else {
        log 'Docker    : not running'
    }

    Write-PathLengthWarning

    $developerMode = Get-DeveloperMode
    log "Dev Mode  : $(if ($null -eq $developerMode) { 'could not be read' } elseif ($developerMode) { 'on' } else { 'off, so winget puts a portable package on Path as a folder rather than linking it' })"
    $candidates = @((Get-RelinkCandidate) | ForEach-Object { $_ })
    $relink = @($candidates | Where-Object { $_.Linked -eq $false })
    $split = Split-RelinkCandidate -Candidates $relink -Record (Read-RelinkRecord)
    $due = if ($split.Due.Count -eq $relink.Count) { 'which' } else { "$($split.Due.Count) of which" }
    $unreadable = @($candidates | Where-Object { $null -eq $_.Linked })
    if ($unreadable.Count -gt 0) { log "Re-link   : $($unreadable.Count) portable package(s) on Path as a folder whose WinGet\Links directory could not be read, so nothing is re-linked" }
    if ($unreadable.Count -eq 0 -or $relink.Count -gt 0) { log "Re-link   : $($relink.Count) portable package(s) on Path as a folder with no link in WinGet\Links$(if ($split.Due.Count -gt 0 -and $developerMode -ne $true) { ", $due -Packages reinstalls once Developer Mode is on, and a reinstall may still leave no link" } elseif ($split.Due.Count -gt 0) { ", $due -Packages reinstalls, and a reinstall may still leave no link" })" }
    if ($split.Shadowed.Count -gt 0) { log "Re-link   : $($split.Shadowed.Count) of them skipped by -Packages for another copy of a command, found or not ruled out, which -Packages -DryRun lists" }
    if ($split.Recorded.Count -gt 0) { log "Re-link   : $($split.Recorded.Count) of them left unlinked by a reinstall at the installed version, which -Packages leaves alone until a new version or until its entry is removed from $(Get-RelinkRecordPath)" }

    $plan = Get-PathCleanup -Machine (Read-PathScope -Scope Machine).Raw -User (Read-PathScope -Scope User).Raw
    $removable = $plan.Machine.Removed.Count + $plan.User.Removed.Count
    $redundant = @(@($plan.Machine.Removed) + @($plan.User.Removed) | Where-Object { $_.Reason -ceq $script:PATH_REDUNDANT_REASON }).Count
    log "Redundant : $redundant Path entr$(if ($redundant -eq 1) { 'y' } else { 'ies' }) whose programs all have a WinGet\Links shortcut, which -CleanPath removes"
    log "Path      : $(if ($removable -gt 0) { "$removable entr$(if ($removable -eq 1) { 'y' } else { 'ies' }) that -CleanPath removes" } else { 'nothing for -CleanPath to remove' })"
    if ($removable -gt 0 -or $plan.Machine.Unjudged.Count -gt 0 -or $plan.User.Unjudged.Count -gt 0) {
        Show-PathFinding -Plan $plan -Write (Get-PathWriteScope)
    }

    if ($upgradable.Explicit.Count -eq 0) { return }
    log ''
    log 'Self-updating, so winget reports the version it was installed at rather than the version it runs:'
    foreach ($row in $upgradable.Explicit) {
        info "$($row.Id)  installed at $($row.Version), source carries $($row.Available)"
        # No command is printed for these, deliberately, because of the following.
        #   - winget cannot move them.
        #   - Offering one invites a full reinstall over a working copy in pursuit of a number that does not change.
        if ($script:SELF_UPDATE_NOTE.ContainsKey($row.Id)) {
            info "  $($script:SELF_UPDATE_NOTE[$row.Id])"
        } else {
            info '  This application updates itself, so upgrade it from its own tooling.'
        }
    }
}

# The reason a package whose installed version reads Unknown is never upgraded here.
$UNKNOWN_REASON = 'winget cannot tell an upgrade from a reinstall for these, and a manifest that uninstalls the previous version first turns a failed reinstall into a package lost.'

# The packages named as held back, left alone, or failed, so one reading shows what an upgrade did and did not do.
function Show-UpgradeSummary {
    param([string[]]$Upgraded, [object[]]$Held, [string[]]$LeftAlone, [object[]]$Failed, [string[]]$HandedOff = @(), [string[]]$NotMoved = @())
    step 'Summary'
    $verb = if ($script:DRY_RUN) { 'Would upgrade' } else { 'Upgraded' }
    info "${verb}: $($Upgraded.Count)$(if ($Upgraded.Count -gt 0) { '  ' + ($Upgraded -join ', ') })"
    if ($HandedOff.Count -gt 0) { info "$(if ($script:DRY_RUN) { 'Would hand' } else { 'Will hand' }) to the PowerShell helper after the other actions: $($HandedOff -join ', ')" }
    if ($NotMoved.Count -gt 0) { info "Not moved, see above: $($NotMoved -join ', ')" }
    info "Held back (in use): $($Held.Count)$(if ($Held.Count -gt 0) { '  ' + (($Held | ForEach-Object { $_.Id }) -join ', ') })"
    info "Left alone (unknown version, shortened id or self-updating): $($LeftAlone.Count)$(if ($LeftAlone.Count -gt 0) { '  ' + ($LeftAlone -join ', ') })"
    info "Failed: $($Failed.Count)"
    foreach ($row in $Failed) {
        info "  $($row.Id)  winget exited $(Format-ExitCode -Code $row.Code)"
        $hint = Get-UpgradeHint -Id $row.Id -Code $row.Code -Source $row.Source
        if ($hint) { info "    $hint" }
    }
}

function Invoke-PackageUpgrade {
    $upgradable = Get-Upgradable

    # A portable package is held back before it is tried, because winget fails on it every run while a process runs from its directory.
    # Nothing is stopped here, since a process is the operator's to end.
    $ready = @()
    $held = @()
    foreach ($row in $upgradable.Ready) {
        $holders = Get-PortableHolder -Id $row.Id
        if ($holders.Count -gt 0) { $held += @{ Id = $row.Id; Source = $row.Source; Holders = $holders } } else { $ready += $row }
    }

    # PowerShell is the pwsh running this script, so winget cannot replace it here and a helper does it after this run ends.
    $handoff = @($ready | Where-Object { $_.Id -ceq 'Microsoft.PowerShell' })
    $ready = @($ready | Where-Object { $_.Id -cne 'Microsoft.PowerShell' })
    # A half-done move is finished even where winget lists no upgrade, so the row is made here rather than read.
    $finish = Get-MsiFinishRow -Row $(if ($handoff.Count -gt 0) { $handoff[0] })
    if ($finish) { $handoff = @($finish) }

    $upgraded = @()
    $failed = @()
    if ($ready.Count -eq 0 -and $handoff.Count -eq 0) {
        if ($held.Count -eq 0) {
            step 'Upgrading winget packages'
            info 'Nothing to upgrade'
        }
    } else {
        step "Upgrading $($ready.Count) winget package(s)"
        foreach ($row in $ready) { info "$($row.Id)  $($row.Version) -> $($row.Available)" }
        # One call per package rather than --all, so each result is its own and a failure names the package it belongs to.
        foreach ($row in $ready) {
            $arguments = @('upgrade', '--id', $row.Id, '--exact', '--disable-interactivity', '--accept-source-agreements', '--accept-package-agreements', '--silent')
            if ($row.Source) { $arguments += '--source', $row.Source }
            $code = run -Command 'winget' -Arguments $arguments
            if ($code -eq 0) { $upgraded += $row.Id; $script:UPGRADED_IDS += $row.Id } else { $failed += @{ Id = $row.Id; Code = $code; Source = $row.Source } }
        }
    }

    # The hand-off waits until every other action has ended.
    # The helper's wait begins when it starts, and its window asks for the windows to be closed.
    $handedOff = @()
    $notMoved = @()
    foreach ($row in $handoff) {
        $refusal = Get-HandoffRefusal -Row $row
        if ($refusal) {
            step 'PowerShell is not handed to the helper'
            info $refusal
            $notMoved += $row.Id
        } else {
            $script:PENDING_HANDOFF += $row
            $handedOff += $row.Id
        }
    }

    if ($held.Count -gt 0) {
        step "Held back, $($held.Count) portable package(s) running from their install"
        info 'Windows will not let winget replace a file a running process holds, so each of these would fail.'
        foreach ($package in $held) {
            info $package.Id
            foreach ($holder in $package.Holders) { info "  $($holder.Name) (process $($holder.Id)), started by $($holder.Parent)" }
            info "  Stop them, then upgrade:"
            info "    Stop-Process -Id $($package.Holders.Id -join ', ')"
            info "    winget upgrade --id $($package.Id) --exact$(Get-SourceSuffix -Source $package.Source)"
        }
    }

    # Named with the command rather than upgraded, because a reinstall that fails part way leaves the host without the package.
    if ($upgradable.Unknown.Count -gt 0) {
        step "Not upgraded, $($upgradable.Unknown.Count) package(s) whose installed version is unknown"
        info $script:UNKNOWN_REASON
        foreach ($row in $upgradable.Unknown) {
            info "$($row.Id)  source carries $($row.Available)"
            info "  winget upgrade --id $($row.Id) --exact --include-unknown$(Get-SourceSuffix -Source $row.Source)"
        }
    }

    # Named rather than silently skipped, because a package winget leaves alone reads as one it upgraded.
    if ($upgradable.Explicit.Count -gt 0) {
        step "Left alone, $($upgradable.Explicit.Count) package(s) that update themselves"
        foreach ($row in $upgradable.Explicit) { info $row.Id }
    }

    if ($upgradable.Truncated.Count -gt 0) {
        step "Not upgraded, $($upgradable.Truncated.Count) package(s) whose id winget shortened"
        info 'winget cuts a long id in its table, so the full id is unknown here. Find it in full with winget list --id and the part before the ellipsis. It may be self-updating or have an unknown version, so upgrade it by hand only once you know it is neither.'
        foreach ($row in $upgradable.Truncated) { info $row.Id }
    }

    $leftAlone = @(@($upgradable.Unknown) + @($upgradable.Explicit) + @($upgradable.Truncated) | ForEach-Object { $_.Id })
    Show-UpgradeSummary -Upgraded $upgraded -Held $held -LeftAlone $leftAlone -Failed $failed -HandedOff $handedOff -NotMoved $notMoved
    if ($failed.Count -gt 0) { warn "$($failed.Count) package(s) did not upgrade" }
}

# --- PowerShell helper ---

# PowerShell cannot be upgraded from inside the pwsh that runs this script, because the running files are in use.
# So it is handed to a Windows PowerShell 5.1 helper that waits for every pwsh process to exit first.
# The helper text is carried here rather than in a file of its own, since this script is distributed alone.
# It is written to the temp directory at launch, and the helper removes it when it ends.

# Where this script keeps a file of its state between runs.
function Get-StateFilePath {
    param([Parameter(Mandatory)][string]$Name)
    $base = if ($env:LOCALAPPDATA) { $env:LOCALAPPDATA } else { [IO.Path]::GetTempPath() }
    return (Join-Path $base "upgrade-host\$Name")
}

# Where the helper records its outcome, for the next run of this script to report.
function Get-HelperLogPath { return (Get-StateFilePath -Name 'powershell-helper.json') }

# How this PowerShell was installed, from where it runs: msix, msi, or other.
# Only the first two are ones winget can move, and a zip or tool install is left to its owner.
function Get-PowerShellInstallKind {
    param([string]$InstallPath = $PSHOME)
    $home7 = [string]$InstallPath
    if ($home7 -like '*\WindowsApps\Microsoft.PowerShell_*') { return 'msix' }
    $programFiles = if ($env:ProgramFiles) { $env:ProgramFiles } else { 'C:\Program Files' }
    $msiRoot = "$programFiles\PowerShell\7"
    if ($home7.TrimEnd('\') -ieq $msiRoot) { return 'msi' }
    return 'other'
}

# The product code of the stable PowerShell 7 MSI, or nothing where the registry does not name exactly one.
# Its display name is matched whole, so a Preview install, which has a name of its own, is never taken for it.
function Get-MsiProductCode {
    $key = 'HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall'
    $found = @()
    foreach ($item in (Get-ChildItem -LiteralPath $key -ErrorAction SilentlyContinue)) {
        $entry = Get-ItemProperty -LiteralPath $item.PSPath -ErrorAction SilentlyContinue
        if (-not $entry -or -not $entry.PSObject.Properties['WindowsInstaller'] -or $entry.WindowsInstaller -ne 1) { continue }
        if (-not $entry.PSObject.Properties['DisplayName'] -or [string]$entry.DisplayName -notmatch '^PowerShell 7-(x64|x86|arm64)$') { continue }
        if ($item.PSChildName -notmatch '^\{[0-9A-Fa-f-]{36}\}$') { continue }
        $found += $item.PSChildName
    }
    if ($found.Count -eq 1) { return $found[0] }
    return $null
}

# A version text as four parts, so 7.7.1 and 7.7.1.0 compare equal, or nothing where it does not parse.
function ConvertTo-ComparableVersion {
    param([string]$Text)
    try { $v = [version](($Text -split '[-+]')[0]) } catch { return $null }
    return New-Object version $v.Major, $v.Minor, ([Math]::Max($v.Build, 0)), ([Math]::Max($v.Revision, 0))
}

# The version of the registered Microsoft.PowerShell MSIX, as text, or nothing where none is registered or it cannot be read.
function Get-MsixRegisteredVersion {
    try { $package = Get-AppxPackage -Name Microsoft.PowerShell -ErrorAction Stop | Sort-Object Version -Descending | Select-Object -First 1 } catch { return $null }
    if (-not $package) { return $null }
    return [string]$package.Version
}

# Whether winget holds a pin on the package, where a failed read counts as pinned so that it fails closed.
# The pin list winget prints holds every pin, whatever id it is given.
# So the id is matched whole, and a pin on the Preview package does not count.
# A pin on the installed copy holds the MSI's product code or the MSIX's family name, which is the id with a publisher suffix.
# A shortened id counts where it could be one of these.
# Only the Id column is read for that, since a package name cut short can end in the letters these begin with.
# Without the header the column is unknown, and a shortened word anywhere counts.
function Test-PackagePinned {
    param([string]$Id)
    $text = (& winget pin list --id $Id --exact --disable-interactivity 2>&1 | Out-String -Width 500)
    if ($LASTEXITCODE -ne 0) { return $true }
    $names = @($Id, (Get-MsiProductCode) | Where-Object { $_ })
    $lines = $text -split "`r?`n"
    $header = $lines | Where-Object { $_ -match '^Name\s+Id\s+Version\s' } | Select-Object -First 1
    $from = if ($header) { $header.IndexOf('Id') } else { 0 }
    $to = if ($header) { $header.IndexOf('Version') } else { [int]::MaxValue }
    foreach ($cell in ($lines | ForEach-Object { [regex]::Matches($_, '\S+') })) {
        $word = $cell.Value
        if ($names -contains $word -or $word.StartsWith("${Id}_", [StringComparison]::OrdinalIgnoreCase)) { return $true }
        if ($cell.Index -ge $from -and $cell.Index -lt $to -and $word -cmatch '^([\x21-\x7E]+)[^\x21-\x7E]+$' -and @($names | Where-Object { $_.StartsWith($Matches[1], [StringComparison]::OrdinalIgnoreCase) }).Count -gt 0) { return $true }
    }
    return $false
}

function Get-RunningPowerShellVersion { return $PSVersionTable.PSVersion.ToString() }

# This user on this machine, which the helper's log records, so a log copied from elsewhere shows no move of this host's.
function Get-MoveOwner { return "$([Environment]::MachineName)/$([Security.Principal.WindowsIdentity]::GetCurrent().User.Value)" }

# Whether Windows still lists the MSI under its product code.
function Test-MsiRegistered {
    param([string]$ProductCode)
    return (Test-Path -LiteralPath "HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall\$ProductCode")
}

# The product code of the MSI that a helper run began to replace and has not removed, or nothing.
# Only the helper's own log says so, since an MSI beside an MSIX can as well be two installs someone keeps on purpose.
# An MSI that is gone ended its move, so its record is not passed on to a later log.
# There it could meet the same MSI installed again.
function Get-MoveRecord {
    $last = Read-HelperOutcome
    if (-not $last) { return $null }
    foreach ($name in 'moving', 'owner') { if (-not $last.PSObject.Properties[$name]) { return $null } }
    if ([string]$last.moving -notmatch '^\{[0-9A-Fa-f-]{36}\}$' -or [string]$last.owner -ne (Get-MoveOwner)) { return $null }
    if (-not (Test-MsiRegistered -ProductCode $last.moving)) { return $null }
    return [string]$last.moving
}

# The mode the helper runs a PowerShell row in, or nothing where the row is left alone.
# An MSI beside a registered MSIX is replaced only where the helper's log names it.
# Otherwise an offer for the version of the MSIX upgrades the MSIX alone, in the mode that never removes an MSI.
function Get-HelperMode {
    param([Parameter(Mandatory)][hashtable]$Row)
    if ((Get-PowerShellInstallKind) -ne 'msi') { return 'MsixToMsix' }
    $finish = $Row.ContainsKey('Finish') -and $Row.Finish
    $productCode = Get-MsiProductCode
    $registered = Get-MsixRegisteredVersion
    if (-not $productCode -or -not $registered -or (Get-MoveRecord) -eq $productCode) { return $(if ($finish) { 'FinishMsiMove' } else { 'MsiToMsix' }) }
    $msix = ConvertTo-ComparableVersion -Text $registered
    if (-not $finish -and $null -ne $msix -and $msix -eq (ConvertTo-ComparableVersion -Text $Row.Version) -and $msix -ne (ConvertTo-ComparableVersion -Text (Get-RunningPowerShellVersion))) { return 'MsixToMsix' }
    return $null
}

# What a run says where it leaves the MSI alone beside an MSIX, with how to end up with the MSIX alone.
function Get-KeptMsiText {
    return "The MSI $(Get-RunningPowerShellVersion) and the MSIX build $(Get-MsixRegisteredVersion) are both installed, and this script has no record of starting to replace this MSI, so the MSI is left alone. winget has no MSI of 7.7.0 or later, so upgrade it where it came from. To keep only the MSIX, check that `"$env:LOCALAPPDATA\Microsoft\WindowsApps\pwsh.exe`" starts, close every other PowerShell 7 window, and run in it: msiexec.exe /x `"$(Get-MsiProductCode)`""
}

# The row that finishes a half-done move, or nothing where the running PowerShell is not the MSI build or no MSIX is ahead of it.
# A move looks half done when the MSI build runs and an MSIX is registered at or above the offered version.
# Where winget offers nothing, it looks half done when the MSIX is above the running MSI.
# Whether it is one is for Get-HelperMode, which gives no mode to a row the helper's log does not bear out.
# Winget then correlates the package to the MSIX and lists no upgrade.
# Row is the upgrade row for Microsoft.PowerShell, or nothing where winget lists none.
function Get-MsiFinishRow {
    param($Row)
    if ((Get-PowerShellInstallKind) -ne 'msi') { return $null }
    # Without a product code the helper could not remove the MSI, so a window would open on every run for nothing.
    if (-not (Get-MsiProductCode)) { return $null }
    # A pin is checked on both paths, since winget lists no upgrade for a pinned package and a gating pin can still permit an offer.
    if (Test-PackagePinned -Id 'Microsoft.PowerShell') { return $null }
    $registered = Get-MsixRegisteredVersion
    $msix = ConvertTo-ComparableVersion -Text $registered
    if ($null -eq $msix) { return $null }
    if ($Row) {
        $offered = ConvertTo-ComparableVersion -Text $Row.Available
        if ($Row.Available -notmatch '^\d+(\.\d+){1,3}$' -or $null -eq $offered -or $msix -lt $offered) { return $null }
        # An offer below 7.7.0 is an MSI the MSIX would not match, so it is left to the refusal that names it.
        if ($offered -lt (New-Object version 7, 7, 0, 0)) { return $null }
        $from = $Row.Version
        $target = $Row.Available
    } else {
        # An MSIX below 7.7.0 is not one winget ships, so it is not the other half of a move this script started.
        if ($msix -lt (New-Object version 7, 7, 0, 0)) { return $null }
        $running = Get-RunningPowerShellVersion
        $comparable = ConvertTo-ComparableVersion -Text $running
        if ($null -eq $comparable -or $msix -le $comparable) { return $null }
        $from = $running
        $target = $registered
    }
    return @{ Id = 'Microsoft.PowerShell'; Version = $from; Available = $target; Source = 'winget'; Finish = $true; Registered = $registered }
}

# The helper's text, which has to run under Windows PowerShell 5.1 and so holds only what that version has.
# Its steps are functions and the entry is guarded, so a test can load it and replace the host-touching ones.
function Get-HelperScriptText {
    return @'
param(
    [string]$Mode = '',
    [string]$LogPath = '',
    [string]$ProductCode = '',
    [int]$WaitSeconds = 900,
    [string]$Id = 'Microsoft.PowerShell',
    [string]$TargetVersion = '',
    [string]$Winget = 'winget',
    [string]$Moving = '',
    [string]$Owner = '',
    [switch]$NoPause
)
Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
$script:State = [ordered]@{ started = (Get-Date).ToString('s'); finished = $null; mode = $Mode; outcome = 'running'; pid = $PID; version = ''; moving = $Moving; owner = $Owner; detail = ''; steps = @(); settings = @() }
$script:Blockers = @()

function Save-State {
    if (-not $script:LogPath) { return }
    $directory = Split-Path -Parent $script:LogPath
    if (-not (Test-Path -LiteralPath $directory)) { New-Item -ItemType Directory -Path $directory -Force | Out-Null }
    # A complete copy is written beside the log and moved over it, so a reader never sees a half-written log.
    $temporary = "$($script:LogPath).tmp"
    $script:State | ConvertTo-Json -Depth 4 | Set-Content -LiteralPath $temporary -Encoding UTF8
    # File.Replace swaps the files in one step, where Move-Item -Force in Windows PowerShell 5.1 deletes the target first.
    if (Test-Path -LiteralPath $script:LogPath) { [IO.File]::Replace($temporary, $script:LogPath, [NullString]::Value) } else { Move-Item -LiteralPath $temporary -Destination $script:LogPath }
}

function Add-Step {
    param([string]$Text)
    Write-Host "==> $Text"
    $script:State.steps += $Text
    Save-State
}

function Set-Outcome {
    param([string]$Outcome, [string]$Detail)
    $script:State.outcome = $Outcome
    $script:State.detail = $Detail
    Write-Host "$Outcome : $Detail"
    Save-State
}

function Format-Code {
    param([int]$Code)
    return ('0x{0:X8}' -f $Code)
}

function Get-PwshProcess {
    param([string]$Scope)
    $msiRoots = @(@('ProgramFiles', 'ProgramFilesX86') | ForEach-Object { [Environment]::GetFolderPath($_) } | Where-Object { $_ } | ForEach-Object { (Join-Path $_ 'PowerShell\7') + '\' })
    foreach ($process in @(Get-Process -Name pwsh -ErrorAction SilentlyContinue)) {
        $path = ''
        try { $path = [string]$process.Path } catch { $path = '' }
        # A process whose path cannot be read, such as an elevated one, may be in either install, so it is waited for.
        if (-not $path) { $process; continue }
        if ($Scope -eq 'msi' -and @($msiRoots | Where-Object { $path.StartsWith($_, [StringComparison]::OrdinalIgnoreCase) }).Count -gt 0) { $process }
        if ($Scope -eq 'msix' -and $path -like '*\WindowsApps\Microsoft.PowerShell_*') { $process }
    }
}

# When a process started, the process that started it, and the command line it runs, each null or empty where it cannot be read.
# The process table is read rather than the process object, which hides an elevated process's start time from an unelevated run.
# A parent that started after its child holds a process id reused since, the test Get-ParentProcessName makes, so it is not named.
function Get-ProcessDetail {
    param([int]$Id)
    $started = $null
    $parent = ''
    $command = ''
    try {
        $entry = Get-CimInstance -ClassName Win32_Process -Filter "ProcessId = $Id" -ErrorAction Stop
        if ($entry) {
            $started = $entry.CreationDate
            $command = [string]$entry.CommandLine
            $parentId = [int]$entry.ParentProcessId
            $owner = Get-CimInstance -ClassName Win32_Process -Filter "ProcessId = $parentId" -ErrorAction Stop
            $parent = if ($owner -and $owner.CreationDate -le $started) { "$([IO.Path]::GetFileNameWithoutExtension([string]$owner.Name)) (pid $parentId)" } else { "pid $parentId, which has exited" }
        }
    } catch {
        Write-Verbose "The process table could not be read for pid ${Id}: $($_.Exception.Message)"
    }
    return [pscustomobject]@{ Started = $started; Parent = $parent; Command = $command }
}

# Each process the wait is blocked on, with what an operator needs to find it, since one with no window cannot be closed as a window.
function Get-PwshBlocker {
    param([string]$Scope)
    foreach ($process in @(Get-PwshProcess -Scope $Scope)) {
        $id = [int]$process.Id
        $detail = Get-ProcessDetail -Id $id
        [pscustomobject]@{ Id = $id; Started = $detail.Started; Parent = $detail.Parent; Command = $detail.Command }
    }
}

# What names the listed processes, where a start time tells a reused process id apart from the process that was shown.
function Get-BlockerKey {
    param([object[]]$Blocker)
    return (@($Blocker | ForEach-Object { if ($_.Started) { "$($_.Id)@$($_.Started.Ticks)" } else { "$($_.Id)@unknown" } } | Sort-Object) -join ',')
}

function Format-PwshBlocker {
    param($Blocker)
    $parts = @("pwsh $($Blocker.Id)")
    if ($Blocker.Started) { $parts += "started $($Blocker.Started.ToString('HH:mm:ss'))" }
    $parts += if ($Blocker.Parent) { "by $($Blocker.Parent)" } else { 'by a process that could not be read' }
    $line = $parts -join ', '
    $command = ([string]$Blocker.Command).Trim()
    if ($command.Length -gt 120) { $command = $command.Substring(0, 117) + '...' }
    if ($command) { $line += ": $command" }
    return $line
}

# The processes still blocking a wait that ran out, for the outcome, so the next run's report names them.
function Get-BlockerNote {
    $blockers = @($script:Blockers)
    if ($blockers.Count -eq 0) { return '' }
    return ': ' + (@($blockers | ForEach-Object { Format-PwshBlocker -Blocker $_ }) -join '; ')
}

# Whether a person is at this window to answer, the same check upgrade-host.ps1 makes.
function Test-HelperInteractive {
    return ([Environment]::UserInteractive -and -not [Console]::IsInputRedirected)
}

# Whether Y was pressed since the last read, where every waiting key is read so an old one does not act later.
function Read-StopRequest {
    $requested = $false
    while ([Console]::KeyAvailable) {
        if ([Console]::ReadKey($true).Key -eq [ConsoleKey]::Y) { $requested = $true }
    }
    return $requested
}

function Show-PwshBlocker {
    param([object[]]$Blocker, [switch]$Offer, [datetime]$Deadline)
    Write-Host 'Waiting for these PowerShell 7 processes to exit:'
    foreach ($entry in $Blocker) { Write-Host "  $(Format-PwshBlocker -Blocker $entry)" }
    Write-Host 'Let the upgrade-host run that started this, and any bootstrap or menu run around it, finish first.'
    Write-Host 'A process with no window, such as one a terminal multiplexer or an editor keeps, ends only when the program that started it ends or the process is stopped.'
    $until = $Deadline.ToString('HH:mm')
    if ($Offer) {
        $which = if (@($Blocker | Where-Object { $_.Started }).Count -eq $Blocker.Count) { 'the processes listed above' } else { 'the processes listed above that show a start time' }
        Write-Host "Press Y to stop $which now, which loses anything unsaved in them. Otherwise close them yourself, and the helper waits until $until."
    } else {
        Write-Host "Close them, and the helper waits until $until."
    }
}

function Stop-PwshBlocker {
    param([object[]]$Blocker)
    foreach ($entry in $Blocker) {
        if (-not $entry.Started) {
            Write-Host "  pwsh $($entry.Id) could not be confirmed as the process listed, since its start time could not be read, so it was not stopped. Close it yourself."
            continue
        }
        if ((Get-ProcessDetail -Id $entry.Id).Started -ne $entry.Started) {
            Write-Host "  pwsh $($entry.Id) is no longer the process listed, so it was not stopped."
            continue
        }
        try {
            Stop-Process -Id $entry.Id -Force -ErrorAction Stop
            Add-Step "Stopped pwsh $($entry.Id) at the operator's request"
        } catch {
            Write-Host "  pwsh $($entry.Id) could not be stopped: $($_.Exception.Message)"
        }
    }
}

function Wait-PwshExit {
    param([string]$Scope, [int]$Seconds)
    $deadline = (Get-Date).AddSeconds($Seconds)
    $interactive = Test-HelperInteractive
    $shown = ''
    $script:Blockers = @()
    while ($true) {
        $blockers = @(Get-PwshBlocker -Scope $Scope)
        $script:Blockers = $blockers
        if ($blockers.Count -eq 0) { return $true }
        if ((Get-Date) -ge $deadline) { return $false }
        $key = Get-BlockerKey -Blocker $blockers
        $offer = $interactive -and @($blockers | Where-Object { $_.Started }).Count -gt 0
        if ($key -ne $shown) {
            # A changed list is shown again, and a Y pressed before it was shown is dropped, so Y only ever stops what is on screen.
            Show-PwshBlocker -Blocker $blockers -Offer:$offer -Deadline $deadline
            $shown = $key
            if ($offer) { [void](Read-StopRequest) }
        } elseif ($offer -and (Read-StopRequest)) {
            Stop-PwshBlocker -Blocker $blockers
        }
        Start-Sleep -Seconds 3
    }
}

function Invoke-Winget {
    param([string[]]$Arguments)
    Write-Host "winget $($Arguments -join ' ')"
    & $script:Winget @Arguments | Out-Host
    return $LASTEXITCODE
}

# Removes the MSI through msiexec, the uninstall Windows registered for it, and returns msiexec's exit code.
# winget uninstall --product-code finds no package once winget correlates the MSI to the MSIX's id, and exits 0x8A150014.
# /passive lets Windows Installer raise the administrator prompt, where /qn would fail without one.
# The product code goes in as one argument with no quotes of its own, since msiexec reads a single-quoted code as an unknown product.
# Restart Manager is turned off, so Windows Installer never closes a process the helper did not list and the operator did not stop.
# A file still in use is then removed at the next restart, and msiexec exits 3010.
function Get-MsiUninstallArgument {
    param([string]$ProductCode)
    return @('/x', $ProductCode, '/passive', '/norestart', 'MSIRESTARTMANAGERCONTROL=Disable')
}

function Invoke-MsiUninstall {
    param([string]$ProductCode)
    $arguments = Get-MsiUninstallArgument -ProductCode $ProductCode
    Write-Host "msiexec.exe $($arguments -join ' ')"
    $process = Start-Process -FilePath (Join-Path $env:SystemRoot 'System32\msiexec.exe') -ArgumentList $arguments -Wait -PassThru
    return $process.ExitCode
}

# Whether Windows still lists the MSI under its product code.
function Test-MsiRegistered {
    param([string]$ProductCode)
    return (Test-Path -LiteralPath "HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall\$ProductCode")
}

function Get-MsiexecReason {
    param([int]$Code)
    switch ($Code) {
        0 { return 'msiexec exited 0 but the MSI is still registered' }
        1602 { return 'the removal was cancelled, or its administrator prompt was declined, so run upgrade-host.ps1 again to retry' }
        1618 { return 'another installation was running, so run upgrade-host.ps1 again once it finishes' }
        default { return "msiexec exited $Code" }
    }
}

function Get-MsixPackage {
    return (Get-AppxPackage -Name Microsoft.PowerShell -ErrorAction SilentlyContinue | Sort-Object Version -Descending | Select-Object -First 1)
}

function Test-MsixCurrent {
    param($Package)
    if (-not $script:TargetVersion) { return $false }
    try { return ([version][string]$Package.Version) -ge ([version]$script:TargetVersion) } catch { return $false }
}

function Get-MsixPowerShellVersion {
    $alias = Join-Path $env:LOCALAPPDATA 'Microsoft\WindowsApps\pwsh.exe'
    if (-not (Test-Path -LiteralPath $alias)) { return '' }
    # Windows PowerShell 5.1 turns a native stderr line into an error under Stop, so the probe runs under Continue.
    $previous = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    try {
        $text = & $alias -NoProfile -NonInteractive -Command '$PSVersionTable.PSVersion.ToString()' 2>$null
        if ($LASTEXITCODE -ne 0 -or -not $text) { return '' }
        return ([string]($text | Select-Object -First 1)).Trim()
    } finally {
        $ErrorActionPreference = $previous
    }
}

# A version text as four parts, so 7.7.1 and 7.7.1.0 compare equal, or nothing where it does not parse.
function ConvertTo-FullVersion {
    param([string]$Text)
    try { $v = [version](($Text -split '[-+]')[0]) } catch { return $null }
    return New-Object version $v.Major, $v.Minor, ([Math]::Max($v.Build, 0)), ([Math]::Max($v.Revision, 0))
}

function Find-StaleSetting {
    $candidates = @(
        (Join-Path $env:LOCALAPPDATA 'Packages\Microsoft.WindowsTerminal_8wekyb3d8bbwe\LocalState\settings.json'),
        (Join-Path $env:LOCALAPPDATA 'Packages\Microsoft.WindowsTerminalPreview_8wekyb3d8bbwe\LocalState\settings.json'),
        (Join-Path $env:LOCALAPPDATA 'Microsoft\Windows Terminal\settings.json'),
        (Join-Path $env:APPDATA 'Code\User\settings.json'),
        (Join-Path $env:APPDATA 'Code - Insiders\User\settings.json')
    )
    foreach ($file in $candidates) {
        if (-not (Test-Path -LiteralPath $file)) { continue }
        $readError = $null
        $named = Select-String -LiteralPath $file -SimpleMatch -Pattern 'Program Files\PowerShell\7', 'Program Files\\PowerShell\\7' -Quiet -ErrorAction SilentlyContinue -ErrorVariable readError
        if ($readError) { "$file (could not be read, so it was not checked)" } elseif ($named) { $file }
    }
}

function Write-StaleSetting {
    $files = @(Find-StaleSetting)
    $script:State.settings = $files
    Save-State
    if ($files.Count -eq 0) { return }
    Write-Host 'These settings files still name the MSI install under Program Files, or could not be read to check. They are listed only, and nothing was changed:'
    foreach ($file in $files) { Write-Host "  $file" }
}

# The registered package once an install or upgrade has returned, waited for because winget can return while the registration is still finishing.
# It reads the package up to 31 times, 2 seconds apart, until the package reports a version that parses and reaches the target.
# The last package read is returned where the bound runs out, so the caller can record the version actually observed.
function Wait-MsixRegistered {
    $package = $null
    for ($attempt = 0; $attempt -le 30; $attempt++) {
        $package = Get-MsixPackage
        if ($package -and (-not $script:TargetVersion -or (Test-MsixCurrent -Package $package))) { return $package }
        if ($attempt -lt 30) { Start-Sleep -Seconds 2 }
    }
    return $package
}

# Why the registered package is not usable after the wait, keeping a version that cannot be read apart from one that is older.
function Format-MsixShortfall {
    param($Package, [switch]$Waited)
    $within = if ($Waited) { ' within 60 seconds' } else { '' }
    if (-not $Package) { return "no MSIX package was registered$within" }
    $text = [string]$Package.Version
    if ($null -eq (ConvertTo-FullVersion -Text $text)) { return "the registered MSIX reported the version '$text', which could not be read as a version$within" }
    return "the registered MSIX is $text, which is still older than $($script:TargetVersion)"
}

# Finish mode never installs, because the MSIX is already registered at the target and only the MSI is left to remove.
function Invoke-MsiToMsix {
    param([switch]$Finish)
    $package = Get-MsixPackage
    # An MSIX that no recorded move put there may be kept beside the MSI on purpose, so the MSI is not removed for it.
    if ($package -and $script:ProductCode -and $script:State.moving -ne $script:ProductCode) {
        Set-Outcome 'skipped' 'the MSI and an MSIX are both installed, and there is no record of a started move of this MSI, so both were left alone'
        return
    }
    if ($package -and (Test-MsixCurrent -Package $package)) {
        Add-Step 'The MSIX build is already installed at the target version, so only the MSI is left to remove'
    } elseif ($Finish) {
        Set-Outcome 'failed' "$(Format-MsixShortfall -Package $package), so nothing was installed and the MSI was left in place"
        return
    } else {
        if ($package) {
            # An older MSIX is replaced in place, and Windows will not replace files a running process holds.
            Add-Step 'Waiting for the older MSIX PowerShell processes to exit'
            if (-not (Wait-PwshExit -Scope 'msix' -Seconds $script:WaitSeconds)) { Set-Outcome 'failed' "an older MSIX pwsh was still running after $($script:WaitSeconds) seconds, and the MSI was left untouched$(Get-BlockerNote)"; return }
        }
        # The MSI is recorded before the install, so a run cut short at any point after this shows which one it was replacing.
        # A failed install that leaves no MSIX of the offered version or later registered is not a started move, so the record goes back to what it was.
        $recorded = $script:State.moving
        $script:State.moving = $script:ProductCode
        Add-Step 'Installing the MSIX build of PowerShell beside the MSI'
        # --force makes winget search its source only, so the installed MSI is not seen and the install is not turned into an upgrade.
        $installArguments = @('install', '--id', $script:Id, '--exact', '--source', 'winget')
        # The offered version is named, so the install brings the version the run announced and not a later one.
        if ($script:TargetVersion) { $installArguments += '--version', $script:TargetVersion }
        $installArguments += '--force', '--disable-interactivity', '--accept-source-agreements', '--accept-package-agreements', '--silent'
        try { $code = Invoke-Winget -Arguments $installArguments } catch { $script:State.moving = $recorded; throw }
        if ($code -ne 0) {
            $script:State.moving = $recorded
            $package = Get-MsixPackage
            if ($package -and (Test-MsixCurrent -Package $package)) { $script:State.moving = $script:ProductCode }
            Set-Outcome 'failed' "winget install exited $(Format-Code -Code $code), and the MSI was left untouched"
            return
        }
        $package = Wait-MsixRegistered
        if ($script:TargetVersion -and -not (Test-MsixCurrent -Package $package)) { Set-Outcome 'failed' "winget reported success but $(Format-MsixShortfall -Package $package -Waited), so the MSI was left in place"; return }
    }
    if (-not $package) { Set-Outcome 'failed' 'winget reported success but no MSIX package is registered, so the MSI was left in place'; return }
    Add-Step 'Checking that the MSIX PowerShell starts'
    $version = Get-MsixPowerShellVersion
    if ($version -notmatch '^\d') { Set-Outcome 'failed' 'the MSIX pwsh did not start, so the MSI was left in place'; return }
    $script:State.version = $version
    Write-Host "The MSIX PowerShell starts and reports $version."
    if (-not $script:ProductCode) { Set-Outcome 'partial' "the MSIX $version works, and the MSI was left in place because its product code was not found"; return }
    Add-Step 'Waiting for the MSI PowerShell processes to exit'
    if (-not (Wait-PwshExit -Scope 'msi' -Seconds $script:WaitSeconds)) { Set-Outcome 'partial' "the MSIX $version works, and the MSI was left in place because its pwsh processes were still running after $($script:WaitSeconds) seconds$(Get-BlockerNote)"; return }
    # The MSIX can stop working while the wait above runs, so it is probed again and the MSI stays unless it still starts.
    $recheck = Get-MsixPowerShellVersion
    if ($recheck -notmatch '^\d') { Set-Outcome 'partial' "the MSIX pwsh no longer starts, so the MSI was left in place"; return }
    # The probe has to parse and reach the offered version.
    # A pwsh that starts at an older or odd version is not the one the MSI is traded for.
    $parsed = ConvertTo-FullVersion -Text $recheck
    if ($null -eq $parsed) { Set-Outcome 'partial' "the MSIX pwsh reported '$recheck', which is not a version, so the MSI was left in place"; return }
    $wanted = ConvertTo-FullVersion -Text $script:TargetVersion
    if ($wanted -and $parsed -lt $wanted) { Set-Outcome 'partial' "the MSIX pwsh reports $recheck, which is below $($script:TargetVersion), so the MSI was left in place"; return }
    Add-Step 'Removing the MSI'
    $code = Invoke-MsiUninstall -ProductCode $script:ProductCode
    # Whether the MSI is still registered decides the outcome, and the exit code only explains a removal that did not happen.
    if (Test-MsiRegistered -ProductCode $script:ProductCode) { Set-Outcome 'partial' "the MSIX $version works, and the MSI is still installed, because $(Get-MsiexecReason -Code $code)"; return }
    $restart = if ($code -eq 3010) { '. Windows asks for a restart to finish removing the MSI' } else { '' }
    $aliasDirectory = if ($env:LOCALAPPDATA) { Join-Path $env:LOCALAPPDATA 'Microsoft\WindowsApps' } else { '' }
    $onPath = (-not $aliasDirectory) -or (@(($env:Path -split ';') | ForEach-Object { $_.Trim().TrimEnd('\') }) -contains $aliasDirectory)
    $note = if ($onPath) { '' } else { ". The MSIX pwsh is reached through $aliasDirectory, which is not on Path, so a pwsh command typed in a console will not find it until it is added" }
    $script:State.moving = ''
    Set-Outcome 'moved' "PowerShell moved from the MSI to the MSIX build $version$restart$note"
    Write-StaleSetting
}

function Invoke-MsixToMsix {
    Add-Step 'Waiting for the MSIX PowerShell processes to exit'
    if (-not (Wait-PwshExit -Scope 'msix' -Seconds $script:WaitSeconds)) { Set-Outcome 'failed' "pwsh processes were still running after $($script:WaitSeconds) seconds, and nothing was changed$(Get-BlockerNote)"; return }
    Add-Step 'Upgrading PowerShell'
    $code = Invoke-Winget -Arguments @('upgrade', '--id', $script:Id, '--exact', '--source', 'winget', '--disable-interactivity', '--accept-source-agreements', '--accept-package-agreements', '--silent')
    if ($code -ne 0) {
        $hint = if ((Format-Code -Code $code) -eq '0x8A150014') { ". winget cannot target the installed copy by id, usually because the new version uses a different install technology, so check: winget show --id $($script:Id)" } else { '' }
        Set-Outcome 'failed' "winget upgrade exited $(Format-Code -Code $code)$hint"
        return
    }
    # The registration is waited for first, because the probe reads the pwsh the registration is still replacing.
    $package = Wait-MsixRegistered
    if ($script:TargetVersion -and -not ($package -and (Test-MsixCurrent -Package $package))) { Set-Outcome 'partial' "winget upgrade succeeded, but $(Format-MsixShortfall -Package $package -Waited), so the result is unverified"; return }
    $version = Get-MsixPowerShellVersion
    # A zero exit with no working pwsh is not an upgrade to report as one.
    if ($version -notmatch '^\d') { Set-Outcome 'partial' 'winget upgrade succeeded, but the MSIX pwsh did not start and report a version, so the result is unverified'; return }
    $script:State.version = $version
    Set-Outcome 'upgraded' "PowerShell upgraded to $version"
}

function Invoke-HelperMain {
    try {
        Save-State
        switch ($script:Mode) {
            'MsiToMsix' { Invoke-MsiToMsix }
            'FinishMsiMove' { Invoke-MsiToMsix -Finish }
            'MsixToMsix' { Invoke-MsixToMsix }
            default { Set-Outcome 'failed' "unknown mode '$($script:Mode)'" }
        }
    } catch {
        Set-Outcome 'failed' "unexpected error: $($_.Exception.Message)"
    } finally {
        $script:State.finished = (Get-Date).ToString('s')
        Save-State
    }
}

if ($MyInvocation.InvocationName -ne '.') {
    Invoke-HelperMain
    if ($PSCommandPath) { Remove-Item -LiteralPath $PSCommandPath -Force -ErrorAction SilentlyContinue }
    if (-not $NoPause) { Read-Host 'Press Enter to close this window' | Out-Null }
}
'@
}

# The helper's last recorded outcome, nothing where none was written, or a stub saying so where it cannot be read.
function Read-HelperOutcome {
    $path = Get-HelperLogPath
    if (-not (Test-Path -LiteralPath $path)) { return $null }
    try {
        $log = Get-Content -Raw -LiteralPath $path | ConvertFrom-Json
        # A log that parses but lacks a field or holds the wrong type would stop the report mid-way, so it is called unreadable.
        $valid = $log -is [pscustomobject]
        if ($valid) { foreach ($name in 'started', 'finished', 'outcome', 'detail', 'settings') { if (-not $log.PSObject.Properties[$name]) { $valid = $false } } }
        $parsed = [datetime]::MinValue
        if ($valid) { $valid = ($log.outcome -is [string]) -and ($log.detail -is [string]) -and ($log.started -is [datetime] -or ($log.started -is [string] -and [datetime]::TryParse($log.started, [Globalization.CultureInfo]::InvariantCulture, [Globalization.DateTimeStyles]::None, [ref]$parsed))) }
        if (-not $valid) { throw 'unexpected shape' }
        return $log
    } catch {
        return [pscustomobject]@{ outcome = 'unreadable'; detail = "the log at $path could not be read"; started = ''; finished = ''; version = ''; settings = @() }
    }
}

# Reports what the last helper run did, since it ran after the script that launched it had ended.
function Show-HelperOutcome {
    $outcome = Read-HelperOutcome
    if ($null -eq $outcome) { return }
    # ConvertFrom-Json turns an ISO timestamp into a date, which would print in the host's own format.
    $started = if ($outcome.started -is [datetime]) { $outcome.started.ToString('s') } else { [string]$outcome.started }
    step "Last PowerShell helper run, started $started"
    if ($outcome.outcome -eq 'unreadable') {
        info $outcome.detail
    } elseif ($outcome.outcome -eq 'running' -or -not $outcome.finished) {
        info 'It did not finish, so the move may be incomplete. It may still be waiting for PowerShell processes to exit.'
    } else {
        info "$($outcome.outcome): $($outcome.detail)"
    }
    $settings = @($outcome.settings)
    if ($settings.Count -gt 0) {
        info 'Settings files that still name Program Files\PowerShell\7, or could not be read to check, listed and not changed:'
        foreach ($file in $settings) { info "  $file" }
    }
}

# Writes the helper to the temp directory and returns its path.
function Write-HelperScript {
    $path = Join-Path ([IO.Path]::GetTempPath()) "upgrade-host-pwsh-$([guid]::NewGuid().ToString('N')).ps1"
    Set-Content -LiteralPath $path -Value (Get-HelperScriptText) -Encoding Ascii
    return $path
}

# Starts the helper in a window of its own, apart from this process so it outlives it.
function Start-HelperProcess {
    param([Parameter(Mandatory)][string[]]$Arguments)
    $exe = Join-Path $env:SystemRoot 'System32\WindowsPowerShell\v1.0\powershell.exe'
    if (-not (Test-Path -LiteralPath $exe)) { throw 'Windows PowerShell 5.1 was not found' }
    Start-Process -FilePath $exe -ArgumentList $Arguments -WindowStyle Normal | Out-Null
}

# Runs the hand-offs the package upgrade left pending, last, so no window is closed in the middle of a re-link or a WSL update.
function Invoke-PowerShellHandoff {
    $pending = @($script:PENDING_HANDOFF)
    $script:PENDING_HANDOFF = @()
    foreach ($row in $pending) {
        $result = Start-PowerShellHelper -Row $row
        if ($result -eq 'launched') { info 'The PowerShell helper is waiting. Once this run and any bootstrap or menu run that started it have ended, close every PowerShell 7 window, including this one. The helper window lists any PowerShell 7 process it still waits on, a windowless one included, and offers to stop them.' }
    }
}

# Whether the helper that wrote a running log is still alive, by its process id.
# A process that is a Windows PowerShell started no later than the log says is taken to be it, since an id can be reused.
# Where the start time or the table cannot be read, it is taken to be alive.
function Test-HelperAlive {
    param($ProcessId, [datetime]$Started)
    if ($null -eq $ProcessId) { return $false }
    # The process table is read as Get-ParentProcessName does, since the process object hides the start time of some processes from an unelevated run.
    try {
        $process = Get-CimInstance Win32_Process -Filter "ProcessId = $([int]$ProcessId)" -ErrorAction Stop
    } catch {
        # A table that cannot be read proves nothing, so the helper is taken to be alive and no second one is started.
        return $true
    }
    if (-not $process -or $process.Name -ne 'powershell.exe') { return $false }
    if ($null -eq $process.CreationDate) { return $true }
    return ($process.CreationDate -le $Started.AddMinutes(1))
}

# Why a PowerShell row is not handed to the helper, or nothing where it can be.
function Get-HandoffRefusal {
    param([Parameter(Mandatory)][hashtable]$Row)
    $kind = Get-PowerShellInstallKind
    if ($kind -eq 'other') {
        return "$($Row.Id) is not moved, because this PowerShell was not installed by winget as an MSI or an MSIX. Upgrade it where it came from."
    }
    if ($kind -eq 'msi' -and (Get-SessionUserMatch) -eq 'other') {
        return "$($Row.Id) is not moved from here. This run is elevated as another account, and the MSIX would be installed for that account and not for the signed-in user."
    }
    $finish = $Row.ContainsKey('Finish') -and $Row.Finish
    if ($kind -eq 'msi' -and -not $finish -and $Row.Available -notmatch '^\d+(\.\d+){1,3}$') {
        return "$($Row.Id) is not moved, because the version winget offers, '$($Row.Available)', cannot be compared with the one the helper installs."
    }
    # Winget's package is MSIX-only from 7.7.0, so an earlier offer is an MSI that the MSIX install would not match.
    if ($kind -eq 'msi' -and -not $finish) {
        $offered = if (($Row.Available -split '\.').Count -lt 3) { "$($Row.Available).0" } else { $Row.Available }
        if ([version]$offered -lt [version]'7.7.0') {
            return "$($Row.Id) is left alone, because the version winget offers, $($Row.Available), is below 7.7.0, which is the first build winget ships as an MSIX. This MSI install is not moved to an MSIX it would not match."
        }
        # A pin that allows the version still lets winget offer it, and the helper's forced install ignores every pin.
        if ((Get-HelperMode -Row $Row) -eq 'MsiToMsix' -and (Test-PackagePinned -Id $Row.Id)) {
            return "$($Row.Id) is not moved from its MSI, because winget holds a pin on it or its pins could not be read. See them with winget pin list. To let the next run move it, remove the pin: winget pin remove --id $($Row.Id) --exact, with --installed added for a pin that was made with it"
        }
    }
    if (-not (Get-HelperMode -Row $Row)) {
        $msix = ConvertTo-ComparableVersion -Text (Get-MsixRegisteredVersion)
        $byHand = if ($null -eq $msix -or $msix -ge (ConvertTo-ComparableVersion -Text $Row.Available)) { '' } else { " To upgrade the MSIX to $($Row.Available), close its windows and run: winget install --id $($Row.Id) --exact --source winget --version $($Row.Available) --force" }
        return "$($Row.Id) is not upgraded. $(Get-KeptMsiText)$byHand"
    }
    $last = Read-HelperOutcome
    if ($last -and $last.outcome -eq 'running' -and -not $last.finished -and (Test-HelperAlive -ProcessId $(if ($last.PSObject.Properties['pid']) { $last.pid }) -Started ([datetime]$last.started))) {
        return "A helper started at $(([datetime]$last.started).ToString('s')) is still running, so another is not started. Close the PowerShell processes, answer any prompt in its window, or wait for it to end."
    }
    return $null
}

# Hands the PowerShell upgrade to the helper, or says why it is not.
# Under a dry run it prints the plan and starts nothing.
function Start-PowerShellHelper {
    param([Parameter(Mandatory)][hashtable]$Row)
    $refusal = Get-HandoffRefusal -Row $Row
    if ($refusal) {
        info $refusal
        return 'skipped'
    }
    $kind = Get-PowerShellInstallKind
    $finish = $Row.ContainsKey('Finish') -and $Row.Finish
    $mode = Get-HelperMode -Row $Row
    $productCode = if ($mode -ne 'MsixToMsix') { Get-MsiProductCode } else { $null }
    $waitSeconds = $script:HELPER_WAIT_SECONDS
    step 'Handing PowerShell to a helper'
    info "$($Row.Id)  $($Row.Version) -> $($Row.Available)"
    if ($finish) {
        info "The MSI build runs and the MSIX build $($Row.Registered) is already registered. The helper skips the install, checks that the MSIX starts, waits for the MSI's pwsh processes to exit, checks it again, and only then removes the MSI."
        if (-not $productCode) { info 'The MSI product code was not found, so the MSI would be kept.' }
    } elseif ($mode -eq 'MsiToMsix') {
        info 'This PowerShell is the MSI build, and winget now carries an MSIX build. The helper installs the MSIX, checks that it starts, and only then removes the MSI.'
        if (-not $productCode) { info 'The MSI product code was not found, so the MSI would be kept.' }
    } else {
        info 'The helper waits for the PowerShell 7 processes to exit, then upgrades it.'
        if ($kind -eq 'msi') { info "Only the MSIX is upgraded. $(Get-KeptMsiText)" }
    }
    info "The helper waits up to $([int]($waitSeconds / 60)) minutes at a time for the PowerShell 7 processes to exit, and its window names each one it waits on."
    $log = Get-HelperLogPath
    $arguments = @('-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', '<helper>', '-Mode', $mode, '-LogPath', "`"$log`"", '-WaitSeconds', "$waitSeconds", '-Winget', "`"$script:WINGET`"")
    if ($Row.Available -match '^\d+(\.\d+){1,3}$') { $arguments += '-TargetVersion', $Row.Available }
    if ($productCode) { $arguments += '-ProductCode', "`"$productCode`"" }
    # Passed on whatever the mode, since the helper writes its log afresh and an MSIX upgrade in between must not lose the record.
    $moving = Get-MoveRecord
    if ($moving) { $arguments += '-Moving', "`"$moving`"" }
    $arguments += '-Owner', "`"$(Get-MoveOwner)`""
    if (-not (Test-CanPrompt)) {
        info 'No one can answer a prompt here, so the helper ends without waiting for a key.'
        $arguments += '-NoPause'
    }
    if ($script:DRY_RUN) {
        Write-Host "  [dry run] powershell.exe $($arguments -join ' ')"
        return 'planned'
    }
    $helper = $null
    try {
        $helper = Write-HelperScript
        $arguments[$arguments.IndexOf('<helper>')] = "`"$helper`""
        Start-HelperProcess -Arguments $arguments
    } catch {
        # No child exists to delete the copy, so it is deleted here.
        if ($helper) { Remove-Item -LiteralPath $helper -Force -ErrorAction SilentlyContinue }
        warn "The PowerShell helper did not start: $($_.Exception.Message)"
        return 'failed'
    }
    info "The helper's outcome is recorded at $log and reported by the next run."
    return 'launched'
}

# --- Re-linking ---

# The registry key and value that turn Developer Mode on, the same pair install-tools.ps1 writes.
$DEVELOPER_MODE_KEY = 'HKLM\SOFTWARE\Microsoft\Windows\CurrentVersion\AppModelUnlock'
$DEVELOPER_MODE_VALUE = 'AllowDevelopmentWithoutDevLicense'

# Whether Developer Mode is on, as true or false, and null where the value could not be read.
# A missing value is off.
# With it on, winget creates a portable package's shortcut in WinGet\Links without administrator.
# Install-tools.ps1 is what turns it on, since this script never writes the registry outside Path.
function Get-DeveloperMode {
    try {
        $key = [Microsoft.Win32.Registry]::LocalMachine.OpenSubKey($script:DEVELOPER_MODE_KEY.Substring(5))
        if ($null -eq $key) { return $false }
        try {
            return ($key.GetValue($script:DEVELOPER_MODE_VALUE, 0) -eq 1)
        } finally {
            $key.Dispose()
        }
    } catch {
        return $null
    }
}

# Where one link leads, or nothing where this host cannot say.
# LinkTarget exists from PowerShell 7.2, so the item's Target is read on an older 7, and the .NET resolver where that has it.
function Get-LinkItemTarget {
    param([Parameter(Mandatory)]$Item)
    foreach ($name in 'LinkTarget', 'Target') {
        if ($Item.PSObject.Properties[$name] -and $Item.$name) { return [string]($Item.$name | Select-Object -First 1) }
    }
    if ($Item.PSObject.Properties['FullName'] -and [IO.File].GetMethod('ResolveLinkTarget')) {
        try {
            $resolved = [IO.File]::ResolveLinkTarget([string]$Item.FullName, $false)
            if ($resolved) { return $resolved.FullName }
        } catch {
            return $null
        }
    }
    return $null
}

# The name and target of every link in a Links directory, nothing where it is absent, and null where it could not be read.
# An unreadable inventory is not an empty one, since reading it as empty would read every linked package as unlinked.
# A link whose target cannot be read here makes the inventory unreadable too, since it could be the one that names a package.
# A function of its own so a test can stand in for the host.
function Get-LinkEntryList {
    param([Parameter(Mandatory)][string]$Links)
    $state = Get-DirectoryState -Path $Links
    if ($state -eq 'missing') { return , @() }
    if ($state -ne 'present') { return $null }
    try {
        $items = @(Get-ChildItem -LiteralPath $Links -Force -ErrorAction Stop)
    } catch {
        return $null
    }
    $entries = @()
    foreach ($item in $items) {
        $target = Get-LinkItemTarget -Item $item
        if ($target) {
            $entries += [pscustomobject]@{ Name = [string]$item.Name; Target = $target }
        } elseif ($item.PSObject.Properties['Attributes'] -and ($item.Attributes -band [IO.FileAttributes]::ReparsePoint)) {
            return $null
        }
    }
    return , $entries
}

# The targets of every link in a Links directory, on the same terms as the entries.
function Get-LinkTargetList {
    param([Parameter(Mandatory)][string]$Links)
    $entries = Get-LinkEntryList -Links $Links
    if ($null -eq $entries) { return $null }
    return , @($entries | ForEach-Object { $_.Target })
}

# Whether winget has linked anything from one package's folder.
# Any link counts, since a command is linked by its alias and a package may hold programs it declares no command for.
# So a package is never reinstalled again for lack of a link that winget does not make.
# The answer is null where the Links directory could not be read, and a caller never reads that as unlinked.
function Test-PackageLinked {
    param([Parameter(Mandatory)][string]$Root)
    foreach ($location in (Get-PackageLocation)) {
        if (-not $Root.StartsWith("$($location.Packages)\", [StringComparison]::OrdinalIgnoreCase)) { continue }
        $targets = Get-LinkTargetList -Links $location.Links
        # A Links directory that could not be read answers null, which is neither linked nor unlinked.
        if ($null -eq $targets) { return $null }
        foreach ($target in $targets) {
            if ($target.StartsWith("$Root\", [StringComparison]::OrdinalIgnoreCase)) { return $true }
        }
    }
    return $false
}

# The portable packages whose own folder is on the user Path, each with whether winget has linked anything from it.
# Winget names the folder <id>_<source>_<suffix>, and an entry may name a subdirectory of it.
# So the id is whatever precedes the source's own name.
# An entry under a folder not named that way is not a winget package.
# Only the user Path under the user's own package root is read, since that is where an unelevated install lands.
function Get-RelinkCandidate {
    $locations = Get-PackageLocation
    if ($locations.Count -eq 0) { return , @() }
    $prefix = "$($locations[0].Packages)\"
    $found = [ordered]@{}
    foreach ($entry in ((Read-PathScope -Scope User).Raw -split ';')) {
        if (-not $entry.Trim()) { continue }
        $target = Get-PathEntryTarget -Entry $entry
        if (-not $target.StartsWith($prefix, [StringComparison]::OrdinalIgnoreCase)) { continue }
        $name = $target.Substring($prefix.Length).Split('\')[0]
        $id = Get-PackageFolderId -Name $name
        if (-not $id) { continue }
        if ($found.Contains($id)) {
            if ($found[$id].Folder -ieq $name) { $found[$id].Entries += $target }
            continue
        }
        # A Path entry whose package folder is gone is a dead entry, which -CleanPath removes, and not a package to reinstall.
        if ((Get-DirectoryState -Path ($prefix + $name)) -ne 'present') { continue }
        $found[$id] = @{ Id = $id; Folder = $name; Entries = @($target); Linked = (Test-PackageLinked -Root ($prefix + $name)) }
    }
    return , @($found.Values)
}

# The installer type winget would pick for a fresh install of one version, or nothing where it printed none.
# That is the type a reinstall under --force gets, since --force hides the installed copy.
# The scope is named as the reinstall names it, since winget filters installers by scope before it picks one.
function Get-InstallerType {
    param([Parameter(Mandatory)][string]$Id, [Parameter(Mandatory)][string]$Version)
    $text = (& winget show --id $Id --exact --source winget --scope user --version $Version --disable-interactivity 2>&1 | Out-String -Width 500)
    if ($LASTEXITCODE -ne 0) { return $null }
    if ($text -match '(?m)^\s*Installer Type:\s*(\S+)') { return $Matches[1].ToLowerInvariant() }
    return $null
}

# The version winget lists for an installed id in the user scope, or nothing where it lists none.
# The scope is named because a package installed in both scopes lists twice, and the machine copy's version is not the one to reinstall.
# Parsed by header offset on the same rule as the upgrade table.
function Get-InstalledVersion {
    param([Parameter(Mandatory)][string]$Id)
    $text = (& winget list --id $Id --exact --scope user --disable-interactivity 2>&1 | Out-String -Width 500)
    if ($LASTEXITCODE -ne 0) { return $null }
    $lines = $text -split "`r?`n"
    $header = $lines | Where-Object { $_ -match '^Name\s+Id\s+Version' } | Select-Object -First 1
    if (-not $header) { return $null }
    $idColumn = $header.IndexOf('Id')
    $versionColumn = $header.IndexOf('Version')
    foreach ($line in $lines) {
        if ($line.Length -le $versionColumn -or $line -match '^Name\s+Id\s+Version') { continue }
        if ($line.Substring($idColumn, $versionColumn - $idColumn).Trim() -cne $Id) { continue }
        return (($line.Substring($versionColumn) -split '\s+')[0]).Trim()
    }
    return $null
}

# Whether a portable package's install folder still holds what winget put there, by comparing it with a fresh download of the same version.
# State is clean, modified with the relative paths that differ, or unknown with the reason it could not be told.
# Every failure is unknown, so a package that could not be checked is never reinstalled over.
# A file only in the install folder was added by the user and does not count.
# A zip is extracted and each file is compared at its own relative path.
# Any other installer type is not compared, since a single program may be installed under another name and no file of it can be matched.
# Every temporary directory is removed in the finally block.
function Test-PackageModified {
    param([Parameter(Mandatory)][string]$Id, [Parameter(Mandatory)][string]$Version, [Parameter(Mandatory)][string]$Folder)
    $root = Join-Path ([IO.Path]::GetTempPath()) "upgrade-host-check-$([guid]::NewGuid().ToString('N'))"
    try {
        $download = Join-Path $root 'download'
        $extract = Join-Path $root 'package'
        New-Item -ItemType Directory -Path $download -Force | Out-Null
        $null = & winget download --id $Id --exact --version $Version --source winget --scope user --skip-dependencies --download-directory $download --disable-interactivity --accept-source-agreements --accept-package-agreements 2>&1 | Out-String
        if ($LASTEXITCODE -ne 0) { return @{ State = 'unknown'; Files = @(); Reason = "winget download exited $(Format-ExitCode -Code $LASTEXITCODE)" } }
        $installers = @(Get-ChildItem -LiteralPath $download -File | Where-Object { $_.Extension -ine '.yaml' })
        if ($installers.Count -ne 1) { return @{ State = 'unknown'; Files = @(); Reason = "the download held $($installers.Count) installer files, so there is no one to compare" } }
        $installer = $installers[0]
        $differing = @()
        if ($installer.Extension -ieq '.zip') {
            Add-Type -AssemblyName System.IO.Compression.FileSystem
            [IO.Compression.ZipFile]::ExtractToDirectory($installer.FullName, $extract)
            $compared = 0
            # Hidden files are listed too, since a changed hidden settings file is still a change.
            # The prefix is read back from the file system, since a short temp path is listed under its long names.
            $base = (Get-Item -LiteralPath $extract).FullName
            foreach ($file in @(Get-ChildItem -LiteralPath $extract -File -Recurse -Force)) {
                $relative = $file.FullName.Substring($base.Length).TrimStart('\', '/')
                $installed = Join-Path $Folder $relative
                if (-not (Test-Path -LiteralPath $installed -PathType Leaf)) { continue }
                $compared++
                if ((Get-FileHash -LiteralPath $file.FullName -Algorithm SHA256).Hash -ne (Get-FileHash -LiteralPath $installed -Algorithm SHA256).Hash) { $differing += $relative }
            }
            if ($compared -eq 0) { return @{ State = 'unknown'; Files = @(); Reason = 'no file of the package is also in the install folder, so nothing could be compared' } }
        } else {
            return @{ State = 'unknown'; Files = @(); Reason = "the installer is a $($installer.Extension) file rather than a zip, which is not one that can be compared" }
        }
        if ($differing.Count -gt 0) { return @{ State = 'modified'; Files = $differing; Reason = '' } }
        return @{ State = 'clean'; Files = @(); Reason = '' }
    } catch {
        return @{ State = 'unknown'; Files = @(); Reason = "the comparison failed: $($_.Exception.Message)" }
    } finally {
        if (Test-Path -LiteralPath $root) {
            try { Remove-Item -LiteralPath $root -Recurse -Force -ErrorAction Stop } catch { warn "The temporary directory $root could not be removed: $($_.Exception.Message)" }
        }
    }
}

function Get-RelinkRecordPath { return (Get-StateFilePath -Name 'relink-no-link.json') }

# A record that is missing or cannot be read is an empty one, which costs at most one more reinstall per package.
function Read-RelinkRecord {
    param([ref]$Problem)
    $record = @{}
    $path = Get-RelinkRecordPath
    if (-not (Test-Path -LiteralPath $path)) { return $record }
    try {
        $data = Get-Content -Raw -LiteralPath $path | ConvertFrom-Json
    } catch {
        $message = "The re-link record at $path could not be read, so every package in it counts as due a reinstall: $($_.Exception.Message)"
        if ($Problem) { $Problem.Value = $message } else { warn $message }
        return $record
    }
    if ($null -eq $data) { return $record }
    foreach ($property in $data.PSObject.Properties) { $record[$property.Name] = [string]$property.Value }
    return $record
}

function Save-RelinkRecord {
    param([hashtable]$Record)
    $path = Get-RelinkRecordPath
    $sorted = [ordered]@{}
    foreach ($id in ($Record.Keys | Sort-Object)) { $sorted[$id] = $Record[$id] }
    $directory = Split-Path -Parent $path
    if (-not (Test-Path -LiteralPath $directory)) { New-Item -ItemType Directory -Path $directory -Force | Out-Null }
    $sorted | ConvertTo-Json | Set-Content -LiteralPath $path -Encoding UTF8
}

# A recorded package is due again once its installed version differs from the one recorded, so a new version gets one attempt.
# Only a recorded package has its version read here, and one whose version cannot be read is due, so the re-link reports why.
# A package that is not recorded is Shadowed rather than due where Find-OtherCopy holds a re-link of it back.
# One such command skips the whole package, since winget reinstalls a package whole.
function Split-RelinkCandidate {
    param([object[]]$Candidates, [hashtable]$Record)
    $due = @()
    $recorded = @()
    $shadowed = @()
    $search = @()
    if (@($Candidates).Count -gt 0) { $search = @((Read-PathScope -Scope Machine).Raw -split ';') + @((Read-PathScope -Scope User).Raw -split ';') }
    foreach ($candidate in $Candidates) {
        if ($Record.ContainsKey($candidate.Id) -and (Get-InstalledVersion -Id $candidate.Id) -ceq $Record[$candidate.Id]) { $recorded += $candidate; continue }
        $root = "$((Get-PackageLocation)[0].Packages)\$($candidate.Folder)"
        $programs = @()
        $copy = $null
        foreach ($entry in $candidate.Entries) {
            $folder = Get-NormalizedFolder -Target $entry
            if ((Get-DirectoryState -Path $folder) -eq 'missing') { continue }
            $files = Get-FolderFile -Path $folder
            if ($null -eq $files) { $copy = @{ Problem = "its folder $folder could not be read. Make it readable and run this again" }; break }
            $programs += @($files | Where-Object { $_ -like '*.exe' } | ForEach-Object { "$folder\$_" })
        }
        if (-not $copy) { $copy = Find-OtherCopy -Program $programs -SearchEntry $search -Root $root -Links (Get-PackageLocation)[0].Links }
        if ($copy) { $copy.Id = $candidate.Id; $shadowed += $copy } else { $due += $candidate }
    }
    return @{ Due = $due; Recorded = $recorded; Shadowed = $shadowed }
}

# Reinstalls each portable package that sits on Path as a folder, so winget creates the shortcut it could not before Developer Mode was on.
# The reinstall is winget install --force at the version already installed, and the three parts of that command are each deliberate.
#   - Install rather than upgrade, because an upgrade of the version already installed finds nothing to do.
#   - --force, because it makes winget search only the source, so the installed copy is not seen and the install is not turned into an upgrade.
#     The files are then replaced in place and nothing is uninstalled first.
#   - --version, because --force also ignores a pin, and this must never move a package that was pinned.
# A package with a process running from it is held back on the same rule as an upgrade.
# A package whose installed version cannot be read is left alone, since the command would then name no version.
# A reinstall that still leaves no link is recorded at its version, and that version is not reinstalled again.
# A manifest may keep its folder on Path by design, so another reinstall at the same version gains nothing.
function Invoke-PackageRelink {
    $all = @((Get-RelinkCandidate) | ForEach-Object { $_ })
    $unreadable = @($all | Where-Object { $null -eq $_.Linked })
    $unlinkedNow = @($all | Where-Object { $_.Linked -eq $false })
    # A package this run just upgraded was installed by the same installer under the same Developer Mode state, so a reinstall gains nothing.
    $upgradedHere = @($unlinkedNow | Where-Object { $_.Id -in $script:UPGRADED_IDS })
    $pending = @($unlinkedNow | Where-Object { $_.Id -notin $script:UPGRADED_IDS })
    $recordProblem = $null
    $record = if ($pending.Count -gt 0) { Read-RelinkRecord -Problem ([ref]$recordProblem) } else { @{} }
    $split = Split-RelinkCandidate -Candidates $pending -Record $record
    $candidates = @($split.Due)
    if ($candidates.Count -eq 0 -and $unreadable.Count -eq 0 -and $upgradedHere.Count -eq 0 -and $split.Recorded.Count -eq 0 -and $split.Shadowed.Count -eq 0) { return }
    if ($candidates.Count -gt 0) { step "Re-linking $($candidates.Count) portable package(s) on Path as a folder" } else { step 'Re-linking portable packages on Path as a folder, none reinstalled' }
    if ($recordProblem) { warn $recordProblem }
    if ($unreadable.Count -gt 0) { info "Not re-linked, since the WinGet\Links directory could not be read: $(($unreadable | ForEach-Object { $_.Id }) -join ', ')" }
    if ($upgradedHere.Count -gt 0) {
        $names = ($upgradedHere | ForEach-Object { $_.Id }) -join ', '
        if ($script:DRY_RUN) { info "Upgraded in this dry run, so not re-linked, and a folder may stay on Path: $names" } else { info "Upgraded but still not linked (a manifest may keep its folder on Path by design): $names" }
        if ((Get-DeveloperMode) -ne $true) { info 'Developer Mode is not on, which also leaves a portable package unlinked. Run install-tools.ps1 -Install, which turns it on.' }
    }
    if ($split.Recorded.Count -gt 0) {
        info "Not re-linked (a reinstall at the installed version left its folder on Path before, and a new version gets one more attempt): $(($split.Recorded | ForEach-Object { $_.Id }) -join ', ')"
        info "  To reinstall one again at this version, remove its entry from $(Get-RelinkRecordPath)"
    }
    $taken = @($split.Shadowed | Where-Object { -not $_.Problem -and $_.Shortcut })
    if ($taken.Count -gt 0) {
        info "Not re-linked, $($taken.Count) package(s) where a re-link would replace a shortcut or file in WinGet\Links that is not theirs:"
        foreach ($copy in $taken) {
            info "  $($copy.Id)"
            if ($copy.Target) {
                info "    The shortcut $($copy.Shortcut) leads to $($copy.Target), so it belongs to another package, and a re-link would replace it"
                info "    Two packages provide $($copy.Name), so decide which of them to keep"
            } else {
                info "    $($copy.Shortcut) is not a shortcut of this package, and a re-link would replace it"
                info "    Decide whether to keep that file"
            }
        }
    }
    $copies = @($split.Shadowed | Where-Object { -not $_.Problem -and -not $_.Shortcut })
    if ($copies.Count -gt 0) {
        info "Not re-linked, $($copies.Count) package(s) with another copy of a command:"
        foreach ($copy in $copies) {
            info "  $($copy.Id)"
            $lead = if ($copy.RunsToday) { "Runs today as $($copy.Name)" } else { "Would run as $($copy.Name) if winget dropped this package's folder from Path" }
            info "    ${lead}: $($copy.Other)"
            info "    This package's: $($copy.Own)"
            foreach ($line in (Get-CopyAdvice -Copy $copy)) { info "    $line" }
        }
    }
    $doubts = @($split.Shadowed | Where-Object { $_.Problem })
    if ($doubts.Count -gt 0) {
        info "Not re-linked, $($doubts.Count) package(s) where another copy of a command could not be ruled out:"
        foreach ($doubt in $doubts) { info "  $($doubt.Id): $($doubt.Problem)" }
    }
    if ($candidates.Count -eq 0) { return }
    if ((Get-DeveloperMode) -ne $true) {
        info 'Developer Mode is not on, so an unelevated winget could not create their shortcuts and nothing is re-linked. Run install-tools.ps1 -Install, which turns it on.'
        return
    }
    $relinked = @()
    $held = @()
    $unread = @()
    $failed = @()
    $unlinked = @()
    $unverified = @()
    $wrongType = @()
    $modified = @()
    $unchecked = @()
    if ($script:DRY_RUN) { info 'Before each reinstall, the package is downloaded and compared with its install folder, and a modified one is skipped. Nothing is downloaded in a dry run.' }
    $locations = Get-PackageLocation
    $prefix = "$($locations[0].Packages)\"
    foreach ($candidate in $candidates) {
        $holders = Get-PortableHolder -Id $candidate.Id
        if ($holders.Count -gt 0) { $held += @{ Id = $candidate.Id; Holders = $holders }; continue }
        $version = Get-InstalledVersion -Id $candidate.Id
        # A version cell that is a range or Unknown names no version, so it is not passed to --version.
        if (-not $version -or $version -notmatch '^\d') { $unread += $candidate.Id; continue }
        # --force hides the installed copy, so winget picks an installer as for a fresh install.
        # A manifest that also offers another installer type could then put a second, non-portable copy beside this one.
        $type = Get-InstallerType -Id $candidate.Id -Version $version
        if ($type -notin @('portable', 'zip')) { $wrongType += "$($candidate.Id) ($(if ($type) { $type } else { 'type unknown' }))"; continue }
        # --force overrides winget's own guard against replacing a portable install whose files changed, so the check is made here first.
        if (-not $script:DRY_RUN) {
            $check = Test-PackageModified -Id $candidate.Id -Version $version -Folder "$($prefix)$($candidate.Folder)"
            if ($check.State -eq 'modified') { $modified += @{ Id = $candidate.Id; Version = $version; Files = @($check.Files) }; continue }
            if ($check.State -ne 'clean') { $unchecked += "$($candidate.Id) ($($check.Reason))"; continue }
        }
        # The scope is named because every candidate is a user copy, and a winget setting preferring machine scope would otherwise install a second one.
        $code = run -Command 'winget' -Arguments @('install', '--id', $candidate.Id, '--exact', '--source', 'winget', '--scope', 'user', '--version', $version, '--force', '--disable-interactivity', '--accept-source-agreements', '--accept-package-agreements', '--silent')
        if ($code -ne 0) { $failed += @{ Id = $candidate.Id; Code = $code }; continue }
        # A success that left no link is reported apart, since winget can still fall back to the folder on Path.
        if (-not $script:DRY_RUN) {
            $linked = Test-PackageLinked -Root "$($prefix)$($candidate.Folder)"
            if ($null -eq $linked) { $unverified += $candidate.Id; continue }
            if (-not $linked) { $unlinked += $candidate.Id; $record[$candidate.Id] = $version; continue }
            $record.Remove($candidate.Id)
        }
        $relinked += $candidate.Id
    }
    if (-not $script:DRY_RUN -and ($unlinked.Count -gt 0 -or $relinked.Count -gt 0)) { Save-RelinkRecord -Record $record }
    $verb = if ($script:DRY_RUN) { 'Would re-link' } else { 'Re-linked' }
    info "${verb}: $($relinked.Count)$(if ($relinked.Count -gt 0) { '  ' + ($relinked -join ', ') })"
    info "Held back (in use): $($held.Count)"
    foreach ($package in $held) {
        info "  $($package.Id)"
        foreach ($holder in $package.Holders) { info "    $($holder.Name) (process $($holder.Id)), started by $($holder.Parent)" }
        info '    Stop them and run this again.'
    }
    if ($unlinked.Count -gt 0) { info "Reinstalled but still not linked (a manifest may keep its folder on Path by design), so not reinstalled again at this version: $($unlinked -join ', ')" }
    if ($unverified.Count -gt 0) { info "Reinstalled, but the WinGet\Links directory could not be read to confirm a link: $($unverified -join ', ')" }
    if ($wrongType.Count -gt 0) { info "Left alone (installer type is not portable or zip, or could not be read): $($wrongType -join ', ')" }
    if ($unread.Count -gt 0) { info "Left alone (installed version could not be read): $($unread -join ', ')" }
    if ($unchecked.Count -gt 0) { info "Left alone (whether its files were modified could not be checked): $($unchecked -join '; ')" }
    if ($modified.Count -gt 0) {
        info "Not reinstalled, $($modified.Count) package(s) modified since winget installed it, so a reinstall would overwrite its changed files:"
        foreach ($package in $modified) {
            info "  $($package.Id)"
            info "    Changed: $($package.Files -join ', ')"
            info "    To reinstall anyway: winget install --id $($package.Id) --exact --source winget --scope user --force --version $($package.Version)"
        }
    }
    info "Failed: $($failed.Count)"
    foreach ($row in $failed) { info "  $($row.Id)  winget exited $(Format-ExitCode -Code $row.Code)" }
    if ($relinked.Count -gt 0) { info 'Run -CleanPath to remove any Path entry left behind that these no longer need.' }
    if ($failed.Count -gt 0) { warn "$($failed.Count) package(s) did not re-link" }
}

function Invoke-WslUpdate {
    step 'Updating the WSL platform'
    if (-not (Get-Command wsl.exe -ErrorAction SilentlyContinue)) {
        warn 'wsl.exe not found, so there is no WSL platform to update'
        return
    }
    Assert-DockerStopped
    info 'This restarts every distribution, so anything running inside one is stopped'
    $code = run -Command 'wsl.exe' -Arguments '--update'
    if ($code -ne 0) { warn "wsl --update exited $code" }
}

function Invoke-Upgrade {
    log "Host: $(Get-HostDescription)"
    log "Mode: $($script:MODE)$(if ($script:DRY_RUN) { ' (dry run)' })"

    # The guard runs before the prompt, so a run that cannot finish says so rather than asking first and refusing after.
    if ($script:MODE -in @('wsl', 'all')) { Assert-DockerStopped }

    if (-not (confirm 'Upgrade this host?')) { die 'Declined' }

    # A Ctrl+C runs the finally block and no catch block, so an abort is told from a failure by this flag.
    $aborted = $true
    try {
        if ($script:MODE -in @('packages', 'all')) {
            Show-HelperOutcome
            Invoke-PackageUpgrade
            # After the upgrades, because an upgraded portable package is linked by winget itself where Developer Mode is on.
            Invoke-PackageRelink
        }
        if ($script:MODE -in @('wsl', 'all')) {
            # The WSL action ends the run with exit where Docker has started since the first check, and exit runs finally with no catch.
            # That refusal is a failure to carry on from and not an abort, so the flag is cleared first.
            if ((Get-DockerProcess).Count -gt 0) { $aborted = $false }
            Invoke-WslUpdate
        }

        # After the packages rather than before, because a package move is what grows Path.
        Write-PathLengthWarning
        $aborted = $false
    } catch {
        $aborted = $false
        throw
    } finally {
        # Last, and even when an action above failed, since the summary has already promised the hand-off.
        # An abort is not a failure to carry on from, so nothing is handed to the helper then.
        if (-not $aborted) { Invoke-PowerShellHandoff }
    }

    step 'Done'
}

# --- Entry ---

# PowerShell records which switches were given and not the order they came in, so two actions is a refusal rather than the last one winning.
# Refusing is also the better answer: an action silently discarded is one the caller believes ran.
function Resolve-Mode {
    $given = @($script:ACTIONS.Keys | Where-Object { $script:ACTIONS[$_] })
    if ($given.Count -gt 1) { die "More than one action given ($($given -join ', ')), name one" }
    if ($given.Count -eq 0) { return 'packages' }
    return $given[0]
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
    $script:MODE = Resolve-Mode
    Test-HostSupported

    switch ($script:MODE) {
        'status' { Show-Status }
        'cleanpath' { Invoke-PathCleanup }
        default { Invoke-Upgrade }
    }
}

Invoke-WithUtf8Console { main }
