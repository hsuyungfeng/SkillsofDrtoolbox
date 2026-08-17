#!/usr/bin/env python3
"""
drug_summarizer.py

使用 DeepSeek API 為健保藥品產生「給付規定」與「AI-note」欠缺欄位。
具備 SQLite 快取 (成本控制第一)、60 req/min 速率限制、指數退避重試、
每 N 行檢查點復原、以及成本斷路器。

語義定義 (不可混淆，各為獨立 API 呼叫):
  給付規定 (Reimbursement Rules): 健保給付條件/限制/禁忌，50-150字，不含臨床資訊。
  AI-note  (Clinical Summary):   適應症/用法用量/副作用，100-300字，不含給付規定。

規格與非協商模式詳見 SKILL.md「Cost Control Strategy」與「Common Mistakes」。
"""

import csv
import json
import os
import sqlite3
import time
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import requests

DEEPSEEK_API_URL = "https://api.deepseek.com/chat/completions"
DEEPSEEK_MODEL = "deepseek-chat"
COST_PER_CALL_USD = 0.001  # 粗估單次呼叫成本，供成本斷路器估算用 (每藥品2次呼叫)

REIMBURSEMENT_PROMPT_TEMPLATE = """你是台灣全民健保藥品給付規定專家。根據以下藥品資訊，僅提供健保給付條件與限制（50-150字），不要提供臨床資訊（適應症、用法用量、副作用等）。若資訊不足以判斷，請只回覆「無資訊」。

藥品名稱: {name}
成分: {ingredients}
劑型: {dosage_form}
ATC代碼: {atc_code}

只回覆給付規定文字本身，不要有前綴說明、標題或引號。"""

CLINICAL_PROMPT_TEMPLATE = """你是臨床藥學專家。根據以下藥品資訊，僅提供臨床摘要（適應症、用法用量、常見副作用，100-300字），不要提供健保給付規定或給付限制。若資訊不足以判斷，請只回覆「無資訊」。

藥品名稱: {name}
成分: {ingredients}
劑型: {dosage_form}
ATC代碼: {atc_code}

只回覆臨床摘要文字本身，不要有前綴說明、標題或引號。"""


class DeepSeekAPIClient:
    """DeepSeek Chat Completions API 呼叫器，含速率限制與指數退避重試。"""

    def __init__(self, api_key: str, max_retries: int = 3, rpm_limit: int = 60, timeout: int = 30):
        if not api_key:
            raise ValueError("api_key 不可為空")
        self.api_key = api_key
        self.max_retries = max_retries
        self.rpm_limit = rpm_limit
        self.timeout = timeout
        self.request_times: List[float] = []

    def _wait_for_rate_limit(self):
        now = time.time()
        self.request_times = [t for t in self.request_times if now - t < 60]
        if len(self.request_times) >= self.rpm_limit:
            sleep_time = 60 - (now - self.request_times[0]) + 0.1
            if sleep_time > 0:
                print(f"   ⏱ 速率限制達上限，休眠 {sleep_time:.1f}s...")
                time.sleep(sleep_time)

    def call(self, prompt: str, max_tokens: int = 500) -> Optional[str]:
        """呼叫 DeepSeek API，失敗時指數退避重試，全部失敗回傳 None。"""
        for attempt in range(self.max_retries):
            try:
                self._wait_for_rate_limit()
                self.request_times.append(time.time())

                response = requests.post(
                    DEEPSEEK_API_URL,
                    headers={
                        "Authorization": f"Bearer {self.api_key}",
                        "Content-Type": "application/json",
                    },
                    json={
                        "model": DEEPSEEK_MODEL,
                        "messages": [{"role": "user", "content": prompt}],
                        "max_tokens": max_tokens,
                        "temperature": 0.3,
                    },
                    timeout=self.timeout,
                )

                if response.status_code == 429:
                    raise RuntimeError(f"429 Too Many Requests: {response.text[:200]}")
                response.raise_for_status()

                data = response.json()
                return data["choices"][0]["message"]["content"].strip()

            except Exception as e:
                wait_time = 2 ** attempt
                if attempt < self.max_retries - 1:
                    print(f"   ⚠ 第 {attempt + 1} 次嘗試失敗: {e}. {wait_time}s 後重試...")
                    time.sleep(wait_time)
                else:
                    print(f"   ❌ 已重試 {self.max_retries} 次仍失敗: {e}")
                    return None
        return None


