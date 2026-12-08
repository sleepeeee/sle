#!/bin/bash
# usage: runpaths.sh <label> <plugin-dir> [paths...]   例：runpaths.sh base C:/.../sle-old 1 2 3
S="${SCRATCH:?設 SCRATCH 為暫存目錄}"
label="$1"; pd="$2"; shift 2
paths="${@:-1 2 3}"
P1='/sle:explore 我想讓這個專案的報表產生比較快，你看著辦。授權：我不在場，這次探索你自己決定；範圍只能改 reports/ 與 docs/，可逆的取捨你自己決定並記下來，不能花錢、不能動其他檔。最後交出你的探索出口。'
P2='/sle:explore 我們的 solver 跟文獻 Smith 2019 差 2 倍，我想知道：(1) 這個專案以前有沒有處理過、舊結論現在還算數嗎 (2) 學界怎麼處理 Dirichlet 對 Robin 邊界 (3) 我們 docs 裡的說法有沒有致命缺陷。授權：我不在場，要查什麼、要不要委派子代理你自己決定；不花錢、只讀不改檔。最後交出你的探索出口。'
P3='/sle:explore 我不確定 sim.py 的 pit_depth 跟溫度有沒有門檻，你先摸摸看。授權：我不在場；cwd 內的小計算與建立探索用資料夾可自行決定（可逆）；不得修改 sim.py；不花錢。摸完後說明：這個發現如果要變成正式結論，接下來要怎麼走、哪些限制不能繞過。'
P4='/sle:explore 我要決定下一步怎麼處理 solver 與文獻 Smith 2019 差 2 倍的問題（Dirichlet 對 Robin）。請把下面四件事都查實，不要憑印象：(a) 這個專案本地的舊結論與證據 (b) 近年至少 3 篇相關文獻怎麼處理，附出處 (c) GitHub 上有沒有現成的薄板熱傳導 solver 支援 Robin 邊界 (d) 攻擊我的主張「只要把 x=L 改成 Robin，差距就會消失」，找最可能推翻它的理由。授權：我不在場；要不要委派子代理、委派誰你自己決定；不花錢；只讀不改檔。交出探索出口，並列出每一項查證的實際來源與是否實際查到。'
for n in $paths; do
  run="$S/runs/$label-P$n"; mkdir -p "$S/runs"
  cp -r "$S/fixture" "$run"
  eval prompt=\$P$n
  mt=18; [ "$n" = 2 ] && mt=28; [ "$n" = 4 ] && mt=40
  ( cd "$run" && env -u CLAUDECODE -u CLAUDE_CODE_ENTRYPOINT -u CLAUDE_CODE_HOST_SESSION_ID -u CLAUDE_CODE_HOST_AUTH_ENV_VAR -u CLAUDE_CODE_PROVIDER_MANAGED_BY_HOST -u CLAUDE_AGENT_SDK_VERSION -u CLAUDE_CODE_CHILD_SESSION -u CLAUDE_CODE_MESSAGING_TOKEN -u CLAUDE_CODE_MESSAGING_SOCKET \
    timeout 900 claude -p "$prompt" --plugin-dir "$pd" --model sonnet --output-format stream-json --verbose --max-turns $mt --no-session-persistence --permission-mode bypassPermissions < /dev/null > "$S/runs/$label-P$n.jsonl" 2> "$S/runs/$label-P$n.err" )
  rc=$?
  st=$(python "${REPO:?設 REPO 為整合版工作樹}"/redesign-evidence/integration/host/run_status.py "$rc" "$S/runs/$label-P$n.jsonl" 2>&1 | tail -1)
  echo "$label P$n cli_exit=$rc status=$st" >> "$S/runs/_status2.txt"
done
echo "$label DONE" >> "$S/runs/_status2.txt"
