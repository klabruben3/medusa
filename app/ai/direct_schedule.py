"""Read explicit course schedules without sending document content to a provider."""
import re
from datetime import date

from ..types.schema import AssessmentComponent, ExtractionResult, Module
from .generate_module import AssessmentDraft
from .labelled_guide import labelled_guide, table_rows

MONTHS = "jan feb mar apr may jun jul aug sep oct nov dec".split()
DAY = r"(\d{1,2})\s+([A-Za-z]{3,9})"
WINDOW = re.compile(r"\b(\d{1,2})(?:\s+([A-Za-z]{3,9}))?\s*[-–—]\s*(?:[A-Za-z]+day\s+)?" + DAY + r"\b")
NOTICE = "Read directly from the schedule without an external model. Check dates and omissions. Ranges are windows, not deadlines."


def iso(year, d, m):
    return date(year, MONTHS.index(m[:3].lower()) + 1, int(d)).isoformat()


def interval(year, text):
    match = WINDOW.search(text)
    if not match:
        return None
    d, m, last, month = match.groups()
    start, end = iso(year, d, m or month), iso(year, last, month)
    if start > end:
        raise ValueError("reversed window")
    return dict(dateAvailable=start, dateEnd=end)


def schedule_rows(rows, year):
    items = []
    numbers = {"CT": 0, "WA": 0}
    def add(name, kind, units, when):
        if not when or any(a.name == name for a in items):
            raise ValueError("missing date or duplicate")
        items.append(AssessmentComponent(id=f"proposal-{len(items)}", name=name, type=kind,
                     weight=-1, maxScore=-1, studyUnits=units.strip() or None, **when))

    for row in rows:
        line = " ".join(row).strip()
        # Bilingual schedules often put the assessment in a merged cell.
        slot = re.fullmatch(r"(\d{1,2})/(\d{1,2})\s*[-–—]\s*(\d{1,2})/(\d{1,2})", row[0] if row else "")
        if slot:
            d1,m1,d2,m2 = map(int, slot.groups())
            start, end = date(year,m1,d1), date(year,m2,d2)
            if end < start:
                raise ValueError("reversed window")
            for cell in row[1:]:
                test = re.search(r"\bClass Test (\d+):\s*([\d., &–-]+)$", cell, re.I)
                if test:
                    add("Class Test " + test[1], "class-test", test[2],
                        dict(dateAvailable=start.isoformat(), dateEnd=end.isoformat()))
            continue
        if re.search(r"\bSemester Test on work of Study Guide Units\b", line, re.I):
            add("Semester test", "semester-test", re.split(r"Guide Units\s*", line, flags=re.I)[-1], interval(year, line))
            continue
        if len(row) >= 5 and row[0].isdigit():
            when = interval(year, row[1])
            for key, num, units in re.findall(r"\b(CT|WA)\s*(\d*)\s*\(([^)]+)\)", row[4]):
                numbers[key] += 1
                label, kind = ("Class test", "class-test") if key == "CT" else ("Assignment", "assignment")
                add(label + " " + (num or str(numbers[key])), kind, units, when)
            if row[4].strip() == "LT" and len(row) > 5 and row[5].startswith("Study units "):
                add("Longer assessment", "class-test", row[5][12:], when)
        for cell in row:
            m = re.match(r"^(Test|Quiz)\s+(\d+)(?::\s*|\s*\()SUs?\s+(.+)", cell, re.I)
            if not m:
                continue
            kind, num, tail = m.groups()
            exact = re.search(r"\([A-Za-z]+day,\s*" + DAY + r"\)", tail)
            if exact:
                when = dict(date=iso(year, *exact.groups()))
                units = tail[:exact.start()]
            elif "assessment week" in tail.lower():
                when = interval(year, tail)
                units = tail.split(") will")[0]
            else:
                continue
            add(kind.title() + " " + num, "online-test" if kind.lower() == "quiz" else "class-test", units, when)
    return items


