"""Private evaluation boundary. No network client or live route."""
import json
import re
from dataclasses import dataclass
from datetime import date
from math import isfinite
from typing import Protocol


@dataclass(frozen=True)
class Target:
    owner: str
    draft: str
    job: str
    scope: str

    def __post_init__(self):
        if self.scope not in ("identity", "assessments", "full"):
            raise ValueError("unsupported scope")
        if not all(isinstance(x, str) and x.strip() for x in (self.owner, self.draft, self.job)):
            raise ValueError("missing target")


class Provider(Protocol):
    def extract(self, target: Target) -> dict: ...


def analyze(target, provider=None):
    if provider is None:
        raise RuntimeError("Document proposal provider disabled")
    response = provider.extract(target)
    if response["target"] != target:
        raise PermissionError("stale proposal")
    return review(target, response["source"], response["result"])


def unique(pairs):
    if len(dict(pairs)) != len(pairs):
        raise ValueError("duplicate annotation key")
    return dict(pairs)


def expand(pages):
    for position, page in enumerate(pages):
        if page["index"] != position:
            raise ValueError("page sequence incomplete")
        body = page["markdown"]
        for table in page.get("tables", []):
            token = "[{0}]({0})".format(table["id"])
            if token not in body:
                raise ValueError("unlinked table")
            body = body.replace(token, table["content"])
        if re.search(r"\[tbl-.*?\]\(", body):
            raise ValueError("missing table")
        for line, text in enumerate(body.splitlines(), 1):
            if text.strip():
                yield dict(page=position+1, line=line, text=text.strip())


def clean(text):
    return " ".join(text.replace("**", "").strip().split())


def table_cells(text):
    return [clean(v) for v in text.strip("|").split("|")]


def calendar_value(text):
    from datetime import datetime
    for fmt in ("%Y-%m-%d", "%d %B %Y", "%d %b %Y"):
        try:
            return datetime.strptime(text, fmt).date().isoformat()
        except ValueError:
            pass
    return None


def table_header(lines, index):
    for i in range(index - 1, -1, -1):
        prev = lines[i]
        if prev["page"] != lines[index]["page"] or not prev["text"].startswith("|"):
            break
        header = [s.lower() for s in table_cells(prev["text"])]
        if header == ["task", "submission deadline", "final share"]:
            return ["assessment", "due date", "weight"]
        if "assessment" in header:
            if len(header) == 3 and set(header) == {"assessment", "due date", "weight"}:
                return header
            break
    return None


def vertical_rows(lines):
    """Read complete, typed triples under an explicit header on one page."""
    for i, first in enumerate(lines):
        if clean(first["text"]) != "Assessment":
            continue
        header = lines[i:i+3]
        if ([clean(x["text"]) for x in header] != ["Assessment", "Due date", "Weight"]
                or header[-1]["page"] != first["page"]):
            continue
        for j in range(i+3, len(lines)-2, 3):
            group = lines[j:j+3]
            label, date, weight = (clean(x["text"]) for x in group)
            if (group[-1]["page"] != first["page"] or label.startswith(("#", "|"))
                    or not (calendar_value(date) or date == "See next page")
                    or not re.fullmatch(r"\d+(?:\.\d+)?%|See page \d+", weight)):
                break
            yield group, label, date, weight


