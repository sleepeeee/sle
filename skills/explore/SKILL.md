---
name: explore
description: sle 的想清楚階段：使用者拋出模糊方向、想做某件事但還沒定案、要開始新東西、或 plan／ship 發現方向可能錯時使用。把不確定拆成問題樹，事實自己查、需實測的在授權內試算、只問會改變決策的題，答完重算再決定要不要往下；定案後才進 /sle:plan。
---

# sle / explore — 想清楚（花最多時間在這）

先查使命、現有方案、已核准範圍與未決工作。續作依[原任務](../about/references/policy.md#治理與接續)，不重做已定案的訪談。

## 中心思想

1. 依 `sle:rigor` 限定結論強度。未驗證的想法標候選。
2. 自行查證事實，只問會改變下一步的問題。
3. 偏好與取捨預設 interactive，由使用者決定。assisted／autonomous 僅在授權內代決並記 AI-PROXY。代決或已授權時讀 [autonomy](../about/references/autonomy.md)。
4. 依序查專案、外部現成方案，再考慮自建。
5. 工具故障才降級，改用可行方法並交代少查了什麼。

## 循環（不設固定問數或步數）

這階段不改共享程式與設定（那走 plan／ship）、不產 proposal／tasks；授權內的 probe 試算可以做。達門檻的知識當下寫卡（見「知識錨定」）。

1. **建／更新問題樹**：把不確定拆成四類節點並標依賴：**事實**（查得到）、**偏好**（他想要什麼、取捨）、**授權**（能不能花錢／動什麼）、**需實測**（查不到、要跑才知道）。使用者的話用原詞引用；先前討論過的內容算線索，先核實仍適用再沿用，不重問。
2. **處理當前前沿節點**：
<<<<<<< HEAD
   - 事實：自己查，**要有實際的工具呼叫當憑據**；使用者點名要查的外部事實（文獻、現成做法、舊結論）不能拿背景知識代答，沒查到就在出口列為「未驗證」並讓該節點維持未解；使用者點名要查的文獻，至少打開最關鍵的 1–2 個來源原文（WebFetch／Read）再下結論；引用外部來源要標讀到的層級（原件／摘要／搜尋摘錄），只讀到搜尋摘錄的不能寫成「來源支持」，打不開要寫原因。本地先依專案規則分流。盤點用指定目錄，預設查 `.rsx/notes/` 的 `INDEX.md`、`ASSETS.md`、`DECISIONS.md`。已知原件按權限直讀。內容題依專案指定入口查健康、檢索、回原文，關係題查圖譜。同號先對路徑和版本。專案限定引擎時不另走通用後端。
     - 未指定內容查法且允許時，`mcall doctor` 通後用 `mcall vec query --source-type rsx_ref "<語義查詢>" --top-k 8`（有 `.rsx/literature/` 另查 `--source-type literature`，換 ≥2 種措辭），再 grep `.rsx/knowledge/`、EXP 標題與 `primary_metric`。通用後端不可用就標明只做了關鍵字匹配。
     - 外部缺口依需要派 `prior-art`／`lit-scout`，單點查證自己做，派法與信封見 [references/delegation.md](references/delegation.md)。
=======
   - 事實：自己查，**要有實際的工具呼叫當憑據**；使用者點名要查的外部事實（文獻、現成做法、舊結論）不能拿背景知識代答，沒查到就在出口列為「未驗證」並讓該節點維持未解；使用者點名要查的文獻，至少打開最關鍵的 1–2 個來源原文（WebFetch／Read）再下結論；引用外部來源要標讀到的層級（原件／摘要／搜尋摘錄），只讀到搜尋摘錄的不能寫成「來源支持」，打不開要寫原因。本地先依專案規則分流。盤點用指定目錄，預設跑 `python "${CLAUDE_PLUGIN_ROOT}/scripts/kb_index.py" query "<問題>" --root <專案根>`（`--catalog assets|decisions` 換目錄）：它先更新目錄，連其他分支已提交、本工作樹還沒有的卡一起比對，並說明查詢範圍；標「他處未整合」的列用列尾指令讀原文，當線索不當結論。已知原件按權限直讀。內容題依專案指定入口查健康、檢索、回原文，關係題查圖譜。同號先對路徑和版本。專案限定引擎時不另走通用後端。
   - 未指定內容查法且允許時，`mcall doctor` 通後用 `mcall vec query --source-type rsx_ref "<語義查詢>" --top-k 8`（有 `.rsx/literature/` 另查 `--source-type literature`，換 ≥2 種措辭），再 grep `.rsx/knowledge/`、EXP 標題與 `primary_metric`。通用後端不可用就標明只做了關鍵字匹配。
   - 外部缺口依需要派 `prior-art`／`lit-scout`，單點查證自己做，派法與信封見 [references/delegation.md](references/delegation.md)。
>>>>>>> 0d0e9c4 (查詢一併比對其他分支已提交、本工作樹沒有的知識卡，並說明查詢範圍)
   - 需實測：在授權內開 `probe-<slug>/`（`README.md` 第一行 `Trigger: …`、第二行 `Status: active`；其餘格式見 `/sle:exp`），結果與**產生它的腳本或完整指令、輸入版本**都存在 probe 內（別人要能重跑），只當**候選假說**，不寫成 REF／Finding 卡、永不當確認證據；要確認得走新預登記與新資料。算力去哪跑依專案規則；超出授權或要花錢就是硬停。
   - 偏好與取捨：interactive 用 `AskUserQuestion`（寫法見「提問紀律」，一題附一個推薦，無依賴的小題可合併）；assisted／autonomous 在授權範圍內選推薦項並寫 AI-PROXY，範圍外照問。
3. **答後重算**：新答案改變哪些節點？哪些變無關、哪些冒出新問題、哪些已能下結論。回第 2 步，直到前沿清空或剩下的只有硬停項。
4. **挑戰假設**（有競爭方向、且值得時才做，不是每次必跑）：載入 `sle:rigor` 寫出什麼證據會推翻推薦方案；方向有分歧或風險高時派 `falsifier`；真有多條競爭路線、想要異質視角才呼叫 `/sle:muse`（先告知使用者要花額度）。把「想法」與「待驗證的事實」分開攤，未驗證的事實不進決策、不自動寫進決策資產。muse 提出但不採納的路線也列出並寫原因。
5. **出口**。

## 提問紀律

每個選項用具體場景說明可見差別、好處、代價及不可逆後果。涉及工作方式時，加上適用時機、代理行為與使用者會看到的變化。

避免術語和空泛比較。例：「要從結論找回當初的實驗，你希望現在建索引，還是等筆記多了再做？」

## Milestone 錨定（先問、高閾值）

跟「知識錨定」不同，milestone 要先問：它會改寫 `.rsx/notes/status.md` 的 MISSION 段，影響之後所有 change 的方向（改使命屬硬停，任何模式都不代決）。收尾若浮出跨多個 change、活幾週的大方向，offer 使用者寫入 MISSION（目標／為什麼／完成判準／開始於）；他說要才覆寫，說不要就不寫、不重複問。ship 收尾不動 MISSION。單一 change 範圍的不要 offer，offer 疲勞會讓真正該問的那次被忽略。
Milestone 結束由使用者喊「milestone X 完成」清空，或由新的 explore 定下新的 milestone 取代。

## 知識錨定（當下寫、高閾值）

這是全 SLE 寫卡的唯一門檻（plan、ship、muse、debug 都指向這裡）。探索中遇到「值得跨 change 重用、且非顯而易見」的知識，**達門檻就當下寫、不先問**，寫完一句話告訴使用者寫了哪張、為什麼；他說不要就移到回收筒。等到收尾才回想，中途一斷就沒了。

只有這些值得寫：
- 第三方 API 的隱藏限制或 gotcha
- 手調出來的複雜配置鏈（環境變數、CLI 參數串）
- 跨多模組才解掉的深層認知
- 失敗根因、驗證缺口、設計債、可重現缺陷

純導讀、邏輯確認、查得到的常識不寫。邊界：「30 天後重讀不能直接避免重踩」，或沒有明確的 reproduction／command／source，就不寫。

卡型：
- 工具／API／設定的限制與做法 → 照 `${CLAUDE_PLUGIN_ROOT}/templates/ref.md` 寫 `.rsx/knowledge/REF-NNN`，frontmatter `source:` 標確定程度：`official-docs`（查過官方並附 URL）、`experiment`（實測重現過）、`inferred`（只是推論），外部來源未驗證的標 `external-unverified`。
- 失敗根因、驗證缺口 → 照 `templates/finding.md` 寫 `.rsx/findings/F-NNN`，標 `status: tentative`，等 ship 判定。

不回填雙向 crossref、不跑 gate。自己剛寫的卡是線索不是證據，之後引用前回原始來源核對。

## 出口

不產 change 儀式檔。依 `${CLAUDE_PLUGIN_ROOT}/skills/about/references/presentation.md` 選表或樹，交出：

- **共享理解摘要**：已解／未解／風險／治理模式與原任務引用／授權（哪些已給、哪些仍要問）；本階段全部 **AI-PROXY**（Trust 可連回原段，無則省略，其他模式無則寫無）。plan 直接讀這份當輸入。
- **一句話 what**（要做什麼＋選定方案）交給 `/sle:plan`；牽涉研究 claim、benchmark、模型效果、proxy 指標時寫成可偽證形式（「做 X 達 Y，若 Z 則證偽」）。純 plumbing、UI 文案、機械修 bug 不適用。
- **實際做了什麼**：只列影響結論的部分：未驗證項、降級了什麼、派了哪些角色與回程（含 `fallback`）、寫了哪些卡。
