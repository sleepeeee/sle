---
name: fig
description: 要把結果畫成圖或放進報告前先讀 — 八條鐵則、落點與 caption 寫法
argument-hint: '<這張圖要說什麼（一句話的主張）>'
---

# sle / fig — 圖表與報告產出

> **工具型 skill**：獨立可呼叫、**不參與 ship 收尾守門**（同 exp／lit／muse）。
> 若 `${CLAUDE_PLUGIN_ROOT}` 以字面出現（未被替換，如 Codex 環境）：plugin 根 = 本 SKILL.md 所在目錄的上上層（`<plugin根>/skills/<name>/SKILL.md`）；本機安裝下即 `C:/sle`。MUST NOT 把含未替換變數的命令原樣丟進 shell。
> 哲學：ponytail + karpathy。零新腳本、不附樣式模組——下面那段 rcParams 直接貼進畫圖腳本就好，多一個要維護的共用檔不划算。

## 一張圖是一個主張，不是陣列的截圖

它只講一件事，而且跳過內文直接看圖的人也要能拿到正確的那件事。預設 matplotlib 的輸出達不到這個標準：尺寸是給螢幕看的、標題搶了 caption 的位置、配色轉灰階就糊掉、該是向量的地方輸出點陣。

## 先選場景，鐵則的嚴格度跟著場景走

同一套規則硬套在所有情境會壞事。**開始畫之前先決定這張圖是哪一種**：

| 場景 | 典型產出 | 鐵則怎麼套 |
|---|---|---|
| **發表圖** | 論文、投稿、正式報告裡的圖 | 八條**全部**照嚴格版 |
| **簡報與診斷圖** | 給指導教授看的投影片、自己看的除錯圖、組會用圖 | 第 1、2、4 條放寬（見下方各條的「簡報例外」），**第 3、5、6、7、8 條照樣是鐵則**——數字要有出處、要說清楚有幾個 seed、軸要標單位、不准用彩虹色階、字體一致，這幾條跟場景無關 |

**這個分級是刻意的**：3.25 吋單欄配 8pt 字是雙欄論文排版的規格，硬套到 16:9 投影片上，台下看不見；15 類別的混淆矩陣、晶圓缺陷分布圖擠進 3.25 吋只會糊成一片。**MUST NOT 用「發表圖的規格」當成所有圖的預設**。

## 八條鐵則（SHALL）

1. **用最終要顯示的尺寸畫。** 先決定這張圖顯示時多寬，用那個寬度建圖。**MUST NOT 先畫大再縮**——8 吋畫好縮進 3.25 吋的欄，刻度字就剩 3pt，這是真實論文圖看不清楚最常見的原因。發表圖：單欄 ≈ 3.25 吋、跨欄 ≈ 6.75 吋。**簡報例外**：投影片用 8-10 吋寬配 14-18pt 字；大型混淆矩陣、晶圓圖、樣本網格該多大就多大，**MUST NOT 為了守單欄寬把內容擠爛**。這條真正在禁的是「畫完再縮」，不是某個特定寬度。
2. **輸出向量——但點多到會卡就不要。** 圖表（軸、線、文字）SHALL 輸出 PDF（給文件用）＋ SVG（給預覽／markdown 用）；點陣化的圖表是缺陷，一放大就糊。PNG 只給真的是點陣的內容：照片、樣本影像網格、像素級熱圖。**例外（照實記，不是偷懶）**：資料點多到向量檔會大到卡住編輯器或瀏覽器（晶圓上數萬顆 die 的散佈圖、點雲）時，SHALL 改輸出高解析 PNG（≥300 dpi）並在 caption 或腳本註解寫明為何用點陣。**簡報例外**：PowerPoint 對 PDF 支援差，投影片用圖出 PNG（≥300 dpi）即可。
3. **每個數字都來自實際跑出來的結果。** 只能取自 EXP 卡的 `runs`／`results/` 或既有知識卡裡有出處的數字。**MUST NOT 畫憑印象、憑合理推測、或四捨五入後就忘了原值的數字**，也 MUST NOT 把合成的示範資料留在會交付的腳本裡。這條是既有 `runs 全記` 紅線在圖上的延伸。
4. **發表圖不要 `ax.set_title`。** 有 caption 的地方，標題是 caption 的工作，圖上再放一次是重複又吃垂直空間；多圖組合用 (a)(b) panel 標號指名。**簡報例外**：投影片與診斷圖**沒有 caption 這個位置**，這時 title SHALL 存在——台下三秒內要知道這張在講什麼，靠的就是它。
5. **畫出不確定度，或明說沒有。** 一個 seed 是軼事不是結果。SHALL 畫跨 seed 的區間（mean ± std 或 95% CI）並在 caption 寫明 seed 數；只有一次 run 就照實寫「單一 seed」，MUST NOT 用畫法暗示跑了很多次。對應 EXP 卡的 confidence 分級（n<3 → tentative）。畫 std 時**用哪個 `ddof` SHALL 與卡上記的一致**（預設 `ddof=1`），並在 caption 寫明——`numpy.std` 預設是 `ddof=0`，直接畫會跟卡上的數字對不起來。
6. **軸要標單位。** 「Loss」是標籤；「step」沒說是 optimizer step 還是 token 數就不是。
7. **色盲與灰階安全。** MUST NOT 用 `jet`／`rainbow`／`hsv`——它們會在資料裡憑空造出結構。順序型資料用 `viridis`／`cividis`，發散型用 `RdBu`，分類用色盲安全的離散色盤，並且讓線條同時靠**線型或標記**區分，不是只靠顏色。
8. **同一份產出裡所有圖用同一套無襯線字。** 刻度字會印到 5-8pt，無襯線比較耐。整份文件的圖要一致，包含流程圖。

