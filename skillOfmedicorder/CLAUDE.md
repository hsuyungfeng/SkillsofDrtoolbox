# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## What this is

This repo is a Claude Code **skill** (`medicalorderupdate.md`) plus its supporting Python scripts and source
documents. It builds/updates a CSV of Taiwan NHI (全民健保) medical service payment items — filtering
diagnostic/treatment items whose code ends in `C`, and filling in each item's `支付規定` (payment
regulation text) by looking it up in a set of official review-guideline documents (`審查注意事項/`).

There are **two parallel pipelines** in this repo:

- `scripts/` — the original PageIndex-tree-based design described by `medicalorderupdate.md`. It has never
  actually been run in this checkout (see below) and its required data directories don't exist here.
- `rag_processing/` — a second, simpler pipeline (uploaded mid-session by the user, not part of the
  original skill) that does the same job without pre-built trees or vector embeddings. **This is the one
  that has actually been run and produced real output in `current/`.** See
  "Working pipeline: rag_processing/" below before touching `scripts/`.

## scripts/ — original design, unused in this checkout

`scripts/pipeline_tree.py`, `scripts/optimized_hybrid_search.py`, `scripts/medical_workflow.py`, and
`scripts/api_server.py` all expect two directories at the repo root that are **not present in this
checkout**:

- `PageIndex/results/*_tree.json` — pre-built tree structures for each document in `審查注意事項/`
  (title/text/start_index nodes). Required for any tree/hybrid/vector search.
- `current/` — holds the previous-version CSV (`OLD_CSV` in `pipeline_tree.py`, currently hardcoded to
  `醫療服務給付項目251027準確板_已優化填入支付規定.csv`) and the new source CSV
  (`醫療服務給付項目及支付標準_1150316.csv`) that `pipeline_tree.py` reads, plus pipeline output.

`medicalorderupdate.md` (the skill definition) points at a separate, fuller project checkout at
`/home/hsu/Desktop/DrtoolBox/UpdateList/MedicalOderUpdate` under a `rag_processing/` subfolder — that is
where those directories and the PageIndex trees actually live. When working in *this* repo, treat missing
`PageIndex/` or `current/` as expected, not a bug — either point scripts at the other checkout or generate
the trees before running the pipeline.

`審查注意事項/` here contains the primary source doc set (17 `.docx` + 1 `.odt`, per medical specialty)
used to build those trees. Note `_load_documents()` in `optimized_hybrid_search.py` only globs `.pdf`,
`.docx`, `.doc` — the one `.odt` file (`全民健康保險醫療費用審查注意事項(完整版)...odt`) is silently
skipped by that loader.

The root CSV `醫療服務給付項目251215簡化填入支付規定.csv` is a raw NHI fee-schedule export with columns
`診療項目代碼, 健保支付點數, 生效起日, 生效迄日, 英文項目名稱, 中文項目名稱, 支付規定` (regulation column
currently all `null` — this is the kind of file the pipeline fills in).

### Running scripts/

No `requirements.txt`/`pyproject.toml` — dependencies are declared inline via `uv run --with ...` (see
`medicalorderupdate.md` for the exact flag lists per script). `uv` is available on this machine. Example:

```bash
uv run --with numpy --with ollama --with pymupdf --with python-docx --with tiktoken \
  --with openai --with python-dotenv --with pyyaml --with pandas --with openpyxl \
  python3 scripts/pipeline_tree.py
```

Search relies on a local **Ollama** instance with `qwen2.5:14b` (reranking/LLM search) and
`nomic-embed-text:latest` (vector search) pulled — both must be running for anything beyond
`method="tree"`.

CLI entry points:
- `scripts/pipeline_tree.py` — batch-fills `支付規定` for all C-class items: old-CSV lookup first, then
  tree search fallback, else flags high-point (>350) unresolved items to `notebooklm_pending_*.json` for
  manual NotebookLM follow-up.
- `scripts/optimized_hybrid_search.py <query>` / `--code <code>` / `--combined <query> <code>` /
  `--method tree|vector|hybrid|llm` — standalone search CLI.
- `scripts/medical_workflow.py lookup|enrich|batch|interactive` — higher-level workflow wrapping the
  searcher (single lookup, bulk-enrich an Excel/CSV list, batch JSON lookup, or an interactive REPL).
- `scripts/api_server.py` — FastAPI wrapper (`GET /search`, `/code/{code}`, `/combined`, `/context`,
  `/health`, `POST /cache/clear`, `GET /cache/stats`) exposing the same searcher over HTTP on :8000.
- `scripts/test_search_accuracy.py` — runs fixed keyword/code/combined test cases against the searcher and
  prints/saves a pass-rate summary to `PageIndex/test_results.json`.

### scripts/ architecture

Everything funnels through `OptimizedHybridSearch` in `scripts/optimized_hybrid_search.py`, which all
other scripts import. It supports four search modes:

