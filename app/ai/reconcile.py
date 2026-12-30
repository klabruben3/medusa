"""Local evidence reconciliation. Never save, substitute a filename, or guess a year."""
import re
from datetime import date
from .fragments import (fragment, tutorial_header, ReviewedBrief, RowEvidence, heading_year, present,
                        evidence_note, incomplete_module, first_text, PRACTICE)
from .marking import verified_maximum, normalize_sitting, cover_evidence, describe, TableConflict
from .course_rules import course, link_groups
from .direct_schedule import direct_schedule, guide_draft, iso
from .generate_module import AssessmentDraft
from ..types.schema import AssessmentComponent, ExtractionResult, Module
from ..utils.documents import DocumentError

CODE = r"\b([A-Z]{4})\s?(\d{3})\b"
DATE = r"(?<!\d)(?:(20\d\d)[/-](\d\d)[/-](\d\d)|(\d{1,2})[./-](\d{1,2})[./-](20\d\d)|(\d{1,2}) +([A-Za-z]{3,9}) +(20\d\d))\b"


def reject(reason):
    raise DocumentError(reason, 422, "document_conflict")


def unique(values, field):
    options = {v for v in values if v not in (None, "", -1)}
    if len(options) > 1:
        reject(f"Conflicting {field}. Check the source documents or upload one version at a time.")
    return next(iter(options), None)


def full_date(m):
    y, mo, d, d2, mo2, y2, d3, mo3, y3 = m.groups()
    if y3:
        return iso(int(y3), d3, {"okt":"oct","mei":"may","mrt":"mar","des":"dec"}.get(mo3[:3].lower(),mo3))
    return date(int(y or y2), int(mo or mo2), int(d or d2)).isoformat()


def scanned_header(text):
    """Restore a bilingual label pair and a complete vertical column, never isolated numbers."""
    warnings = []
    pair = re.compile(r"(?im)^(test|toets) +(\d{1,2})[ /]*\r?\n(test|toets) +(\d{1,2})[ /]*$")
    def label(match):
        left, a, right, b = match.groups()
        if left.lower() == right.lower() or a == b:
            return match[0]
        if a != b+"1":
            reject("The two test numbers disagree. Check the original paper.")
        warnings.append(f"OCR read {left} {a} and {right} {b}. Verify the proposed test number {b} against the scan.")
        return f"{left} {b}\n{right} {b}"
    text = pair.sub(label, text)
    column = re.search(
        r"(?is)\b(?:tydsduur|duration)[:/].{0,24}\b(?:max|maks)[:/].{0,32}\b(?:date|datum)[:/]"
        r".{0,30}\b(?:time|tyd):\s*\n(\d{1,3}) +(minutes?|hours?)/?\s*\n"
        r"(?:(\d{1,3}) +(minute|uur)\s*\n)?([1-9]\d{0,3})\s*\n"
        r"(\d\d/\d\d/20\d\d)\s*\n((?:[01]\d|2[0-3]):[0-5]\d)\b", text[:1500])
    if column:
        n,unit,n2,unit2,maximum,day,clock=column.groups()
        if n2 and (n != n2 or (unit.lower().startswith("hour") != (unit2.lower()=="uur"))):
            reject("The two durations disagree.")
        text = text[:column.start()] + f"Duration: {n} {unit} Max: {maximum} Date: {day} Time: {clock} " + text[column.end():]
        warnings.append("Confirm marks, duration and time read from the scanned column.")
    return text, warnings


