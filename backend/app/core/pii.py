"""Deterministic PII detection & redaction (Decree 13 / GDPR egress gateway).

Used in two places:
  1. Pre-LLM redaction: text sent to the (mock) model never contains PII.
  2. Blind CV export (Silico F5): redact + re-scan; export is blocked if anything remains.
"""
import re
import unicodedata
from dataclasses import dataclass
from typing import List

# Vietnam phone numbers: 0xx / +84, with spaces, dots or dashes (e.g. 0903.123.456, +84 90 312 3456)
PHONE = re.compile(r"(?<!\d)(?:\+?84|0)(?:[\s.\-]?\d){9,10}(?!\d)")
EMAIL = re.compile(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}")
# Strict verifier only: obfuscated forms recruiters miss by hand ("nam.nguyen [at] gmail dot com")
EMAIL_OBFUSCATED = re.compile(r"(?i)[\w.\-]+\s*(?:\[at\]|\(at\)|\sat\s)\s*[\w\-]+\s*(?:\.|\sdot\s|\[dot\])\s*(?:com|vn|net|io|org)\b")
PHONE_SPACED = re.compile(r"(?<!\d)(?:\d[\s.\-/]?){10,11}(?!\d)")
CCCD = re.compile(r"(?<!\d)\d{12}(?!\d)")                      # 12-digit citizen ID
CMND = re.compile(r"(?i)(?:CMND|CCCD|citizen id|passport)[:\s#]*[A-Z]?\d{8,12}")
URL_PROFILE = re.compile(r"(?i)(?:https?://)?(?:www\.)?(?:github\.com|gitlab\.com|linkedin\.com/in|facebook\.com)/[\w\-./]+")
# Personal sites and portfolios: any explicit URL, or a bare domain on a TLD people use for personal pages.
# Tech names that look like domains (Socket.io, crates.io) are not PII.
URL_ANY = re.compile(r"(?i)(?:https?://|www\.)[^\s|,;)\]]+")
URL_BARE = re.compile(r"(?i)(?<![\w@.])(?!(?:socket|crates|draw|next|node|vue|nuxt|d3)\.)(?:[a-z0-9\-]+\.)+"
                      r"(?:io|dev|me|page|site|app|tech|blog|xyz|info|com|org|vn)(?:/[\w\-./#?=&%]*)?(?![\w])")
DOB = re.compile(r"(?i)(?:date of birth|dob|ngày sinh)\s*[:\-]?\s*\d{1,2}[/.\-]\d{1,2}[/.\-]\d{2,4}")
ADDRESS = re.compile(r"(?i)(?:address|địa chỉ)\s*[:\-]\s*[^\n]{6,80}")
SALARY = re.compile(r"(?i)(?:current|expected)?\s*(?:salary|lương)\s*[:\-]?\s*[\d.,]+\s*(?:VND|USD|\$|tr|triệu|m)?")

DETECTORS = [
    ("CCCD", CMND), ("CCCD", CCCD), ("EMAIL", EMAIL), ("PHONE", PHONE), ("PROFILE_URL", URL_PROFILE),
    ("PERSONAL_URL", URL_ANY), ("PERSONAL_URL", URL_BARE),
    ("DOB", DOB), ("ADDRESS", ADDRESS), ("SALARY", SALARY),
]


STRICT_DETECTORS = DETECTORS + [("EMAIL_OBFUSCATED", EMAIL_OBFUSCATED), ("PHONE_SPACED", PHONE_SPACED)]


def fold(s: str) -> str:
    """Accent-insensitive, length-preserving fold ("Nguyễn" -> "Nguyen", "đ" -> "d")."""
    out = []
    for ch in s:
        if ch in "đĐ":
            out.append("d" if ch == "đ" else "D")
            continue
        base = unicodedata.normalize("NFD", ch)[0]
        out.append(base)
    return "".join(out)


@dataclass
class Finding:
    kind: str
    start: int
    end: int
    text: str


def find_pii(text: str, extra_terms: List[str] = (), strict: bool = False) -> List[Finding]:
    out: List[Finding] = []
    for kind, rx in (STRICT_DETECTORS if strict else DETECTORS):
        for m in rx.finditer(text):
            out.append(Finding(kind, m.start(), m.end(), m.group(0)))
    folded = fold(text)
    for term in extra_terms:
        if not term or len(term) < 3:
            continue
        pat = r"[\s\-_.]*".join(re.escape(w) for w in fold(term).split())
        for m in re.finditer(pat, folded, flags=re.IGNORECASE):
            out.append(Finding("NAME_OR_EMPLOYER", m.start(), m.end(), m.group(0)))
    # keep longest non-overlapping
    out.sort(key=lambda f: (f.start, -(f.end - f.start)))
    merged: List[Finding] = []
    for f in out:
        if merged and f.start < merged[-1].end:
            continue
        merged.append(f)
    return merged


def redact(text: str, extra_terms: List[str] = (), placeholder: str = "[{kind}]", strict: bool = True):
    findings = find_pii(text, extra_terms, strict=strict)
    parts, last = [], 0
    for f in findings:
        parts.append(text[last:f.start])
        parts.append(placeholder.format(kind=f.kind))
        last = f.end
    parts.append(text[last:])
    return "".join(parts), findings


def contains_pii_value(value) -> bool:
    """Used by the telemetry validator: reject any string that looks like PII."""
    if isinstance(value, str):
        return bool(find_pii(value))
    if isinstance(value, dict):
        return any(contains_pii_value(v) for v in value.values())
    if isinstance(value, (list, tuple)):
        return any(contains_pii_value(v) for v in value)
    return False
