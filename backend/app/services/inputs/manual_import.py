"""Import existing manual test cases (CSV or JSON) and convert them into executable steps."""
from __future__ import annotations

import csv
import io
import json
import re
from typing import Any

_QUOTED = r"['\"“”‘’]([^'\"“”‘’]+)['\"“”‘’]"


def _loc(text: str) -> dict:
    text = text.strip().strip("'\"“”‘’")
    if text.startswith(("#", ".", "[")) or "=" in text and text.startswith("["):
        return {"strategy": "css", "value": text}
    return {"strategy": "text", "value": text}


def convert_step(line: str) -> dict:
    """Best-effort conversion of a plain-English step. Unconvertible steps are flagged `inferred`."""
    s = line.strip().rstrip(".")
    low = s.lower()
    q = re.findall(_QUOTED, s)
    url = re.search(r"(https?://\S+|/[\w\-./?=&%]*)", s)
    if re.match(r"^(go to|navigate to|open|visit|browse to)\b", low) and url:
        return {"action": "goto", "description": s, "value": url.group(1)}
    if re.match(r"^(click|press|tap|select the)\b", low) and q:
        return {"action": "click", "description": s, "locator": {"strategy": "role", "role": "button", "value": q[0]},
                "fallback_locators": [{"strategy": "text", "value": q[0]}, {"strategy": "role", "role": "link", "value": q[0]}]}
    m = re.match(r"^(enter|type|fill|input)\s+" + _QUOTED + r"\s+(?:in|into|in the|into the)\s+(.+?)(?:\s+field)?$", s, re.I)
    if m:
        return {"action": "fill", "description": s, "value": m.group(2),
                "locator": {"strategy": "label", "value": m.group(3).strip(" '\"")},
                "fallback_locators": [{"strategy": "placeholder", "value": m.group(3).strip(" '\"")}]}
    m = re.match(r"^(select|choose)\s+" + _QUOTED + r"\s+(?:from|in)\s+(.+?)(?:\s+dropdown)?$", s, re.I)
    if m:
        return {"action": "select_option", "description": s, "value": m.group(2),
                "locator": {"strategy": "label", "value": m.group(3).strip(" '\"")}}
    m = re.match(r"^(check|tick)\s+(.+)$", s, re.I)
    if m:
        return {"action": "check", "description": s, "locator": {"strategy": "label", "value": (q[0] if q else m.group(2)).strip()}}
    if re.search(r"\b(verify|should|expect|assert|confirm|see|displayed|shown|appears)\b", low):
        if "url" in low and url:
            return {"action": "assert_url", "description": s, "value": url.group(1)}
        if q:
            neg = re.search(r"\b(not|no longer|isn't|is not)\b", low)
            return {"action": "assert_not_text" if neg else "assert_text", "description": s, "value": q[0]}
    return {"action": "screenshot", "description": f"[NOT CONVERTED] {s}", "inferred": True}


def parse_manual_tests(filename: str, data: bytes) -> list[dict]:
    name = filename.lower()
    rows: list[dict[str, Any]] = []
    if name.endswith(".json"):
        obj = json.loads(data)
        rows = obj if isinstance(obj, list) else obj.get("test_cases", [])
    else:
        reader = csv.DictReader(io.StringIO(data.decode("utf-8-sig", errors="replace")))
        rows = [{(k or "").strip().lower().replace(" ", "_"): (v or "").strip() for k, v in r.items()} for r in reader]
    tests = []
    current_condition = ""
    for i, r in enumerate(rows):
        r = {k.replace("-", "_").replace("/", "_"): v for k, v in r.items()} if isinstance(r, dict) else r
        title = r.get("title") or r.get("name") or r.get("test_case") or r.get("test_case_name") or r.get("scenario") \
            or r.get("summary") or f"Imported test {i + 1}"
        # "Test Condition" may be filled only on the first row of a group (merged cells in spreadsheets).
        condition = r.get("test_condition") or r.get("condition") or r.get("test_objective") or current_condition
        current_condition = condition
        test_input = r.get("input") or r.get("inputs") or r.get("test_data") or r.get("data") or ""
        steps_raw = r.get("steps") or r.get("test_steps") or ""
        if isinstance(steps_raw, list) and steps_raw and isinstance(steps_raw[0], dict):
            steps = steps_raw  # already structured (native JSON schema)
        else:
            lines = steps_raw if isinstance(steps_raw, list) else re.split(r"\n|(?:^|\s)\d+[.)]\s", str(steps_raw))
            steps = [convert_step(l) for l in lines if str(l).strip()]
        expected = r.get("expected_result") or r.get("expected") or r.get("expected_results") or r.get("expected_outcome") or ""
        needs_ai = not steps_raw
        if needs_ai:
            # Table format (Test Case | Input | Expected Result): the AI turns it into browser steps against the site map.
            steps = [{"action": "screenshot", "description": f"[NOT CONVERTED] {title} — input: {str(test_input)[:150]}",
                      "inferred": True}]
        unconverted = [st["description"] for st in steps if st.get("inferred")]
        if expected and not any(str(st.get("action", "")).startswith("assert_") for st in steps):
            q = re.findall(_QUOTED, expected)
            if q:
                steps.append({"action": "assert_text", "description": f"Expected: {expected[:150]}", "value": q[0]})
        pre = r.get("preconditions") or r.get("precondition") or []
        tests.append({
            "title": str(title)[:500], "test_condition": str(condition)[:300], "needs_conversion": needs_ai or bool(unconverted),
            "manual_input": str(test_input)[:2000],
            "category": (r.get("category") or r.get("type") or "functional"),
            "priority": r.get("priority") or "P2", "preconditions": pre if isinstance(pre, list) else [pre] if pre else [],
            "steps": steps or [{"action": "screenshot", "description": "[NOT CONVERTED] no steps provided", "inferred": True}],
            "test_data": r.get("test_data") if isinstance(r.get("test_data"), dict) else ({"input": str(test_input)} if test_input else {}),
            "expected_result": expected or "See imported test description", "target_url": r.get("url") or "",
            "risk": r.get("risk") or "", "source": {"type": "imported", "notes": f"Imported from {filename}"},
            "confidence": 0.5 if unconverted else 0.7,
            "inferred_items": [f"Step not converted automatically: {u[:120]}" for u in unconverted],
            "tags": ["imported"] + (["needs_conversion"] if needs_ai or unconverted else []),
        })
    return tests
