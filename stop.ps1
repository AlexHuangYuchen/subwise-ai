# Stop the container and the tunnel. Data stays in the subwise_data volume.
Set-Location $PSScriptRoot
podman rm -f --ignore subwise | Out-Null
if (Test-Path .tunnel.pid) {
    $p = Get-Process -Id ([int](Get-Content .tunnel.pid)) -ErrorAction SilentlyContinue
    if ($p -and $p.ProcessName -eq 'ssh') { Stop-Process -Id $p.Id }
    Remove-Item .tunnel.pid
}
Write-Host 'Stopped.'
