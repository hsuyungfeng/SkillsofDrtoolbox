#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
醫療服務給付項目更新 Pipeline
- 篩選診療項目代碼結尾為C的項目
- 查舊CSV取得支付規定作為參考（若無舊版則略過此步驟）
- 本地RAG（關鍵詞/代碼比對）+ 本地LLM（OpenAI相容API，8080埠）重新生成支付規定（≤50字）
- 點數>350且查無規定時記錄NotebookLM待查清單
"""

import pandas as pd
import json
import sys
from pathlib import Path
from typing import Optional

sys.path.insert(0, str(Path(__file__).parent))
from process_rag_optimized import MedicalRAGProcessor, LLM_BASE_URL, LLM_MODEL

BASE_DIR = Path(__file__).parent.parent
CURRENT_DIR = BASE_DIR / "current"
RAG_DIR = BASE_DIR / "審查注意事項"
OLD_CSV = CURRENT_DIR / "醫療服務給付項目251027準確板_已優化填入支付規定.csv"

# 舊版CSV裡已知污染片段：確認為截斷/錯置的殘缺列表項，套用在339筆完全不相關的
# 項目上（門診診察費分級、腎臟移植諮詢費、X光片診察...），視同無舊版參考
BAD_OLD_REG_PATTERNS = [
    "護理人員訪視次數在三十人次",
]


def is_bad_old_reg(reg: str) -> bool:
    return any(p in reg for p in BAD_OLD_REG_PATTERNS)


def find_latest_csv(target: Optional[str] = None) -> Path:
    """自動偵測最新CSV（排除舊版），或接受指定檔名"""
    if target:
        p = CURRENT_DIR / target
        if not p.exists():
            raise FileNotFoundError(f"找不到: {p}")
        return p
    candidates = [
        f
        for f in CURRENT_DIR.glob("*.csv")
        if "支付規定" not in f.name
        and "251027" not in f.name
        and "251215" not in f.name
        and "test_batch" not in f.name
    ]
    if not candidates:
        raise FileNotFoundError("current/ 目錄找不到新版CSV")
    return max(candidates, key=lambda f: f.stat().st_mtime)


def load_old_regulations(old_csv: Path) -> dict:
    """載入舊CSV的支付規定，以診療項目代碼為key；舊版不存在時回傳空dict（首次執行時正常）"""
    if not old_csv.exists():
        print(f"舊CSV不存在（{old_csv.name}），略過舊版參考，全部改用RAG+LLM生成")
        return {}
    df = pd.read_csv(old_csv, encoding="utf-8-sig")
    code_col = next(c for c in df.columns if "診療項目代碼" in c)
    result = {}
    skipped_bad = 0
    if "支付規定" in df.columns:
        for _, row in df.iterrows():
            code = str(row[code_col]).strip()
            reg = str(row["支付規定"]).strip() if pd.notna(row["支付規定"]) else ""
            if reg and reg != "null":
                if is_bad_old_reg(reg):
                    skipped_bad += 1
                    continue
                result[code] = reg
    print(f"舊CSV載入 {len(result)} 筆有效支付規定（過濾掉 {skipped_bad} 筆已知污染片段）")
    return result


def filter_c_items(df: pd.DataFrame, code_col: str) -> pd.DataFrame:
    """篩選診療項目代碼結尾為C的項目"""
    mask = df[code_col].astype(str).str.strip().str.endswith("C")
    result = df[mask].copy()
    print(f"篩選xxxC項目：{len(result)} 筆（共{len(df)}筆）")
    return result


def generate_regulation(
    processor: MedicalRAGProcessor,
    code: str,
    chinese_name: str,
    old_reg: str,
) -> str:
    """本地RAG（關鍵詞比對）+ 本地LLM生成支付規定（≤50字）"""
    search_results = processor.semantic_search(code, chinese_name, top_k=3)

    if not search_results and not old_reg:
        return "null"

    parts = []
    if old_reg:
        parts.append(f"舊版支付規定參考：{old_reg}")
    if search_results:
        rag_text = "\n".join(
            [doc["content"][:1500] for doc in search_results if doc.get("content")]
        )
        parts.append(f"法規文件：\n{rag_text}")

    context = "\n\n".join(parts)

    prompt = f"""根據以下資料，為診療項目代碼「{code}」（{chinese_name}）提供健保支付規定摘要。
