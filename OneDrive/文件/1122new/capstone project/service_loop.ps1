# Keeps one service running; restarts it 5 seconds after it exits.
# Usage: powershell -File service_loop.ps1 -Name web|ngrok|line
param([Parameter(Mandatory = $true)][ValidateSet('web', 'ngrok', 'line')][string]$Name)

$root = $PSScriptRoot
Set-Location $root
$python = (Get-Command python -ErrorAction SilentlyContinue).Source
if (-not $python) { $python = Join-Path $env:LOCALAPPDATA 'Programs\Python\Python311\python.exe' }

function Test-Running {
    switch ($Name) {
        'web'   { return [bool](Get-NetTCPConnection -LocalPort 8000 -State Listen -ErrorAction SilentlyContinue) }
        'ngrok' { return [bool](Get-Process ngrok -ErrorAction SilentlyContinue) }
        'line'  { return [bool](Get-CimInstance Win32_Process -Filter "Name='python.exe'" | Where-Object { $_.CommandLine -match 'line_worker' }) }
    }
}

while ($true) {
    if (-not (Test-Running)) {
        switch ($Name) {
            'web'   { & $python -m uvicorn app:app --host 127.0.0.1 --port 8000 }
            'line'  { & $python line_worker.py }
            'ngrok' {
                $ngrok = (Get-Command ngrok -ErrorAction SilentlyContinue).Source
                if ($ngrok) { & $ngrok http 8000 --log (Join-Path $env:TEMP 'ngrok_autostart.log') }
            }
        }
    }
    Start-Sleep -Seconds 5
}