def paper(text, scanned=False, allow_partial=False):
    text, review = scanned_header(text) if scanned else (text, [])
    header = normalize_sitting(" ".join(text.split()))
    header = re.sub(r"\s*/\s*(?=(?:max|maks|time|tyd|duration|tydsduur|marks)\b)", " ", header, flags=re.I)
    # Split bilingual table headers can place the value above the translated label.
    header = re.sub(r"\b(max|maks|duration|tydsduur|time|tyd)\s*/\s*(?=\d)", r"\1: ", header, flags=re.I)
    header = re.sub(r"\bTotal:\s*(\d+)\s+marks\b",r"Total marks: \1",header,flags=re.I)
    if re.search(r"\b(memo(?:randum)?|solutions?|practice|mock)\b", header[:550], re.I):
        return None
    code = unique([a+b for a,b in re.findall(CODE, header)], "paper module codes")
    tests = re.findall(r"\b((?:class |semester |tutorial )?test|quiz|assignment)\s*(\d{1,2})\b", header[:950], re.I)
    name = unique([kind.title()+" "+n for kind,n in tests], "paper names")
    if not name and re.search(r"\b(?:examination|exam)\b", header[:2100], re.I):
        opp = re.search(r"\b(1st|2nd|first|second) (?:exam(?:ination)? )?(?:opportunity|opp)\b",header,re.I)
        sittings = {1 if v.lower() in ("1st","first") else 2 for v in re.findall(
            r"\b(1st|2nd|first|second) (?:exam(?:ination)? )?(?:opportunity|opp)\b",header,re.I)}
        if len(sittings)>1:
            reject("Conflicting exam opportunities. Check the heading and footer.")
        if opp:
            name = "Exam " + ("1" if opp[1].lower() in ("1st","first") else "2")
    if not name and re.search(r"(?i)type of assessment/\s*class test\b",header[:600]):
        name="Class Test"
    if not code or not name:
        return None
    when = unique([full_date(m) for m in re.finditer(DATE, header[:1350])], "paper dates")
    if not when and not allow_partial:
        return None
    marks = unique([int(v) for v in re.findall(r"\b(?:max(?:imum)?(?: marks)?|maks|marks|total marks)\s*[:.]\s*([1-9]\d{0,3})\b",header[:1200],re.I)], "maximum marks")
    try:
        marks = verified_maximum(text, marks)
    except TableConflict:
        marks = None
        review.append("The marking table disagrees with its total. Verify the maximum manually.")
    periods = set()
    for length, unit in re.findall(r"\b(?:duration|tydsduur|duur)\s*:\s*(\d{1,3})\s*(hours?|uur|h|minutes?|min|mins)\b",header[:1250],re.I):
        minutes = int(length) * (60 if unit.lower() in ("hour","hours","uur","h") else 1)
        if 0 < minutes <= 1440:
            periods.add(minutes)
    duration = unique(periods, "durations")
    clock = unique([f"{int(h):02}:{minute}" for h,minute in re.findall(
        r"\b(?:time|tyd)\s*:\s*([01]?\d|2[0-3])[:h]([0-5]\d)",header[:1300],re.I)],"start times")
    kind = {"Exam":"exam","Assignment":"assignment","Quiz":"online-test","Semester":"semester-test"}.get(name.split()[0],"class-test")
    return AssessmentDraft(code=code, conflicts=[], warnings=review+["Confirm the date and intended sitting." if when else "No confirmed date. Check the intended sitting."],
        assessments=[AssessmentComponent(id="proposal-0",name=name,type=kind,date=when,time=clock,
                                         duration=f"{duration} min" if duration else None,weight=-1,maxScore=marks or -1)])


