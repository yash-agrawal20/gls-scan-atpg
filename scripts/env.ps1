# Dot-source from the repo:   . .\scripts\env.ps1
#
# 1. The real repo path contains an apostrophe (Winter'26). ABC (inside Yosys) and POSIX shells
#    treat it as a quote, so all work runs through an apostrophe-free directory junction
#    ($env:GLS_LINK, default %USERPROFILE%\dv-tools\gls-scan-atpg). It is created on first use
#    (no admin needed); deleting the junction never touches the repo.
# 2. Puts the OSS CAD Suite (Yosys, Icarus, Verilator, sby, eqy, GTKWave) first in PATH.
#    Override its location with $env:OSS_CAD_SUITE.
# 3. Activates the project venv (cocotb) and cd's into the junction.
$Real  = Split-Path -Parent $PSScriptRoot
$Link  = if ($env:GLS_LINK) { $env:GLS_LINK } else { "$env:USERPROFILE\dv-tools\gls-scan-atpg" }
if ($Link.Contains("'")) { throw "GLS_LINK must not contain an apostrophe: $Link" }
if (-not (Test-Path $Link)) {
    New-Item -ItemType Junction -Path $Link -Target $Real | Out-Null
    Write-Host "created junction $Link -> $Real"
}
$Suite = if ($env:OSS_CAD_SUITE) { $env:OSS_CAD_SUITE } else { "$env:USERPROFILE\dv-tools\oss-cad-suite" }
if (-not (Test-Path "$Suite\bin\yosys.exe")) { throw "OSS CAD Suite not found at $Suite (set `$env:OSS_CAD_SUITE)" }
$env:OSS_CAD_SUITE = $Suite
$env:GLS_ROOT = $Link
if (-not ($env:PATH.StartsWith("$Suite\bin;"))) { $env:PATH = "$Suite\bin;$Suite\lib;$env:PATH" }
# `verilator` in the suite is a Perl wrapper PowerShell cannot run; verilator_bin needs VERILATOR_ROOT.
$env:VERILATOR_ROOT = "$Suite\share\verilator"
function global:verilator { & "$env:OSS_CAD_SUITE\bin\verilator_bin.exe" @args }
Set-Location $Link
. "$Link\.venv\Scripts\Activate.ps1"
Write-Host "gls-scan-atpg env: root=$Link  suite=$Suite"
