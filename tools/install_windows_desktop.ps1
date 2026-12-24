# Install a per-user Start menu shortcut to this MyAI checkout.
# ProgramsPath is intended for isolated testing; normal use discovers Windows' folder.
param(
    [string]$ProgramsPath = [Environment]::GetFolderPath('Programs'),
    [string]$InstalledLauncher = ''
)

$ErrorActionPreference = 'Stop'
try {
    if ([string]::IsNullOrWhiteSpace($ProgramsPath) -or -not [IO.Path]::IsPathRooted($ProgramsPath)) {
        throw 'Der Programme-Ordner muss ein absoluter Pfad sein.'
    }
    $root = Split-Path -Parent $PSScriptRoot
    $launcher = Join-Path $root 'start_myai.cmd'
    $name = 'MyAI.lnk'
    $icon = Join-Path $root 'myai\web\icons\myai.ico'
    # The installed starter hands over to a program without a window and ends at once.
    $minimized = 7
    if ($InstalledLauncher) {
        if (-not [IO.Path]::IsPathRooted($InstalledLauncher)) { throw 'Der Starterpfad muss absolut sein.' }
        $launcher = $InstalledLauncher
        $root = Split-Path -Parent $launcher
        $name = 'MyAI (installiert).lnk'
        $icon = Join-Path $root 'myai.ico'
    }
    if (-not [IO.File]::Exists($launcher)) {
        throw "Der MyAI-Starter fehlt: $launcher"
    }
    $destination = Join-Path $ProgramsPath $name
    $shell = New-Object -ComObject WScript.Shell
    if (Test-Path -LiteralPath $destination) {
        $existing = Get-Item -LiteralPath $destination -Force
        if (($existing.Attributes -band [IO.FileAttributes]::ReparsePoint) -or $existing.PSIsContainer) {
            throw "Eintrag bereits vorhanden und nicht identisch: $destination"
        }
        $shortcut = $shell.CreateShortcut($destination)
        if ($shortcut.TargetPath -ne $launcher -or $shortcut.WorkingDirectory -ne $root -or
            $shortcut.Arguments -ne '' -or $shortcut.Description -ne 'Lokalen MyAI-Assistenten starten') {
            throw "Eintrag bereits vorhanden und nicht identisch: $destination"
        }
        $changed = $false
        if ($InstalledLauncher -and $shortcut.WindowStyle -ne $minimized) {
            # The entry of an earlier release: the same one, only with a visible terminal window.
            $shortcut.WindowStyle = $minimized
            $changed = $true
        }
        # ',0' is no icon of its own; another myai.ico is an outdated path. An icon the user chose stays.
        if ([IO.File]::Exists($icon) -and $shortcut.IconLocation -ne "$icon,0" -and
            ($shortcut.IconLocation -eq ',0' -or $shortcut.IconLocation -like '*\myai.ico,*')) {
            $shortcut.IconLocation = "$icon,0"
            $changed = $true
        }
        if ($changed) { $shortcut.Save() }
        Write-Host "MyAI ist bereits im Startmenue eingerichtet: $destination"
        exit 0
    }
    [IO.Directory]::CreateDirectory($ProgramsPath) | Out-Null
    $temporary = Join-Path $ProgramsPath ('.myai-' + [Guid]::NewGuid().ToString('N') + '.lnk')
    try {
        $shortcut = $shell.CreateShortcut($temporary)
        $shortcut.TargetPath = $launcher
        $shortcut.WorkingDirectory = $root
        if ($InstalledLauncher) { $shortcut.WindowStyle = $minimized }
        $shortcut.Description = 'Lokalen MyAI-Assistenten starten'
        if ([IO.File]::Exists($icon)) { $shortcut.IconLocation = "$icon,0" }
        $shortcut.Save()
        # File.Move refuses to replace a destination created concurrently.
        [IO.File]::Move($temporary, $destination)
    } finally {
        if ([IO.File]::Exists($temporary)) { [IO.File]::Delete($temporary) }
    }
    Write-Host "MyAI-Eintrag angelegt: $destination"
    if (-not $InstalledLauncher) {
        Write-Host 'Der Eintrag verwendet diesen Arbeitsordner und benoetigt die Windows-Einrichtung.'
    }
    exit 0
} catch {
    [Console]::Error.WriteLine("Einrichtung fehlgeschlagen: $_")
    exit 1
}
