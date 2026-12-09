param(
    [string]$ContainerName = "rag-demo-ui",
    [string]$DockerCommand = "docker",
    [switch]$DryRun
)

$ErrorActionPreference = "Stop"
if (-not $ContainerName.StartsWith("rag-demo-")) {
    throw "ContainerName must start with 'rag-demo-' (only this project's demo containers are managed)."
}

$existing = & $DockerCommand ps -a --filter "name=^/${ContainerName}$" --format "{{.Names}} {{.Status}}" 2>&1
if ($LASTEXITCODE -ne 0) {
    throw "docker ps failed. Check Docker Desktop / the Docker command. Output: $existing"
}
if (-not $existing) {
    Write-Output "Container '$ContainerName' not found; nothing to stop."
    return
}

if ($DryRun) {
    Write-Output "DRY RUN: would execute: $DockerCommand stop -t 30 $ContainerName"
    Write-Output "DRY RUN: would execute: $DockerCommand rm $ContainerName"
    return
}

$stopOutput = & $DockerCommand stop -t 30 $ContainerName 2>&1
if ($LASTEXITCODE -ne 0) {
    throw "docker stop failed with exit $LASTEXITCODE. Output: $stopOutput"
}

$removeOutput = & $DockerCommand rm $ContainerName 2>&1
if ($LASTEXITCODE -ne 0) {
    throw "docker rm failed with exit $LASTEXITCODE. Container may still exist. Output: $removeOutput"
}

Write-Output "Stopped and removed '$ContainerName'. App data and ledger were retained."
Write-Output "Note: the app may have exited 137 if it did not stop gracefully within 30s."
