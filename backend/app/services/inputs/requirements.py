"""Requirements / PRD / user-story ingestion (Mode B: Requirements + Application Context)."""
from __future__ import annotations

import io
import json
import re

MAX_TEXT = 400_000


def extract_text(filename: str, content_type: str, data: bytes) -> str:
    name = (filename or "").lower()
    if name.endswith(".pdf") or content_type == "application/pdf":
        from pypdf import PdfReader

        reader = PdfReader(io.BytesIO(data))
        return "\n".join((p.extract_text() or "") for p in reader.pages)[:MAX_TEXT]
    if name.endswith(".docx") or "wordprocessingml" in (content_type or ""):
        import docx

        d = docx.Document(io.BytesIO(data))
        parts = [p.text for p in d.paragraphs]
        for table in d.tables:
            for row in table.rows:
                parts.append(" | ".join(c.text.strip() for c in row.cells))
        return "\n".join(parts)[:MAX_TEXT]
    text = data.decode("utf-8", errors="replace")
    if name.endswith((".html", ".htm")):
        text = re.sub(r"<script.*?</script>|<style.*?</style>", " ", text, flags=re.S | re.I)
        text = re.sub(r"<[^>]+>", " ", text)
    return text[:MAX_TEXT]


_STORY = re.compile(r"\bas an? (.+?),? i (?:want|need|would like) (?:to )?(.+?)(?:,? so that (.+?))?[.\n]", re.I | re.S)
_REQ_ID = re.compile(r"^\s*((?:REQ|FR|NFR|US|AC|STORY)[-_ ]?\d+[a-z]?)\s*[:.)-]\s*(.+)$", re.I)
_NUMBERED = re.compile(r"^\s*(?:\d+(?:\.\d+)*[.)]|[-*•])\s+(.{12,})$")
_AC = re.compile(r"^\s*(given .+|when .+|then .+|and .+)$", re.I)
_MUST = re.compile(r"\b(must|shall|should|required|cannot|can't|must not|should not|only)\b", re.I)


def parse_requirements(text: str) -> dict:
    """Split free text into referenceable requirement items (R-001...) for the generator and conflict detection."""
    items: list[dict] = []
    seen: set[str] = set()

    def add(kind: str, body: str, ref: str | None = None) -> None:
        body = re.sub(r"\s+", " ", body).strip()
        key = body.lower()[:200]
        if len(body) < 8 or key in seen:
            return
        seen.add(key)
        items.append({"ref": ref or f"R-{len(items) + 1:03d}", "type": kind, "text": body[:800]})

    for m in _STORY.finditer(text):
        add("user_story", f"As a {m.group(1)}, I want to {m.group(2)}" + (f", so that {m.group(3)}" if m.group(3) else ""))
    heading = ""
    for line in text.splitlines():
        if not line.strip():
            continue
        if re.match(r"^\s*#{1,6}\s+", line) or (len(line) < 80 and line.strip().isupper()):
            heading = line.strip("# ").strip()
            continue
        m = _REQ_ID.match(line)
        if m:
            add("requirement", m.group(2), ref=m.group(1).upper().replace(" ", "-"))
            continue
        if _AC.match(line):
            add("acceptance_criterion", (heading + ": " if heading else "") + line.strip())
            continue
        m = _NUMBERED.match(line)
        if m and _MUST.search(m.group(1)):
            add("requirement", (heading + ": " if heading else "") + m.group(1))
            continue
        if _MUST.search(line) and 20 < len(line) < 400:
            add("statement", (heading + ": " if heading else "") + line.strip())
    return {"items": items[:400], "item_count": len(items)}


def parse_structured(filename: str, data: bytes) -> dict | None:
    """JSON requirements: [{"id": ..., "text"/"description": ...}] are accepted as-is."""
    if not filename.lower().endswith(".json"):
        return None
    try:
        obj = json.loads(data)
    except json.JSONDecodeError:
        return None
    if isinstance(obj, dict) and "requirements" in obj:
        obj = obj["requirements"]
    if not isinstance(obj, list):
        return None
    items = []
    for i, it in enumerate(obj):
        if isinstance(it, dict):
            text = it.get("text") or it.get("description") or it.get("title") or ""
            if text:
                items.append({"ref": str(it.get("id") or f"R-{i + 1:03d}"), "type": it.get("type", "requirement"),
                              "text": str(text)[:800]})
        elif isinstance(it, str):
            items.append({"ref": f"R-{i + 1:03d}", "type": "requirement", "text": it[:800]})
    return {"items": items[:400], "item_count": len(items)}