def schedule(source):
    pages = source.get("pages", [])
    if not pages:
        return None
    head = pages[0][1][:260]
    match = re.search(CODE, head)
    year = unique(re.findall(r"\b20\d\d\b",head), "schedule years")
    if match and (match.start()>90 or re.search(r"(?i)prerequisit",head[:match.start()])):
        return None
    if not match or not year:
        return None
    code = match[1]+match[2]
    year = int(year)
    # Parallel cohort timetables may share dates but use different lecture slots.
    if len(pages) > 1 and all(re.match(
            r"^([A-Z]{4})\s?(\d{3})\s+(20\d\d)\s+\([A-Z]+_\d+", t.strip()) for _,t in pages):
        groups = [schedule({"pages": [page]}) for page in pages]
        if any(not group or group.code != code for group in groups):
            reject("Check the module and class groups on the timetable.")
        common = []
        for row in groups[0].assessments:
            matches = [[a for a in group.assessments if a.name == row.name] for group in groups]
            if any(len(m) != 1 for m in matches):
                continue
            if len({(m[0].date, m[0].studyUnits, m[0].type) for m in matches}) != 1:
                continue
            if len({m[0].time for m in matches}) > 1:
                row.time = None
            common.append(row)
        if not common:
            reject("No matching class test dates across groups. Choose your class timetable.")
        return AssessmentDraft(code=code, assessments=common, conflicts=[], warnings=[
            "Only tests matching across class groups are included. Check group-specific times and any other activities separately."])
    items, evidence = [], []
    def add(name, kind, when, number, units=None, clock=None, weight=-1, start=None):
        if start and when < start:
            reject("Availability starts after the deadline.")
        items.append(AssessmentComponent(id=f"proposal-{len(items)}",name=name,type=kind,date=when,
                     dateAvailable=start,studyUnits=units,time=clock,maxScore=-1,weight=weight))
        evidence.append(f"{name} p. {number}")
    for number, text in pages:
        if re.search(r"(?i)assessment.{0,18}plan",head):
            for m in re.finditer(r"(?is)\bAssessment\s+(\d{1,2})\s*:(.*?)(?=\bAssessment\s+\d{1,2}\s*:|\Z)",text):
                tail=m[2]
                day=r"\s*:?\s*(\d{1,2}) +([A-Za-z]{3,9})(?: +(20\d\d))?(?:\s*@\s*([0-2]?\d):([0-5]\d))?"
                end=re.search("deadline"+day,tail,re.I)
                if not end:
                    continue
                start=re.search("available"+day,tail,re.I)
                if any(v and v[3] and int(v[3])!=year for v in (start,end)):
                    reject("Deadline year does not match the plan.")
                weight=unique([int(n) for n in re.findall(r"\[(\d{1,2}|100)%\]",tail)],"assessment weights")
                clock=f"{int(end[4]):02}:{end[5]}" if end[4] and int(end[4])<24 else None
                add("Assessment "+m[1],"assignment",iso(year,end[1],end[2]),number,
                    clock=clock,weight=weight if weight is not None else -1,
                    start=iso(year,start[1],start[2]) if start else None)
        previous = None
        for line in text.splitlines():
            if len(re.findall(r"\d{1,2}-(?:[A-Za-z]{3}|[Ss]ept)\b",line)) > 1:
                previous = None
                continue
            day=re.search(r"(?<!\d)(\d{1,2})-([A-Za-z]{3}|[Ss]ept)\b",line)
            clock=re.match(r"^([01]?\d|2[0-3]):([0-5]\d)[-–]",line.strip())
            current = iso(year,day[1],day[2]) if day else previous if clock else None
            previous = current if day else None
            test=re.search(r"\b(?:class )?test +(\d+)\b",line,re.I)
            if current and test and not re.search(r"(?i)WIK/MIC",line):
                units=re.search(r"(?:LE[_/]SU|SUs?|:)\s*([\d., &–-]+)",line[test.end():])
                add("Class Test "+test[1],"class-test",current,number,
                    units[1].strip() if units else None,
                    f"{int(clock[1]):02}:{clock[2]}" if clock else None)
    if items:
        return AssessmentDraft(code=code,assessments=items,conflicts=[],
                warnings=["Check dates, missing marks, and units. " + ", ".join(evidence[:25])])
    return None



