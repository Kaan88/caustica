# Track 20a step 1: baseline sweep. Writes captures/perf/baseline.csv (rename it to keep a run).
# Run: powershell -NoProfile -ExecutionPolicy Bypass -File tools/perf_baseline.ps1 [-Backend d3d12|vulkan]
# -Backend picks the renderer (default: the exe's own, D3D12 on Windows) and writes baseline-<backend>.csv.
# The last column is the renderer that ran, from RENDER_OK. A run on another renderer than -Backend,
# one the CPU traced, one that failed or an --rr run whose RR did not start is reported and left out,
# and the script then exits 1.
param([string]$Exe = "target/validation/release/caustica.exe", [int]$Frames = 300, [ValidateSet("", "d3d12", "vulkan")][string]$Backend = "")
. (Join-Path $PSScriptRoot 'run_check.ps1')
$out = if ($Backend) {"captures/perf/baseline-$Backend.csv"} else {"captures/perf/baseline.csv"}
New-Item -ItemType Directory -Force (Split-Path $out) | Out-Null
$backendArg = if ($Backend) {"--$Backend "} else {""}
"case,mode,extra,gpu_ms,frame_ms,fence_wait_ms,trace_ms,reconstruct_ms,display_ms,ui_ms,backend" | Set-Content $out -Encoding utf8
$cases = @(
  @{n="p0-classic"; a="--preset 0"}, @{n="p13-bunny"; a="--preset 13"},
  @{n="p17-mirror-corridor"; a="--preset 17"}, @{n="p21-neon"; a="--preset 21"},
  @{n="glass-dragon"; a="--scene scenes/meshes/glass-dragon.json"},
  @{n="stained-glass-hall"; a="--scene scenes/builtin/stained-glass-hall.json"},
  @{n="glass-stack"; a="--scene scenes/builtin/glass-stack.json"},
  @{n="sponza"; a="--scene scenes/meshes/sponza.json"}
)
$runs = @()
foreach ($c in $cases) { foreach ($m in "--rr","--no-rr") { $runs += ,@($c.n, $c.a, $m, "") } }
# Sweeps on Classic and the mirror corridor: bounces and spp (separate fixed and per-sample costs).
foreach ($c in $cases[0], $cases[2]) {
  foreach ($x in "--set bounces=1", "--set bounces=2", "--spp 1") { $runs += ,@($c.n, $c.a, "--no-rr", $x) }
}
$missing = 0
foreach ($r in $runs) {
  $appArgs = "$backendArg--headless --frames $Frames --no-vsync --width 1440 --height 900 $($r[1]) --spp 4 $($r[2]) $($r[3])"
  $tmp = [IO.Path]::GetTempFileName()
  $why = ''; $lines = @(); $errors = @()
  try {
    # Not -Wait: in PowerShell 5.1 it can hang after the process has exited.
    $p = Start-Process $Exe -ArgumentList $appArgs -RedirectStandardOutput $tmp -RedirectStandardError "$tmp.err" -NoNewWindow -PassThru
    $null = $p.Handle # keeps the exit code readable after exit
    if (-not $p.WaitForExit(180000)) { $p.Kill(); $p.WaitForExit(); $why = 'timed out' }
    else { $why = Get-RunProblem $p.ExitCode $tmp "$tmp.err" $Backend }
    $lines = @(Get-Content $tmp -Encoding utf8); $errors = @(Get-Content "$tmp.err" -Encoding utf8)
  } catch { $why = "$_" }
  finally { Remove-Item $tmp, "$tmp.err" -ErrorAction SilentlyContinue }
  $line = $lines | Where-Object { $_ -match '^RENDER_OK ' } | Select-Object -First 1
  if (-not $why -and $r[2] -eq "--rr" -and $line -notmatch " rr=true ") { $why = 'Ray Reconstruction did not run' }
  if ($why) { $missing++; Write-Host "LEFT OUT, ${why}: $appArgs"; $errors | Select-Object -Last 5; continue }
  $ran = [regex]::Match($line, "backend=(\w+)").Groups[1].Value
  $v = foreach ($k in "gpu_ms_mean","frame_ms_mean","fence_wait_ms_mean","trace_ms_mean","reconstruct_ms_mean","display_ms_mean","ui_ms_mean") { [regex]::Match($line, "$k=([\d.]+)").Groups[1].Value }
  "$($r[0]),$($r[2].TrimStart('-')),$($r[3] -replace ',',';'),$($v -join ','),$ran" | Add-Content $out -Encoding utf8
}
Get-Content $out
if ($missing) { Write-Host "$missing of $($runs.Count) runs left out"; exit 1 }
