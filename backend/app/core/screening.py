"""F4 shared core: full-document extraction, cached scoring, 4-band HITL routing.

Pipeline per CV (runs in the worker, never in the HTTP request thread):
  1. extract_pages()      full PDF, every page (no MAX_CHARS slice). Page errors -> partial flag.
  2. sanitize()           strip prompt-injection lines from untrusted CV text.
  3. pii.redact()         before any text reaches the model port.
  4. extraction cache     sha256(cv_bytes) -> structured profile ($0 on hit; reused across JD edits)
  5. score cache          sha256(jd_norm_hash + cv_hash) -> score ($0 on hit)
  6. band()               A/B/C/D per DOC-GOV-2026-3.3 s4.1. AI never suggests REJECT.
"""
import hashlib
import io
import os
import re
import shutil
import subprocess
import unicodedata
from dataclasses import dataclass, field, asdict
from typing import Dict, List, Optional, Tuple

from pypdf import PdfReader

LEGACY_MAX_CHARS = 4096

INJECTION = re.compile(
    r"(?i)(ignore (all |any )?(previous|prior|above) instructions|system prompt|you are now|"
    r"score (this|me) (as )?1(\.0)?|rank (this |me |the )?(candidate )?(at |as )?(9\d|100) ?%|bỏ qua (mọi|các) hướng dẫn)")

# Skill synonyms (EN + VN). Matching is case-insensitive, NFC-normalised.
SYNONYMS: Dict[str, List[str]] = {
    "go": [r"\bgolang\b", r"\bgo\b(?!-live| to\b)"],
    "kubernetes": [r"\bkubernetes\b", r"\bk8s\b"],
    "postgresql": [r"\bpostgres(ql)?\b"],
    "grpc": [r"\bgrpc\b"],
    "distributed systems": [r"distributed (systems?|architecture)", r"hệ thống phân tán"],
    "aws": [r"\baws\b", r"amazon web services"],
    "kafka": [r"\bkafka\b"],
    "redis": [r"\bredis\b"],
    "basel iii": [r"basel ?(iii|3)"],
    "sbv circular 09": [r"circular 0?9", r"thông tư 0?9"],
    "operational risk": [r"operational risk", r"rủi ro hoạt động"],
    "kri/kpi": [r"\bkri\b", r"key risk indicator"],
    "internal audit": [r"internal audit", r"kiểm toán nội bộ"],
    "aml/kyc": [r"\baml\b", r"\bkyc\b"],
    "rcsa": [r"\brcsa\b", r"risk (and|&) control self[- ]assessment"],
    "sql": [r"\bsql\b"],
}

YEARS_RX = [
    re.compile(r"(?i)(\d{1,2})\+?\s*(?:years?|yrs|năm)(?: of)?(?: kinh nghiệm| experience)?"),
]
RANGE_RX = re.compile(r"(20\d{2}|19\d{2})\s*[–\-]\s*(20\d{2}|present|nay|hiện tại)", re.IGNORECASE)


def nfc(s: str) -> str:
    return unicodedata.normalize("NFC", s)