- `tree` — scores tree nodes against the query using exact phrase / medical-code / keyword / synonym /
  fuzzy / section-header / density signals (`_calculate_tree_score`). No LLM or embeddings needed; this is
  what `pipeline_tree.py` uses exclusively for speed.
- `vector` — embeds the query and every node's text via Ollama (`nomic-embed-text`) and ranks by cosine
  similarity. Expensive (embeds every node on every call, no embedding cache) — only use for small
  candidate sets.
- `hybrid` (default) — runs tree + vector, normalizes each to a 0–50 scale, and merges by
  `doc_title:title` key.
- `llm` — tree search then Ollama (`qwen2.5:14b`) re-ranks the top candidates.

`search_by_code(code)` and `search_combined(query, code)` are separate paths tuned for exact medical-code
lookups (code match scored highest, then payment-related keywords near the code).

A two-tier `SearchCache` (in-memory dict, capped at 100 items, plus pickle files under
`scripts/.search_cache/`, 24h TTL) memoizes `tree`/`hybrid` search and `search_by_code` results, keyed on
`query:method:top_k` or `code:top_k`. Vector-only search is never cached (embedding variance).

Medical codes are recognized via regex (`_extract_medical_codes`): patterns like `48001C` (letter+digits+
optional letter), `DRG123`, etc. Domain synonym expansion (`_expand_synonyms`) is a fixed dict (e.g.
`巡迴醫療 → 居家/照護/門診/山地/離島`) — extend this dict directly when adding new query aliases rather than
special-casing callers.

`pipeline_tree.py`'s fill logic, in priority order per C-class item: (1) exact code match against the
previous version's already-filled CSV (`old_regs`), (2) top tree-search hit on the item's Chinese name
(cleaned to the first 3 non-trivial lines, truncated to 50 chars), (3) leave `null` and, if
`健保支付點數 > 350`, queue it in `notebooklm_pending_*.json` for a human/NotebookLM to resolve manually.

## Working pipeline: rag_processing/

This is the pipeline that has actually been run end-to-end in this checkout. No PageIndex trees, no vector
embeddings — it chunks the source docs into paragraph-level nodes at load time and scores them with the
same keyword/code/synonym style as `scripts/`, then asks a local LLM to write the final ≤50-char summary.

**Files:**
- `rag_processing/process_rag_optimized.py` — `MedicalRAGProcessor`: loads `審查注意事項/` (`.docx`, `.pdf`,
  `.odt`; **`.txt` is deliberately excluded** — see below), splits each doc into nodes on Chinese
  section-numbering patterns (`SECTION_PATTERNS`: 壹貳參…、一二三…、（一）、1.、第X章), scores nodes against
  a code/keywords/synonyms query (`semantic_search`), and calls the local LLM (`chat()`).
- `rag_processing/pipeline.py` — batch driver: filters C-class items, loads `OLD_CSV` as a prior-version
  reference (with a contamination denylist, see below), calls `generate_regulation()` per row, writes the
  filled CSV and `notebooklm_pending_*.json` (>350 points, still `null`).
- `rag_processing/quality_check.py` — post-hoc QA: character-bigram overlap between item name and filled
  regulation text flags rows as 正常/中度可疑/高度可疑. Known to false-positive on correct answers that use
  abbreviations/synonyms instead of repeating the item name (e.g. CBC vs 紅血球計數) — treat "高度可疑" as a
  lead to investigate, not a ground truth.
- `rag_processing/regenerate_flagged.py` — finds rows whose filled text is byte-identical across multiple
  *unrelated* item codes (a much higher-precision defect signal than the bigram check alone) and
  regenerates just those, in place.

**Local LLM backend:** an OpenAI-compatible `llama.cpp` server on `http://localhost:8080/v1` (no Ollama on
this machine). `LLM_MODEL` in `process_rag_optimized.py` must match whatever `curl localhost:8080/v1/models`
reports. Two things that will silently break output if missed:
- The model is a **reasoning model** — it emits a long `reasoning_content` before `content`. Every chat call
  passes `extra_body={"chat_template_kwargs": {"enable_thinking": False}}` in `MedicalRAGProcessor.chat()`;
  without it, `max_tokens` gets consumed entirely by reasoning and `content` comes back empty
  (`finish_reason: "length"`), and each call takes ~10x longer.
- **This server does not support `/v1/embeddings`** (started without `--embeddings`). Don't add
  vector/cosine-similarity search back in without confirming embeddings are enabled — `semantic_search` is
  keyword/bigram-only by design here, not a shortcut.

**`current/` layout** (git-ignored-style working directory, not checked in structure from `scripts/`):
- `current/醫療服務給付項目及支付標準260801.csv` — the new source CSV being processed (C-class filter +
  fill target).
- `current/醫療服務給付項目251027準確板_已優化填入支付規定.csv` — `OLD_CSV`, the prior-version reference
  `pipeline.py` reads for `old_regs`. **This filename is what the code expects; the file's actual content
  should come from whichever root-level CSV has real per-item text (see below), not from the file that
  historically had this name.**
