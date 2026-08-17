#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
使用本地 LLM（OpenAI 相容 API）+ 關鍵詞/代碼/同義詞規則檢索，
為醫療服務給付項目填入支付規定。

不使用向量嵌入 - 8080 埠的 llama.cpp 伺服器未開 --embeddings，
改用段落分節 + 關鍵詞比對做檢索，取代原本的 cosine similarity。
"""

import re
import zipfile
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import List, Dict, Optional
import fitz  # PyMuPDF
from docx import Document
from openai import OpenAI

LLM_BASE_URL = "http://localhost:8080/v1"
LLM_MODEL = "ornith-1.0-35b-Q4_K_M.gguf"

# 段落標題偵測：常見中文法規編號樣式（壹、一、(一)、1. 、第一章...）
SECTION_PATTERNS = [
    re.compile(r"^[壹貳參肆伍陸柒捌玖拾]+、"),
    re.compile(r"^[一二三四五六七八九十百廿卅]+[、，]"),
    re.compile(r"^[（(][一二三四五六七八九十百]+[）)]"),
    re.compile(r"^\d+[、.．]"),
    re.compile(r"^第[一二三四五六七八九十百]+[章節條篇]"),
]

# 醫療領域同義詞擴展（與 scripts/optimized_hybrid_search.py 對齊）
SYNONYMS = {
    "巡迴醫療": ["居家", "照護", "門診", "山地", "離島"],
    "居家照護": ["居家", "護理", "照護", "在宅"],
    "手術": ["處置", "治療", "手術費"],
    "檢查": ["檢驗", "化驗", "篩檢"],
    "注射": ["施打", "打針", "針劑"],
    "牙醫": ["牙科", "齒科", "牙齒"],
    "眼科": ["眼睛", "視力", "眼科"],
    "精神科": ["心理", "精神", "心智"],
    "安寧": ["末期", "緩和", "安寧療護"],
    "住院": ["病房", "入院", "病床"],
    "急診": ["緊急", "急迫"],
    "復健": ["復健科", "物理治療", "職能治療"],
    "中醫": ["傳統醫學", "針灸", "中藥"],
    "藥品": ["藥物", "藥費", "用藥"],
    "材料": ["衛材", "敷料", "器械"],
}

ODT_NS = {"text": "urn:oasis:names:tc:opendocument:xmlns:text:1.0"}


class MedicalRAGProcessor:
    def __init__(
        self,
        data_dir: str,
        rag_dir: str,
        base_url: str = LLM_BASE_URL,
        model: str = LLM_MODEL,
    ):
        self.data_dir = Path(data_dir)
        self.rag_dir = Path(rag_dir)
        self.nodes: List[Dict] = []  # {title, text, doc_title, start_index}
        self.llm_model = model
        self.client = OpenAI(base_url=base_url, api_key="not-needed")

    # ------------------------------------------------------------------
    # 文件載入 + 分節
    # ------------------------------------------------------------------

    def load_documents(self):
        """載入審查注意事項目錄中的所有文件，切成段落節點"""
        print("載入審查注意事項目錄中的文件...")
        # 不含 .txt：該目錄下的 .txt 是原始給付項目定寬資料匯出（非規定文字），
        # 每行都含代碼，混進來會在關鍵詞/代碼比對時把真正的規定段落擠掉
        supported_ext = {".docx", ".pdf", ".odt"}

        for file_path in sorted(self.rag_dir.rglob("*")):
            if file_path.suffix.lower() not in supported_ext:
                continue
            try:
                paragraphs = self._extract_paragraphs(file_path)
            except Exception as e:
                print(f"讀取文件失敗 {file_path.name}: {e}")
                continue

            if not paragraphs:
                print(f"（略過，無內容）{file_path.name}")
                continue

            nodes = self._group_into_nodes(paragraphs, file_path.stem)
            self.nodes.extend(nodes)
            print(f"已載入: {file_path.name}（{len(nodes)} 個段落節點）")

        print(f"總共載入 {len(self.nodes)} 個段落節點")

    def _extract_paragraphs(self, file_path: Path) -> List[str]:
        suffix = file_path.suffix.lower()
        if suffix == ".docx":
            return self._extract_docx_paragraphs(file_path)
        elif suffix == ".pdf":
            return self._extract_pdf_paragraphs(file_path)
        elif suffix == ".odt":
            return self._extract_odt_paragraphs(file_path)
        else:  # .txt
            with open(file_path, "r", encoding="utf-8", errors="ignore") as f:
                return [line.strip() for line in f.read().split("\n") if line.strip()]

    def _extract_docx_paragraphs(self, file_path: Path) -> List[str]:
        doc = Document(file_path)
        paragraphs = [p.text.strip() for p in doc.paragraphs if p.text.strip()]
        for table in doc.tables:
            for row in table.rows:
                for cell in row.cells:
                    text = cell.text.strip()
                    if text:
                        paragraphs.append(text)
        return paragraphs

    def _extract_pdf_paragraphs(self, file_path: Path) -> List[str]:
        paragraphs = []
        with fitz.open(file_path) as pdf:
            for page in pdf:
                for line in page.get_text().split("\n"):
                    line = line.strip()
                    if line:
                        paragraphs.append(line)
        return paragraphs

    def _extract_odt_paragraphs(self, file_path: Path) -> List[str]:
        """ODT 是 zip 容器，內容在 content.xml；不能直接當純文字讀"""
        with zipfile.ZipFile(file_path) as z:
            with z.open("content.xml") as f:
                tree = ET.parse(f)

        paragraphs = []
        for elem in tree.getroot().iter():
            tag = elem.tag.split("}")[-1]
            if tag in ("p", "h"):
                text = "".join(elem.itertext()).strip()
                if text:
                    paragraphs.append(text)
        return paragraphs

    def _is_section_header(self, text: str) -> bool:
        if len(text) > 40:
            return False
        return any(p.match(text) for p in SECTION_PATTERNS)

    def _group_into_nodes(self, paragraphs: List[str], doc_title: str) -> List[Dict]:
        """依編號樣式把段落分組成節點，每個節點是一個小節（標題+內容）"""
        nodes = []
        current_title = doc_title
        current_text: List[str] = []
        start_index = 0

        for i, para in enumerate(paragraphs):
            if self._is_section_header(para) and current_text:
                nodes.append(
                    {
                        "title": current_title,
                        "text": "\n".join(current_text),
                        "doc_title": doc_title,
                        "start_index": start_index,
                    }
                )
                current_title = para[:40]
                current_text = [para]
                start_index = i
            else:
                current_text.append(para)

        if current_text:
            nodes.append(
                {
                    "title": current_title,
                    "text": "\n".join(current_text),
                    "doc_title": doc_title,
                    "start_index": start_index,
                }
            )
        return nodes

    # ------------------------------------------------------------------
    # 檢索（關鍵詞/代碼/同義詞比對，取代向量嵌入）
    # ------------------------------------------------------------------

    def semantic_search(
        self, code: str, chinese_name: str, top_k: int = 3
    ) -> List[Dict]:
        """在段落節點中依關鍵詞/代碼/同義詞評分，回傳最相關的 top_k 個"""
        keywords = self._extract_keywords(chinese_name)
        synonyms = self._expand_synonyms(chinese_name)

        scored = []
        for node in self.nodes:
            score = self._score_node(node, code, keywords, synonyms)
            if score > 0:
                scored.append((score, node))

        scored.sort(key=lambda x: x[0], reverse=True)
        return [
            {
                "content": node["text"],
                "path": node["doc_title"],
                "filename": node["doc_title"],
                "title": node["title"],
                "score": score,
            }
            for score, node in scored[:top_k]
        ]

    def _score_node(
        self, node: Dict, code: Optional[str], keywords: List[str], synonyms: List[str]
    ) -> float:
        title = node["title"]
        text = node["text"]
        score = 0.0

        if code:
            if code in title:
                score += 50
            elif code in text:
                score += 30

        for kw in keywords:
            if len(kw) < 2:
                continue
            if kw in title:
                score += 8
            if kw in text:
                score += 3

        for syn in synonyms:
            if syn in title:
                score += 5
            if syn in text:
                score += 2

        return score

    def _extract_keywords(self, text: str) -> List[str]:
        """從診療名稱提取關鍵詞（去除常見前綴詞、標點、數字後切詞）"""
        patterns = [
            r"全民健康保險",
            r"西醫",
            r"中醫",
            r"牙醫",
            r"改善方案",
            r"--",
            r"[\(\)（）]",
            r"[0-9]+",
        ]
        result = text
        for p in patterns:
            result = re.sub(p, " ", result)
        return re.findall(r"[一-鿿]{2,}|[A-Za-z]{3,}", result)

    def _expand_synonyms(self, text: str) -> List[str]:
        expanded = []
        for key, values in SYNONYMS.items():
            if key in text or text in key:
                expanded.extend(values)
        return list(set(expanded))

    # ------------------------------------------------------------------
    # LLM 生成
    # ------------------------------------------------------------------

    def chat(self, prompt: str, max_tokens: int = 200, temperature: float = 0.1) -> str:
        """呼叫本地 OpenAI 相容 API。這是推理模型，預設會先輸出長篇 reasoning_content
        才產生 content，容易把 max_tokens 燒光導致 content 被截斷成空字串；
        用 chat_template_kwargs.enable_thinking=False 關閉 thinking 模式直接拿答案。"""
        try:
            response = self.client.chat.completions.create(
                model=self.llm_model,
                messages=[{"role": "user", "content": prompt}],
                max_tokens=max_tokens,
                temperature=temperature,
                extra_body={"chat_template_kwargs": {"enable_thinking": False}},
            )
            content = response.choices[0].message.content
            return (content or "").strip()
        except Exception as e:
            print(f"LLM 呼叫失敗: {e}")
            return ""

    def generate_regulation_text(
        self, search_results: List[Dict], code: str, chinese_name: str
    ) -> str:
        """使用 LLM 生成支付規定文本"""
        if not search_results:
            return "null"

        context = "\n---\n".join(
            f"[{d.get('title', '')}] {d['content'][:2000]}"
            for d in search_results
            if d.get("content")
        )

        prompt = f"""根據以下法規文件內容，為診療項目代碼 '{code}' 和項目名稱 '{chinese_name}' 提供相關的支付規定。

