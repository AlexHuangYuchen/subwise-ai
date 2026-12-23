# Start SubWise AI: Podman machine -> loopback-only tunnel to Ollama -> container.
# Run: powershell -ExecutionPolicy Bypass -File .\start.ps1   (add -Build to rebuild the image)
param([switch]$Build, [int]$Port = 5004)
Set-Location $PSScriptRoot
$model = 'qwen3.5:4b'

try { $tags = Invoke-RestMethod http://127.0.0.1:11434/api/tags -TimeoutSec 5 }
catch { Write-Host 'Ollama is not running. Open the Ollama app, then run this script again.'; exit 1 }
if ($tags.models.name -notcontains $model) { Write-Host "Model missing. Run: ollama pull $model"; exit 1 }

if ((podman machine inspect --format '{{.State}}') -ne 'running') {
    podman machine start
    if ($LASTEXITCODE) { exit 1 }
}

# Ollama listens on 127.0.0.1 only. Forward that port into the Podman VM over its own SSH
# connection, so neither the firewall nor OLLAMA_HOST has to be opened to the network.
# (Not "podman machine ssh": on Windows it leaves a file named NUL in the current folder.)
$known = Join-Path $env:TEMP 'subwise_known_hosts'
Remove-Item $known -ErrorAction SilentlyContinue
$id = podman machine inspect --format '{{.SSHConfig.IdentityPath}}'
$sshPort = podman machine inspect --format '{{.SSHConfig.Port}}'
$user = podman machine inspect --format '{{.SSHConfig.RemoteUsername}}'
$sshArgs = @('-i', "`"$id`"", '-p', $sshPort, '-o', 'StrictHostKeyChecking=no', '-o', "UserKnownHostsFile=`"$known`"",
    '-o', 'LogLevel=ERROR', '-o', 'BatchMode=yes')
function Test-Tunnel {
    $t = Start-Process ssh -NoNewWindow -Wait -PassThru -ArgumentList ($sshArgs + @("$user@127.0.0.1",
        'curl -s -m 5 -o /dev/null http://127.0.0.1:11434/api/version'))
    return $t.ExitCode -eq 0
}
if (-not (Test-Tunnel)) {
    $p = Start-Process ssh -WindowStyle Hidden -PassThru -ArgumentList (@('-N', '-o', 'ExitOnForwardFailure=yes',
        '-o', 'ServerAliveInterval=30', '-R', '127.0.0.1:11434:127.0.0.1:11434') + $sshArgs + @("$user@127.0.0.1"))
    $p.Id | Out-File .tunnel.pid -Encoding ascii
    Start-Sleep 3
    if (-not (Test-Tunnel)) { Write-Host 'Could not open the tunnel to Ollama. See the troubleshooting table in README.md.'; exit 1 }
}

if (-not (Test-Path agent.env)) { Copy-Item agent.env.example agent.env }
podman image exists subwise:hw4
if ($Build -or $LASTEXITCODE) {
    podman build -t subwise:hw4 -f Containerfile .
    if ($LASTEXITCODE) { exit 1 }
}
podman rm -f --ignore subwise | Out-Null
podman run -d --name subwise --network 'pasta:-T,11434' -p "${Port}:5000" --env-file agent.env -v subwise_data:/app/instance subwise:hw4 | Out-Null
if ($LASTEXITCODE) { exit 1 }

foreach ($i in 1..20) {
    try { Invoke-WebRequest "http://127.0.0.1:$Port/login" -UseBasicParsing -TimeoutSec 3 | Out-Null
          Write-Host "SubWise AI is ready: http://127.0.0.1:$Port"; exit 0 } catch { Start-Sleep 1 }
}
Write-Host 'The site did not answer. Check: podman logs subwise'; exit 1
