#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
針對目前「支付規定」仍為 null 的項目，用（可能已更新的）審查注意事項文件庫
重新查詢並生成，就地更新輸出CSV。其餘已有內容的項目不動。

用途：審查注意事項/ 新增文件後，重跑此腳本讓先前查無規定的項目有機會被新文件補上。
"""

import sys
import json
import pandas as pd
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from process_rag_optimized import MedicalRAGProcessor
import pipeline

BASE_DIR = Path(__file__).parent.parent
CURRENT_DIR = BASE_DIR / "current"
RAG_DIR = BASE_DIR / "審查注意事項"
OUTPUT_CSV = CURRENT_DIR / "醫療服務給付項目_醫療服務給付項目及支付標準260801_C類已填支付規定.csv"
NLM_PENDING = CURRENT_DIR / "notebooklm_pending_醫療服務給付項目及支付標準260801.json"


def main():
    df = pd.read_csv(OUTPUT_CSV, encoding="utf-8-sig", keep_default_na=False)
    code_col = "診療項目代碼"

    null_mask = df["支付規定"].astype(str).str.strip() == "null"
    null_codes = df.loc[null_mask, code_col].astype(str).str.strip().tolist()
    print(f"待重新查詢: {len(null_codes)} 筆（目前為 null）")

    old_regs = pipeline.load_old_regulations(pipeline.OLD_CSV)

    processor = MedicalRAGProcessor(
        str(CURRENT_DIR), str(RAG_DIR), base_url=pipeline.LLM_BASE_URL, model=pipeline.LLM_MODEL
    )
    processor.load_documents()

    nlm_needed = []
    if NLM_PENDING.exists():
        with open(NLM_PENDING, "r", encoding="utf-8") as f:
            nlm_needed = json.load(f)
    nlm_codes = {item["code"] for item in nlm_needed}

    resolved = 0
    for i, code in enumerate(null_codes):
        if i % 20 == 0:
            print(f"進度: {i}/{len(null_codes)}（已解出 {resolved}）", flush=True)

        idx = df.index[df[code_col].astype(str).str.strip() == code]
        if len(idx) == 0:
            continue
        idx = idx[0]

        chinese_name = str(df.at[idx, "中文項目名稱"])
        old_reg = old_regs.get(code, "")

        new_reg = pipeline.generate_regulation(processor, code, chinese_name, old_reg)

        if new_reg != "null":
            resolved += 1
        df.at[idx, "支付規定"] = new_reg

        try:
            points = float(df.at[idx, "健保支付點數"])
        except (ValueError, TypeError):
            points = 0

        if new_reg == "null" and points > 350:
            if code not in nlm_codes:
                nlm_needed.append({"code": code, "name": chinese_name, "points": points})
                nlm_codes.add(code)
        elif new_reg != "null" and code in nlm_codes:
            nlm_needed = [item for item in nlm_needed if item["code"] != code]
            nlm_codes.discard(code)

    df.to_csv(OUTPUT_CSV, index=False, encoding="utf-8-sig")
    print(f"\n已解出 {resolved}/{len(null_codes)} 筆，輸出：{OUTPUT_CSV}")

    with open(NLM_PENDING, "w", encoding="utf-8") as f:
        json.dump(nlm_needed, f, ensure_ascii=False, indent=2)
    print(f"NotebookLM待查更新：{len(nlm_needed)}筆 → {NLM_PENDING}")


if __name__ == "__main__":
    main()
