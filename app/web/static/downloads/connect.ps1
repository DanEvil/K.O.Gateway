param(
    [Parameter(Mandatory = $true)]
    [string]$SubUrl
)

$ErrorActionPreference = 'Stop'

# Core URL is rendered by the server with the active subscription domain.
# If the raw template is ever served, derive the host from the personal link.
$CoreDownloadUrl = "__PS_BASE__/static/downloads/sing-box-windows.zip"
if (-not $CoreDownloadUrl -or $CoreDownloadUrl -like '*__PS_BASE__*') {
    $CoreDownloadUrl = ([uri]$SubUrl).GetLeftPart([System.UriPartial]::Authority) + '/static/downloads/sing-box-windows.zip'
}

$WorkDir = Join-Path $env:LOCALAPPDATA 'WDTT'
New-Item -ItemType Directory -Force -Path $WorkDir | Out-Null
$zipPath = Join-Path $WorkDir 'sing-box.zip'
$cfgPath = Join-Path $WorkDir 'config.json'

$ProxyKey = 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Internet Settings'

function Get-ProxyState {
    $state = @{ Enable = 0; Server = $null; AutoConfig = $null }
    try {
        $props = Get-ItemProperty -Path $ProxyKey -ErrorAction Stop
        $state.Enable = [int]$props.ProxyEnable
        $state.Server = $props.ProxyServer
        $state.AutoConfig = $props.AutoConfigURL
    } catch { }
    return $state
}

function Set-WinInetRefresh {
    try {
        Add-Type -Namespace WDTT -Name WinInet -MemberDefinition @'
[System.Runtime.InteropServices.DllImport("wininet.dll", SetLastError = true)]
public static extern bool InternetSetOption(System.IntPtr hInternet, int dwOption, System.IntPtr lpBuffer, int dwBufferLength);
'@ -ErrorAction Stop
        [void][WDTT.WinInet]::InternetSetOption([IntPtr]::Zero, 39, [IntPtr]::Zero, 0)
        [void][WDTT.WinInet]::InternetSetOption([IntPtr]::Zero, 37, [IntPtr]::Zero, 0)
    } catch { }
}

function Restore-Proxy {
    param([hashtable]$State)
    if ($null -eq $State) { return }
    try {
        Set-ItemProperty -Path $ProxyKey -Name ProxyEnable -Value ([int]$State.Enable) -ErrorAction Stop
        if ($null -ne $State.Server) {
            Set-ItemProperty -Path $ProxyKey -Name ProxyServer -Value ([string]$State.Server) -ErrorAction Stop
        } else {
            Remove-ItemProperty -Path $ProxyKey -Name ProxyServer -ErrorAction SilentlyContinue
        }
        if ($null -ne $State.AutoConfig) {
            Set-ItemProperty -Path $ProxyKey -Name AutoConfigURL -Value ([string]$State.AutoConfig) -ErrorAction Stop
        } else {
            Remove-ItemProperty -Path $ProxyKey -Name AutoConfigURL -ErrorAction SilentlyContinue
        }
        Set-WinInetRefresh
        Write-Host 'System proxy restored.' -ForegroundColor DarkGray
    } catch {
        Write-Host 'Could not restore the system proxy automatically.' -ForegroundColor Yellow
        Write-Host 'Check Settings > Network > Proxy manually.' -ForegroundColor Yellow
    }
}

Write-Host '[1/3] Downloading sing-box core...' -ForegroundColor Cyan
Invoke-WebRequest -Uri $CoreDownloadUrl -OutFile $zipPath -UseBasicParsing
Expand-Archive -Path $zipPath -DestinationPath $WorkDir -Force
$exe = Get-ChildItem -Path $WorkDir -Recurse -Filter 'sing-box.exe' | Select-Object -First 1
if (-not $exe) { throw 'sing-box.exe was not found in the downloaded archive.' }

Write-Host '[2/3] Fetching personal config...' -ForegroundColor Cyan
$config = Invoke-RestMethod -Uri $SubUrl -UseBasicParsing

$isAdmin = ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole(
    [Security.Principal.WindowsBuiltInRole]::Administrator
)
if (-not $isAdmin) {
    # No admin rights: drop TUN, keep mixed-in with set_system_proxy.
    $config.inbounds = @($config.inbounds | Where-Object { $_.type -ne 'tun' })
    Write-Host 'No admin rights: system proxy mode on 127.0.0.1:2080 (TUN skipped).' -ForegroundColor Yellow
    Write-Host 'Run this command from an elevated PowerShell for full TUN mode.' -ForegroundColor Yellow
}

$config | ConvertTo-Json -Depth 64 | Set-Content -Path $cfgPath -Encoding UTF8

$proxyState = Get-ProxyState

Write-Host '[3/3] Tunnel is up. Press Ctrl+C to disconnect.' -ForegroundColor Green
try {
    & $exe.FullName run -c $cfgPath
} finally {
    # sing-box sets the system proxy itself; restore the previous registry state
    # even when the process is interrupted with Ctrl+C.
    Restore-Proxy -State $proxyState
}