def module_plan(text, rows, year, code):
    title = re.search(r"\b" + re.escape(code) + r"\s*[-–—]\s*([^:\n]{3,100}):\s*Information Document", text, re.I)
    plan = re.search(r"Participation Mark 100%\s*=\s*([^\n]+)", text, re.I)
    split = re.search(r"Final Module Mark\s*=\s*\(PM x (\d+)%\)\s*\+\s*\(Exam x (\d+)%\)", text, re.I)
    if not (title and plan and split):
        return None
    terms = re.findall(r"\(([A-Za-z ]{2,50}) (\d+)%\)", plan[1])
    if not terms or sum(int(p) for _, p in terms) != 100 or sum(map(int, split.groups())) != 100:
        return None
    weeks, exams, activities = [], [], []
    for row in rows:
        if len(row) < 4:
            continue
        when = interval(year, row[1])
        if not when:
            if activities and not any(row[:3]) and re.fullmatch(r"\(\d+%\)", " ".join(row[3:]).strip()):
                label, dates = activities[-1]
                activities[-1] = (label + " " + " ".join(row[3:]).strip(), dates)
            continue
        if re.fullmatch(r"Week \d+", row[0]):
            weeks.append(when)
        label = " ".join(row[3:]).strip()
        if re.fullmatch(r"Exam \d+", label):
            exams.append(dict(label=label, start=when["dateAvailable"], end=when["dateEnd"]))
        elif label:
            activities.append((label, when))
    if len(weeks)<2 or not exams or weeks[0]["dateAvailable"] >= weeks[-1]["dateEnd"]:
        return None
    def threshold(pattern):
        found = re.search(pattern, text, re.I)
        return int(found[1]) if found else None
    minimum = threshold(r"participation mark (?:of at least |of not less than |must be at least )(\d+)%")
    requirements = dict(finalMin=threshold(r"final mark should be at least (\d+)%"),
                        examMin=threshold(r"examination.s subminimum is (\d+)%"), participationMin=minimum)
    if any(n is not None and n > 100 for n in requirements.values()):
        return None
    assessments, components = [], []
    # A pooled total may be itemized in a later timetable. Split only when the
    # independent source weights agree with both named groups.
    weights = {label.lower(): int(n) for label, n in terms}
    details = {}
    tests = []
    for activity, window in activities:
        match = re.fullmatch(r"(Big )?Test: (Weeks? [\d\s–—-]+?)\s*\((\d+)%\)", activity, re.I)
        if match:
            tests.append((match[1], match[2], int(match[3]), window))
    semester = [t for t in tests if not t[0] and t[2] == weights.get("semester test")]
    if len(semester) == 1:
        details["semester test"] = semester[0]
        others = [t for t in tests if t != semester[0]]
        if any(t[0] for t in others) and sum(t[2] for t in others) == weights.get("big tests"):
            terms = [(k, v) for k, v in terms if k.lower() != "big tests"]
            for index, test in enumerate(others, 1):
                label = f"Big test {index}"
                details[label.lower()] = test
                terms.append((label, str(test[2])))
    for label, percent in terms:
        if label.lower() not in details and not re.fullmatch("Tutorial Tests|Semester Test|Big Tests", label, re.I):
            return None
        semester = label.lower() == "semester test"
        slug = code.lower() + "-" + label.lower().replace(" ", "-")
        if any(a.id == slug for a in assessments):
            return None
        detail = details.get(label.lower())
        window = dict(detail[3], studyUnits=detail[1]) if detail else {}
        assessments.append(AssessmentComponent(id=slug, name=label, weight=int(percent), maxScore=100,
                           type="semester-test" if semester else "class-test", **window))
        components.append(dict(componentId=slug, weight=int(percent)))
    notes = [NOTICE, "Percentage entry for category totals. Verify teaching dates, individual tests and lecturer details."]
    if minimum is None:
        notes.append("No participation minimum was found. Check admission requirements before saving. Zero means unconfigured.")
    module = Module(code=code, moduleId=code.lower(), name=title[1].strip(), addedYear=year,
                    semesterStart=weeks[0]["dateAvailable"], semesterEnd=weeks[-1]["dateEnd"],
                    assessments=assessments, hasExam=True, examOpportunities=exams,

                    participationFormula=dict(components=components, minimumToPass=minimum or 0),
                    finalMarkFormula=dict(participationWeight=int(split[1]), examWeight=int(split[2])),
                    passRequirements=requirements, dataNote=" ".join(notes[1:]))
    return ExtractionResult(module=module, warnings=notes)


