"""Conservative course rules. Category weights never become per-event weights."""
import re
from datetime import date
from .direct_schedule import iso
from ..types.schema import AssessmentComponent, ExtractionResult, Module
from ..utils.documents import DocumentError

LABELS = {
    "Weekly tests": r"weekly (?:ct|tests?)\b|weeklikse (?:toetse|kt)",
    "Matlab": r"matlab",
    "Class assignments": r"klas\s*opdrag|class assignments|attendance",
    "Semester test": r"semester\s*test|semestertoets",
    "MIC test": r"wik toets|mic test",
    "Class tests": r"class tests|klastoetse",
}


def conflict():
    raise DocumentError("Conflicting course rules. Check the guide and assessment plan.", 422, "document_conflict")


def one(values):
    values = set(values)
    if len(values) > 1:
        conflict()
    return next(iter(values), None)


def groups(text):
    """Only use an anchored formula or an explicit best-of row, never nearby percentages."""
    rules = {}
    for anchor in re.finditer(r"\b(?:PM\s*=|participation mark\s*[:=]|deelnamepunt\s*[:=])\s*(?=\d)", text, re.I):
        parts = re.match(r"\d{1,3}\s*%\s*\([^()]{1,130}\)(?:\s*\+\s*\d{1,3}\s*%\s*\([^()]{1,130}\))*",
                         text[anchor.end():])
        if not parts:
            continue
        parsed = {}
        for weight, detail in re.findall(r"(\d+)\s*%\s*\(([^()]+)\)", parts[0]):
            label = one(k for k,v in LABELS.items() if re.search(v,detail,re.I))
            if not label or label in parsed:
                conflict()
            count = re.match(r"(\d+)\b",detail)
            parsed[label] = dict(weight=int(weight),count=int(count[1]) if count else None)
        if sum(a["weight"] for a in parsed.values()) != 100 or (rules and rules != parsed):
            conflict()
        rules = parsed
    best_rows = {}
    for n, label, best, w in re.findall(
            r"\b(\d{1,2}) (class\s*tests?|quizzes)\s*\(best (\d{1,2})(?: counts?)?\)\s*(\d+)\s*%", text,re.I):
        if not 0 < int(best) <= int(n):
            conflict()
        name = "Quizzes" if label.lower()=="quizzes" else "Class tests"
        rule = dict(weight=int(w),count=int(n),best=int(best))
        if best_rows.setdefault(name,rule) != rule:
            conflict()
    if best_rows:
        if sum(x['weight'] for x in best_rows.values()) != 100 or (rules and rules != best_rows):
            conflict()
        rules=best_rows
    return rules


