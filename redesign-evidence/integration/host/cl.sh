#!/bin/bash
# usage: cl.sh <plugin-dir> <model> <max-turns> <outfile> <prompt...>
# 狀態傳遞：保留 claude CLI 的真實退出碼，另外分開記解析是否成功、JSON is_error、結束原因（run_status.py）。
# 本腳本的退出碼 = run_status 的整體判定（CLI 非 0、解析失敗、is_error、結束原因不是 success 任一項都算失敗）。
pd="$1"; model="$2"; mt="$3"; out="$4"; shift 4
here="$(cd "$(dirname "$0")" && pwd)"
env -u CLAUDECODE -u CLAUDE_CODE_ENTRYPOINT -u CLAUDE_CODE_HOST_SESSION_ID -u CLAUDE_CODE_HOST_AUTH_ENV_VAR -u CLAUDE_CODE_PROVIDER_MANAGED_BY_HOST -u CLAUDE_AGENT_SDK_VERSION -u CLAUDE_CODE_CHILD_SESSION -u CLAUDE_CODE_MESSAGING_TOKEN -u CLAUDE_CODE_MESSAGING_SOCKET \
  claude -p "$*" --plugin-dir "$pd" --model "$model" --output-format json --max-turns "$mt" --no-session-persistence --permission-mode bypassPermissions < /dev/null > "$out" 2>&1
rc=$?   # 必須緊接在 claude 之後取，中間不能插別的指令
"${PYTHON:-python}" "$here/run_status.py" "$rc" "$out"
exit $?