def guide_draft(guide):
    thresholds = guide["thresholds"]
    weights = guide["weights"]
    pages = ", ".join(map(str, guide["evidence"]))
    note = (f"Cover p. 1. Grading rules on PDF pages {pages} of {guide['pages']}. "
            "Only module identity and grading rules were extracted from searchable text. "
            "Check additional exam conditions. Enter semester dates and add the assessment schedule separately.")
    warnings = [note]
    if guide["unreadable"]:
        warnings.append(f"{guide['unreadable']} pages had little or no searchable text. Check images separately.")
    if not weights:
        warnings.append("Confirm the exam and participation split before calculating grades.")
    module = Module(code=guide["code"], moduleId=guide["code"].lower(), name=guide["name"],
                    addedYear=guide["year"], semesterStart="", semesterEnd="", hasExam=True,
                    participationFormula=dict(components=[], minimumToPass=thresholds["participationMin"]),
                    passRequirements=thresholds, dataNote=note,
                    finalMarkFormula=dict(participationWeight=weights[0], examWeight=weights[1]) if weights else None)
    return ExtractionResult(module=module, warnings=warnings)


def direct_schedule(sources, assessment_only):
    if len(sources) != 1:
        return None
    blocks = sources[0].get("blocks", [])
    try:
        course = course_document(sources[0].get("text", ""), assessment_only)
        if course:
            return course
        rows = [[" ".join(c.split()) for c in row] for block in blocks
                if block.get("type") == "table" for row in table_rows(block)]
        if not rows or len(rows) > 400:
            return None
        text = "\n".join(b["content"] for b in blocks if b.get("type") != "table")
        labelled = labelled_guide(text, rows, assessment_only)
        if labelled:
            return labelled
        combined = text + "\n" + "\n".join(" ".join(row) for row in rows)
        years = set(re.findall(r"\b20\d{2}\b", combined))
        codes = set(re.findall(r"\b[A-Z]{3,6}\d{3}\b", re.sub(r"(?im)^Prerequisites?:[^\n]*", "", combined)))
        if len(years) != 1 or len(codes) != 1:
            return None
        code, year = codes.pop(), int(years.pop())
        if not assessment_only:
            return module_plan(text, rows, year, code)
        if not re.search(r"planning schedule|time schedule|work schedule", combined, re.I):
            return None
        items = schedule_rows(rows, year)
        if items:
            return AssessmentDraft(code=code, assessments=items, conflicts=[], warnings=[
                NOTICE, "Confirm missing marks and weights. Only recognized scheduled activities are listed."])
    except (KeyError, TypeError, ValueError, AttributeError):
        return None
    return None

