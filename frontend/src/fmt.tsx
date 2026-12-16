// Shared formatting and badges (design system v2.0: 2.2, 2.5, 5.3).
const D = new Intl.DateTimeFormat("en-GB", { day: "2-digit", month: "short", year: "numeric", timeZone: "Asia/Ho_Chi_Minh" });
const T = new Intl.DateTimeFormat("en-GB", { hour: "2-digit", minute: "2-digit", timeZone: "Asia/Ho_Chi_Minh" });
export function Time({ v }: { v: string | null | undefined }) {
  if (!v) return <>–</>;
  const d = new Date(v);
  return <span className="num" title={d.toISOString()}>{D.format(d)}, {T.format(d)} ICT</span>;
}
export const vnd = (n: number | string | null | undefined) =>
  n == null ? "–" : `${Number(n).toLocaleString("de-DE")} ₫`;

export const BAND_LABEL: Record<string, string> = {
  A: "Strong Criteria Match", B: "Partial Match — Verify Gaps", C: "Low Alignment — Hold", D: "Manual Review Required" };

export function Band({ band, score, short }: { band: string | null; score?: number | string | null; short?: boolean }) {
  if (!band) return <span className="badge info">Queued</span>;
  return <span className={"badge band " + band} title={BAND_LABEL[band]}><i />
    {score != null && `${Number(score).toFixed(2)} · `}{short ? band : BAND_LABEL[band]}</span>;
}

// CV-INGEST-BADGE: proves the whole document was read.
export function Ingest({ r }: { r: { error?: string | null; pages_total: number | null; pages_parsed: number | null;
  chars_parsed?: number | null; partial_extraction?: boolean | null; ocr_pages?: number | null } }) {
  if (r.error) return <span className="badge band D mono">Extraction failed</span>;
  if (r.pages_total == null) return null;
  const chars = r.chars_parsed != null ? ` (${Number(r.chars_parsed).toLocaleString("en-US")} chars)` : "";
  if (r.partial_extraction) return <span className="badge band B mono">Partial: {r.pages_parsed}/{r.pages_total} pages{chars}</span>;
  return <span className="badge mono">{r.ocr_pages ? "OCR: " : chars ? "Parsed: " : ""}{r.pages_parsed}/{r.pages_total} pages{chars}</span>;
}
