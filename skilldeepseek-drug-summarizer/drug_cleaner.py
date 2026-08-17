#!/usr/bin/env python3
"""
drug_cleaner.py

清洗健保用藥品項查詢檔 CSV，套用三條驗證規則後去重複，覆蓋寫回原檔案。
規則與欄位語意詳見 SKILL.md / WORKFLOW.md。
"""

import csv
from pathlib import Path
from typing import Dict


def clean_drug_data(
    csv_path: str,
    today_roc_year: int,
    validity_window_years: int = 5,
    permanent_end_date: str = "9991231",
    min_payment_price: float = 0.0,
) -> Dict:
    """
    清洗藥品CSV並覆蓋寫回原檔案。

    規則 (依序套用):
      1. 支付價 >= min_payment_price
      2. 有效迄日 == permanent_end_date (永久藥證)
      3. 有效起日年份 (ROC, 取欄位前3碼) 落在
         [today_roc_year - validity_window_years, today_roc_year] 區間內
      4. 去重複: 同一藥品代號僅保留有效起日最新的一筆

    Args:
        csv_path: 待清洗的 CSV 路徑 (UTF-8，需含 藥品代號/支付價/有效起日/有效迄日 欄位)
        today_roc_year: 基準民國年，用來計算5年窗口 (不use datetime.now() 推導)
        validity_window_years: 有效起日回溯窗口年數
        permanent_end_date: 視為「永久」的有效迄日值
        min_payment_price: 支付價下限 (含)

    Returns:
        {
            "status": "success" | "error",
            "original_rows": int,
            "rows_kept": int,
            "rows_deleted": int,
            "dedup_count": int,
        }
        失敗時額外含 "error" 訊息。
    """
    path = Path(csv_path)
    if not path.exists():
        return {"status": "error", "error": f"找不到檔案: {csv_path}"}

    try:
        with open(path, "r", encoding="utf-8-sig", newline="") as f:
            reader = csv.DictReader(f)
            fieldnames = reader.fieldnames
            rows = list(reader)
    except Exception as e:
        return {"status": "error", "error": f"讀取失敗: {e}"}

    if not fieldnames:
        return {"status": "error", "error": "CSV 沒有標頭列"}

    required_cols = {"藥品代號", "支付價", "有效起日", "有效迄日"}
    missing = required_cols - set(fieldnames)
    if missing:
        return {"status": "error", "error": f"CSV 缺少必要欄位: {sorted(missing)}"}

    original_rows = len(rows)
    valid_start_year_min = today_roc_year - validity_window_years
    valid_start_year_max = today_roc_year

    # 規則 1-3: 支付價 / 有效迄日 / 有效起日窗口
    filtered = []
    for row in rows:
        price_raw = (row.get("支付價") or "").strip()
        try:
            price = float(price_raw) if price_raw else -1.0
        except ValueError:
            continue
        if price < min_payment_price:
            continue

        end_date = (row.get("有效迄日") or "").strip()
        if end_date != permanent_end_date:
            continue

        start_date = (row.get("有效起日") or "").strip()
        if len(start_date) < 3 or not start_date[:3].isdigit():
            continue
        start_year = int(start_date[:3])
        if not (valid_start_year_min <= start_year <= valid_start_year_max):
            continue

        filtered.append(row)

    rows_after_filter = len(filtered)

    # 規則 4: 去重複，同代號保留有效起日最新 (字串比較即可，YYYMMDD 皆為7碼零填充)
    dedup_dict: Dict[str, dict] = {}
    for row in filtered:
        code = (row.get("藥品代號") or "").strip()
        if not code:
            continue
        start_date = (row.get("有效起日") or "").strip().zfill(7)
        existing = dedup_dict.get(code)
        if existing is None or start_date > existing["_start_date_key"]:
            row["_start_date_key"] = start_date
            dedup_dict[code] = row

    final_rows = list(dedup_dict.values())
    for row in final_rows:
        row.pop("_start_date_key", None)

    rows_kept = len(final_rows)
    dedup_count = rows_after_filter - rows_kept
    rows_deleted = original_rows - rows_kept

    try:
        with open(path, "w", encoding="utf-8", newline="") as f:
            writer = csv.DictWriter(f, fieldnames=fieldnames)
            writer.writeheader()
            writer.writerows(final_rows)
    except Exception as e:
        return {"status": "error", "error": f"寫入失敗: {e}"}

    return {
        "status": "success",
        "original_rows": original_rows,
        "rows_kept": rows_kept,
        "rows_deleted": rows_deleted,
        "dedup_count": dedup_count,
    }
