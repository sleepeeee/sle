---
id: <change-name>
title: <一句話標題>
date: YYYY-MM-DD
scope: <change 名或獨立檢查範圍>
hunter: <實際各席以加號串接，替補寫原席名-subagent-fallback>
raw_count: <驗證表總列數>
new_true_count: <new-true 列數>
---

# 漂移核實

<!-- 落 .rsx/drift-hunts/<id>.md。id 用 change 名，重跑加 -2、-3。獨立呼叫用 adhoc-YYYYMMDD-HHMM。 -->
查核版本與限制：<來源版本、掃描範圍、未完成部分及原因>

| arm | source_ref | 檔案與行號 | 舊引用與影響 | 類型 | merged_from | 核實依據 | validated_scope | outcome |
|---|---|---|---|---|---|---|---|---|
| <席> | <原報告條目> | <path:line> | <舊約與失敗情境> | <literal／contract> | <各席條目與合併理由或 —> | <證據，重複須指既往報告與對照項> | <current-change／unrelated／unknown> | <new-true／repeat／rejected> |

## 結論

<!-- 同源問題只寫一次根因與可行的預防方法，說明如何驗證。無須另填表或另開任務。 -->

- 核對總數。新真 <N> ＋重複 <N> ＋駁回 <N> ＝ <raw_count>。
- 已修 <file:line 與處置>。沒修 <位置，以及要使用者決定什麼，或為什麼這次動不了>。
- 過時 <幾條。沒有就寫「查過，沒有」。沒查完就寫沒查到哪裡>。
- 散落 <哪件事、正本位置、收法、以後要手改幾處。沒有就寫「查過，沒有」和查了哪幾件事。沒查完就寫沒查到哪裡>。
- 下一階段 <是否另有阻塞及原因>。漂移本身不放行也不擋關。
