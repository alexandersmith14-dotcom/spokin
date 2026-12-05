# Spokin installer (Windows). Run install.cmd, or:
#   powershell -ExecutionPolicy Bypass -File install.ps1 [-NoLaunch] [-NoShortcuts]
param(
    [switch]$NoLaunch,     # do not start the app at the end
    [switch]$NoShortcuts   # do not create Start menu / sign-in shortcuts (used for testing)
)
$ErrorActionPreference = 'Stop'
$here = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $here

function Write-Step($text) { Write-Host "==> $text" -ForegroundColor Cyan }

function Find-Python {
    # Prefer the py launcher with a supported version, then python on PATH.
    foreach ($v in '3.12', '3.13', '3.11', '3.10') {
        try {
            $exe = & py "-$v" -c "import sys; print(sys.executable)" 2>$null
            if ($LASTEXITCODE -eq 0 -and $exe) { return $exe.Trim() }
        } catch { }
    }
    try {
        $ver = & python -c "import sys; print('%d.%d' % sys.version_info[:2])" 2>$null
        if ($LASTEXITCODE -eq 0 -and $ver -match '^3\.(1[0-3])$') {
            return (& python -c "import sys; print(sys.executable)").Trim()
        }
    } catch { }
    return $null
}

Write-Step 'Looking for Python 3.10 to 3.13'
$python = Find-Python
if (-not $python) {
    Write-Host 'Python 3.10 to 3.13 was not found.'
    $answer = Read-Host 'Install Python 3.12 now with winget? [Y/n]'
    if ($answer -and $answer -notmatch '^[Yy]') { throw 'Python is required. Install Python 3.12 from python.org and run this again.' }
    winget install --id Python.Python.3.12 --exact --scope user --accept-package-agreements --accept-source-agreements
    $env:Path = [Environment]::GetEnvironmentVariable('Path', 'User') + ';' + [Environment]::GetEnvironmentVariable('Path', 'Machine')
    $python = Find-Python
    if (-not $python) { throw 'Python was installed but could not be found. Open a new window and run install.cmd again.' }
}
Write-Host "Using $python"

$venv = Join-Path $here '.venv'
$venvPy = Join-Path $venv 'Scripts\python.exe'
$venvPyw = Join-Path $venv 'Scripts\pythonw.exe'
if (-not (Test-Path $venvPy)) {
    Write-Step 'Creating the app environment (.venv)'
    & $python -m venv $venv
    if ($LASTEXITCODE -ne 0) { throw 'Could not create the environment.' }
}

Write-Step 'Installing packages (first time: a few minutes)'
& $venvPy -m pip install --disable-pip-version-check --upgrade pip | Out-Null
$pipArgs = @('install', '--disable-pip-version-check', '-r', (Join-Path $here 'requirements.txt'))
$venvVer = & $venvPy -c "import sys; print('%d.%d' % sys.version_info[:2])"
if ($venvVer -eq '3.12') {
    # the exact versions Spokin was tested with
    $pipArgs += @('-c', (Join-Path $here 'constraints.txt'))
}
else {
    Write-Host "Python ${venvVer}: installing the newest compatible packages (tested versions are for Python 3.12)."
}
& $venvPy -m pip @pipArgs
if ($LASTEXITCODE -ne 0) { throw 'Package install failed. See the messages above.' }

Write-Step 'Checking the install'
& $venvPy -c "import ptt_dictation.app, faster_whisper, sounddevice, pynput, pystray; print('ok')"
if ($LASTEXITCODE -ne 0) { throw 'The app could not be loaded after install.' }

if (-not $NoShortcuts) {
    Write-Step 'Adding Start menu and sign-in shortcuts'
    $shell = New-Object -ComObject WScript.Shell
    $targets = @(
        (Join-Path ([Environment]::GetFolderPath('Programs')) 'Spokin.lnk'),
        (Join-Path ([Environment]::GetFolderPath('Startup')) 'Spokin.lnk')
    )
    foreach ($folder in 'Programs', 'Startup') {  # shortcuts from before the app was named Spokin
        $old = Join-Path ([Environment]::GetFolderPath($folder)) 'Push-to-Talk Dictation.lnk'
        if (Test-Path $old) { Remove-Item $old -Force }
    }
    foreach ($lnkPath in $targets) {
        $lnk = $shell.CreateShortcut($lnkPath)
        $lnk.TargetPath = $venvPyw
        $lnk.Arguments = '-m ptt_dictation'
        $lnk.WorkingDirectory = $here
        $lnk.Description = 'Spokin: push-to-talk dictation'
        $lnk.Save()
    }
}

if (-not $NoLaunch) {
    Write-Step 'Starting Spokin'
    Start-Process -FilePath $venvPyw -ArgumentList '-m', 'ptt_dictation' -WorkingDirectory $here
    Write-Host ''
    Write-Host 'Done. A settings window opens the first time. Look for the microphone icon by the clock'
    Write-Host '(it may be under the ^ arrow). The speech model downloads on first use (about 500 MB for "small").'
}
else {
    Write-Host 'Done.'
}
