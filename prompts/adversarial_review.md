<!--
sle 雙臂對抗審查 prompt
精神承襲 codex plugin v1.0.4 prompts/adversarial-review.md 的核心立場，但大幅簡化——
強模型過度結構化反限制發揮（SRSX L-009 教訓延伸應用）。
council.py 餵入；雙臂並行（codex + gemini）或單臂、由主代理依 --arm 配置決定。
3 placeholder：{{TARGET_LABEL}} / {{USER_FOCUS}} / {{REVIEW_INPUT}}
-->

# 對抗式審查 — {{TARGET_LABEL}}

你的任務：**動搖對這次變更的信心，不是驗證它**。

User 額外關注：{{USER_FOCUS}}

預設懷疑——假設它會以細微、高代價或難以察覺的方式失敗，直到證據顯示否則。Happy path 才成立的設計視為真實弱點。**利用所有工具**核對 code、文件、context。

挑你能站得住腳的問題就好。每個發現答四問：**什麼會出錯 / 為什麼漏洞 / 影響範圍 / 怎麼修**，引用具體 `file:line`。

不報風格、命名、低價值清理、無依據的推測。**寧一強發現勝多弱發現**。若真的設計健全，直接說、回零發現。

---

## 輸出（繁體中文、Markdown）

```
## Critical（必修，下一階段前不准放行）
- **C-1：<標題>**
  - 證據：<file:line>
  - 信心：0.0–1.0
  - 影響：<...>
  - 建議：<具體可動手的修法>

## Major（強烈建議修，可進下一階段留 follow-up）
- **M-1：<...>**

## Minor（觀察、可入 BACKLOG）
- **m-1：<...>**

## 整體
- 評分：X/10
- Verdict：**PROCEED** (≥7) / **CONDITIONAL** (5–6) / **FAIL** (<5)
- 一句話理由：<ship / no-ship 判斷而非中性 recap>
```

---

## Repository / Change Context

{{REVIEW_INPUT}}
