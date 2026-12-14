# Starts the three supervised services (website, ngrok tunnel, LINE notification worker) in hidden windows.
$script = Join-Path $PSScriptRoot 'service_loop.ps1'
foreach ($name in 'web', 'ngrok', 'line') {
    Start-Process -WindowStyle Hidden -FilePath 'powershell.exe' `
        -ArgumentList '-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', "`"$script`"", '-Name', $name
}