相關法規文件內容：
{context}

注意事項：
1. 不要重複'中文項目名稱'欄位中已有的內容
2. 如果沒有相關的支付規定，請回覆 'null'
3. 回覆內容必須小於 100 字元
4. 內容必須是這個項目特有的規定細節，不要輸出「需符合適應症」「應檢附相關文件」這類套用在任何項目都成立的空泛通用句——若只能生成這種通用句，請回覆 'null'
5. 無需制式化回覆，根據內容實際情況回覆

請僅回覆支付規定內容，不要包含其他文字。
"""

        result = self.chat(prompt, max_tokens=200)
        if len(result) > 100:
            result = result[:100]

        if not result or result.lower() == "null":
            return "null"
        if result in chinese_name or chinese_name in result:
            return "null"

        return result

    # ------------------------------------------------------------------
    # 整批處理 CSV（獨立使用時的進入點；批次 pipeline 見 pipeline.py）
    # ------------------------------------------------------------------

    def process_csv(self, csv_filename: str, output_filename: str):
        import pandas as pd

        print(f"開始處理 CSV 文件: {csv_filename}")
        df = pd.read_csv(self.data_dir / csv_filename, encoding="utf-8-sig")
        print(f"CSV 文件包含 {len(df)} 筆記錄")

        if "支付規定" not in df.columns:
            df["支付規定"] = ""
            print("已新增「支付規定」欄位")

        for index, row in df.iterrows():
            if index % 100 == 0:
                print(f"處理進度: {index}/{len(df)}")

            code = str(row["診療項目代碼"])
            chinese_name = str(row["中文項目名稱"])

            if (
                pd.notna(row["支付規定"])
                and str(row["支付規定"]).strip()
                and not str(row["支付規定"]).startswith(
                    "依據『全民健康保險醫療服務給付項目及支付標準』"
                )
            ):
                continue

            search_results = self.semantic_search(code, chinese_name, top_k=3)
            regulation_text = self.generate_regulation_text(
                search_results, code, chinese_name
            )
            df.at[index, "支付規定"] = regulation_text

        output_path = self.data_dir / output_filename
        df.to_csv(output_path, index=False, encoding="utf-8-sig")
        print(f"結果已保存至: {output_path}")
        return df