def matching_rows(lines, name, when, weight):
    """Match each value independently. Preserve contradictions and both halves of a split row."""
    records, continuations, amendments = [], [], []
    evidence = []
    for group, label, date, share in vertical_rows(lines):
        if label in (name, name + " (continued)"):
            evidence.extend(group)
            bucket = records if label == name else continuations
            bucket.append((group[0], date, share, label == name))
    for index, item in enumerate(lines):
        text = clean(item["text"])
        cells = table_cells(text)
        if text.startswith("|") and (name in cells or name + " (continued)" in cells):
            evidence.append(item)
            header = table_header(lines, index)
            if not header or len(cells) != 3:
                records.append((item, "", "", False))
                continue
            fields = dict(zip(header, cells))
            label = fields["assessment"]
            record = (item, fields["due date"], fields["weight"], label == name)
            if label == name + " (continued)":
                continuations.append(record)
            else:
                records.append(record)
        elif text.startswith(name + " is due on "):
            evidence.append(item)
            match = re.fullmatch(re.escape(name) + r" is due on (.+?) and counts (.+?) of the module mark\.", text)
            records.append((item, *(match.groups() if match else ("", "")), True))
        elif text.startswith("#") and (text.endswith("/ " + name) or text == "## " + name):
            evidence.append(item)
            dates, weights = [], []
            for nxt in lines[index+1:]:
                line = clean(nxt["text"])
                if nxt["page"] != item["page"] or line.startswith("#"):
                    break
                if line.startswith("Submit by:"):
                    evidence.append(nxt)
                    pair = re.fullmatch(r"Submit by: (.+?) Final weighting: (.+)", line)
                    dates.append(pair[1] if pair else "")
                    weights.append(pair[2] if pair else "")
                elif line.startswith("Due date:") or line.startswith("Contribution to final mark:"):
                    evidence.append(nxt)
                    (dates if line.startswith("Due date:") else weights).append(line.split(":", 1)[1].strip())
            records.append((item, dates[0] if len(dates) == 1 else "",
                            weights[0] if len(weights) == 1 else "", True))
        elif text.startswith("Correction: " + name + " "):
            evidence.append(item)
            amendments.append(text)

    flags = {"assessment_name": "review",
             "due_date": "missing" if when is None else "review",
             "weight_percent": "missing" if weight is None else "review"}
    if not records or not all(r[3] for r in records):
        return evidence, flags
    # An identical repeated schedule can corroborate a value. Never pick among different rows.
    if len({r[0]["page"] for r in records}) != len(records):
        return evidence, flags
    flags["assessment_name"] = "supported"
    dates = {r[1] for r in records}
    weights = {r[2] for r in records}
    if continuations:
        if len(records) != 1 or len(continuations) != 1:
            return evidence, flags
        first, last = records[0], continuations[0]
        if (last[0]["page"] != first[0]["page"] + 1 or first[1] != "See next page"
                or last[2] != f"See page {first[0]['page']}"):
            return evidence, flags
        dates = {last[1]}
    if weight is not None and all(re.fullmatch(r"\d+(?:\.\d+)?%", w)
                                  and float(w[:-1]) == weight for w in weights):
        flags["weight_percent"] = "supported"
    if len(dates) != 1 or when is None:
        return evidence, flags
    printed = calendar_value(next(iter(dates)))
    if amendments:
        if len(amendments) != 1 or not printed:
            return evidence, flags
        change = re.fullmatch(r"Correction: " + re.escape(name) +
                              r" deadline is (.+?)\. This replaces (.+?)\.", amendments[0])
        if not change or calendar_value(change[2]) != printed:
            return evidence, flags
        printed = calendar_value(change[1])
    if printed == when:
        flags["due_date"] = "supported"
    return evidence, flags


def identity_status(value, evidence):
    if value is None:
        return "missing"
    normalized = {clean(item["text"]).lstrip("# ") for item in evidence}
    if len(normalized) == 1 and len(evidence) == len({item["page"] for item in evidence}):
        return "supported"
    return "review"


def review(target, source, result):
    raw = result["document_annotation"]
    doc = json.loads(raw, object_pairs_hook=unique) if isinstance(raw, str) else raw
    allowed = {"module_name", "module_code", "assessments"}
    if not isinstance(doc, dict) or set(doc) - allowed or not source:
        raise ValueError("unexpected document fields")
    lines = list(expand(result["pages"]))
    if not lines:
        raise ValueError("missing OCR evidence")
    proposal = dict(target=vars(target).copy(), source=source)
    if target.scope != "assessments":
        identity = {}
        for key in ("module_code", "module_name"):
            value = doc[key]
            if value is not None and (not isinstance(value, str) or not value.strip()):
                raise ValueError("invalid identity")
            evidence = [item for item in lines if value and re.search(
                r"(?<!\w)" + re.escape(value) + r"(?!\w)", item["text"])]
            identity[key] = dict(value=value, evidence=evidence,
                                 status=identity_status(value, evidence))
        proposal["identity"] = identity
    if target.scope != "identity":
        if not isinstance(doc["assessments"], list):
            raise ValueError("invalid assessments")
        rows = []
        for row in doc["assessments"]:
            if set(row) != {"assessment_name", "due_date", "weight_percent"}:
                raise ValueError("unexpected assessment fields")
            name, when, weight = (row[k] for k in ("assessment_name", "due_date", "weight_percent"))
            if not isinstance(name, str) or not name.strip():
                raise ValueError("invalid name")
            if when is not None and (not isinstance(when, str) or date.fromisoformat(when).isoformat() != when):
                raise ValueError("invalid deadline")
            if weight is not None and (type(weight) not in (int, float) or not isfinite(weight) or not 0 <= weight <= 100):
                raise ValueError("invalid weight")
            matches, fields = matching_rows(lines, name, when, weight)
            rows.append(dict(**row, evidence=matches, fields=fields,
                             status="supported" if set(fields.values()) == {"supported"} else "review"))
        for row in rows:
            if sum(x["assessment_name"].casefold() == row["assessment_name"].casefold() for x in rows) > 1:
                row["status"] = "review"
                for key, status in row["fields"].items():
                    if status == "supported":
                        row["fields"][key] = "review"
        proposal["assessments"] = rows
    return proposal
