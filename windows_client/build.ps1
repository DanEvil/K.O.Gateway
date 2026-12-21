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

# CRT линкуем статически: KOGateway.exe не должен требовать VCRUNTIME140.dll
# и Visual C++ Redistributable на чистой Windows. Конфиг лежит в .cargo\config.toml,
# но RUSTFLAGS из окружения перекрывает его, поэтому дублируем явно.
$crtFlag = "-C target-feature=+crt-static"
if ([string]::IsNullOrWhiteSpace($env:RUSTFLAGS)) {
    $env:RUSTFLAGS = $crtFlag
} elseif ($env:RUSTFLAGS -notmatch 'crt-static') {
    $env:RUSTFLAGS = "$($env:RUSTFLAGS) $crtFlag"
}

cargo build --release
if ($LASTEXITCODE -ne 0) { throw "cargo build failed" }

$exe = Join-Path $PSScriptRoot "target\release\KOGateway.exe"
if (-not (Test-Path $exe)) { throw "KOGateway.exe not found" }

# Проверяем импорт таблицы: зависимость от динамической CRT недопустима.
$dumpbin = Get-Command dumpbin.exe -ErrorAction SilentlyContinue
if ($dumpbin) {
    $deps = (& $dumpbin.Source /dependents $exe | Out-String)
} else {
    $deps = [Text.Encoding]::ASCII.GetString([IO.File]::ReadAllBytes($exe))
}
if ($deps -match '(?im)^\s*(VCRUNTIME\d*\.dll|MSVCP\d*\.dll|api-ms-win-crt-[^"\s]*|ucrtbase\.dll)' -or
    $deps -match 'VCRUNTIME140|api-ms-win-crt-') {
    throw "KOGateway.exe всё ещё зависит от динамической CRT (VCRUNTIME/ucrt)."
}

New-Item -ItemType Directory -Force -Path $OutDir | Out-Null
Copy-Item $exe (Join-Path $OutDir "KOGateway.exe") -Force
$size = [math]::Round((Get-Item (Join-Path $OutDir "KOGateway.exe")).Length / 1MB, 2)
Write-Host "Готово: $OutDir\KOGateway.exe ($size МиБ, CRT статически)"
