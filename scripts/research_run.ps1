# 從目前外掛副本啟動研究工具，保留呼叫者的專案工作目錄。
$ErrorActionPreference = 'Stop'
$tool = $args | Select-Object -First 1
if ($tool -notin @('direct-seat', 'ledger', 'wait', 'policy', 'recovery')) {
    Write-Error '用法：research_run.ps1 direct-seat|ledger|wait|policy|recovery [參數]'
}
$scriptName = @{
    'direct-seat' = 'direct_seat.py'
    'ledger' = 'check_goal_ledger.py'
    'wait' = 'wait_council.py'
    'policy' = 'sle_policy.py'
    'recovery' = 'sle_recovery.py'
}[$tool]
$scriptPath = Join-Path $PSScriptRoot $scriptName
$toolArgs = @($args | Select-Object -Skip 1)
$env:PYTHONUTF8 = '1'
$launcher = Get-Command py.exe -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1
if ([Environment]::OSVersion.Platform -eq [PlatformID]::Win32NT -and $launcher) {
    $python = $launcher.Source
    $toolArgs = @('-3', $scriptPath) + $toolArgs
} else {
    $command = Get-Command python3, python.exe -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1
    if (-not $command) { Write-Error '找不到可直接執行的 Python 3。' }
    $python = $command.Source
    $toolArgs = @($scriptPath) + $toolArgs
}
# Windows PowerShell 5.1 合併 stderr 時會把診斷轉成 ErrorRecord，仍須傳回 Python 的原始退出碼。
$ErrorActionPreference = 'Continue'
$PSNativeCommandUseErrorActionPreference = $false
& $python @toolArgs
exit $LASTEXITCODE
