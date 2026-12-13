param([string]$Ico = (Join-Path $PSScriptRoot 'kogateway.ico'), [string]$Out = (Join-Path $PSScriptRoot 'preview-256.png'))
$b = [IO.File]::ReadAllBytes($Ico)
$n = [BitConverter]::ToUInt16($b, 4)
$entry = 6 + 16 * ($n - 1)
$len = [BitConverter]::ToUInt32($b, $entry + 8)
$off = [BitConverter]::ToUInt32($b, $entry + 12)
$data = New-Object byte[] $len
[Array]::Copy($b, [int]$off, $data, 0, [int]$len)
[IO.File]::WriteAllBytes($Out, $data)
Write-Host "frames=$n size=$len -> $Out"
