# Spokin uninstaller: stops the app and removes its shortcuts.
# Asks before deleting settings and the app environment. Your downloaded speech models
# (in the Hugging Face cache) are left alone.
$ErrorActionPreference = 'Stop'
$here = Split-Path -Parent $MyInvocation.MyCommand.Path

Write-Host '==> Stopping the app' -ForegroundColor Cyan
Get-CimInstance Win32_Process -Filter "Name like 'python%'" |
    Where-Object { $_.CommandLine -match 'ptt_dictation' } |
    ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }

Write-Host '==> Removing shortcuts' -ForegroundColor Cyan
foreach ($lnk in @(
        (Join-Path ([Environment]::GetFolderPath('Programs')) 'Spokin.lnk'),
        (Join-Path ([Environment]::GetFolderPath('Startup')) 'Spokin.lnk'),
        (Join-Path ([Environment]::GetFolderPath('Programs')) 'Push-to-Talk Dictation.lnk'),
        (Join-Path ([Environment]::GetFolderPath('Startup')) 'Push-to-Talk Dictation.lnk'))) {
    if (Test-Path $lnk) { Remove-Item $lnk -Force; Write-Host "removed $lnk" }
}

$settings = Join-Path $env:APPDATA 'ptt-dictation'
if (Test-Path $settings) {
    $a = Read-Host "Delete your settings and log in $settings ? [y/N]"
    if ($a -match '^[Yy]') { Remove-Item $settings -Recurse -Force; Write-Host 'settings deleted' }
}
$venv = Join-Path $here '.venv'
if (Test-Path $venv) {
    $a = Read-Host "Delete the app environment in $venv ? [y/N]"
    if ($a -match '^[Yy]') { Remove-Item $venv -Recurse -Force; Write-Host 'environment deleted' }
}
Write-Host 'Done. You can delete this folder to remove the app files.'
