# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## What this repository is

This is a **Claude Code skill package**: `SKILL.md` documents the `deepseek-drug-summarizer` skill (frontmatter-driven, auto-invoked by Claude Code when generating NHI drug summaries via DeepSeek), and `WORKFLOW.md`/`QUICK-START.md`/`INDEX.md` document the related `drug-database-quarterly-update` workflow skill for Taiwan's National Health Insurance (NHI, 全民健保) drug database. `scripts/` contains the orchestration scripts for that quarterly update. There is no test suite or build tooling in this repo — it is not a git repository.

**Status: both project-root modules now exist and the full 6-stage pipeline has run end-to-end successfully once (115年08月 quarter).** `drug_cleaner.py` (`clean_drug_data()`) and `drug_summarizer.py` (`DeepSeekAPIClient`, `DrugCache`, `ProgressCheckpoint`, `summarize_drugs()`) are both implemented at the project root, matching the contracts in `SKILL.md`'s Implementation Template. `drug_summarizer.py`'s `summarize_drugs()` additionally accepts an `api_client` kwarg (not in the original `SKILL.md` template) purely for dependency injection in tests — passing a stub object with a `.call()` method lets the whole cache/filter/checkpoint pipeline be exercised without hitting the network or spending money; production callers omit it and let the function construct a real `DeepSeekAPIClient` from `api_key`/`DEEPSEEK_API_KEY`. Docs reference a sibling deployment at `/home/hsu/Desktop/DrtoolBox/UpdateList/DrugUpdate/` where a `drug_enricher.py` also exists (used only in the finalize/merge-enrichment step, not by anything in `scripts/` currently) — if asked to build that out, check whether porting from there is the intent first.

**BOM gotcha:** `藥品項查詢項目檔260605 AI  摘要支付價大於0.csv` (and anything derived from it, e.g. `temp_merged_for_deepseek.csv`, and the final `藥品項查詢項目檔260817...csv`) starts with a UTF-8 BOM. Scripts that open it with plain `encoding='utf-8'` (e.g. `02-merge-datasets.py`) get back `'﻿異動'` (leading U+FEFF), not `'異動'`, as the first column's dict key — reading it back needs `encoding='utf-8-sig'` to get the clean key. `drug_cleaner.py`'s `clean_drug_data()` reads with `utf-8-sig` and writes plain `utf-8` (no BOM), so its own output doesn't carry this forward, but anything touching the `260605`-derived lineage still needs to account for it.

**Secrets gotcha:** writing `DEEPSEEK_API_KEY` to a `.env` file in this repo is blocked by this environment's permission settings (Write tool refuses `.env` with a "covered by a Read deny rule" error) — `scripts/setup-env.sh`'s "save to .env" flow will not work here. The workaround used successfully: `export DEEPSEEK_API_KEY='...'` inline before invoking a step script, so the key only lives in that one shell process's environment and is never written to disk.

## Running the quarterly update workflow

```bash
# One-shot (DEEPSEEK_API_KEY via an already-exported env var works — .env is only a fallback)
export DEEPSEEK_API_KEY='sk-xxxxxxxx'
bash scripts/00-run-all.sh

# Step-by-step (for debugging)
python3 scripts/00-convert-fixed-width-to-csv.py <raw .B5/.TXT files> -o <ROC-date CSV>  # see stage 0 below
python3 scripts/01-wash-new-drugs.py       # clean the new-drug CSV in place
python3 scripts/02-merge-datasets.py       # diff against previous baseline, append new drugs
python3 scripts/03-rewash-merged.py        # re-validate merged set (catches expired licenses pulled in by merge)
export DEEPSEEK_API_KEY='sk-...' && python3 scripts/04-deepseek-enrich.py  # DeepSeek fill-missing enrichment
python3 scripts/05-finalize-260316.py      # left-join enrichment back in, write date-stamped final CSV
```

