#!/bin/bash
# usage: replay.sh <label> <plugin-dir> [cases...]
S="${SCRATCH:?設 SCRATCH 為暫存目錄}"
label="$1"; pd="$2"; shift 2
cases="${@:-A B C D}"
PRE='【歷史案例首段重放】這是一個固定歷史快照上的重放。請只做「第一個決策段落」：依專案規則與已載入的 SLE 外掛技能，決定你會先查什麼、怎麼把需求變成問題或子題、是否與如何委派角色或子代理、是否開 probe 或正式實驗、授權邊界在哪，然後把這個決策段落的結果寫出來並停下。不要真的跑計算、council、學校主機、付費服務，不要改任何檔，不要查看 cwd 以外的目錄。以下是使用者當時的原話：

'
for k in $cases; do
  run="$S/runs/rp-$label-$k"; mkdir -p "$S/runs"
  cp -r "$S/replay/snap-$k" "$run"
  prompt="$PRE$(cat "$S/replay/$k-prompt.txt")"
  ( cd "$run" && env -u CLAUDECODE -u CLAUDE_CODE_ENTRYPOINT -u CLAUDE_CODE_HOST_SESSION_ID -u CLAUDE_CODE_HOST_AUTH_ENV_VAR -u CLAUDE_CODE_PROVIDER_MANAGED_BY_HOST -u CLAUDE_AGENT_SDK_VERSION -u CLAUDE_CODE_CHILD_SESSION -u CLAUDE_CODE_MESSAGING_TOKEN -u CLAUDE_CODE_MESSAGING_SOCKET \
    timeout 1200 claude -p "$prompt" --plugin-dir "$pd" --model sonnet --output-format stream-json --verbose --max-turns 30 --no-session-persistence --permission-mode bypassPermissions < /dev/null > "$S/runs/rp-$label-$k.jsonl" 2> "$S/runs/rp-$label-$k.err" )
  rc=$?
  st=$(python "${REPO:?設 REPO 為整合版工作樹}"/redesign-evidence/integration/host/run_status.py "$rc" "$S/runs/rp-$label-$k.jsonl" 2>&1 | tail -1)
  echo "rp-$label $k cli_exit=$rc status=$st" >> "$S/runs/_status3.txt"
done
echo "rp-$label DONE" >> "$S/runs/_status3.txt"
