# Dot-source this file to apply proxy variables to the current PowerShell session.
[CmdletBinding()]
param(
    [AllowNull()][AllowEmptyString()][string]$NoProxy = $null,
    [switch]$Verify,
    [switch]$Clear
)

$proxyNames = @('HTTP_PROXY', 'HTTPS_PROXY', 'ALL_PROXY', 'NO_PROXY')
if ([Environment]::OSVersion.Platform -ne [PlatformID]::Win32NT) {
    $proxyNames += @('http_proxy', 'https_proxy', 'all_proxy', 'no_proxy')
}
if ($Clear) {
    foreach ($proxyName in $proxyNames) {
        [Environment]::SetEnvironmentVariable($proxyName, $null, 'Process')
    }
    Write-Host '[vps-proxy-env] Cleared current-session proxy variables.'
    return
}

$panelPython = Join-Path $PSScriptRoot '..\.venv\Scripts\python.exe'
if (-not (Test-Path -LiteralPath $panelPython -PathType Leaf)) {
    throw 'Set up the panel virtual environment first.'
}
$proxyJson = & $panelPython -B (Join-Path $PSScriptRoot 'run_cli.py') proxy-info
if ($LASTEXITCODE -ne 0) { throw 'Could not read panel configuration.' }
$proxyInfo = $proxyJson | ConvertFrom-Json
$effectiveNoProxy = [string]$proxyInfo.no_proxy
if ($PSBoundParameters.ContainsKey('NoProxy')) {
    $effectiveNoProxy = ([string]$NoProxy).Trim()
}
foreach ($proxyName in $proxyNames) {
    $proxyValue = if ($proxyName -ieq 'NO_PROXY') { $effectiveNoProxy } else { [string]$proxyInfo.proxy }
    [Environment]::SetEnvironmentVariable($proxyName, $proxyValue, 'Process')
}
Write-Host "[vps-proxy-env] Active for current session: $($proxyInfo.proxy)"

if ($Verify) {
    $exitJson = & $panelPython -B (Join-Path $PSScriptRoot 'run_cli.py') verify
    if ($LASTEXITCODE -ne 0) { Write-Warning 'Exit check failed.'; return }
    $exitResult = $exitJson | ConvertFrom-Json
    if ($exitResult.status -eq 'matched' -or $exitResult.status -eq 'observed') {
        Write-Host "Observed exit IP: $($exitResult.ip) [$($exitResult.status)]"
    } elseif ($exitResult.status -eq 'mismatch') {
        Write-Warning "Exit IP mismatch: $($exitResult.ip) (expected $($exitResult.expected_ip))."
    } else {
        Write-Warning 'Exit IP check failed; verify that the tunnel is running.'
    }
}
