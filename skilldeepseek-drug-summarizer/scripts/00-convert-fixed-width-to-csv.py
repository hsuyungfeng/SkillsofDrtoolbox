#!/usr/bin/env python3
"""
步驟 0: 將健保用藥品項查詢檔 (固定寬度, Big5編碼) 轉換為標準 UTF-8 CSV

來源檔案格式依據:
  健保用藥品項查詢檔欄位格式說明(109.01.09更新，更正末欄名稱).pdf
  - 每筆記錄固定長度 1859 bytes + CRLF (共 1861 bytes/筆)
  - 編碼: Big5
  - 39 個欄位, 以「迄末位置」(累計結束位置) 定義每欄位邊界

用法:
  python3 scripts/00-convert-fixed-width-to-csv.py <輸入檔1> [輸入檔2 ...] -o <輸出CSV>

範例:
  python3 scripts/00-convert-fixed-width-to-csv.py \
      "健保用藥品項115年08月查詢檔txt(另案上網)/all1_11508_1.TXT" \
      "健保用藥品項115年08月查詢檔txt(另案上網)/all1_11508_2.TXT" \
      -o 健保用藥品項查詢項目檔_1150816.csv

注意:
  - New_mark / 口服錠註記 / 單複方註記 / 藥品分類 / 品質分類碼 / 未生產或未輸入達五年
    這幾個欄位在來源PDF中只給了位置與長度，沒有附代碼對照表（例如「單複方註記」實際
    出現的值是 'N' 而非「單方」/「複方」文字），因此本腳本原樣保留原始代碼，不做翻譯。
    若有官方代碼對照表，之後可以在 RAW_ONLY_FIELDS 對應處補上轉換邏輯。
  - 「藥價參考金額/日期/截止日期」對應下游清洗腳本 (drug_cleaner.py) 使用的
    「支付價/有效起日/有效迄日」欄位名稱，此處直接改用後者的欄位名，
    方便直接餵給 01-wash-new-drugs.py。若這個欄位對應在語意上有誤，
    請對照官方公告再行調整。
"""

import csv
import sys
import argparse
from pathlib import Path

RECORD_LEN = 1859  # 資料長度 (不含 CRLF)
ENCODING = "big5"

# (輸出欄位名稱, 迄末位置)  -- 迄末位置 為 PDF 中的「累計結束位置」(1-indexed, inclusive)
FIELDS = [
    ("New_mark",              2),
    ("口服錠註記",              13),
    ("單複方註記",              16),
    ("藥品代號",               27),   # 藥品代碼
    ("支付價",                37),   # 藥價參考金額
    ("有效起日",               45),   # 藥價參考日期
    ("有效迄日",               53),   # 藥價參考截止日期
    ("藥品英文名稱",             174),
    ("規格量",                182),  # 藥品規格量
    ("規格單位",               235),  # 藥品規格單位
    ("成分",                 292),  # 成份名稱
    ("成份含量",               305),
    ("成份含量單位",             357),
    ("劑型",                 444),  # 藥品劑型
    ("_空白1",                603),
    ("藥商",                 624),  # 藥商名稱
    ("_空白2",                766),
    ("藥品分類",               768),
    ("品質分類碼",              770),
    ("藥品中文名稱",             899),
    ("分類分組名稱",             1200),
    ("複方一_成份名稱",           1256),
    ("複方一_成份含量",           1269),
    ("複方一_成份含量單位",         1321),
    ("複方二_成份名稱",           1378),
    ("複方二_成份含量",           1390),
    ("複方二_成份含量單位",         1442),
    ("複方三_成份名稱",           1499),
    ("複方三_成份含量",           1511),
    ("複方三_成份含量單位",         1563),
    ("複方四_成份名稱",           1620),
    ("複方四_成份含量",           1632),
    ("複方四_成份含量單位",         1684),
    ("複方五_成份名稱",           1741),
    ("複方五_成份含量",           1753),
    ("複方五_成份含量單位",         1805),
    ("製造廠名稱",              1848),
    ("ATC代碼",               1857),  # ATC CODE
    ("未生產或未輸入達五年",         1859),
]

# 這些是純填充/保留欄位，不輸出到最終CSV
DROP_FIELDS = {"_空白1", "_空白2"}


def iter_records(path: Path):
    """以固定長度 (RECORD_LEN + CRLF) 逐筆讀取二進位記錄。"""
    with open(path, "rb") as f:
        while True:
            chunk = f.read(RECORD_LEN + 2)  # + CRLF
            if not chunk:
                return
            if len(chunk) < RECORD_LEN:
                # 檔尾不足一筆完整記錄，略過（理論上不應發生，因為檔案大小整除）
                return
            yield chunk[:RECORD_LEN]


def parse_record(raw: bytes) -> dict:
    row = {}
    prev = 0
    for name, end in FIELDS:
        field_bytes = raw[prev:end]
        prev = end
        if name in DROP_FIELDS:
            continue
        try:
            value = field_bytes.decode(ENCODING, errors="replace").strip()
        except Exception:
            value = field_bytes.decode(ENCODING, errors="replace").strip()
        row[name] = value
    return row


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("inputs", nargs="+", help="輸入的固定寬度檔案 (.B5 / .TXT，內容相同，任選其一命名)")
    parser.add_argument("-o", "--output", required=True, help="輸出 CSV 路徑")
    parser.add_argument("--limit", type=int, default=None, help="僅處理前 N 筆記錄 (測試用)")
    args = parser.parse_args()

    fieldnames = [name for name, _ in FIELDS if name not in DROP_FIELDS]

    total = 0
    with open(args.output, "w", encoding="utf-8", newline="") as out_f:
        writer = csv.DictWriter(out_f, fieldnames=fieldnames)
        writer.writeheader()

        for input_path in args.inputs:
            input_path = Path(input_path)
            if not input_path.exists():
                print(f"❌ 找不到輸入檔: {input_path}", file=sys.stderr)
                sys.exit(1)

            print(f"⏳ 讀取: {input_path}")
            count = 0
            for raw in iter_records(input_path):
                row = parse_record(raw)
                writer.writerow(row)
                count += 1
                total += 1
                if args.limit and total >= args.limit:
                    break
            print(f"   ✓ {count:,} 筆")
            if args.limit and total >= args.limit:
                break

    print(f"\n✅ 完成，共寫入 {total:,} 筆到 {args.output}")


if __name__ == "__main__":
    main()
