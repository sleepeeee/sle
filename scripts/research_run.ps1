# 從目前外掛副本啟動研究工具，保留呼叫者的專案工作目錄。
$ErrorActionPreference = 'Stop'
$tool = $args | Select-Object -First 1
if ($tool -notin @('direct-seat', 'ledger', 'wait', 'policy')) {
    Write-Error '用法：research_run.ps1 direct-seat|ledger|wait|policy [參數]'
}
$scriptName = @{
    'direct-seat' = 'direct_seat.py'
    'ledger' = 'check_goal_ledger.py'
    'wait' = 'wait_council.py'
    'policy' = 'sle_policy.py'
}[$tool]
$scriptPath = Join-Path $PSScriptRoot $scriptName
$toolArgs = @($args | Select-Object -Skip 1)
$env:PYTHONUTF8 = '1'
$launcher = Get-Command py.exe -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1
if ([Environment]::OSVersion.Platform -eq [PlatformID]::Win32NT -and $launcher) {
    & $launcher.Source -3 $scriptPath @toolArgs
} else {
    $python = Get-Command python3, python.exe -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1
    if (-not $python) { Write-Error '找不到可直接執行的 Python 3。' }
    & $python.Source $scriptPath @toolArgs
}
exit $LASTEXITCODE
