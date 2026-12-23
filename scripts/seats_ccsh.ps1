# seats.py 的學校席（cc-sh）啟動器。必須用 pwsh -File 啟動（載入使用者 profile 的 cc-sh 函式）；
# 用 -NoProfile 會改叫 cc-sh.cmd，多行 prompt 會被截斷（2026-12-17 實測）。prompt 由檔案讀入，不經 python 命令列轉手。
# AddDir 用分號串成一個字串（pwsh -File 不接受重複的具名參數）。
param([Parameter(Mandatory)][string]$PromptFile, [string]$AddDir = '')
$ErrorActionPreference = 'Stop'
Get-ChildItem env: | Where-Object { $_.Name -match '^(ANTHROPIC_|CLAUDE_CODE_|OPENAI_)' -or $_.Name -eq 'CLAUDECODE' } |
    ForEach-Object { Remove-Item "env:$($_.Name)" -ErrorAction SilentlyContinue }
$env:SLE_COUNCIL_NESTED = '1'
$prompt = Get-Content -Raw -Encoding utf8 $PromptFile
$dirs = @(); foreach ($d in ($AddDir -split ';' | Where-Object { $_ })) { $dirs += @('--add-dir', $d) }
$global:LASTEXITCODE = 0
& cc-sh -p $prompt --permission-mode plan --allowedTools 'Read Grep Glob' --output-format stream-json --verbose --include-partial-messages @dirs 6>$null 3>&1 |
    ForEach-Object {
        if ($_ -is [System.Management.Automation.WarningRecord]) { [Console]::Error.WriteLine($_.Message) }
        else { $_ }
    }
exit $LASTEXITCODE