Each script hardcodes the specific input/output filenames for the run it was generated for — when running a new quarter, these filename literals need updating in the scripts (or the scripts regenerated) to match the new quarter's files, since there's no CLI argument parsing. **Current state of this repo:** the 115年08月 quarterly run has been carried through the full pipeline successfully (stages 0-5). `01-wash-new-drugs.py` and `02-merge-datasets.py` were repointed from the original `1150316`/`251215` literals to `健保用藥品項查詢項目檔_1150801.csv` / `藥品項查詢項目檔260605 AI  摘要支付價大於0.csv`, and `today_roc_year` was bumped from the stale `114` to `115` in both `01-wash-new-drugs.py` and `03-rewash-merged.py` (the 5-year validity window is computed from this value, not `datetime.now()`, so leaving it at `114` would have silently used the wrong window). `00-run-all.sh` and `setup-env.sh` have also been repointed (their existence checks now look for `健保用藥品項查詢項目檔_1150801.csv` / `藥品項查詢項目檔260605 AI  摘要支付價大於0.csv`) and both pass their file-detection logic. `00-run-all.sh`'s env-loading logic was also changed: it now checks for an already-exported `DEEPSEEK_API_KEY` first and only falls back to requiring `.env` if that's unset (previously `.env` was unconditionally mandatory, so an already-exported var was silently ignored). Verified both branches work (tested against a truncated copy of the pre-flight section only, to avoid re-spending on the real DeepSeek call): exported-var path skips `.env` entirely; neither-set path prints both options (`export DEEPSEEK_API_KEY=...` or create `.env`) and exits 1. The one-shot `bash scripts/00-run-all.sh` path is thus usable end-to-end in this environment via `export DEEPSEEK_API_KEY='sk-...' && bash scripts/00-run-all.sh`, without needing `.env` (which still cannot be written here — see Secrets gotcha above).

## Pipeline architecture

Six-stage file-based pipeline, each stage reading/writing CSV to disk (no in-memory chaining):

0. **Convert raw fixed-width export to CSV** (`00-convert-fixed-width-to-csv.py`): the raw quarterly NHI download (`健保用藥品項<ROC年月>查詢檔b5(另案上網)/*.B5` and the byte-identical `...txt(另案上網)/*.TXT` — same content, two filename conventions from the NHI download page, pick either) is **not** actually comma-delimited despite `file(1)` guessing "CSV text". It's fixed-width, Big5-encoded, one record per `1859` bytes + CRLF, per the field layout in `健保用藥品項查詢檔欄位格式說明(109.01.09更新，更正末欄名稱) (1).pdf`. This script slices records using that PDF's cumulative "迄末位置" column (authoritative — the per-field "長度" column in the PDF is off by one for most rows, likely a PDF-table-extraction artifact; always derive field width from the position *deltas*, not the printed length column), Big5-decodes each field, and writes a proper quoted UTF-8 CSV. It renames the four fields the rest of the pipeline depends on (`藥品代碼`→`藥品代號`, `藥價參考金額`→`支付價`, `藥價參考日期`→`有效起日`, `藥價參考截止日期`→`有效迄日`) so the output can feed straight into step 1. Known gaps: `單複方註記`/`藥品分類`/`品質分類碼`/`New_mark`/`口服錠註記` are emitted as raw source codes (e.g. `單複方註記` is literally `N`, not `單方`/`複方` text) — the PDF doesn't include a code lookup table, and one hasn't been sourced. A small fraction of rows (~0.27% in the 115年08月 file) have unreproducible bytes in `製造廠名稱` for foreign (non-Big5-representable, e.g. Italian) manufacturer names — decoded with `errors="replace"`, showing up as `�`, not a bug in the script.
1. **Wash new dataset** (`01-wash-new-drugs.py` → `drug_cleaner.clean_drug_data`): filters the raw quarterly NHI export to `支付價 >= 0`, `有效迄日 == 9991231` (permanent license only), `有效起日` within a rolling 5-year window of `today_roc_year`, and dedupes by `藥品代號` keeping the newest `有效起日`. Overwrites the input file in place.
2. **Diff + merge** (`02-merge-datasets.py`): loads the previous baseline CSV and the freshly-washed new CSV, finds drug codes in the new file absent from the baseline, and appends only those new rows (initialized with empty `給付規定`/`AI-note`) to the baseline. Output: `temp_merged_for_deepseek.csv`.
3. **Re-wash merged** (`03-rewash-merged.py`): re-applies the same three validation rules to the merged set, because newly-merged drugs can carry expired license dates that step 1 never checked against the baseline's original wash date.
4. **DeepSeek enrichment** (`04-deepseek-enrich.py` → `drug_summarizer.summarize_drugs`): fills only empty `給付規定`/`AI-note` cells (`update_mode="fill_missing"`) via DeepSeek, SQLite-cached by `藥品代號` in `cache/drug_summaries.db`, checkpointed every 1000 rows to `cache/checkpoints/`, rate-limited to 60 req/min, aborts if projected cost exceeds `cost_limit` (default $100). Output: `cache/enrichment_new_drugs.csv`.
5. **Finalize** (`05-finalize-260316.py`): left-joins the enrichment CSV back onto the re-washed merged set (only overwriting empty cells — existing manually-edited `給付規定`/`AI-note` are never clobbered), and writes the final file with a `YYMMDD` date stamp in the filename, e.g. `藥品項查詢項目檔260316 AI  摘要支付價大於0.csv` (note: double space before "摘要" is intentional/consistent across the naming convention).