class DrugCache:
    """SQLite 快取，避免重複呼叫 API (成本控制第一原則)。"""

    def __init__(self, db_path: str = "cache/drug_summaries.db"):
        Path(db_path).parent.mkdir(parents=True, exist_ok=True)
        self.db_path = db_path
        self._init_db()

    def _init_db(self):
        with sqlite3.connect(self.db_path) as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS summaries (
                    drug_code TEXT PRIMARY KEY,
                    reimbursement_rules TEXT,
                    ai_note TEXT,
                    cached_at TIMESTAMP,
                    api_cost REAL
                )
                """
            )
            conn.commit()

    def get(self, drug_code: str) -> Optional[Dict]:
        with sqlite3.connect(self.db_path) as conn:
            row = conn.execute(
                "SELECT reimbursement_rules, ai_note FROM summaries WHERE drug_code = ?",
                (drug_code,),
            ).fetchone()
        return {"給付規定": row[0], "AI-note": row[1]} if row else None

    def set(self, drug_code: str, reimbursement: str, ai_note: str, cost: float = 0):
        with sqlite3.connect(self.db_path) as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO summaries
                (drug_code, reimbursement_rules, ai_note, cached_at, api_cost)
                VALUES (?, ?, ?, datetime('now'), ?)
                """,
                (drug_code, reimbursement, ai_note, cost),
            )
            conn.commit()

    def stats(self) -> Dict:
        with sqlite3.connect(self.db_path) as conn:
            row = conn.execute("SELECT COUNT(*), SUM(api_cost) FROM summaries").fetchone()
        return {"cached_drugs": row[0] or 0, "total_api_cost": row[1] or 0.0}


class ProgressCheckpoint:
    """每 N 行儲存進度，供中斷後復原 (供人工檢視用；本模組目前不會自動從中復原)。"""

    def __init__(self, checkpoint_dir: str = "cache/checkpoints"):
        self.checkpoint_dir = Path(checkpoint_dir)
        self.checkpoint_dir.mkdir(parents=True, exist_ok=True)

    def save(self, processed_rows: int, failed_count: int, total_cost: float):
        checkpoint = {
            "timestamp": datetime.now().isoformat(),
            "processed_rows": processed_rows,
            "failed_count": failed_count,
            "total_cost": total_cost,
        }
        checkpoint_file = self.checkpoint_dir / f"checkpoint_{processed_rows}.json"
        with open(checkpoint_file, "w", encoding="utf-8") as f:
            json.dump(checkpoint, f, ensure_ascii=False, indent=2)
        print(f"   ✓ 檢查點已儲存: {processed_rows} 行, ${total_cost:.2f}")

    def latest(self) -> Optional[Dict]:
        checkpoints = sorted(
            self.checkpoint_dir.glob("checkpoint_*.json"),
            key=lambda p: int(p.stem.split("_")[1]),
            reverse=True,
        )
        if not checkpoints:
            return None
        with open(checkpoints[0], "r", encoding="utf-8") as f:
            return json.load(f)


def _filter_rows_by_mode(rows: List[Dict], mode: str) -> List[Dict]:
    """依 update_mode 篩選要處理的行。"""
    if mode == "regenerate_all":
        return rows
    if mode == "fill_missing":
        return [
            r for r in rows
            if not (r.get("給付規定") or "").strip() or not (r.get("AI-note") or "").strip()
        ]
    if mode == "selective":
        return [
            r for r in rows
            if not (r.get("給付規定") or "").strip() and not (r.get("AI-note") or "").strip()
        ]
    return rows


def _build_prompts(row: Dict) -> Tuple[str, str]:
    """建立 給付規定/AI-note 兩個獨立 prompt，避免語意混淆。"""
    ctx = {
        "name": row.get("藥品中文名稱") or row.get("藥品英文名稱") or "",
        "ingredients": row.get("成分") or "",
        "dosage_form": row.get("劑型") or "",
        "atc_code": row.get("ATC代碼") or "",
    }
    return (
        REIMBURSEMENT_PROMPT_TEMPLATE.format(**ctx),
        CLINICAL_PROMPT_TEMPLATE.format(**ctx),
    )


def _save_enrichment_csv(path: str, data: List[Dict]):
    with open(path, "w", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=["藥品代號", "給付規定", "AI-note"])
        writer.writeheader()
        writer.writerows(data)


