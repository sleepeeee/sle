# 接手清單（2026-12-08，額度用完時中斷）

已完成：P0 基準（22/22 self-check 全過）、P1–P2 調查五份、design.md、I1（角色＋gen_codex_agents）、I2（explore 循環＋autonomy／presentation）、I4（council.md 拆三檔，審查載入降 31–42%）。p5-scenarios.md 已寫，舊版快照在 scratchpad `sle-old-de65d8d`（可能被清，需要時 `git archive de65d8d` 重建）。

中斷時仍在跑：I3 研究面（exp／research-goal／research-run／lit）。先讀 `impl-I3.md` 是否存在；不存在就看 `git status` 對 I3 擁有的檔做了什麼，再決定續做或重派。

待辦（依序）：
1. 跨線引用收尾：about/SKILL.md 與 README.md:64 的「council.md 第一節」改指 council-triage.md；`release_verify.py:37` 的 L3 判定要加 council-triage.md、council-web-ops.md；lit SKILL 寫死 `C:/aeroscholar-cli`（I3）；`prompts/lit_ingest.md` 的 `C:/sle/templates/lit.md`。
2. grep 殘留：「六動作」「固定跑 muse」「不得提問」。
3. 全套 self-check（AGENTS.md 清單＋gen_codex_agents）。
4. P5：依 p5-scenarios.md 派 runner（舊／新）＋盲評。
5. H01／H02 宿主實測（需使用者同意用訂閱額度）。
6. `release.py bump --to 0.9.431`、commit、push 候選分支；最終報告。

待使用者決定：prompts 三處 ponytail 句（adversarial_review.md:38、drift_hunt.md:19、muse.md:26）留或刪；H01/H02 實呼額度。
