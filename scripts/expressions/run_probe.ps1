# Run expr_probe.jsx headless in After Effects once per expression engine.
# Writes expr_probe_<js|es>.json and .aep to the output folder, and a log
# ending in DONE.
#   pwsh scripts/expressions/run_probe.ps1 -OutDir <out dir> [-AeVersion 2027] [-Cases <case list>] [-BaseAep <project>]
param(
    [Parameter(Mandatory = $true)][string]$OutDir,
    [string[]]$Engines = @("javascript-1.0", "extendscript"),
    [string]$Cases = "",
    [string]$BaseAep = "",
    [string]$AeVersion = "2026",
    [int]$MaxMinutes = 20
)
$repo = (Resolve-Path "$PSScriptRoot\..\..").Path
$jsx = "$PSScriptRoot\expr_probe.jsx"
$aeDir = if ($AeVersion -eq "2018") { "Adobe After Effects CC 2018" } else { "Adobe After Effects $AeVersion" }
$ae = "C:\Program Files\Adobe\$aeDir\Support Files\AfterFX.com"
New-Item -ItemType Directory -Force "$repo\scripts\_tmp_expr" | Out-Null
New-Item -ItemType Directory -Force $OutDir | Out-Null
# The script resolves no relative path.
$OutDir = (Resolve-Path $OutDir).Path
if ($Cases) { $Cases = (Resolve-Path $Cases).Path }
if ($BaseAep) { $BaseAep = (Resolve-Path $BaseAep).Path }
foreach ($engine in $Engines) {
    $tag = if ($engine -eq "javascript-1.0") { "js" } else { "es" }
    $lines = @($engine, $OutDir, $Cases)
    if ($BaseAep) { $lines += $BaseAep }
    Set-Content -Path "$repo\scripts\_tmp_expr\config.txt" -Value $lines -Encoding ASCII
    $log = "$OutDir\probe_${tag}_log.txt"
    Remove-Item $log -ErrorAction SilentlyContinue
    $before = @(Get-Process AfterFX* -ErrorAction SilentlyContinue | ForEach-Object { $_.Id })
    Write-Output "=== launching $engine in AE $AeVersion"
    # Not `&`, which never returns when AE hangs before running the script.
    $p = Start-Process -FilePath $ae -ArgumentList @("-noui", "-ro", "`"$jsx`"") -NoNewWindow -PassThru -RedirectStandardOutput "$OutDir\ae_${tag}_stdout.txt" -RedirectStandardError "$OutDir\ae_${tag}_stderr.txt"
    $start = Get-Date
    $deadline = $start.AddMinutes($MaxMinutes)
    $last = ""
    $lastChange = Get-Date
    while ((Get-Date) -lt $deadline) {
        Start-Sleep 5
        if (-not (Test-Path $log)) {
            # The script opens its log first thing, so no log means it never started.
            if (((Get-Date) - $start).TotalMinutes -gt 5) { Write-Output "NO START $engine"; break }
            continue
        }
        if (Select-String -Path $log -Pattern "^DONE$" -CaseSensitive -Quiet) { break }
        $now = Get-Content $log -Raw
        if ($now -ne $last) { $last = $now; $lastChange = Get-Date }
        if (((Get-Date) - $lastChange).TotalMinutes -gt 6) { Write-Output "STALLED $engine"; break }
    }
    if (Test-Path $log) { Get-Content $log } else { Write-Output "NO LOG for $engine" }
    Start-Sleep 3
    # Stop only the AE this run started, and its dynamiclinkmanager.
    Get-CimInstance Win32_Process -Filter "ParentProcessId=$($p.Id)" | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
    Get-CimInstance Win32_Process -Filter "Name like 'AfterFX%'" | Where-Object { $before -notcontains $_.ProcessId -and $_.CommandLine -like "*expr_probe.jsx*" } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force }
    # A launch a few seconds after AE was stopped often never runs its script.
    if ($engine -ne $Engines[-1]) { Start-Sleep 180 }
}
Write-Output "=== all done"
