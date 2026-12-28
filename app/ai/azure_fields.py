"""Project explicitly labelled Azure tables onto the existing evidence matcher."""
import re
from collections import defaultdict
from math import isfinite

from .document_proposals import calendar_value, clean

CORE = ("assessment", "due date", "weight")
ALIASES = {"task": "assessment", "deadline": "due date", "weight (%)": "weight",
           "max score": "marks", "maximum mark": "marks", "date available": "opens",
           "end date": "ends", "assessment type": "type"}
TYPES = set("weekly-test class-test semester-test exam assignment online-test attendance aleks class-work practical practical-exam mcq".split())
CLOCK = r"(?:[01]\d|2[0-3]):[0-5]\d"


def details(row):
    fields = {}
    kind = row.get("type", "").lower().replace(" ", "-")
    if kind in TYPES:
        fields["type"] = kind
    marks = row.get("marks", "")
    if re.fullmatch(r"\d+(?:\.\d+)?", marks) and 0 < float(marks) and isfinite(float(marks)):
        fields["maxScore"] = float(marks)
    if row.get("required", "").lower() in ("yes", "no"):
        fields["required"] = row["required"].lower() == "yes"
    if re.fullmatch(r"[\w -]{1,60}", row.get("category", "")):
        fields["category"] = row["category"]
    if re.fullmatch(CLOCK, row.get("time", "")):
        fields["time"] = row["time"]
    for key, name in (("opens", "dateAvailable"), ("ends", "dateEnd")):
        if row.get(key) and calendar_value(row[key]):
            fields[name] = calendar_value(row[key])
    slots = []
    for option in re.split(r"\s*/\s*", row.get("slots", "")):
        match = re.fullmatch(r"(\d{4}-\d\d-\d\d) (" + CLOCK + ")", option)
        if not match or not calendar_value(match[1]):
            break
        slots.append(dict(date=match[1], time=match[2]))
    else:
        fields["slots"] = slots
    return fields


def recover_pair(row, lines):
    """Require the split labels and the entire row as unique adjacent page lines."""
    if "category" in row or "required" in row:
        return
    pair = re.fullmatch(r"([\w-]{1,60}) (Yes|No)", row.get("category required", ""), re.I)
    if not pair or not row.get("assessment"):
        return
    if sum(a.lower() == "category" and b.lower() == "required"
           for a, b in zip(lines, lines[1:])) != 1:
        return
    expected = []
    for key, value in row.items():
        if value:
            expected.extend(pair.groups() if key == "category required" else [value])
    if lines.count(row["assessment"]) != 1:
        return
    matches = [i for i in range(len(lines)) if lines[i:i+len(expected)] == expected]
    if len(matches) == 1:
        row["category"], row["required"] = pair.groups()


def project(result):
    doc = result.get("analyzeResult", result)
    tables, extras = [], defaultdict(list)
    for table in doc.get("tables", []):
        width = table["columnCount"]
        if width == 3:
            tables.append(table)
            continue
        if not 4 <= width <= 20 or len(table["boundingRegions"]) != 1:
            continue
        height = table["rowCount"]
        if not 2 <= height <= 101:
            raise ValueError("Invalid table size")
        grid = {}
        for cell in table["cells"]:
            r, c = cell["rowIndex"], cell["columnIndex"]
            if (not 0 <= r < height or not 0 <= c < width or (r, c) in grid
                    or cell.get("rowSpan", 1) != 1 or cell.get("columnSpan", 1) != 1):
                break
            grid[r, c] = clean(cell["content"])
        else:
            header = [grid.get((0, c), "").lower() for c in range(width)]
            header = [ALIASES.get(h, h) for h in header]
            if len(set(header)) != width or not set(CORE).issubset(header):
                continue
            page = table["boundingRegions"][0]["pageNumber"]
            if not 1 <= page <= len(doc["pages"]):
                raise ValueError("Missing table page")
            raw_lines = doc["pages"][page-1]["lines"]
            if len(raw_lines) > 300:
                raise ValueError("Oversized page")
            page_lines = [clean(line["content"]) for line in raw_lines]
            cells = []
            for r in range(height):
                row = {h: grid.get((r, c), "") for c, h in enumerate(header)}
                for c, h in enumerate(CORE):
                    cells.append(dict(rowIndex=r, columnIndex=c, content=row[h] if r else h.title()))
                if r and row["assessment"]:
                    evidence = " | ".join(f"{k}: {v}" for k, v in row.items() if v)
                    recover_pair(row, page_lines)
                    extras[row["assessment"]].append(dict(values=details(row), page=page,
                                                          row=r+1, text=evidence))
            tables.append(dict(table, columnCount=3, cells=cells))
    projected = dict(doc, tables=tables)
    return (dict(result, analyzeResult=projected) if "analyzeResult" in result else projected), extras


def enrich(output, extras, lines):
    for row in output.get("assessments", []):
        matches = extras.get(row["assessment_name"], [])
        if len(matches) == 1 and matches[0]["values"]:
            row["details"] = matches[0]
    if "identity" in output and "assessments" in output:
        labels = {"final minimum": "finalMin", "exam minimum": "examMin",
                  "participation minimum": "participationMin", "minimum completion": "minimumCompletionPercent"}
        rules = defaultdict(list)
        for line in lines:
            match = re.fullmatch(r"([a-z ]+):\s*(\d+(?:\.\d+)?)%", line["text"].lower())
            if match and match[1] in labels and 0 <= float(match[2]) <= 100:
                rules[labels[match[1]]].append(dict(value=float(match[2]), **line))
        if rules:
            output["passSuggestions"] = {k: v[0] for k, v in rules.items() if len(v) == 1}
    return output
