"""SI-F5: 1-click blind CV in Silico's client template (replaces banned ChatGPT + manual Word).

Built from the full extracted CV:
  - name, contacts, CCCD, DOB, address, profile URLs, salary -> removed (strict detectors)
  - employer names (from experience lines "years | role | employer") -> "Employer A/B/C"
  - skills come from the screening evidence (page-cited), so the client sees the same proof
Then verify_profile() re-scans the final text; any hit blocks sharing (BLOCKED_RESIDUAL_PII).
"""
import re
from typing import Dict, List

from .core import pii
from .core import screening as sc

EXP_LINE = re.compile(r"^\s*((?:19|20)\d{2}\s*[–\-]\s*(?:(?:19|20)\d{2}|present|nay|hiện tại))\s*\|\s*([^|]+?)\s*\|\s*([^|,\n]+)",
                      re.IGNORECASE | re.MULTILINE)
HEADER = re.compile(r"^[A-ZÀ-Ỹ][A-ZÀ-Ỹ /&]{4,}$")
SECTION = re.compile(r"^(SUMMARY|TÓM TẮT|PROFILE)\s*$", re.IGNORECASE | re.MULTILINE)


def _employers(text: str) -> List[str]:
    seen = []
    for m in EXP_LINE.finditer(text):
        emp = m.group(3).strip()
        if emp and emp not in seen:
            seen.append(emp)
    return seen


def _yrs(v):
    try:
        return f"{int(float(v))}+"
    except (TypeError, ValueError):
        return "?"


def build_blind_profile(pdf_bytes: bytes, full_name: str, alias: str, evaluation: Dict) -> Dict:
    evaluation = evaluation or {}
    ex = sc.extract_pages(pdf_bytes)
    pages, _ = sc.sanitize(ex.page_texts)
    text = "\n".join(pages)
    employers = _employers(text)
    emp_alias = {e: f"Employer {chr(65 + i)}" for i, e in enumerate(employers)}

    experience = []
    for m in EXP_LINE.finditer(text):
        period, role, emp = m.group(1).strip(), m.group(2).strip(), m.group(3).strip()
        experience.append({"period": period, "role": role, "employer": emp_alias.get(emp, "Employer")})

    # summary: first paragraph after a SUMMARY header, else first 400 chars of page 1
    summary = ""
    sm = SECTION.search(text)
    if sm:
        lines = []
        for line in text[sm.end():].splitlines():
            st = line.strip()
            if lines and (HEADER.match(st) or EXP_LINE.match(st)):
                break                      # stop at the next section / experience line
            if st:
                lines.append(st)
        summary = " ".join(lines)[:600]
    if not summary:
        summary = pages[0][:400] if pages else ""
    for e, a in emp_alias.items():
        summary = re.sub(re.escape(e), a, summary, flags=re.IGNORECASE)
    summary, findings = pii.redact(summary, [full_name] + employers, placeholder="[removed]")

    report: Dict[str, int] = {}
    for p in pages:
        _, f = pii.redact(p, [full_name] + employers)
        for x in f:
            report[x.kind] = report.get(x.kind, 0) + 1
    report["EMPLOYER"] = len(employers)

    cites = (evaluation or {}).get("citations") or []
    return {
        "alias": alias,
        "headline": f"{_yrs(evaluation.get('years_exp'))} yrs · " + ", ".join(c["skill"] for c in cites[:5]),
        "years_exp": evaluation.get("years_exp"),
        "skills": [{"skill": c["skill"], "evidence_page": c["page"]} for c in cites],
        "experience": experience,
        "summary": " ".join(summary.split()),
        "ai_band": evaluation.get("band"),
        "pages_parsed": f"{evaluation.get('pages_parsed')}/{evaluation.get('pages_total')}",
        "masking_report": {"by_kind": report, "total": sum(report.values())},
        "template": "Silico Blind Client Profile v1",
    }


def verify_profile(content: Dict, full_name: str) -> List[Dict]:
    """Strict re-scan of everything the client will see. Returns masked previews only."""
    fields = [content.get("headline", ""), content.get("summary", "")]
    fields += [f"{e['period']} {e['role']} {e['employer']}" for e in content.get("experience", [])]
    out = []
    for f in fields:
        for x in pii.find_pii(f, [full_name], strict=True):
            prev = x.text[:2] + "•" * max(0, len(x.text) - 4) + x.text[-2:]
            out.append({"kind": x.kind, "preview": prev})
    return out