要求：
1. 僅回覆支付規定內容，不要包含任何說明或前綴文字
2. 不要重複中文項目名稱的內容
3. 回覆必須小於50字元
4. 內容必須是這個項目特有的規定細節（例如：申報條件、次數/頻率限制、排除情形、檢附文件要求等具體規則）
5. 若參考資料跟這個項目對不上、或只能生成「需符合適應症」「應檢附相關文件」這類套用在任何項目都成立的空泛通用句，請回覆 null，不要編造
6. 若無相關規定請只回覆 null

參考資料：
{context}
"""
    result = processor.chat(prompt, max_tokens=150)
    if len(result) > 50:
        result = result[:50]
    if not result or result.lower() == "null":
        return "null"
    if result in chinese_name or chinese_name in result:
        return "null"
    return result


def run_pipeline(target_csv: Optional[str] = None):
    """主流程"""
    new_csv = find_latest_csv(target_csv)
    print(f"處理目標：{new_csv.name}")

    # 讀取新CSV，用utf-8-sig消除BOM
    df = pd.read_csv(new_csv, encoding="utf-8-sig")
    code_col = next(c for c in df.columns if "診療項目代碼" in c)
    df = df.rename(columns={code_col: "診療項目代碼"})
    code_col = "診療項目代碼"

    # 篩選xxxC
    df_c = filter_c_items(df, code_col)

    # 載入舊CSV支付規定
    old_regs = load_old_regulations(OLD_CSV)

    # 初始化RAG處理器
    processor = MedicalRAGProcessor(
        str(CURRENT_DIR), str(RAG_DIR), base_url=LLM_BASE_URL, model=LLM_MODEL
    )
    processor.load_documents()

    # 新增支付規定欄位
    df_c = df_c.copy()
    df_c["支付規定"] = "null"
    nlm_needed = []

    total = len(df_c)
    for i, (idx, row) in enumerate(df_c.iterrows()):
        if i % 50 == 0:
            print(f"進度: {i}/{total}")

        code = str(row[code_col]).strip()
        chinese_name = str(row.get("中文項目名稱", ""))
        try:
            points = (
                float(row["健保支付點數"]) if pd.notna(row.get("健保支付點數")) else 0
            )
        except (ValueError, TypeError):
            points = 0

        old_reg = old_regs.get(code, "")
        reg = generate_regulation(processor, code, chinese_name, old_reg)

        if reg == "null" and points > 350:
            nlm_needed.append({"code": code, "name": chinese_name, "points": points})

        df_c.at[idx, "支付規定"] = reg

    # 輸出CSV
    output_name = f"醫療服務給付項目_{new_csv.stem}_C類已填支付規定.csv"
    output_path = CURRENT_DIR / output_name
    df_c.to_csv(output_path, index=False, encoding="utf-8-sig")
    print(f"輸出：{output_path}（{len(df_c)}筆）")

    # 輸出NotebookLM待查清單
    if nlm_needed:
        nlm_list_path = CURRENT_DIR / f"notebooklm_pending_{new_csv.stem}.json"
        with open(nlm_list_path, "w", encoding="utf-8") as f:
            json.dump(nlm_needed, f, ensure_ascii=False, indent=2)
        print(f"NotebookLM待查：{len(nlm_needed)}筆 → {nlm_list_path}")

    return output_path, nlm_needed


if __name__ == "__main__":
    target = sys.argv[1] if len(sys.argv) > 1 else None
    run_pipeline(target)
