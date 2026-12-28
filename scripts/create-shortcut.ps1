[CmdletBinding()]
param([switch]$Minimized, [switch]$Force)

$ErrorActionPreference = 'Stop'
$root = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot '..')).Path
$pythonw = Join-Path $root '.venv\Scripts\pythonw.exe'
$launcher = Join-Path $root 'launch_panel.pyw'
if (-not (Test-Path -LiteralPath $pythonw -PathType Leaf)) {
    throw 'Create the project virtual environment and install requirements first.'
}
$desktop = [Environment]::GetFolderPath('DesktopDirectory')
if (-not $desktop -or -not (Test-Path -LiteralPath $desktop -PathType Container)) {
    throw 'Could not locate the current user desktop.'
}
$link = Join-Path $desktop 'VPS Tunnel Panel.lnk'
if ((Test-Path -LiteralPath $link) -and -not $Force) {
    throw 'Shortcut already exists; pass -Force to replace it.'
}
$shell = New-Object -ComObject WScript.Shell
$shortcut = $shell.CreateShortcut($link)
$shortcut.TargetPath = $pythonw
$shortcut.Arguments = '"' + $launcher + '"'
if ($Minimized) { $shortcut.Arguments += ' --minimized' }
$shortcut.WorkingDirectory = $root
$shortcut.Description = 'VPS Tunnel Panel (no console; notification area controls)'
$icon = Join-Path $root 'assets\vps-tunnel-panel.ico'
if (Test-Path -LiteralPath $icon -PathType Leaf) { $shortcut.IconLocation = "$icon,0" }
$shortcut.Save()
Write-Host 'Created VPS Tunnel Panel shortcut on your desktop.'
