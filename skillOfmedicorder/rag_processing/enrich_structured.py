#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
把「支付規定」欄位從單句摘要（≤50字）升級成四段式結構化摘要：
1.申報條件 2.應檢附文件 3.重複申報限制 4.特殊注意事項
（無相關內容的類別整行省略），全部合計 <200 字元。

依據：舊版支付規定（NotebookLM1150316，經 pipeline.load_old_regulations 過濾污染片段）
     + 審查注意事項/ RAG 檢索結果（含新版 260807 文件）。

可中斷續跑：每筆結果立刻附加寫入 <output>.checkpoint.jsonl，重跑時會跳過已處理的代碼。
"""

import sys
import json
import time
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).parent))
from process_rag_optimized import MedicalRAGProcessor
import pipeline

BASE_DIR = Path(__file__).parent.parent
CURRENT_DIR = BASE_DIR / "current"
RAG_DIR = BASE_DIR / "審查注意事項"
TARGET_CSV = CURRENT_DIR / "醫療服務給付項目_醫療服務給付項目及支付標準260801_C類已填支付規定.csv"
CKPT_PATH = CURRENT_DIR / "醫療服務給付項目_醫療服務給付項目及支付標準260801_C類已填支付規定.enrich.checkpoint.jsonl"

PROMPT_TEMPLATE = """根據以下資料，為診療項目代碼「{code}」（{chinese_name}）提供健保支付規定摘要，保留完整結構但精簡文字。

輸出格式（僅回覆下列格式，不要有開場白、結語或其他說明文字；無相關內容的類別直接整行省略，不要輸出「無」二字）：
1.申報條件：（具體條件，如適應症、次數/頻率限制、年齡或病程限制）
2.應檢附文件：（具體應檢附的證明/報告/同意書等，僅列此項目特有者）
3.重複申報限制：（具體間隔天數/次數上限/排除情形）
4.特殊注意事項：（其餘此項目特有的重要規則，例如與其他代碼互斥、機構資格限制）

規則：
- 四類合計不超過180字元（保留安全餘裕，避免被截斷），用最精簡的中文表達，可用「；」分隔多個條件
- 每一類獨立判斷：只要「這一類」有項目特有的具體內容（次數、天數、部位、年齡、排除情形、特定應檢附文件等），就要寫出來；只有空泛套語（如「需符合臨床適應症」「應檢附相關文件」「按表定標準計算」）的類別才整行省略
- 只要四類中有任何一類能寫出具體內容，就必須輸出該類，絕對不要因為「其他類別沒內容」而把整份回覆變成 null
- 只有在參考資料完全跟這個項目對不上、或四類都只剩空泛套語時，才回覆 null（單一字串 null，不含其他文字）
- 不要重複中文項目名稱的內容

參考資料：
{context}
"""


def generate_structured(processor: MedicalRAGProcessor, code: str, chinese_name: str, old_reg: str) -> str:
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

    prompt = PROMPT_TEMPLATE.format(code=code, chinese_name=chinese_name, context=context)
    result = processor.chat(prompt, max_tokens=400)
    if len(result) > 200:
        # 硬上限保護：從最後一個完整分隔處截斷，避免切在句子中間
        cut = result[:200]
        last_sep = max(cut.rfind("；"), cut.rfind("\n"), cut.rfind("。"))
        result = cut[: last_sep + 1] if last_sep > 100 else cut
    if not result or result.lower() == "null":
        return "null"
    if result in chinese_name or chinese_name in result:
        return "null"
    return result


def load_checkpoint(path: Path) -> dict:
    data = {}
    if path.exists():
        with open(path, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                obj = json.loads(line)
                data[obj["code"]] = obj["result"]
    return data


def append_checkpoint(path: Path, code: str, result: str) -> None:
    with open(path, "a", encoding="utf-8") as f:
        f.write(json.dumps({"code": code, "result": result}, ensure_ascii=False) + "\n")


def main():
    df = pd.read_csv(TARGET_CSV, encoding="utf-8-sig", keep_default_na=False)
    code_col = "診療項目代碼"

    # 目標：目前已有內容（非null）的列，升級成結構化格式
    target_rows = df[df["支付規定"].str.strip() != "null"]
    print(f"待升級: {len(target_rows)} 筆（目前已填、將改寫成結構化格式）")

    old_regs = pipeline.load_old_regulations(pipeline.OLD_CSV)

    processor = MedicalRAGProcessor(
        str(CURRENT_DIR), str(RAG_DIR), base_url=pipeline.LLM_BASE_URL, model=pipeline.LLM_MODEL
    )
    processor.load_documents()

    done = load_checkpoint(CKPT_PATH)
    codes_to_process = [
        str(row[code_col]).strip()
        for _, row in target_rows.iterrows()
        if str(row[code_col]).strip() not in done
    ]
    print(f"{len(done)} 筆已在 checkpoint 中，本次實際處理 {len(codes_to_process)} 筆")

    code_to_name = dict(zip(df[code_col].astype(str).str.strip(), df["中文項目名稱"]))

    start = time.time()
    for i, code in enumerate(codes_to_process):
        chinese_name = str(code_to_name.get(code, ""))
        old_reg = old_regs.get(code, "")
        result = generate_structured(processor, code, chinese_name, old_reg)
        if result == "null" and len(old_reg) > 30:
            # 舊資料明顯有實質內容卻回null，重試一次（模型偶發過度保守）
            result = generate_structured(processor, code, chinese_name, old_reg)
        append_checkpoint(CKPT_PATH, code, result)
        done[code] = result

        if (i + 1) % 20 == 0 or (i + 1) == len(codes_to_process):
            elapsed = time.time() - start
            rate = (i + 1) / elapsed if elapsed > 0 else 0
            remaining = (len(codes_to_process) - (i + 1)) / rate if rate > 0 else 0
            print(
                f"進度: {i + 1}/{len(codes_to_process)}，已耗時 {elapsed:.0f}s，預估剩餘 {remaining / 60:.1f} 分",
                flush=True,
            )

    # 套用結果：保留原內容作為fallback（結構化生成失敗時不覆蓋掉原本的內容）
    upgraded = 0
    fallback_kept = 0
    for idx, row in df.iterrows():
        code = str(row[code_col]).strip()
        if code not in done:
            continue
        new_val = done[code]
        if new_val != "null":
            df.at[idx, "支付規定"] = new_val
            upgraded += 1
        else:
            fallback_kept += 1  # 結構化生成查無結果，保留原本的單句摘要

    df.to_csv(TARGET_CSV, index=False, encoding="utf-8-sig")
    print(f"\n已升級 {upgraded} 筆，{fallback_kept} 筆維持原單句摘要（結構化生成查無更多內容）")
    print(f"輸出：{TARGET_CSV}")


if __name__ == "__main__":
    main()