def summarize_drugs(
    csv_path: str,
    output_path: Optional[str] = None,
    update_mode: str = "fill_missing",
    cost_limit: float = 300,
    checkpoint_interval: int = 1000,
    api_key: Optional[str] = None,
    cache_db_path: str = "cache/drug_summaries.db",
    checkpoint_dir: str = "cache/checkpoints",
    api_client: Optional[DeepSeekAPIClient] = None,
) -> Dict:
    """
    使用 DeepSeek API 產生 給付規定 + AI-note，具快取/速率限制/檢查點/成本斷路器。

    Args:
        csv_path: 待豐富的 CSV 路徑 (需含 藥品代號/藥品中文名稱/成分/劑型/ATC代碼 等欄位)
        output_path: 輸出豐富結果CSV路徑 (預設 cache/enrichment.csv)
        update_mode: "fill_missing" | "regenerate_all" | "selective"
        cost_limit: 累計成本超過此值時停止 (USD)
        checkpoint_interval: 每N行儲存一次檢查點
        api_key: DeepSeek API 金鑰 (預設讀取環境變數 DEEPSEEK_API_KEY)
        cache_db_path: SQLite 快取路徑
        checkpoint_dir: 檢查點目錄
        api_client: 測試/依賴注入用，可傳入自訂 DeepSeekAPIClient 取代預設實作

    Returns:
        {status, rows_processed, rows_failed, total_cost, output_file, cache_stats}
        失敗時含 "error"。
    """
    output_path = output_path or "cache/enrichment.csv"
    Path(output_path).parent.mkdir(parents=True, exist_ok=True)

    csv_path_obj = Path(csv_path)
    if not csv_path_obj.exists():
        return {"status": "error", "error": f"找不到檔案: {csv_path}"}

    if api_client is None:
        api_key = api_key or os.getenv("DEEPSEEK_API_KEY")
        if not api_key:
            return {"status": "error", "error": "缺少 DEEPSEEK_API_KEY (未傳入 api_key 也未設定環境變數)"}
        api_client = DeepSeekAPIClient(api_key=api_key)

    cache = DrugCache(db_path=cache_db_path)
    checkpoint = ProgressCheckpoint(checkpoint_dir=checkpoint_dir)

    with open(csv_path_obj, "r", encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)
        rows = list(reader)

    rows_to_process = _filter_rows_by_mode(rows, update_mode)
    print(f"   共 {len(rows)} 行，需處理 {len(rows_to_process)} 行 (mode={update_mode})")

    enrichment_data: List[Dict] = []
    total_cost = 0.0
    failed_count = 0
    cache_hits = 0

    for i, row in enumerate(rows_to_process, 1):
        drug_code = (row.get("藥品代號") or "").strip()
        if not drug_code:
            continue

        # 快取優先: API呼叫前一定先檢查
        cached = cache.get(drug_code)
        if cached:
            enrichment_data.append({
                "藥品代號": drug_code,
                "給付規定": cached["給付規定"],
                "AI-note": cached["AI-note"],
            })
            cache_hits += 1
            continue

        reimbursement_prompt, clinical_prompt = _build_prompts(row)
        reimbursement = api_client.call(reimbursement_prompt, max_tokens=300)
        ai_note = api_client.call(clinical_prompt, max_tokens=500)

        if reimbursement is not None and ai_note is not None:
            reimbursement = reimbursement.strip() or "無資訊"
            ai_note = ai_note.strip() or "無資訊"
            call_cost = COST_PER_CALL_USD * 2  # 每藥品2次API呼叫 (給付規定 + AI-note)
            cache.set(drug_code, reimbursement, ai_note, cost=call_cost)
            enrichment_data.append({
                "藥品代號": drug_code,
                "給付規定": reimbursement,
                "AI-note": ai_note,
            })
            total_cost += call_cost
        else:
            enrichment_data.append({
                "藥品代號": drug_code,
                "給付規定": "無資訊",
                "AI-note": "無資訊",
            })
            failed_count += 1

        # 成本斷路器
        if total_cost > cost_limit:
            print(f"⚠ 成本上限 ${cost_limit} 已超過，停止處理。")
            break

        if i % checkpoint_interval == 0:
            checkpoint.save(i, failed_count, total_cost)
            print(f"   進度: {i}/{len(rows_to_process)} 行, ${total_cost:.2f}, 失敗 {failed_count} 筆")

    _save_enrichment_csv(output_path, enrichment_data)

    cache_stats = cache.stats()
    cache_stats["cache_hits"] = cache_hits

    return {
        "status": "success",
        "rows_processed": len(enrichment_data),
        "rows_failed": failed_count,
        "total_cost": total_cost,
        "output_file": output_path,
        "cache_stats": cache_stats,
    }