def weighted_plan(source):
    """Only accept a complete, directly weighted assessment formula with explicit pass rules."""
    text = " ".join(" ".join(t for _, t in source.get("pages", [])).split())
    parts = re.split(r"module mark calculation\s*:", text, flags=re.I)
    if len(parts) != 2:
        return None
    body, formula = parts
    limits = re.search(
        r"minimum of (\d{1,3})% of all (?:the )?assessments and achieve a final module mark "
        r"of at least (\d{1,3})% to pass ([A-Z]{4})\s?(\d{3})\b", formula, re.I)
    term = re.search(r"\bsemester,? (\d{1,2}) ([A-Za-z]+)(?: (20\d\d))? [-–] (\d{1,2}) ([A-Za-z]+) (20\d\d)", body, re.I)
    if not limits or not term:
        return None
    code = limits[3].upper() + limits[4]
    unique([code] + [a+b for a,b in re.findall(CODE, body[:160])], "plan codes")
    year = int(unique([term[3], term[6]] + re.findall(r"\b20\d\d\b",body[:180]), "plan years"))
    start, end = iso(year,term[1],term[2]), iso(year,term[4],term[5])
    rule = formula[:limits.start()]
    weights = re.findall(r"Assessment (\d+) \((\d{1,3})%[ -]*\)", rule, re.I)
    if not weights or sum(int(w) for _, w in weights) != 100 or re.search(r"\bexam\w*", rule, re.I):
        return None
    rows = re.split(r"\bAssessment (\d+)\s*:", body, flags=re.I)
    if rows[1::2] != [n for n,_ in weights] or len(set(rows[1::2])) != len(weights):
        reject("Assessment headings and formula disagree.")
    items = []
    for (number, weight), row in zip(weights, rows[2::2]):
        unique([int(weight)] + [int(w) for w in re.findall(r"\[\s*(\d+)\s*%\s*\]", row)], "weights")
        def field(label):
            dates = []
            for d, m, y in re.findall(label + r"\s*:\s*(\d{1,2}) ([A-Za-z]{3,9})(?: (20\d\d))?", row, re.I):
                if y and int(y) != year:
                    reject("The assessment and semester years differ.")
                dates.append(iso(year,d,m))
            return unique(dates, label)
        available, due = field("available"), field("deadline")
        if available and due and available > due:
            reject("Availability starts after the deadline.")
        # Scope explicit maxima to this numbered row. Percentages are weights.
        labels = re.findall(r"\b(?:max(?:imum)?\s+(?:marks?|score)|total marks?)\s*[:=]\s*(\d+(?:[.,]\d+)?)(?![\d.,]\d)(?!\s*[%/])\b", row, re.I)
        maxima = {float(v.replace(",", ".")) for v in labels}
        maximum = next(iter(maxima)) if len(maxima) == 1 else -1
        if not 0 < maximum <= 9999:
            maximum = -1
        items.append(AssessmentComponent(id="plan-"+number, name="Assessment "+number,
            type="assignment", date=due, dateAvailable=available, weight=int(weight), maxScore=maximum))
    completion, final = int(limits[1]), int(limits[2])
    if max(completion,final) > 100:
        reject("Invalid pass requirements.")
    module = Module(moduleId=code.lower(), code=code, name=code, addedYear=year,
        semesterStart=start, semesterEnd=end, hasExam=False, assessments=items,
        passRequirements=dict(finalMin=final, minimumCompletionPercent=completion),
        participationFormula=dict(minimumToPass=final,components=[
            dict(componentId=a.id,weight=a.weight) for a in items]))
    return ExtractionResult(module=module, warnings=[
        "The module code is a title placeholder. Confirm the title, assessment types, dates, and marks. "
        "The supplied 100% assessment formula lists no separate exam."])