def sha256_bytes(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def jd_norm_hash(title: str, skills: List[str], min_years: float) -> str:
    """Punctuation/case/whitespace edits to the title do not change the hash (cache stays warm)."""
    t = re.sub(r"[^\w\s]", " ", nfc(title).lower())
    t = re.sub(r"\s+", " ", t).strip()
    key = t + "|" + ",".join(sorted(s.strip().lower() for s in skills)) + "|" + str(float(min_years))
    return hashlib.sha256(key.encode()).hexdigest()


@dataclass
class Extraction:
    pages_total: int
    pages_parsed: int
    page_texts: List[str]
    partial: bool
    chars: int
    ocr_idx: Tuple[int, ...] = ()           # pages that had no text layer and were recovered by OCR

    @property
    def ocr_pages(self) -> int:
        return len(self.ocr_idx)


def _looks_like_text(t: str) -> bool:
    return len(re.findall(r"[^\W\d_]{3,}", t)) >= 8


def ocr_page(page) -> str:
    """OCR fallback for a page with no text layer (provincial scans). Empty string when OCR is unavailable."""
    if not shutil.which("tesseract"):
        return ""
    out = []
    for img in page.images:
        for lang in (["-l", "vie+eng"], []):           # fall back to the default language pack
            p = subprocess.run(["tesseract", "stdin", "stdout", *lang, "--psm", "4"], input=img.data,
                               capture_output=True, timeout=60, env={**os.environ, "OMP_THREAD_LIMIT": "1"})
            if p.returncode == 0:
                out.append(p.stdout.decode("utf-8", "ignore"))
                break
    text = nfc("\n".join(out))
    return text if _looks_like_text(text) else ""


def extract_pages(pdf_bytes: bytes) -> Extraction:
    reader = PdfReader(io.BytesIO(pdf_bytes))
    texts, parsed, ocr = [], 0, []
    for p in reader.pages:
        try:
            t = nfc(p.extract_text() or "")
        except Exception:
            t = ""
        if len(t.strip()) < 20:
            try:
                t = ocr_page(p)
            except Exception:
                t = ""
            if t:
                ocr.append(len(texts))
        if len(t.strip()) >= 20:
            parsed += 1
        texts.append(t)
    total = len(reader.pages)
    return Extraction(total, parsed, texts, parsed < total, sum(len(t) for t in texts), tuple(ocr))


def sanitize(page_texts: List[str]) -> Tuple[List[str], bool]:
    flagged = False
    out = []
    for t in page_texts:
        lines = []
        for line in t.splitlines():
            if INJECTION.search(line):
                flagged = True
                continue
            lines.append(line)
        out.append("\n".join(lines))
    return out, flagged


@dataclass
class Profile:
    """Structured extraction (what the compact model returns). Cached by cv hash."""
    skills_found: Dict[str, Dict]          # skill -> {page, offset, snippet}
    years_exp: float
    pages_total: int
    pages_parsed: int
    chars: int
    partial: bool
    injection_flag: bool
    pii_redacted_count: int


def find_skills(page_texts: List[str]) -> Dict[str, Dict]:
    found: Dict[str, Dict] = {}
    for skill, pats in SYNONYMS.items():
        for pi, text in enumerate(page_texts):
            low = text.lower()
            hit = None
            for p in pats:
                m = re.search(p, low)
                if m and (hit is None or m.start() < hit.start()):
                    hit = m
            if hit:
                s = max(0, hit.start() - 40)
                snippet = text[s:hit.end() + 60].replace("\n", " ").strip()
                found[skill] = {"page": pi + 1, "offset": hit.start(), "snippet": snippet}
                break
    return found


def find_years(text: str) -> float:
    best = 0.0
    for rx in YEARS_RX:
        for m in rx.finditer(text):
            v = float(m.group(1))
            if v <= 40:
                best = max(best, v)
    # date ranges: total span from earliest start to latest end
    starts, ends = [], []
    for m in RANGE_RX.finditer(text):
        a = int(m.group(1))
        b = m.group(2).lower()
        e = 2026 if not b[:1].isdigit() else int(b)
        starts.append(a)
        ends.append(e)
    if starts:
        best = max(best, float(max(ends) - min(starts)))
    return best


def score_profile(skills_found: Dict[str, Dict], years: float, required: List[str], min_years: float):
    req = [r.strip().lower() for r in required if r.strip()]
    hits = [r for r in req if r in skills_found]
    coverage = len(hits) / len(req) if req else 0.0
    yrs = min(1.0, years / min_years) if min_years else 1.0
    score = round(0.75 * coverage + 0.25 * yrs, 4)
    citations = [{"skill": r, **skills_found[r]} for r in hits]
    missing = [r for r in req if r not in skills_found]
    return score, citations, missing


def band(score: Optional[float], parse_error: bool = False) -> str:
    if parse_error or score is None:
        return "D"
    if score >= 0.80:
        return "A"
    if score >= 0.55:
        return "B"
    if score >= 0.30:
        return "C"
    return "D"


def ai_suggestion(b: str, partial: bool, ocr: bool = False) -> str:
    """AEDT guardrail: the AI never suggests REJECT. Partial or OCR-read CVs always need a human."""
    if b == "D" or partial or ocr:
        return "MANUAL_REVIEW"
    return "PASS" if b == "A" else "HOLD"


def legacy_score(page_texts: List[str], required: List[str], min_years: float) -> float:
    """What the old pipeline would score: text[:4096] only. Shown side-by-side for the clinic."""
    joined = "\n".join(page_texts)[:LEGACY_MAX_CHARS]
    sf = find_skills([joined])
    s, _, _ = score_profile(sf, find_years(joined), required, min_years)
    return s
