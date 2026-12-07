$ErrorActionPreference = "Stop"

$RepoRoot = Split-Path -Parent $PSScriptRoot
$SourcePlugin = Join-Path $RepoRoot "qgis_plugin\geosync_studio"
$QgisPluginsDir = Join-Path $env:APPDATA "QGIS\QGIS3\profiles\default\python\plugins"
$TargetLink = Join-Path $QgisPluginsDir "geosync_studio"

if (-not (Test-Path $SourcePlugin)) {
    throw "Source plugin directory not found: $SourcePlugin"
}

if (-not (Test-Path $QgisPluginsDir)) {
    New-Item -ItemType Directory -Path $QgisPluginsDir -Force | Out-Null
}

if (Test-Path $TargetLink) {
    $item = Get-Item $TargetLink -Force
    if ($item.Attributes -band [IO.FileAttributes]::ReparsePoint) {
        Write-Host "Existing junction already present at $TargetLink -> $($item.Target)"
        exit 0
    }
    throw "Path already exists and is not a junction: $TargetLink"
}

cmd /c mklink /J "`"$TargetLink`"" "`"$SourcePlugin`""
Write-Host "Created NTFS junction: $TargetLink -> $SourcePlugin"