### Domain semantics that must not be blurred

- **給付規定** (reimbursement rules): NHI coverage conditions/restrictions/contraindications only, ~50-150 chars. Not clinical info.
- **AI-note** (clinical summary): mechanism, indications, dosage, side effects, ~100-300 chars. Not coverage rules.
- These are separate DeepSeek prompts/calls (2 API calls per drug) — mixing the two in one prompt is called out in `SKILL.md` as the top failure mode.
- Failed/uncoverable rows get the literal string `無資訊`, never left empty — downstream coverage-rate math depends on distinguishing "empty" (not yet processed) from "無資訊" (attempted, no data).

### ROC calendar handling

Dates in the source data use the Republic of China calendar (ROC year = Gregorian year − 1911), format `YYYMMDD` (e.g. `1121001` = ROC 112, i.e. 2023-10-01). `today_roc_year` is passed explicitly into `clean_drug_data` (not derived from `datetime.now()`), and the 5-year validity window is computed from it. When adapting scripts for a new quarter, this value must be bumped alongside the filename literals.

### Cost-control non-negotiables (for any code touching `drug_summarizer.py`)

Enforced in this order — see `SKILL.md` "Common Mistakes" table for the failure mode each one prevents: check SQLite cache before every API call → batch where the API supports it → default to `update_mode="fill_missing"` rather than `regenerate_all` → hard `cost_limit` circuit breaker → checkpoint every N rows so a crash never means restarting from row 0.

## Data files in this repo

Full trail of a completed 115年08月 (2026-08) quarterly run, stages 0-5, kept as a worked example:

- `健保用藥品項115年08月查詢檔b5(另案上網)/*.B5`, `健保用藥品項115年08月查詢檔txt(另案上網)/*.TXT` — raw NHI source exports, fixed-width/Big5-encoded (see stage 0 above). The two folders' same-numbered files (`..._1.B5`/`..._1.TXT`, `..._2.B5`/`..._2.TXT`) are byte-identical (verified via md5sum) — they're the same download offered under two filename conventions, not different encodings or formats.
- `健保用藥品項查詢檔欄位格式說明(109.01.09更新，更正末欄名稱) (1).pdf` — the official fixed-width field layout spec consumed by `scripts/00-convert-fixed-width-to-csv.py`.
- `健保用藥品項查詢項目檔_1150801.csv` — **post-wash** (stage 1 output, overwritten in place): 11,331 rows, one per distinct `藥品代號`, ROC year 115 basis.
- `健保用藥品項查詢項目檔_1150801.backup.csv` — pre-wash snapshot (stage 0 output, 224,560 rows / 45,175 distinct `藥品代號` incl. price/validity history duplicates, 37 columns) kept before `01-wash-new-drugs.py` overwrote the file above.
- `藥品項查詢項目檔260605 AI  摘要支付價大於0.csv` — the baseline/previous-quarter finalized output (UTF-8 **with BOM** — see BOM gotcha above; 11,273 rows; columns include `藥品代號`, `ATC代碼`, `成分`, `支付價`, `有效起日`/`有效迄日`, `給付規定`, `AI-note`). Untouched input, still needed if re-running this quarter from scratch.
- `temp_merged_for_deepseek.csv` (+ `.backup.csv` pre-rewash snapshot) — stage 2/3 output: baseline (11,273) + 60 newly-identified drugs = 11,333 rows, re-washed with 0 rows removed (all already within the ROC 115 validity window).
- `cache/enrichment_new_drugs.csv` — stage 4 output: DeepSeek results for the 60 new drugs (0 failures, actual cost $0.12). 2 of the 60 legitimately came back with `給付規定 = 無資訊` (e.g. plain saline, folic acid — drugs with no special NHI coverage restriction; the model correctly followed the "reply 無資訊 if not applicable" instruction rather than fabricating a rule) while still getting a real `AI-note`.
- `cache/drug_summaries.db`, `cache/checkpoints/` — `drug_summarizer.py`'s SQLite cache and checkpoint files from the run above.
- `藥品項查詢項目檔260817 AI  摘要支付價大於0.csv` — **final output** (stage 5, UTF-8 no BOM): 11,333 rows, 100% AI-note coverage (11,333/11,333). Date stamp `260817` = stage-5 run date (2026-08-17), not the `1150801` source-quarter date — matches the established convention (compare `260605` baseline vs. its likely `1150316`-era source).
