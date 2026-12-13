param(
    [string]$OutDir = "dist"
)

$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot

# MSVC linker (link.exe) живёт внутри Visual Studio и не попадает в PATH.
# Ищем vcvars64.bat и подмешиваем окружение, иначе cargo падает на старте.
if (-not (Get-Command link.exe -ErrorAction SilentlyContinue)) {
    $vcvars = Get-ChildItem "C:\Program Files\Microsoft Visual Studio\*\*\VC\Auxiliary\Build\vcvars64.bat" -ErrorAction SilentlyContinue |
        Sort-Object FullName -Descending | Select-Object -First 1
    if (-not $vcvars) {
        throw "vcvars64.bat не найден. Установите Visual Studio Build Tools с компонентом C++."
    }
    Write-Host "Окружение MSVC: $($vcvars.FullName)"
    $envDump = cmd /c "call ""$($vcvars.FullName)"" >nul && set"
    foreach ($line in $envDump) {
        if ($line -match '^([^=]+)=(.*)$') {
            Set-Item -Path "Env:$($matches[1])" -Value $matches[2] -ErrorAction SilentlyContinue
        }
    }
    if (-not (Get-Command link.exe -ErrorAction SilentlyContinue)) {
        throw "link.exe всё ещё недоступен после vcvars64."
    }
}

cargo build --release
if ($LASTEXITCODE -ne 0) { throw "cargo build failed" }

$exe = Join-Path $PSScriptRoot "target\release\KOGateway.exe"
if (-not (Test-Path $exe)) { throw "KOGateway.exe not found" }

New-Item -ItemType Directory -Force -Path $OutDir | Out-Null
Copy-Item $exe (Join-Path $OutDir "KOGateway.exe") -Force
$size = [math]::Round((Get-Item (Join-Path $OutDir "KOGateway.exe")).Length / 1MB, 2)
Write-Host "Готово: $OutDir\KOGateway.exe ($size МиБ)"
