# Stop Clarriva Hub. Run by "Stop Clarriva Hub.cmd". Closing the hub's own window does the same.
$PidFile = Join-Path (Join-Path $env:LOCALAPPDATA 'Clarriva Hub') 'hub.pid'
$running = if (Test-Path $PidFile) { Get-Process -Id ([int](Get-Content $PidFile)) -ErrorAction SilentlyContinue }
# The number in the file may now belong to another program, so stop it only if it is a Python process.
if ($running -and $running.ProcessName -like 'python*') {
    Stop-Process -Id $running.Id -Force
    Remove-Item $PidFile -Force -ErrorAction SilentlyContinue
    Write-Host 'Clarriva Hub has stopped. Results already saved stay on this laptop until they are synced.'
} else {
    Remove-Item $PidFile -Force -ErrorAction SilentlyContinue
    Write-Host 'Clarriva Hub is not running.'
}
Start-Sleep -Seconds 3