def course_document(text, assessment_only):
    """Recognize edition covers, dated papers and month/unit plan rows."""
    clean = " ".join(text.split())
    identity = clean
    if not assessment_only:
        # Only exclude an explicitly bounded list. Other module mentions
        # still make a single-module draft ambiguous.
        identity = re.sub(
            r"\bPrerequisites?:? [A-Z]{4} ?\d{3}(?:, [A-Z]{4} ?\d{3})* (?=Additional resources\b)",
            "", clean)
        # Native table rows are serialized as JSON, with empty merged cells.
        identity = re.sub(
            r'\[(?:"", )*"Prerequisites?:?", (?:"", )*"[A-Z]{4} ?\d{3}(?:, [A-Z]{4} ?\d{3})*"(?:, "")*\]',
            "", identity)
    codes = {a + b for a, b in re.findall(r"\b([A-Z]{4})\s?(\d{3})\b", identity)}
    if len(codes) != 1:
        return None
    code = codes.pop()
    if not assessment_only:
        cover = re.search(r"\b[A-Z]{4}\s?\d{3}\s+[A-Z]{3}\s+([A-Z][A-Z &,-]{4,110}?)\s+(?:Faculty of|Fakulteit)\b", clean[:600])
        if not cover:
            cover = re.match(
                r"[A-Z]{4} ?\d{3} ([A-Z][A-Z &,-]{4,110}?) "
                r"[A-Z][a-z]+(?: [A-Za-z]+){0,8} Sciences Study guide compiled by:", clean[:600])
        edition = set(re.findall(r"\b(20\d\d)(?: edition|-uitgawe)\b", clean, re.I))
        def minimum(pattern):
            values = set(re.findall(pattern, clean, re.I))
            return int(values.pop()) if len(values) == 1 else None
        final = minimum(r"(?:final module mark of at least|finale modulepunt van ten minste) (\d{1,2})%")
        pm = minimum(r"(?:Participation mark(?:: | \()A minimum of|Deelnamepunt: minimum van) (\d{1,2})% (?:to obtain admission|om toelating)")
        exam = minimum(r"(?:(?:Examination sub-minimum|Eksamen-subminimum):|Examination mark \(Sub minimum of) (\d{1,2})%")
        if not cover or len(edition) != 1 or None in (pm, exam, final):
            return None
        note = "Check the edition year and enter teaching dates from the plan. Confirm assessment weights and the final mark split before calculating grades."
        weights = None
        if re.search(r"Each of the following marks will be 50% of the final mark: "
                     r"• Participation mark \([^)]{1,120}\) • Examination mark \(Sub minimum of \d{1,2}%\)", clean, re.I):
            weights = dict(participationWeight=50, examWeight=50)
        module = Module(code=code, moduleId=code.lower(), finalMarkFormula=weights, name=cover[1].title(),
                        addedYear=int(edition.pop()), semesterStart="", semesterEnd="",
                        hasExam=True, participationFormula=dict(components=[], minimumToPass=pm),
                        passRequirements=dict(participationMin=pm, examMin=exam, finalMin=final),
                        dataNote=note)
        return ExtractionResult(module=module, warnings=[NOTICE, note])

    items = []
    evidence = []
    papers = set(re.findall(r"\b(SEMESTER TEST)\s*[-–]\s*Session (\d+) (20\d\d/\d\d/\d\d)", clean, re.I))
    if len(papers) == 1:
        _, session, day = papers.pop()
        section = re.search(r"\bSection (\d+) \(([A-Za-z ]{1,40})\)", clean[:300])
        if not section:
            return None
        items.append(AssessmentComponent(id="proposal-0", type="semester-test",
            name=f"Semester test (session {session}, section {section[1]})",
            date=date.fromisoformat(day.replace("/", "-")).isoformat(),
            studyUnits=section[2], weight=-1, maxScore=-1))
    elif not papers:
        # Month-only entries are not exact dates. Preserve their labels for review.
        for line in text.splitlines():
            if (len(line) < 90 and re.search(r"\btest", line, re.I)
                    and re.search(r"\b(?:SU|5U)", line, re.I)):
                evidence.append("Check the source row — " + " ".join(line.split()))
        # Restrict look-alike corrections to the numeric part of a study unit.
        def unit_number(value):
            return value.upper().translate(str.maketrans("ILOSBG", "110586"))
        for month, first, last, number in re.findall(
                r"\b(January|February|March|April|May|June|July|August|September|October|November|December)"
                r"[\s|]+[S5$]U\s*([\dILOSBG?]{1,2})\s*[-–—−]\s*[S5$]U\s*([\dILOSBG?]{1,2})[\s|]+TEST\s*(\d{1,2})\b", clean, re.I):
            first, last = unit_number(first), unit_number(last)
            name = f"Test {number}"
            if any(a.name.startswith(name + " (") for a in items):
                return None
            units = None
            if first.isdigit() and last.isdigit() and 0 < int(first) <= int(last):
                units = f"SU{first}–SU{last}"
            else:
                evidence.insert(0, f"{name} has unclear study units. Check the original before entering them.")
            items.append(AssessmentComponent(id=f"proposal-{len(items)}", type="class-test",
                name=f"{name} ({month.title()})", studyUnits=units, weight=-1, maxScore=-1))
    if items:
        return AssessmentDraft(code=code, assessments=items, conflicts=[], warnings=[
            NOTICE, "Verify the academic year, assessment section, maximum marks and weights. Month labels do not set deadlines.", *evidence[:12]])
    return None
