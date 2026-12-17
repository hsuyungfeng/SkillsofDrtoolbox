# Doctor Toolbox Skills Repository Guide (`SkillsofDrtoolbox`)

本倉庫包含台灣全民健康保險（NHI）醫療給付與用藥資料庫的兩大核心自動化處理技能（Skills）。AI Agent 可根據任務需求呼叫對應技能模組：

---

## 📂 技能目錄導覽 (Skills Directory)

```
/home/hsuyungfeng/DevSoft/SkillsofDrtoolbox/
├── skillOfmedicorder/              # 診療項目給付規定生成技能 (B+C 雙類別)
│   ├── SKILL.md                    # 技能定義與規格說明
│   ├── AGENTS.md                   # Agent 操作手冊
│   ├── rag_processing/             # RAG 檢索與 Pipeline 核心
│   └── 審查注意事項/               # 官方審查注意事項知識庫 (3,219 節點)
│
└── skilldeepseek-drug-summarizer/  # 健保用藥季度更新與豐富化技能
    ├── SKILL.md                    # 技能定義與規格說明
    ├── AGENTS.md                   # Agent 操作手冊
    ├── cache/drug_summaries.db     # SQLite 摘要快取庫
    └── run_drug_update_260928.py   # 自動化更新與整併腳本
```

---

## 🏥 技能一：`skillOfmedicorder`（醫療服務給付項目更新）

* **適用情境**：
  * 收到最新發布的醫療服務給付項目檔（如 `261001BC.csv`）。
  * 需為 B 類與 C 類診療項目建立三段式繁體中文「支付規定」（審查原則格式，$\le 400$ 字元）。
* **快速執行指令**：
  ```bash
  cd /home/hsuyungfeng/DevSoft/SkillsofDrtoolbox/skillOfmedicorder
  PYTHONUNBUFFERED=1 uv run --with pandas --with openai --with pymupdf --with python-docx \
    python3 -u rag_processing/pipeline.py 醫療服務給付項目及支付標準261001BC.csv \
    2>&1 | tee current/pipeline_run.log
  ```
* **核心規範**：
  * 排除「診察費」（148 筆）。
  * 保留原始「備註」欄位不動。
  * 三層 Context 優先權：備註原文 > 260801舊版 > RAG 審查注意事項。

---

## 💊 技能二：`skilldeepseek-drug-summarizer`（健保用藥季度更新）

* **適用情境**：
  * 季度收到最新全量健保用藥清單（如 `260928.csv`）。
  * 需要與既有基準檔（如 `260907`）比對找出新藥，生成「給付規定」與「AI-note」。
  * 需要將藥價 $> 0$ 之給付規定整併入 `AI-note` 的「`**藥品基本資訊**`」區塊。
* **快速執行指令**：
  ```bash
  cd /home/hsuyungfeng/DevSoft/SkillsofDrtoolbox/skilldeepseek-drug-summarizer
  python3 run_drug_update_260928.py
  ```
* **核心規範**：
  * 清洗 4 原則：支付價 $\ge 0$、永久藥證（9991231）、5 年起日窗口、去重複保留最新。
  * 支付價 $= 0.00$ 標記為 `自費`；支付價 $> 0$ 保留數值。
  * 藥價 $> 0$ 且給付規定有內容者，整併入 `AI-note` 內。

---

## 🛠️ 共用環境與 LLM 服務
* 本地 OpenAI 相容服務：`http://localhost:8080/v1`（Model: `/models/Ornith-1.5-35B-Q5_K_M.gguf`）。
* 兩大技能均具備容錯、快取持久化與 UTF-8-SIG Excel 相容輸出支援。

## 子代理收尾規則（herdr）
- 完成、失敗或阻斷任務後：(1) 把完整結果寫入派工指定的產出檔；(2) 依 `../skills/herdr/SKILL.md` 使用 herdr 回報 planner（pane 由派工訊息提供，不得寫死）；(3) 確認回報已記錄。
- 完整規則見 `../AGENTS.md` §2.1「多代理協作」；範本見 `../.claude/agents/herdr-worker.md`。
- 驗收：`../scripts/check-handoff.sh <phase 目錄>` 回 0。
