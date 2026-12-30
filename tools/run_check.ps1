# What is wrong with a finished headless run, '' when nothing is: verify.ps1 and perf_baseline.ps1 dot-source this
# (the Python tools have caustica_run.py's check). $Out and $Err are the files its stdout and stderr went to.
function Get-RunProblem([int]$ExitCode, [string]$Out, [string]$Err, [string]$Backend = '', [string]$Upscaler = '') {
    $text = @(Get-Content -LiteralPath $Out, $Err -Encoding utf8)
    if ($ExitCode -ne 0) { return "exit code $ExitCode" }
    $line = $text | Where-Object { $_ -match '^RENDER_OK ' } | Select-Object -First 1
    if (-not $line) { return 'no RENDER_OK' }
    # Builds before 2026-12-30 print no tracer=, only one of the two marks.
    if ($line -match ' tracer=cpu\b' -or ($text -match '^CPU_VIEW |renders on the CPU \(software\)')) { return 'the CPU traced it' }
    $ran = [regex]::Match($line, ' backend=(\w+)').Groups[1].Value
    if ($Backend -and $ran -ne $Backend) { return "it ran on '$ran', not $Backend" }
    $up = [regex]::Match($line, ' upscaler=(\w+)').Groups[1].Value
    if ($Upscaler -and $up -ne $Upscaler) { return "asked for $Upscaler, it ran '$up'" }
    return ''
}
