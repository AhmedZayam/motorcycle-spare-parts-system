$ErrorActionPreference = "Stop"

$Project = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $Project

Write-Host "`n===== MSPS ALL-USERS WINDOWS INSTALLER BUILD ====="

$Dist = Join-Path $Project "dist\MotorcycleSpareParts"
$Exe = Join-Path $Dist "MotorcycleSpareParts.exe"
$Internal = Join-Path $Dist "_internal"
$Template = Join-Path $Internal "database\shop_collective_template_v204.db"
$Iss = Join-Path $Project "MSPS_Collective_Setup.iss"

if (!(Test-Path $Exe)) {
    throw "Standalone executable not found. Run Build_MSPS_Standalone.ps1 first."
}
if (!(Test-Path $Internal -PathType Container)) {
    throw "PyInstaller _internal folder is missing."
}
if (!(Test-Path $Template)) {
    throw "Sanitized schema-204 database template is missing from the standalone build."
}
if (!(Test-Path $Iss)) {
    throw "MSPS_Collective_Setup.iss is missing."
}

Write-Host "`n===== PUBLIC PACKAGE CONTENTS PREFLIGHT ====="
$ForbiddenNames = @(
    "shop.db",
    "shop_collective_candidate_v204.db",
    "shop_collective_test_v204.db",
    "shop_collective_import_test_v204_20261202_232602.db"
)
$Unexpected = @(
    Get-ChildItem $Dist -Recurse -File | Where-Object {
        ($ForbiddenNames -contains $_.Name) -or
        ($_.Name -like "*.msbk") -or
        ($_.Name -like "*.db-wal") -or
        ($_.Name -like "*.db-shm")
    }
)
if ($Unexpected.Count -gt 0) {
    $Unexpected | Select-Object FullName | Format-Table -AutoSize
    throw "Potential business/test database or encrypted backup found in dist. Stop and inspect before packaging."
}

Write-Host "Executable: PASS"
Write-Host "Bundled sanitized database template: PASS"
Write-Host "Forbidden business/test databases and backups: NONE"

$Candidates = @(
    "${env:ProgramFiles(x86)}\Inno Setup 6\ISCC.exe",
    "$env:ProgramFiles\Inno Setup 6\ISCC.exe",
    "$env:LOCALAPPDATA\Programs\Inno Setup 6\ISCC.exe"
)

$ISCC = $Candidates |
    Where-Object { $_ -and (Test-Path $_) } |
    Select-Object -First 1

if (!$ISCC) {
    $Command = Get-Command "ISCC.exe" -ErrorAction SilentlyContinue
    if ($Command) { $ISCC = $Command.Source }
}

if (!$ISCC) {
    throw "Inno Setup 6 compiler (ISCC.exe) was not found. Install Inno Setup 6 on this developer computer. Customers will NOT need Inno Setup."
}

Write-Host "`nCompiler: $ISCC"
& $ISCC $Iss
if ($LASTEXITCODE -ne 0) {
    throw "Inno Setup compilation failed with exit code $LASTEXITCODE."
}

$Installer = Join-Path $Project "installer_output\MotorcycleSpareParts_Setup.exe"
if (!(Test-Path $Installer)) {
    throw "Expected installer output was not created: $Installer"
}

$Hash = (Get-FileHash $Installer -Algorithm SHA256).Hash
$SizeMB = [math]::Round((Get-Item $Installer).Length / 1MB, 2)

Write-Host "`n===== INSTALLER BUILD VERIFICATION ====="
Write-Host "Installer: $Installer"
Write-Host "Size (MB): $SizeMB"
Write-Host "SHA-256: $Hash"
Write-Host "`nALL-USERS WINDOWS INSTALLER BUILD PASS"
