"""Structured evidence from incomplete course documents. No filename or current-year input."""
import re
from pydantic import Field
from .generate_module import AssessmentDraft
from ..types.schema import AssessmentComponent, BaseModel, ExtractionResult, Module
from ..utils.documents import DocumentError

CODE = r"\b([A-Z]{4})\s?(\d{3})\b"
PRACTICE = re.compile(r"\b(?:mock|solutions?|memorandum|memo|practice test|model answers?|oefentoets|antwoorde)\b",re.I)
ACTIVITY = re.compile(
    r"\b(?P<kind>matlab (?:tutorial|tut|quiz)|class assignment|class test|tutorial test|tutorial|tutoriaal|tut|"
    r"practical|assignment|klasopdrag|opdrag|quiz|test)\s*(?:no\.?\s*)?[:#-]?\s*(?P<n>[1-9]\d?)(?!\w|\.\d)",re.I)
FIELDS=("date","dateEnd","dateAvailable","time","weight","maxScore","studyUnits","duration","location")


class RowEvidence(BaseModel):
    sources: dict[str,list[int]]
    year: int | None = None
    needsDate: bool = False
    needsCode: bool = False


class ReviewedBrief(AssessmentDraft):
    evidence: dict[str,RowEvidence] = Field(default_factory=dict)


class PartialModule(ExtractionResult):
    incomplete: bool = True


def first_text(source):
    pages=source.get("pages") or []
    return source.get("paper") or (pages[0][1] if pages else source.get("text",""))


def heading_year(source):
    text=" ".join(first_text(source).split())[:240]
    years=set(re.findall(r"\b20\d{2}\b",text))
    # Only use an edition, a module heading or an explicitly labelled year.
    if len(years)!=1 or not re.search(r"(?i)\b(?:year|semester|edition|academic|tutorial|class assignment|exam|test|module|schedule|assessment|plan|tutoriaal)\b",text):
        return None
    year=next(iter(years))
    if re.search(r"(?i)\b(?:tutorial|tutoriaal) \d{1,2} [a-z]{3,9} "+year+r"\b|exam opportunity information [-:] "+year+r"\b",text):
        return int(year)
    if not (re.search(r"(?:[A-Z]{4}\s?\d{3}|[Yy]ear|[Ss]emester|[Ee]dition|[Tt]utorial \d{1,2}|[Tt]est \d{1,2}|[Ee]xam [12])[\s|:()/-]{1,8}"+year+r"\b",text)
            or re.search(year+r"\s+(?:edition|semester|academic year)\b",text,re.I)):
        return None
    return int(year)



def tutorial_header(source):
    """Keep the printed sheet date distinct from deadlines or tests in the exercises."""
    from .reconcile import DATE, full_date
    text=first_text(source).strip()
    head=text.splitlines()[0][:165] if text else ""
    label=r"(?:tutorial|tutoriaal)"
    match=re.match(r"^([A-Z]{4})\s?(\d{3})\s*[:|-]?\s*"+label+
        r"(?:\s*/\s*"+label+r")?\s*([1-9]\d?)(?:\s*/\s*"+label+r"\s*(\d+))?(?!\w)(.*)$",head,re.I)
    if not match or PRACTICE.search(head):
        return None
    code,num=match[1].upper()+match[2],match[3]
    if match[4] and match[4]!=num:
        raise DocumentError("The tutorial numbers disagree.",422,"document_conflict")
    tail=match[5].strip(" :|-")
    tail=re.sub(r"(?i)\b([a-z]+)\/([a-z]+)\b",lambda m:m[2] if m[1][:3].lower()==m[2][:3].lower() else m[0],tail)
    stamp=re.fullmatch(DATE,tail)
    if not stamp and not re.fullmatch(r"(?i)(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|jun[e]?|jul[y]?|aug(?:ust)?|sep(?:tember)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?) 20\d\d",tail):
        return None
    when=full_date(stamp) if stamp else None
    notes=["Confirm the printed tutorial date and whether this activity counts. It is not a submission deadline."]
    if len(set(re.findall(r"\b20\d\d\b",text[:440])))>1:
        when=None
        notes.append("Different years appear on this sheet. Confirm the tutorial date separately.")
    number=r"\d+(?:\.\d+)*"
    units=set()
    for m in re.finditer(r"(?i)\bstudy (?:units?|sections?)\s*:?\s*("+number+
            r"(?:(?:\s*[-–,&]\s*|\s+(?:to|and)\s+)"+number+r")*)",text[:360].replace("\n",";")):
        val=re.sub(r"(?i)\s*(?:to|[-–])\s*","-",m[1])
        units.add(re.sub(r"(?i)\s*(?:and|[,&])\s*",", ",val))
    if len(units)>1:
        notes.append("Multiple study ranges appear. Confirm the units.")
    return AssessmentDraft(code=code,assessments=[AssessmentComponent(id="partial",name="Tutorial "+num,
        type="class-work",maxScore=-1,weight=-1,studyUnits=next(iter(units)) if len(units)==1 else None,
        date=when)],warnings=notes,conflicts=[])

