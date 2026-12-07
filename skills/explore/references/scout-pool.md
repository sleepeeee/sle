# 專業 Agent 路由

角色正本是 prompts/scouts/roles.json 加各角色的 prompt；scripts/scout_agents.py 生成 Claude plugin agents/ 與 Codex 產物 agents/codex/。宿主原生角色可發現時按名稱委派，Claude 使用 sle:<name>；Codex 在隔離測試環境依腳本 stage 到 .codex/agents/ 或使用者明確指定的 agents 目錄，並實測發現。不得自動改宿主設定、猜測已註冊或使用同名未知角色；未發現時回落到現有通用子代理與原始 prompt，記 fallback。

| 角色 | 能力缺口 |
|---|---|
| sle-tech | 技術、原始碼、官方文件、現成方案 |
| sle-lit-light | 學術摘要、文獻地圖 |
| sle-community | 真實使用者經驗與踩坑 |
| sle-video | 影片、演講、教學 |
| sle-knowledge | 本地知識、版本與證據依賴 |
| sle-theory | 理論推導、競爭解釋、最小反例 |

主代理先辨識會改變決策的缺口，再依角色能力、來源可用性、成本、獨立性及預期資訊價值派遣。無需使用者點名；community/video 有實質需求即可派。單點低成本自行查；獨立缺口可並行，沿用預設最多兩個並行與深度 fan-out ≥3 的成本核准；只在原授權內調度，禁止擅自擴權。派工信封仍為 ONE_LINE_WHAT、WHY_NOW、DECISION_CRITERIA、LOCAL_KNOWLEDGE；缺首或第三欄回 INVALID_BRIEF。附授權邊界、來源／版本及已查項。回報實際工具、證據、未知、限制、完成狀態；不能假裝派工成功。結果回來後主代理核對原件、判斷缺口是否解除，必要補派不同角度；不為填滿角色而派遣。

社群 cookie 平台查詢仍受原 prompt 單次累計上限，主代理分配共享額度；429 停通道。學術只看摘要角色不得冒充全文；深讀走 sle:lit。所有角色只讀探索、沒有授權權力；不是正式 Council、不能計入異質席位、不能自行升格結論。