貼進腳本的最小設定（零外部依賴、不建共用模組）：

```python
import matplotlib as mpl
mpl.rcParams.update({
    "figure.figsize": (3.25, 2.2),   # 發表圖單欄；跨欄 (6.75, 3.0)；投影片 (9, 5)
    "figure.dpi": 150,               # 螢幕預覽；出 PNG 時另外傳 dpi=300
    "font.family": "sans-serif",
    "font.size": 8, "axes.labelsize": 8, "xtick.labelsize": 7, "ytick.labelsize": 7,
    # 投影片改成 font.size 16 / labelsize 16 / ticklabelsize 14，並保留 ax.set_title
    "axes.spines.top": False, "axes.spines.right": False,
    "savefig.bbox": "tight", "savefig.pad_inches": 0.02,
})
# 發表圖存兩份：PDF 給文件、SVG 給預覽與 markdown
fig.savefig(out.with_suffix(".pdf")); fig.savefig(out.with_suffix(".svg"))
# 投影片用圖、或點多到向量檔會卡住時：改出高解析點陣，並在 caption/註解寫明理由
# fig.savefig(out.with_suffix(".png"), dpi=300)
```

## 落點：圖放哪、腳本放哪

**腳本 SHALL 與圖同一個資料夾**（`loss-curve.py` → `loss-curve.pdf`／`.svg`）。腳本不見的圖，審稿人要你多跑一個 seed 時就改不動了。

| 這張圖是給 | 放哪 |
|---|---|
| 某個實驗 | 實驗目錄（`.rsx/sle.lock` 的 `experiments_dir`，未設定時為專案根 `experiments/`）的 `EXP-NN_<slug>/figures/`（進 git；**MUST NOT 放進 `results/`**——那整個資料夾 gitignore，圖會消失） |
| 知識卡引用 | **放在引用它的那張卡所在目錄底下的 `figures/<slug>/`**：REF 卡在 `.rsx/knowledge/` → 圖進 `.rsx/knowledge/figures/<slug>/`；Finding 卡在 `.rsx/findings/` → 圖進 `.rsx/findings/figures/<slug>/`。這樣卡內一律寫 `![...](figures/<slug>/x.svg)` 就會通。**MUST NOT 把所有圖集中到 `knowledge/figures/` 再從 Finding 卡用那個相對路徑指過去——那會 404** |
| 使用者要的正式報告／簡報文件 | 走該專案既有的報告資料夾慣例（全域規則：開夾就套腳手架、勿平鋪）。SLE 不指定位置，但**這八條鐵則照樣適用** |

**MUST NOT 把要引用的圖寫到 `/tmp`、暫存目錄，或任何不會進版控的地方。** 中間資料丟暫存沒問題，圖和產生它的腳本不是中間資料。

## caption：跟圖一起寫，不是草稿寫完才補

格式是**先用一句話講出結論，再補讀者要相信它所需的細節**：

> **LPO 用三分之一的計算量就到達 reward 平原。** 保留集 reward 對訓練計算量，LPO 與兩個基線；5 個 seed 的平均，色帶為 95% 區間。虛線是預訓練模型。

- **第一句講發現，不講設定。**「LPO 與基線的訓練曲線」只是把軸標籤再唸一次。
- **圖要能單獨站著。** 跳過內文的人也要拿到正確的主張。
- **方法細節寫在這裡**，因為圖上沒地方放：seed 數、色帶代表什麼、有沒有平滑、有沒有正規化、哪些點有納入擬合。
- **該說沒有的就說**：單一 seed、軸被截斷、run 提早停掉。
- 單圖大約 25-40 字，多圖每個 panel 各有一句。

## 多圖組合

- 每個 panel SHALL 標 (a)(b)，放左上。內文要能講「圖 2b」。
- panel 共用同一個量時 SHALL 共用軸範圍（`sharey=True`），否則讀者會比較兩個不可比的高度。
- 一張圖一個圖例，放在 panel 外面，不是每個 panel 各一個。
- panel 照論證順序排（左到右、上到下），(a) 是內文先討論的那個。
- **撐不起同一個主張的 panel 就是不同的圖。** 2×3 格互不相干的圖是一張聯絡簿，caption 會寫成流水帳。

## 報告怎麼組織

- 一個主題一個資料夾，圖進 `figures/`、資料進 `data/`，**MUST NOT 把檔案平鋪在根目錄**，也 MUST NOT 先建一堆空資料夾佔位。
- 報告內用相對連結引用圖；對話裡交付時給完整路徑。
- 報告裡的每個數字 SHALL 能追到 EXP 卡或知識卡，追不到的就 MUST NOT 寫進去。
- 已經發出去的產出就留在原路徑；要重組舊產出先問，並且改完要回頭確認連結還通。

## 出口

圖（PDF＋SVG）＋ 產生它的腳本落在上表對應位置並進 git；caption 與圖一起寫好。對話裡回報時給路徑，MUST NOT 只說「圖畫好了」。