def fragment(source, paper):
    text=first_text(source)
    # Some covers are blank forms. Require a repeated, agreeing bilingual paper footer.
    if "Module Code/" in text[:900] and "Type of Assessment/" in text[:900]:
        footers=[line.strip() for _,page in source.get("pages",[])[:6] for line in page.splitlines()
                 if re.match(r"^[A-Z]{4}\d{3}: Paper ([12])/Vraestel \1 \| Exam (?:1st|2nd) opp/",line)]
        labels={line.split("|")[0]+"|"+line.split("|")[1] for line in footers}
        if len(labels)>1:
            raise DocumentError("The paper identifiers disagree.",422,"document_conflict")
        if len(footers)>=2:
            text=footers[0]
    flat=" ".join(text.split())
    top=flat[:420]
    if PRACTICE.search(flat[:160]) or re.search(r"(?i)\b(?:memo(?:randum)?|mock|model answers?|practice test)\b",flat[:700]):
        return None
    codes={a+b for a,b in re.findall(CODE,flat[:2100] if source.get("paper") else top)}
    if len(codes)>1:
        return None
    code=next(iter(codes),"")
    exam=re.search(r"\b(1st|2nd|first|second)\s+(?:exam(?:ination)?\s+)?(?:opp|opportunity)\b",flat[:2100],re.I)
    if exam and re.search(r"\bexam(?:ination)?\b",flat[:2100],re.I) and code:
        result=paper(text,scanned=source.get("scannedPaper",False),allow_partial=True)
        if not result:
            return None
        item=result.assessments[0]
        number=re.search(r"\bPaper(?:\s*/\s*Vraestel)?\s+(\d{1,2})\b",flat[:2100],re.I)
        if number and not item.date and re.search(r"(?i)Paper [12]/Vraestel [12]",flat):
            item.name+=" Paper "+number[1]
        if item.maxScore<0:
            # A printed total above a row of component marks is usable only if the sum agrees.
            grid=re.search(r"\b(\d{1,3}) Total/ Totaal ((?:\d{1,3} ){1,35})Examiner\b",flat[:1900],re.I)
            if not grid:
                grid=re.search(r"\b(\d{1,3}) Total/ ((?:\d{1,3} ){1,35})Totaal Examiner\b",flat[:1900],re.I)
            if grid and 0<int(grid[1])==sum(map(int,grid[2].split())):
                item.maxScore=int(grid[1])
        return result
    candidates=list(ACTIVITY.finditer(top[:190]))
    if not candidates:
        return None
    a=candidates[0]
    if a.start()>105 or re.search(r"(?i)\b(?:prepare|before|example|answer|revision|schedule|feedback|results?|for the|marks for)\b",top[:a.start()]):
        return None
    kind=a["kind"].lower()
    label={"tutoriaal":"Tutorial","tut":"Tutorial","klasopdrag":"Class Assignment","opdrag":"Assignment",
           "matlab tut":"Matlab Tutorial"}.get(kind,kind.title())
    if any(m["n"]!=a["n"] for m in candidates):
        return None
    if not code and not re.match(r"(?i)^\s*(class assignment|tutorial|assignment|practical|quiz|klasopdrag)\b",top):
        return None
    name=label+" "+a["n"]
    typ=("online-test" if "quiz" in kind else "practical" if kind=="practical" else
         "class-test" if "test" in kind else "assignment" if label=="Assignment" else "class-work")
    def single(regex):
        values=set(re.findall(regex,top,re.I))
        if len(values)>1:
            raise DocumentError("Conflicting activity details.",422,"document_conflict")
        return next(iter(values),None)
    unit=single(r"\b(?:study units?|SU|LE|leereenheid)\s*[:.]?\s*(\d+(?:\.\d+)*(?:\s*[-–&]\s*\d+(?:\.\d+)*)?)")
    marks=single(r"\b(?:total marks?|maximum marks?|max|totaal)\s*[:=]\s*([1-9]\d{0,3})\b")
    weight=single(r"\b(?:weight|weighting|gewig)\s*[:=]\s*(100|[1-9]?\d)\s*%")
    when=single(r"\b(?:due(?: date)?|deadline|date|datum|submit by)\s*[:=]?\s*(20\d\d-\d\d-\d\d)\b")
    if when:
        from datetime import date
        date.fromisoformat(when)
    item=AssessmentComponent(id="partial",name=name,type=typ,maxScore=int(marks or -1),
        weight=int(weight or -1),studyUnits=unit,date=when)
    return AssessmentDraft(code=code,assessments=[item],conflicts=[],
        warnings=["Activity heading only. Confirm whether it is graded and verify any missing details."])


def present(item):
    return [f for f in FIELDS if getattr(item,f) not in (None,"",-1)]


def evidence_note(item,sources):
    labels={"date":"date","dateEnd":"end date","dateAvailable":"available","studyUnits":"units",
            "time":"time","location":"venue","maxScore":"marks","duration":"duration","weight":"weight"}
    return item.name+" · "+", ".join(labels[f]+" from document "+" / ".join(map(str,ids))
        for f,ids in sources.items() if f in labels)


def incomplete_module(code, years, entries, notes):
    if not code:
        raise DocumentError("No confirmed module code. Import the activities into a selected module instead.",422,"guide_needed")
    note="Partial import. Confirm the title, year, exam status, grading and missing assessment details."
    notes.append(note)
    return PartialModule(module=Module(moduleId=code.lower(),code=code,name="",addedYear=next(iter(set(years)),0),
        semesterStart="",semesterEnd="",hasExam=any(a.type=="exam" for a in entries),
        participationFormula=dict(components=[],minimumToPass=-1),assessments=entries,dataNote=note),warnings=notes)