def course(source, schedule):
    pages = source.get("pages", [])
    if not pages:
        return None
    text = " ".join(" ".join(t for _,t in pages).split())
    header = " ".join(pages[0][1].split())[:250]
    match = re.match(r"([A-Z]{4})\s?(\d{3})\b",header)
    if not match:
        return None
    code = match[1]+match[2]
    if not re.search(r"general information|algemene inligting|module information|moduleinligting",text[:405],re.I) and not (
            "Exam admission" in text and "Pass requirement" in text):
        return None
    linked_years=re.findall(rf"\b{code}[ _]+(?:Planning Schedule|Work Schedule|Study Guide)[ _]+(20\d\d)\b",text,re.I)
    year = one(linked_years+re.findall(r"\b20\d\d\b",header) + re.findall(
        rf"(?:Study Guide|Work Schedule|Studiegids)[ _]+{code}[ _]+(20\d\d)\b",text,re.I))
    rules = groups(text)
    if not rules or not year:
        return None
    year = int(year)
    limits = {}
    for key, pattern in {
        "participationMin":r"participation mark of at least",
        "examMin":r"(?:exam|examination) mark of at least",
        "finalMin":r"(?:final )?module mark of(?: at least)?"
    }.items():
        value = one(int(v) for v in re.findall(pattern+r"\s+(\d{1,2})\s*%",text,re.I))
        if value is not None:
            limits[key]=value
    for key,pattern in {
            "participationMin":r"exam admission participation mark (?:has to be|must be) ≥\s*(\d{1,2})%",
            "examMin":r"minimum of (\d{1,2})% \(sub[-\s\x02]{0,2}minimum\) in the exam"
    }.items():
        value=one(int(v) for v in re.findall(pattern,text,re.I))
        if value is not None:
            limits[key]=one([limits.get(key,value),value])
    split=None
    if re.search(r"finale? module mark",text,re.I) and any(
            re.search(r"participation mark \+ exam mark\s*\n(?:[^\n]{0,5}finale? module mark\s*=\s*\n)?\s*2\b",t,re.I) for _,t in pages):
        split=dict(participationWeight=50,examWeight=50)
    title = code
    lines = [l.strip() for l in pages[0][1].splitlines() if l.strip()]
    if (len(lines)>=3 and lines[0].replace(" ","")==code
            and all(re.fullmatch(r"[A-Z][A-Za-z &-]{6,95}",l) for l in lines[1:3])
            and not any(re.search(r"(?i)lecturer|general information|module information|contact",l) for l in lines[1:3])):
        title=lines[2]
    tests = schedule(source)
    entries = tests.assessments if tests else []
    for num, page in pages:
        # Read only a labelled release/submit table, within the same page.
        head = re.search(r"Matlab (Tutorial|quiz)\b.{0,90}Release.{0,65}Submit.{0,75}Study units",page,re.I|re.S)
        if not head:
            continue
        def day(value):
            if "/" in value:
                d,m=value.split("/")
                return date(year,int(m),int(d)).isoformat()
            d,m=value.split("-")
            return iso(year,d,m)
        token=r"(\d{1,2}(?:-\w{3,4}|/\d{2}))"
        for row in page[head.end():].splitlines()[:12]:
            cell=re.fullmatch(r"\s*(Onramp|\d{1,2})\s+"+token+r"\s+"+token+r"(?:\s+([\d .,&–-]+))?\s*",row)
            if not cell:
                continue
            start,end=day(cell[2]),day(cell[3])
            if start>end:
                conflict()
            name="Matlab "+("Onramp" if cell[1]=="Onramp" else head[1].title()+" "+cell[1])
            entries.append(AssessmentComponent(id=f"lab-{len(entries)}",name=name,type="online-test",
                dateAvailable=start,date=end,studyUnits=cell[4],weight=-1,maxScore=-1,category="Matlab"))
    for group, pattern in {
        "Semester test":r"\b1 (?:ST|test) with a mark out of (\d+)",
        "Weekly tests":r"\b(?:[2-9]|1\d) tests (?:with a )?mark out of (\d+)",
        "Class assignments":r"\b\d+ assignments with a mark out of (\d+)",
        "Matlab":r"\b\d+ (?:Matlab )?quizzes with a mark out of (\d+)"
    }.items():
        maximum=one(int(x) for x in re.findall(pattern,text,re.I))
        if group in rules and maximum:
            rules[group]["maxScore"]=maximum
    module = Module(moduleId=code.lower(),code=code,name=title,addedYear=year,semesterStart="",semesterEnd="",
        finalMarkFormula=split,hasExam=bool(re.search(r"\bexam(?:ination)?\b",text,re.I)),passRequirements=limits,
        participationFormula=dict(components=[],minimumToPass=limits.get("participationMin",-1)),assessments=entries)
    warnings=["Confirm the title, exam rules and any missing thresholds. Group weights apply to the category as a whole."]
    if tests:
        warnings.extend(tests.warnings)
    return ExtractionResult(module=module,warnings=warnings,gradingGroups=[
        dict(label=k,**v) for k,v in rules.items()])


def link_groups(module, rules, notes):
    if not rules:
        return
    info=[]
    for label,rule in rules.items():
        info.append(f"{label} {rule.weight}%" +
                    (f" (best {rule.best} of {rule.count})" if rule.best else f" ({rule.count} activities)" if rule.count else "") +
                    (f" · out of {rule.maxScore}" if rule.maxScore else ""))
        for item in module.assessments:
            title=item.name.lower()
            if title.startswith("matlab "):
                target="Matlab"
            elif title.startswith("class test ") or title.startswith("test "):
                target="Class tests" if "Class tests" in rules else "Weekly tests"
            elif title.startswith("quiz "):
                target="Quizzes"
            elif title.startswith("semester test"):
                target="Semester test"
            else:
                continue
            if target != label:
                continue
            if item.category and item.category != label:
                conflict()
            item.category=label
            if rule.maxScore and "onramp" not in title:
                if item.maxScore not in (-1,rule.maxScore):
                    conflict()
                item.maxScore=rule.maxScore
            rule.assessmentIds.append(item.id)
        if rule.count and len(rule.assessmentIds)>rule.count:
            conflict()
    note="Review participation formula · "+" + ".join(info)
    module.dataNote="\n".join(filter(None,[module.dataNote,note]))
    notes.append(note)
