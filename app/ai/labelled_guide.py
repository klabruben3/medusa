"""Read labelled assessment tables. Never infer a year or a column position."""
import json
import re
from datetime import date, datetime

from ..types.schema import AssessmentComponent, ExtractionResult, Module
from .generate_module import AssessmentDraft

HEADERS = {
    "assessment": "name", "activity": "name", "task": "name",
    "date": "date", "due date": "date", "deadline": "date",
    "weight": "weight", "weight %": "weight", "pm weight": "weight",
    "marks": "marks", "out of": "marks", "total marks": "marks",
    "study units": "units", "units": "units", "scope": "units",
}
KINDS = {"test": "class-test", "class test": "class-test", "quiz": "online-test",
         "semester test": "semester-test", "assignment": "assignment", "practical": "practical"}


def table_rows(block):
    raw = block["content"]
    if block.get("metadata", {}).get("origin") == "ocr" and not raw.lstrip().startswith("{"):
        return [re.split(r"\s*\|\s*|\s{3,}", line.strip()) for line in raw.splitlines() if line.strip()]
    return json.loads(raw)["rows"]


def parse_date(value):
    for fmt in ("%Y-%m-%d", "%d %B %Y", "%d %b %Y"):
        try:
            return datetime.strptime(value, fmt).date().isoformat()
        except ValueError:
            continue
    raise ValueError("ambiguous assessment date")


def read_items(rows):
    columns, items, names = [], [], set()
    for row in rows:
        labels = [HEADERS.get(c.lower().replace("(%)", "%")) for c in row]
        if "name" in labels and "date" in labels:
            if None in labels or len(set(labels)) != len(labels):
                raise ValueError("ambiguous header")
            columns = labels
            continue
        if not columns or not any(row):
            continue
        if len(row) != len(columns):
            raise ValueError("misaligned table")
        fields = dict(zip(columns, row))
        name = fields["name"]
        kind = re.fullmatch(r"(class test|semester test|test|assignment|quiz|practical) +(\d{1,3})", name, re.I)
        if not kind or name.lower() in names:
            raise ValueError("unrecognized or duplicate assessment")
        names.add(name.lower())
        weight = fields.get("weight", "")
        marks = fields.get("marks", "")
        if weight and not re.fullmatch(r"\d{1,3}(?:[.,]\d{1,2})?\s*%", weight):
            raise ValueError("unclear weight")
        if marks and not re.fullmatch(r"[1-9]\d{0,3}", marks):
            raise ValueError("unclear total")
        percent = float(weight[:-1].replace(",", ".")) if weight else -1
        if percent > 100:
            raise ValueError("invalid weight")
        items.append(AssessmentComponent(
            id=f"proposal-{len(items)}", name=name, type=KINDS[kind[1].lower()],
            date=parse_date(fields["date"]), studyUnits=fields.get("units") or None,
            weight=percent, maxScore=int(marks) if marks else -1))
    return items


def labelled_guide(text, tables, assessment_only):
    codes = {a + b for a, b in re.findall(r"\b([A-Z]{3,6}) *(\d{3})\b", text)}
    if len(codes) != 1:
        return None
    code = codes.pop()
    items = read_items(tables)
    if not items:
        return None
    notes = ["Read from labelled rows without an external model. Check all dates, weights and missing rules."]
    if assessment_only:
        return AssessmentDraft(code=code, assessments=items, conflicts=[], warnings=notes)

    def field(label, pattern, optional=False):
        matches = re.findall(r"(?im)^\s*(?:" + label + r")\s*[:=]\s*([^\n]+)$", text)
        values = {m.strip() for m in matches}
        if not values and optional:
            return None
        if len(values) != 1 or not re.fullmatch(pattern, next(iter(values)), re.I):
            raise ValueError("missing or conflicting guide field")
        return values.pop()

    def percentage(label):
        return int(field(label, r"(?:100|\d{1,2})\s*%")[:-1])

    start, end = [parse_date(field("semester " + k, r".{8,22}")) for k in ("start", "end")]
    if start >= end or any(not start <= a.date <= end or a.weight < 0 or a.maxScore <= 0 for a in items):
        raise ValueError("check schedule and weights")
    split = field("final (?:module )?mark", r"\d{1,3}% (?:participation|PM) \+ \d{1,3}% exam")
    pm, exam = map(int, re.findall(r"(\d+)%", split))
    if pm + exam != 100 or exam == 0 or pm == 0 or round(sum(a.weight for a in items), 2) != 100:
        raise ValueError("incomplete grading plan")
    minimum = percentage("participation minimum|exam admission")
    module = Module(
        code=code, moduleId=code.lower(), name=field("module (?:name|title)", r".{3,100}"),
        lecturer=field("lecturer|module coordinator", r".{2,80}", True),
        email=field("e-?mail", r"[^\s@]+@[^\s@]+\.[^\s@]+", True),
        office=field("office", r".{1,60}", True),
        consultationHours=field("consultation hours", r".{1,100}", True),
        addedYear=date.fromisoformat(start).year, semesterStart=start, semesterEnd=end,
        assessments=items, hasExam=True,
        participationFormula=dict(components=[dict(componentId=a.id, weight=a.weight) for a in items],
                                  minimumToPass=minimum),
        finalMarkFormula=dict(participationWeight=pm, examWeight=exam),
        passRequirements=dict(participationMin=minimum, examMin=percentage("exam minimum|exam subminimum"),
                              finalMin=percentage("pass mark|final minimum")))
    return ExtractionResult(module=module, warnings=notes)
