param(
    [switch]$NoAdmin,
    [string]$OutputDirectory
)

$ErrorActionPreference = "Stop"
& (Join-Path $PSScriptRoot "build_exe.ps1") -Lite -NoAdmin:$NoAdmin -OutputDirectory $OutputDirectory
