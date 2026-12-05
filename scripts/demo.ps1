<#
.SYNOPSIS
End-to-end Triangulate walkthrough demo script for Windows PowerShell.
#>
param(
    [switch]$LocalDev,
    [int]$Tasks = 5,
    [int]$Workers = 2
)

$ErrorActionPreference = "Stop"

$triangulateExe = Join-Path $PSScriptRoot "..\.venv\Scripts\triangulate.exe"
if (-not (Test-Path $triangulateExe)) {
    throw "Virtual environment missing. Run: uv venv --python 3.12 .venv; uv pip install --python .venv\Scripts\python.exe -e '.[dev]'"
}

$argsList = @(
    "run",
    "--repo", "click",
    "--commit", "cf19179e8e2fd54c601378cec9e0d21bb12b6fb1",
    "--tasks", "$Tasks",
    "--workers", "$Workers"
)
if ($LocalDev) {
    $argsList += "--local-dev"
}

Write-Host "Running Triangulate pipeline..."
& $triangulateExe @argsList
if ($LASTEXITCODE -ne 0) {
    exit $LASTEXITCODE
}

Write-Host "Rendering static HTML report..."
& $triangulateExe report
if ($LASTEXITCODE -ne 0) {
    exit $LASTEXITCODE
}

$reportPath = Resolve-Path (Join-Path $PSScriptRoot "..\evidence\report\index.html")
Write-Host "Demo complete! Open report in browser: file:///$($reportPath.Path -replace '\\', '/')"
