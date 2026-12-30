"""Local reading of assessment covers. A handwritten grade is never a maximum."""
import re

from ..utils.documents import DocumentError


class TableConflict(DocumentError):
    """A cover is usable, but its conflicting maximum must stay unresolved."""


def normalize_sitting(text):
    # Compact PDF footers often omit all space between the sitting and label.
    return re.sub(r"(?i)\bexam\s*(1st|2nd)\s*opp(?=\b|/)",r"Exam \1 opp",text)


def table_total(text):
    """Require a bilingual marking row, independent total and an exact sum."""
    flat = " ".join(text[:4500].split())
    row = r"((?:\d{1,3} ){2,35})"
    label = r"(?:Total\s*/\s*Totaal|Totaal\s*/\s*Total)"
    end = r"(?=Examiner\b|Punt\b|Mark\b|Moderator\b|$)"
    patterns = (
        # Rows with the total printed above the components.
        (r"\b(\d{1,3}) "+label+" "+row+end, 1, 2),
        (r"\b(\d{1,3}) Total/\s*"+row+r"Totaal "+end, 1, 2),
        # Conventional and interleaved bilingual labels with total at right.
        (label+" "+row+r"(\d{1,3}) "+end, 2, 1),
        (r"Totaal/\s*"+row+r"(\d{1,3}) Total "+end, 2, 1),
    )
    totals = set()
    matched = []
    for pattern, total, parts in patterns:
        for m in re.finditer(pattern,flat,re.I):
            # A leading-total row also looks like a shorter trailing-total row.
            if any(lo<=m.start() and m.end()<=hi for lo,hi in matched):
                continue
            matched.append(m.span())
            value = int(m[total])
            if not value or value != sum(map(int,m[parts].split())):
                raise TableConflict("The marking table does not add up. Check the maximum against the original.",422,"document_conflict")
            totals.add(value)
    if len(totals)>1:
        raise TableConflict("Marking tables have different totals. Review the papers separately.",422,"document_conflict")
    return next(iter(totals),None)


def verified_maximum(text, explicit=None):
    total = table_total(text)
    if total and explicit is not None and total != explicit:
        raise TableConflict("The printed maximum and marking table disagree.",422,"document_conflict")
    return total or explicit

def cover_evidence(source):
    """Reference-only fields, never a scheduled assessment or achieved grade."""
    from ..utils.ink_header import labels
    pages = source.get("pages") or []
    text = source.get("paper") or (pages[0][1] if pages else source.get("text",""))
    fields = dict(source.get("inkHeader",{})) if source.get("scannedPaper") else labels(text)
    fields.pop("ambiguousTutorial",None)
    fields.pop("unresolvedAssignment",None)
    if source.get("scannedPaper") and labels(text).get("reference"):
        fields["reference"] = True
    # Only explicit global maxima or arithmetically verified tables.
    explicit = set(map(int,re.findall(
        r"(?i)\b(?:max(?:imum)?(?: marks)?|maks(?:imum)?(?: punte)?|total marks|totale punte)\s*[:=]\s*([1-9]\d{0,2})(?![\d.,/%])",text[:950])))
    if not source.get("scannedPaper"):
        explicit.update(int(n) for n in re.findall(
            r"(?i)\b(?:max|maks)\s*/\s*([1-9]\d{0,2})(?![\d.,/%])",text[:1200]))
    else:
        explicit.clear()  # A single OCR reading is not enough.
    if "maximum" in fields:
        explicit.add(fields.pop("maximum"))
    try:
        if len(explicit)>1:
            raise TableConflict("Different maximum marks",422,"document_conflict")
        maximum = verified_maximum(text,next(iter(explicit),None))
        if maximum:
            fields["maximum"] = maximum
    except TableConflict:
        fields["conflict"]=True
    return fields


def describe(fields):
    labels={"code":"module", "number":"activity number", "maximum":"maximum"}
    return ", ".join(f"{label} {fields[k]}" for k,label in labels.items() if k in fields)
