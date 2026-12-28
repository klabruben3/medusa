"""Convert Azure Layout into evidence-backed proposals without generative completion."""
import re
from collections import defaultdict

from .azure_fields import enrich, project
from .document_proposals import calendar_value, clean, matching_rows, review


def parse(result):
    if result.get("status", "succeeded") != "succeeded":
        raise ValueError("Incomplete result")
    doc = result.get("analyzeResult", result)
    if doc["modelId"] != "prebuilt-layout":
        raise ValueError("Expected prebuilt-layout")
    lines, names, headings = [], {}, set()
    for i, page in enumerate(doc["pages"], 1):
        if page["pageNumber"] != i:
            raise ValueError("Invalid page sequence")
        text = [clean(line["content"]) for line in page["lines"]]
        if len(text) > 300 or sum(map(len, text)) > 60000:
            raise ValueError("Oversized page")
        # Pair only adjacent lines on this page, near the top and anchored to study metadata.
        for j, line in enumerate(text):
            if (j < 7 and j+2 < len(text) and re.fullmatch(r"[A-Z]{2,8} ?\d{2,5}", line)
                    and re.fullmatch(r"[A-Za-z][A-Za-z -]{2,80}", text[j+1])
                    and text[j+2].startswith("Study period begins ")):
                headings.add((line, text[j+1]))
            header = re.fullmatch(r"([A-Z]{2,8} ?\d{2,5})\s*\|\s*(.+)", line)
            if header:
                headings.add(header.groups())
            if line.startswith("Available from:") and j:
                names.setdefault(text[j-1], None)
                lines[-1]["text"] = "## " + text[j-1]
            if line.startswith("Final weighting:") and j and text[j-1].startswith("Submit by:"):
                lines[-1]["text"] += " " + line
            else:
                lines.append(dict(page=i, line=j+1, text=line))
    for table in doc.get("tables", []):
        if table["columnCount"] != 3:
            continue
        grid = defaultdict(dict)
        regions = table["boundingRegions"]
        if len(regions) != 1:
            continue
        page = regions[0]["pageNumber"]
        if not 1 <= page <= len(doc["pages"]):
            raise ValueError("Table page missing")
        if not 0 <= table["rowCount"] <= 101:
            raise ValueError("Invalid row count")
        for cell in table["cells"]:
            r, c = cell["rowIndex"], cell["columnIndex"]
            if not (0 <= r < table["rowCount"] and 0 <= c < 3):
                raise ValueError("Invalid cell")
            if c in grid[r] or cell.get("rowSpan", 1) != 1 or cell.get("columnSpan", 1) != 1:
                raise ValueError("Ambiguous cell")
            grid[r][c] = clean(cell["content"])
        header = [grid[0].get(i, "").lower() for i in range(3)]
        if header == ["task", "submission deadline", "final share"]:
            header = ["assessment", "due date", "weight"]
        if set(header) != {"assessment", "due date", "weight"}:
            continue
        # Ignore a flattened copy of the same table when structured cells exist.
        for item in lines:
            if item["page"] == page and item["text"] == "Assessment":
                item["text"] = "[table]"
        for r in range(table["rowCount"]):
            row = [grid[r].get(i, "") for i in range(3)]
            if r:
                names.setdefault(row[header.index("assessment")].removesuffix(" (continued)"), None)
            lines.append(dict(page=page, line=r+1, text="| " + " | ".join(row) + " |"))
    # Only select from observed values. The existing evidence matcher checks row
    # associations, conflicting values, corrections and split-page references.
    dates, weights = set(), set()
    for item in lines:
        for d in re.findall(r"\b(?:\d{4}-\d\d-\d\d|\d{1,2} [A-Za-z]+ \d{4})\b", item["text"]):
            if calendar_value(d):
                dates.add(calendar_value(d))
        weights.update(float(w) for w in re.findall(r"(\d+(?:\.\d+)?)%", item["text"]))
    values = {}
    if len(headings) == 1:
        values.update(zip(("module_code", "module_name"), headings.pop()))
    if len(names) > 50 or len(dates) > 100 or len(weights) > 100 or len(lines) > 800:
        raise ValueError("Proposal too complex")
    for name in names:
        if not name:
            continue
        def supported(d, w, key):
            return matching_rows(lines, name, d, w)[1][key] == "supported"
        values[name + ".assessment_name"] = name
        for field, candidates in (("due_date", [d for d in dates if supported(d, None, "due_date")]),
                                  ("weight_percent", [w for w in weights if supported(None, w, "weight_percent")])):
            if len(candidates) == 1:
                values[name + "." + field] = candidates[0]
    return len(doc["pages"]), values, lines



def layout(result):
    return parse(project(result)[0])[:2]


def proposal(target, source, expected, result):
    projected, extras = project(result)
    count, values, lines = parse(projected)
    if count != expected or not 1 <= count <= 2:
        raise ValueError("Incomplete analysis")
    rows = [dict(assessment_name=name, due_date=values.get(name+".due_date"),
                 weight_percent=values.get(name+".weight_percent"))
            for key, name in values.items() if key.endswith(".assessment_name")]
    doc = dict(module_code=values.get("module_code"), module_name=values.get("module_name"),
               assessments=rows)
    pages = [dict(index=i, markdown="\n".join(x["text"] for x in lines if x["page"] == i+1))
             for i in range(count)]
    output = review(target, source, dict(document_annotation=doc, pages=pages))
    return enrich(output, extras, lines)
