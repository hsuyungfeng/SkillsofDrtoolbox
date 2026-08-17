#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
自動化品質抽查：檢查「支付規定」內容是否跟「中文項目名稱」語意相關。
不用 embedding（8080 埠不支援），改用中文字元 bigram 重疊率當快速相關性指標：
- overlap = 0（且代碼本身也沒出現在內容裡）→ 高度可疑，很可能是牛頭不對馬嘴
- overlap 低（重疊率 < 閾值）→ 中度可疑，建議人工複核
- 其餘 → 正常
"""

import re
import sys
import json
import pandas as pd
from pathlib import Path

NOISE_PATTERNS = [
    r"[（）()\-\–—、，,．.:：/／]",
    r"[0-9０-９一二三四五六七八九十]+",
]


def clean(text: str) -> str:
    result = str(text)
    for p in NOISE_PATTERNS:
        result = re.sub(p, "", result)
    return result


def bigrams(text: str) -> set:
    chars = clean(text)
    return {chars[i : i + 2] for i in range(len(chars) - 1)} if len(chars) >= 2 else set()


def check_row(code: str, name: str, reg: str) -> dict:
    name_bg = bigrams(name)
    reg_bg = bigrams(reg)
    overlap = name_bg & reg_bg
    code_in_reg = code.strip().lower() in str(reg).lower()

    if not name_bg:
        ratio = 0.0
    else:
        ratio = len(overlap) / len(name_bg)

    if not overlap and not code_in_reg:
        level = "高度可疑"
    elif ratio < 0.15 and not code_in_reg:
        level = "中度可疑"
    else:
        level = "正常"

    return {
        "code": code,
        "name": name,
        "regulation": reg,
        "overlap_count": len(overlap),
        "overlap_ratio": round(ratio, 2),
        "code_in_reg": code_in_reg,
        "level": level,
    }


def main():
    csv_path = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(
        "current/醫療服務給付項目_醫療服務給付項目及支付標準260801_C類已填支付規定.csv"
    )
    df = pd.read_csv(csv_path, encoding="utf-8-sig", keep_default_na=False)

    filled = df[df["支付規定"].str.strip() != "null"]
    print(f"總筆數: {len(df)}，已填入: {len(filled)}")

    results = []
    for _, row in filled.iterrows():
        r = check_row(
            str(row["診療項目代碼"]).strip(),
            str(row["中文項目名稱"]),
            str(row["支付規定"]),
        )
        results.append(r)

    high = [r for r in results if r["level"] == "高度可疑"]
    mid = [r for r in results if r["level"] == "中度可疑"]
    ok = [r for r in results if r["level"] == "正常"]

    print(f"\n正常: {len(ok)} ({len(ok)/len(results)*100:.1f}%)")
    print(f"中度可疑: {len(mid)} ({len(mid)/len(results)*100:.1f}%)")
    print(f"高度可疑: {len(high)} ({len(high)/len(results)*100:.1f}%)")

    out_path = csv_path.parent / f"quality_check_{csv_path.stem}.json"
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(
            {"高度可疑": high, "中度可疑": mid},
            f,
            ensure_ascii=False,
            indent=2,
        )
    print(f"\n可疑清單已輸出: {out_path}")

    print("\n=== 高度可疑範例（前15筆）===")
    for r in high[:15]:
        print(f"{r['code']} | {r['name'][:30]} -> {r['regulation'][:60]}")


if __name__ == "__main__":
    main()