def supplemental(source):
    """Only attach labelled values to a separately identified module."""
    pages = source.get("pages", [])
    if not pages:
        return None
    header = pages[0][1][:180]
    ident = re.search(CODE,header)
    year = unique(re.findall(r"\b20\d\d\b",header), "information sheet years")
    if not ident or not year or not re.search(r"general information|module information|module details|semester dates",header,re.I):
        return None
    text = "\n".join(t for _,t in pages)
    additions = {}
    for key,label in (("semesterStart","semester start"),("semesterEnd","semester end"),
                      ("lecturer","lecturer"),("office","office"),("email","e-?mail")):
        found = re.findall(r"(?im)^\s*(?:"+label+r")\s*:\s*([^\n]{1,90})$",text)
        value = unique([v.strip() for v in found],label)
        if value:
            if key.startswith("semester"):
                parsed=re.fullmatch(DATE,value)
                if not parsed:
                    continue
                value=full_date(parsed)
                if not value.startswith(year):
                    reject("Semester and module years differ.")
            if key=="email" and not re.fullmatch(r"\S+@\S+\.\S+",value):
                continue
            additions[key]=value
    conditions = []
    for number, page in pages:
        for rule in re.findall(r"(?i)(?:students (?:are required to|must) complete|each test will be completed|a further prerequisite)[^.]{1,230}\.", " ".join(page.split())):
            conditions.append(f"p. {number} · {rule}")
    if additions or conditions:
        return ident[1]+ident[2], int(year), additions, conditions[:4]
    return None

