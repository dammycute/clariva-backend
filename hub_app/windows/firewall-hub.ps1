# Let students' phones and computers on the exam Wi-Fi reach Clarriva Hub through Windows Firewall.
# Run once per laptop, by "Allow Clarriva Hub through the firewall.cmd" or by the start script when the rule is
# missing. Windows asks "Do you want to allow this app to make changes?" because firewall rules need it.
#
# The rule: name "Clarriva Hub (exam Wi-Fi)", incoming TCP on the hub's port (8000) only, from devices on the
# same local network only (LocalSubnet), on Private and Public networks (a new Wi-Fi is Public by default).
# To take it away: run this script with -Remove, or in PowerShell as administrator:
#     Remove-NetFirewallRule -DisplayName 'Clarriva Hub (exam Wi-Fi)'
param([int]$Port = 8000, [switch]$Remove)
$Rule = 'Clarriva Hub (exam Wi-Fi)'

$admin = ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole(
    [Security.Principal.WindowsBuiltInRole]::Administrator)
if (-not $admin) {
    $relaunch = @('-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', "`"$PSCommandPath`"", '-Port', $Port)
    if ($Remove) { $relaunch += '-Remove' }
    try { Start-Process powershell -Verb RunAs -Wait -ArgumentList $relaunch }
    catch { Write-Host 'Windows did not allow the change, so the firewall was not changed.' }
    exit
}

Get-NetFirewallRule -DisplayName $Rule -ErrorAction SilentlyContinue | Remove-NetFirewallRule
if ($Remove) {
    Write-Host "Removed the firewall rule '$Rule'. Other devices can no longer reach the hub."
} else {
    New-NetFirewallRule -DisplayName $Rule -Direction Inbound -Action Allow -Protocol TCP -LocalPort $Port `
        -RemoteAddress LocalSubnet -Profile Private, Public `
        -Description 'Lets phones and computers on the exam Wi-Fi reach Clarriva Hub.' | Out-Null
    Write-Host "Added the firewall rule '$Rule' (port $Port, devices on this network only)."
}
Start-Sleep -Seconds 3