- `current/醫療服務給付項目_<source-stem>_C類已填支付規定.csv` — pipeline output.
- `current/notebooklm_pending_<source-stem>.json` — unresolved, high-point items for manual/NotebookLM
  follow-up.

**Root-level CSV gotcha — verify before trusting any of them as "old regs":** three root CSVs exist and
look similar but are not equivalent:
- `醫療服務給付項目251027準確板.csv` — **100% generic boilerplate** ("依據『全民健康保險醫療服務給付項目及
  支付標準』第二部相關章節，本項為…項目。需符合臨床適應症…") for every single C-class row. Not real content.
  Do not use as `OLD_CSV`.
- `醫療服務給付項目251215簡化填入支付規定.csv` — mixed: ~80% is a *different* generic template ("審查原則:
  1.申報條件…2.應檢附文件…3.限制條件…"), the rest is `null`. Also not reliable as `OLD_CSV`.
- `醫療服務給付項目NotebookLM1150316.csv` — the only one with genuine, item-specific content (references
  real document sections). **This is the correct source for `OLD_CSV`.** Still, 339 of its rows carry one
  specific corrupted/truncated fragment (see below) that must be filtered out.

**Known data contamination:** `NotebookLM1150316.csv` has 339 rows whose `支付規定` is the literal string
`"2.地區醫院(含)層級以下，且過去三個月內，平均每月每位護理人員訪視次數在三十人次(含)以下之院所，"` — a
truncated, misassigned list fragment applied across structurally unrelated item types (drug items, lab
tests, consultation fees, X-ray fees…). `pipeline.load_old_regulations()` filters this via
`BAD_OLD_REG_PATTERNS` (substring match on `"護理人員訪視次數在三十人次"`) — if `OLD_CSV` is ever replaced
with a fresh export, re-check for this or similar contamination before trusting `old_regs` wholesale (the
`regenerate_flagged.py` duplicate-text-across-codes check is the fast way to spot it after the fact).

**Prompt behavior:** both `generate_regulation()` (pipeline.py) and `generate_regulation_text()`
(process_rag_optimized.py) explicitly instruct the LLM to answer `null` rather than emit a generic
"需符合適應症...應檢附相關文件" filler sentence when it lacks item-specific grounding — earlier runs without
this instruction produced plausible-sounding but non-specific boilerplate for lab-test/surgery-category
items that had weak RAG hits. If output quality regresses, check this instruction is still in the prompt
before re-tuning retrieval.

**Quality-check loop actually used:** run `pipeline.py` → `quality_check.py` → cross-check
`quality_check_*.json`'s "高度可疑" list for exact-duplicate-text-across-unrelated-codes (the real signal,
not just bigram score) → `regenerate_flagged.py` → repeat until the duplicate-cluster count stabilizes.
Full 1890-row runs take **40–120 minutes** depending on how many rows have `old_reg` (rows with no old_reg
and no RAG hit short-circuit to `null` in ~0s; rows with real context take ~3–4s each for the LLM call) —
run in background, don't block on it synchronously.

**NotebookLM follow-up for the residual `notebooklm_pending_*.json`:** a notebook named
`醫療服務給付項目C類-支付規定查詢-審查注意事項` (id `6eb35dff-34db-4176-9342-c065082b4cf6`) was created with
all 21 files from `審查注意事項/` as sources, for querying items the local pipeline couldn't resolve.
Gotchas:
- `nlm login`/the notebooklm-mcp tools need a valid session; if `notebook_list`/`refresh_auth` report
  expired auth, run `nlm login` in a real terminal (not something Claude can do headlessly — it needs
  interactive Google sign-in). **Never let the user paste raw session cookies into chat** as a workaround —
  if that already happened, tell them to revoke sessions at
  https://myaccount.google.com/security afterward.
- `notebooklm-mcp-cli` versions before 0.9.11 have a bug where `nlm login` crashes with an uncaught
  `ValueError` instead of falling through to the interactive re-auth flow when the saved profile is stale —
  `uv tool upgrade notebooklm-mcp-cli` fixes it.
- `source_add` does **not** accept `.odt` (supported: PDF/TXT/MD/DOCX/CSV/EPUB/audio/image/MP4 — no ODT).
  Convert via `MedicalRAGProcessor._extract_odt_paragraphs()` → join with `\n` → write `.txt` → upload that
  instead.
- Verified finding: items in `notebooklm_pending_*.json` came back `null` with `sources_used: []` even
  against the full 21-document notebook — these are genuinely not covered by `審查注意事項/` content (mostly
  niche lab tests and specific visit/case-management fees), not a retrieval or prompt-phrasing problem. Don't
  assume rephrasing the query will help; it needs different source documents (e.g. lab-test necessity
  bulletins, individual item interpretations) that aren't in this repo.