def reconcile(sources, assessment_only):
    modules, rows, codes, years, notes = [], {}, [], [], []
    group_rules = {}
    rule_sources = []
    evidence = {}
    row_years = {}
    ignored = 0
    extra = []
    for index, source in enumerate(sources,1):
        prefix=f"Document {index}"
        opening = first_text(source).strip()
        title = opening.partition("\n")[0]
        facts = cover_evidence(source) if not source.get("guide") else {}
        scoped_plan = False
        # A filename can veto scheduling, never supply identity, dates or marks.
        named_reference = re.search(r"(?i)(?:^|[ _.-])(?:memo(?:randum)?|feedback|solutions?)(?=[ _.-]|$)",source.get("filename",""))
        if facts.get("reference") or (named_reference and not source.get("guide")):
            detail = describe(facts)
            note = "Answer or feedback material. No new assessment scheduled."
            if detail:
                note += " Review " + detail + " against the original."
            if len(sources)==1:
                raise DocumentError(note,422,"reference_only")
            notes.append(prefix+" · "+note)
            ignored += 1
            continue
        if (PRACTICE.search(title[:220]) or re.search(
                r"(?im)^\s*(?:memo(?:randum)?|solutions?|model answers?|antwoorde)\s*$",opening[:220])
                or re.search(r"(?i)\b(?:mock|practice test|oefentoets)\b",opening[:220])) and not source.get("guide"):
            if len(sources)==1:
                return None
            ignored += 1
            notes.append(prefix+" · Practice or answer material excluded.")
            continue
        if source.get("inkHeader",{}).get("unresolvedAssignment"):
            raise DocumentError("Handwritten class assignment. Confirm its number and date against the schedule.",422,"partial_scan")
        if source.get("inkHeader",{}).get("ambiguousTutorial"):
            if len(sources)>1:
                reject(prefix+" has a tutorial variant or inconsistent numbers. Check the original.")
            raise DocumentError("Check the tutorial number and version on the cover and footer. No assessment created.",422,"partial_scan")
        # Marked answer sheets and repeat sittings can have identical headers.
        # Without reliable paper metadata, keep only evidence for manual review.
        if source.get("scannedPaper") and re.search(
                r"(?i)\b(?:surname|student\s*(?:no|number)|voorletters)\b", opening[:440]
        ) and not re.search(r"(?i)\b(?:duration|tydsduur|type of assessment|exam|modulekode|deadline|due date)\b", opening[:1200]):
            detail = describe(facts)
            note = "Check this scanned answer form against the assessment schedule."
            if detail:
                note += " Verify " + detail + "."
            if len(sources)==1:
                raise DocumentError(note,422,"partial_scan")
            ignored += 1
            notes.append(prefix+" · "+note)
            continue
        try:
            result = guide_draft(source["guide"]) if "guide" in source else tutorial_header(source)
            if not result:
                result = weighted_plan(source)
                scoped_plan = result is not None
            if not result:
                result = course(source, schedule)
            if not result and not assessment_only:
                result = direct_schedule([source],False)
            if not result:
                result = direct_schedule([source],True)
            if not result and source.get("paper"):
                result = paper(source["paper"], scanned=source.get("scannedPaper",False))
            if not result:
                result = schedule(source)
            if not result:
                result = fragment(source, paper)
            if not result and len(sources)>1 and not assessment_only:
                details = supplemental(source)
                if details:
                    code, year, changes, conditions = details
                    codes.append(code)
                    years.append(year)
                    extra.append(changes)
                    notes.append(prefix + " · Review supplementary requirements and contact details.")
                    notes.extend(prefix + " · " + condition for condition in conditions)
                    continue
        except DocumentError:
            raise
        except (ValueError, TypeError, IndexError):
            reject(f"{prefix} has ambiguous dates or invalid fields. Check the original.")
        if not result:
            if len(sources)==1 and source.get("inkHeader") and describe(facts):
                raise DocumentError("Partial scan. Verify "+describe(facts)+
                    " and add a clear cover or schedule. No assessment created.",422,"partial_scan")
            if len(sources)==1:
                return None
            reject(f"{prefix} could not be matched. Upload it separately to avoid mixing courses.")
        if facts.get("conflict") and not scoped_plan:
            if len(sources)>1:
                reject(prefix+" has conflicting mark totals. Review it separately.")
            targets = result.module.assessments if isinstance(result, ExtractionResult) else result.assessments
            for target in targets:
                target.maxScore=-1
            notes.append(prefix+" · Conflicting totals. Confirm maximum marks manually.")
        notes.extend(f"{prefix} · {n}" for n in result.warnings)
        if isinstance(result,ExtractionResult):
            if result.gradingGroups:
                incoming={g.label:g for g in result.gradingGroups}
                if group_rules and incoming != group_rules:
                    reject("Participation categories disagree.")
                group_rules=incoming
                rule_sources.append(index)
            mod=result.module
            modules.append(mod)
            years.append(mod.addedYear)
            codes.append(mod.code)
            entries=mod.assessments
        else:
            entries=result.assessments
            codes.append(result.code)
        if len(sources)>1 and not codes[-1]:
            reject(f"{prefix} has no confirmed module code.")
        source_year=mod.addedYear if isinstance(result,ExtractionResult) else heading_year(source)
        if source_year:
            years.append(source_year)
        for entry in entries:
            for d in (entry.date,entry.dateAvailable,entry.dateEnd):
                if d:
                    years.append(int(d[:4]))
            key=re.sub(r"[^a-z0-9]","",entry.name.lower())
            row_year=unique([source_year]+[int(d[:4]) for d in (entry.date,entry.dateAvailable,entry.dateEnd) if d],"activity years")
            if len(sources)>1 and not row_year:
                reject(f"{prefix} has no confirmed year. Review it separately before combining editions.")
            row_years[key]=row_year
            refs=evidence.setdefault(key,{})
            for field in ["name"]+present(entry):
                if index not in refs.setdefault(field,[]):
                    refs[field].append(index)
            if key in rows:
                old=rows[key]
                if old.type!=entry.type:
                    reject("The same assessment has different types.")
                for field in ("date","dateEnd","dateAvailable","time","weight","maxScore","studyUnits","duration","location"):
                    value=unique([getattr(old,field),getattr(entry,field)],entry.name+" "+field)
                    if value is not None:
                        setattr(old,field,value)
                if (old.date and old.dateEnd and old.date>old.dateEnd or
                    old.dateAvailable and (old.date or old.dateEnd) and old.dateAvailable>(old.date or old.dateEnd)):
                    reject("The combined assessment dates are reversed.")
            else:
                rows[key]=entry.model_copy(deep=True)
    code=unique(codes,"module codes")
    unique(years,"academic years")
    entries=list(rows.values())
    if ignored==len(sources):
        return None
    for k,item in rows.items():
        if len(evidence[k]["name"])>1:
            notes.append(evidence_note(item,evidence[k]))
    if assessment_only:
        if not entries:
            reject("No scheduled assessments were found. Add the assessment timetable.")
        for i,item in enumerate(entries):
            item.id=f"proposal-{i}"
        if group_rules:
            # Use the same verified group maxima as the module editor. Keep
            # category weights separate and retain evidence for each mark.
            link_groups(modules[0].model_copy(update={"assessments":entries}), group_rules, notes)
            for k, entry in rows.items():
                rule = group_rules.get(entry.category)
                if rule and rule.maxScore and entry.maxScore == rule.maxScore:
                    evidence[k]["maxScore"] = sorted(set(evidence[k].get("maxScore", [])) | set(rule_sources))
        metadata={entry.id:RowEvidence(sources=evidence[k],year=row_years[k],
            needsDate=not any((entry.date,entry.dateAvailable,entry.dateEnd)),needsCode=not code)
            for k,entry in rows.items()}
        return ReviewedBrief(code=code or "",assessments=entries,conflicts=[],warnings=notes,evidence=metadata)
    if not modules:
        if entries:
            for i,entry in enumerate(entries):
                entry.id=f"proposal-{i}"
            return incomplete_module(code,years,entries,notes)
        return None
    base=modules[0]
    for other in modules[1:]:
        if base.name==base.code:
            base.name=other.name
        if other.name!=other.code and base.name.casefold()!=other.name.casefold():
            reject("The module titles differ.")
        for field in ("semesterStart","semesterEnd","lecturer","email","office","consultationHours","examDate","examDateEnd"):
            value=unique([getattr(base,field),getattr(other,field)],field)
            if value is not None:
                setattr(base,field,value)
        if base.passRequirements and other.passRequirements:
            for attr in type(base.passRequirements).model_fields:
                value=unique([getattr(mod.passRequirements,attr) for mod in (base,other)],attr)
                setattr(base.passRequirements,attr,value)
        elif other.passRequirements:
            base.passRequirements=other.passRequirements
        left,right=base.participationFormula,other.participationFormula
        minimum=unique([left.minimumToPass,right.minimumToPass],"admission thresholds")
        if minimum is not None:
            left.minimumToPass=minimum
        if left.components and right.components and left.components!=right.components:
            reject("Participation formula components disagree.")
        if not left.components:
            left.components=right.components
        for field in ("finalMarkFormula","hasExam"):
            a,b=getattr(base,field),getattr(other,field)
            if a is not None and b is not None and a!=b:
                reject("The supplied grading rules differ.")
            if a is None:
                setattr(base,field,b)
    # Keep existing component IDs intact when unrelated papers arrive first.
    order = {re.sub(r"[^a-z0-9]","",a.name.lower()):a.id for a in base.assessments}
    entries = [rows[k] for k in order] + [a for k,a in rows.items() if k not in order]
    for item,original in zip(entries,base.assessments):
        item.id=original.id
    if len({a.id for a in entries})!=len(entries):
        reserved={a.id for a in base.assessments}
        for i,item in enumerate(entries[len(base.assessments):]):
            item.id=f"schedule-{i}"
            if item.id in reserved:
                reject("Duplicate assessment identifiers.")
    for changes in extra:
        for field,value in changes.items():
            setattr(base,field,unique([getattr(base,field),value],field))
    if base.semesterStart and base.semesterEnd and base.semesterStart>=base.semesterEnd:
        reject("The semester dates are reversed.")
    base.assessments=entries
    link_groups(base,group_rules,notes)
    if any(a.maxScore<0 or a.weight<0 for a in entries):
        notes.append("Enter missing marks and weights before saving. No participation formula was inferred from dates.")
    return ExtractionResult(module=base,warnings=notes,gradingGroups=list(group_rules.values()) or None)
