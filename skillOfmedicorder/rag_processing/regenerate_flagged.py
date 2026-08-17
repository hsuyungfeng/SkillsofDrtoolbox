#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
針對品質抽查抓出的可疑項目（同一段支付規定文字被套用在多個不相關項目上），
用修正後的 old_regs 過濾 + 收緊過的提示詞重新生成，就地更新輸出CSV。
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


def find_flagged_codes(df: pd.DataFrame) -> list:
    """找出「支付規定」文字被超過1個不同項目重複套用的可疑筆數"""
    filled = df[df["支付規定"].str.strip() != "null"]
    dup = filled.groupby("支付規定")["診療項目代碼"].apply(list)
    dup = dup[dup.apply(len) > 1]
    codes = [c for codes in dup for c in codes]
    return codes


def main():
    df = pd.read_csv(OUTPUT_CSV, encoding="utf-8-sig", keep_default_na=False)
    code_col = "診療項目代碼"

    flagged_codes = find_flagged_codes(df)
    print(f"待重新生成: {len(flagged_codes)} 筆")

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

    changed = 0
    for i, code in enumerate(flagged_codes):
        if i % 20 == 0:
            print(f"進度: {i}/{len(flagged_codes)}")

        idx = df.index[df[code_col].astype(str).str.strip() == code]
        if len(idx) == 0:
            continue
        idx = idx[0]

        chinese_name = str(df.at[idx, "中文項目名稱"])
        old_reg = old_regs.get(code, "")
        old_value = df.at[idx, "支付規定"]

        new_reg = pipeline.generate_regulation(processor, code, chinese_name, old_reg)

        if new_reg != old_value:
            changed += 1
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
    print(f"\n已更新 {changed}/{len(flagged_codes)} 筆，輸出：{OUTPUT_CSV}")

    with open(NLM_PENDING, "w", encoding="utf-8") as f:
        json.dump(nlm_needed, f, ensure_ascii=False, indent=2)
    print(f"NotebookLM待查更新：{len(nlm_needed)}筆 → {NLM_PENDING}")


if __name__ == "__main__":
    main()
