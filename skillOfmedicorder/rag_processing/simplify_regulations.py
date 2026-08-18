#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
用本地 LLM 精簡「支付規定」欄位：只保留 1.申報條件 2.重複申報限制 相關的具體內容，
刪除應檢附文件細節、特殊注意事項、點數計算方式等套版說明。

可中斷續跑：每筆結果立刻附加寫入 <output>.checkpoint.jsonl，重跑時會跳過已處理的代碼。
"""

import argparse
import csv
import json
import sys
import time
from pathlib import Path

from openai import OpenAI

LLM_BASE_URL = "http://localhost:8080/v1"
LLM_MODEL = "ornith-1.0-35b-Q4_K_M.gguf"

client = OpenAI(base_url=LLM_BASE_URL, api_key="not-needed", timeout=60.0)

PROMPT_TEMPLATE = """你是台灣全民健康保險醫療給付規定編輯。請將下方「原始支付規定」精簡改寫，只保留與「申報條件」及「重複申報限制」直接相關的具體內容（例如：適應症條件、天數/次數上限、間隔天數、年齡或病程限制等），刪除其餘規定（應檢附文件細節清單、特殊注意事項、點數計算方式、機構資格說明等套版內容），除非該內容本身就是申報條件的一部分。

診療項目代碼：{code}
項目名稱：{name}
原始支付規定：
{original}

輸出格式（無相關內容的類別直接整行省略，不要輸出「無」二字）：
1.申報條件：（精簡後的具體條件）
2.重複申報限制：（精簡後的具體限制）

規則：
- 只輸出上述格式內容，不要任何開場白、結語或其他說明文字
- 兩類合計不超過150字元，用最精簡的中文表達，可用「；」分隔多個條件
- 若原文兩類皆無具體、項目專屬的內容（只有空泛套語如「應符合適應症」「點數依表定標準」），只回覆 null
"""


def chat(prompt: str, max_tokens: int = 300, temperature: float = 0.1, retries: int = 3) -> str:
    for attempt in range(retries):
        try:
            response = client.chat.completions.create(
                model=LLM_MODEL,
                messages=[{"role": "user", "content": prompt}],
                max_tokens=max_tokens,
                temperature=temperature,
                extra_body={"chat_template_kwargs": {"enable_thinking": False}},
            )
            content = response.choices[0].message.content
            return (content or "").strip()
        except Exception as e:
            print(f"LLM 呼叫失敗（第 {attempt + 1} 次）：{e}", file=sys.stderr)
            time.sleep(2)
    return ""


def simplify(code: str, name: str, original: str) -> str:
    prompt = PROMPT_TEMPLATE.format(code=code, name=name, original=original[:2000])
    result = chat(prompt, max_tokens=300)
    if len(result) > 200:
        result = result[:200]
    return result or "null"


def load_checkpoint(ckpt_path: Path) -> dict:
    data = {}
    if ckpt_path.exists():
        with open(ckpt_path, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                obj = json.loads(line)
                data[obj["code"]] = obj["simplified"]
    return data


def append_checkpoint(ckpt_path: Path, code: str, simplified: str) -> None:
    with open(ckpt_path, "a", encoding="utf-8") as f:
        f.write(json.dumps({"code": code, "simplified": simplified}, ensure_ascii=False) + "\n")


def process(
    input_path: str,
    output_path: str,
    code_col: str,
    name_col: str,
    reg_col: str,
    limit: int = 0,
) -> None:
    input_path = Path(input_path)
    output_path = Path(output_path)
    ckpt_path = output_path.with_suffix(".checkpoint.jsonl")

    with open(input_path, encoding="utf-8-sig") as f:
        reader = csv.DictReader(f)
        fieldnames = reader.fieldnames
        rows = list(reader)

    done = load_checkpoint(ckpt_path)
    total = len(rows)

    def needs_llm(row):
        v = (row.get(reg_col) or "").strip()
        return bool(v) and v.lower() != "null"

    pending = [r for r in rows if needs_llm(r) and r[code_col] not in done]
    if limit:
        pending = pending[:limit]

    to_process_count = sum(1 for r in rows if needs_llm(r) and r[code_col] not in done)
    print(
        f"{input_path.name}: {total} 筆總資料，{to_process_count} 筆待送 LLM，"
        f"{len(done)} 筆已在 checkpoint 中（本次實際處理 {len(pending)} 筆）",
        flush=True,
    )

    start = time.time()
    for i, row in enumerate(pending):
        code = row[code_col]
        name = row.get(name_col, "")
        original = (row.get(reg_col) or "").strip()
        simplified = simplify(code, name, original)
        append_checkpoint(ckpt_path, code, simplified)
        done[code] = simplified

        if (i + 1) % 20 == 0 or (i + 1) == len(pending):
            elapsed = time.time() - start
            rate = (i + 1) / elapsed if elapsed > 0 else 0
            remaining = (len(pending) - (i + 1)) / rate if rate > 0 else 0
            print(
                f"[{input_path.name}] {i + 1}/{len(pending)} 完成，"
                f"已耗時 {elapsed:.0f}s，預估剩餘 {remaining / 60:.1f} 分",
                flush=True,
            )

    if limit:
        print(f"--limit {limit}：只做了測試批次，不寫出完整 CSV（用 --limit 0 或不加此參數跑全部）")
        return

    for row in rows:
        code = row[code_col]
        original = (row.get(reg_col) or "").strip()
        if code in done:
            row[reg_col] = done[code]
        elif not original:
            row[reg_col] = "null"

    with open(output_path, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=fieldnames)
        w.writeheader()
        w.writerows(rows)
    print(f"完成，已寫出：{output_path}（{len(rows)} 筆）", flush=True)


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description="精簡「支付規定」欄位，聚焦申報條件與重複申報限制")
    ap.add_argument("input")
    ap.add_argument("output")
    ap.add_argument("--code-col", default="診療項目代碼")
    ap.add_argument("--name-col", default="中文項目名稱")
    ap.add_argument("--reg-col", default="支付規定")
    ap.add_argument("--limit", type=int, default=0, help="只測試前 N 筆，不寫出完整 CSV")
    args = ap.parse_args()
    process(args.input, args.output, args.code_col, args.name_col, args.reg_col, args.limit)
