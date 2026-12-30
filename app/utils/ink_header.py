"""Read bounded cover fields, without silently correcting handwritten digits."""
import re
from collections import Counter
from PIL import Image


REFERENCE = re.compile(r"\b(?:memo(?:randum)?|solutions?|model answers?|answer key|feedback|terugvoer|memoranda|nasienriglyne|marking guide|oplossings?|antwoorde)\b",re.I)
ACTIVITY = re.compile(r"\b(class\s*assignment|class\s*test|tutorial\s*test|semester\s*test|test|toets|ct|kt|assignment|klasopdrag|tutorial|tutoriaal|quiz|opdrag|class|exam)\s*[:#-]?\s*([1-9]\d?)(?:\.0|st|nd|[ab])?(?![\w./])",re.I)


def labels(text):
    title=" ".join(text.split())[:380]
    fields={}
    codes={a+b for a,b in re.findall(r"\b([A-Z]{4})[ -]?(\d{3})\b",text[:3300].upper())}
    if len(codes)==1:
        fields["code"]=codes.pop()
    numbers={int(n) for _,n in ACTIVITY.findall(title)}
    numbers.update(int(n) for n in re.findall(r"(?i)\bexam\s*([12])(?:st|nd)\s*(?:opp|solutions?)",text[:1600]))
    numbers.update(int(n) for n in re.findall(r"(?i)\|\s*class test (\d{1,2})\.0\b",text[:2600]))
    if len(numbers)==1:
        fields["number"]=numbers.pop()
    # Only use printed maximum fields in the heading, never question marks or circled grades.
    limits=set()
    for pattern in (r"\b(?:marks|ntarks|nlarks)\s*/\s*punte\s*[:.]?\s*\[?([1-9]\d{0,2})\]",
                    r"\btotal\s*/\s*totaal\s*/\s*([1-9]\d{0,2})\b",
                    r"\b(?:initials|voorletters)\s*:?\s*\[([1-9]\d{0,2})\s*marks\]"):
        limits.update(int(v) for v in re.findall(pattern," ".join(text[:820].split()),re.I))
    # Compact answer forms can put the overall mark beside the identity box.
    before_question=re.split(r"(?i)\b(?:vraag|question|instructions?)\s*\d*",title)[0]
    if re.search(r"(?i)\b(?:student\s*number|surname|voorletters)\b",before_question):
        limits.update(int(n) for n in re.findall(r"(?i)\[([1-9]\d{0,2})\s*marks\]",before_question))
    if len(limits)==1:
        fields["maximum"]=limits.pop()
    if (REFERENCE.search(text.strip().partition('\n')[0][:110])
            or re.search(r"(?im)^\s*(?:memo(?:randum|radum)?(?:\s+20\d{2})?|solutions?|feedback)\s*$",text[:1800])
            or re.search(r"(?i)\b(?:exam [12](?:st|nd) solutions?|oplossings?/ exam)\b",text[:1600]) or re.search(r"(?i)\bmemo(?:randum)?\s*(?:\d{4})?\s*$",title)):
        fields["reference"]=True
    return fields


def consensus(readings):
    votes={}
    for text in readings:
        for key,value in labels(text).items():
            votes.setdefault(key,Counter())[value]+=1
    # A variant in the footer can disagree with the header. Never merge their numbers.
    variants={n for t in readings for n in re.findall(
        r"(?i)\btutorial(?: test)?\s*([1-9]\d?)(?:[ab])?\b",t[:1800])}
    result={k:next(iter(counts)) for k,counts in votes.items()
            if len(counts)==1 and (k=='reference' or sum(counts.values())>=2)}
    # Do not reduce a sub-paper (for example 3B) to a generic Tutorial 3.
    suffix=any(re.search(r"(?i)\btutorial(?: test)?\s*\d{1,2}[a-z]\b",t[:1800]) for t in readings)
    if len(variants)>1 or suffix:
        result.pop("number",None)
        result["ambiguousTutorial"]=True
    return result


def read_header(image, original, recognize):
    """Read two versions of the heading, including the margin and footer.

    Grayscale keeps dark ink. The second pass suppresses pale lines and
    isolates coloured handwriting from the printed form.
    """
    if min(image.size) < 220 or image.height > image.width * 3:
        return {}
    from PIL import ImageChops, ImageFilter
    lines = [original]
    w,h=image.size
    top=image.crop((0,0,w,int(h*.29))).convert("RGB")
    bottom=image.crop((0,int(h*.92),w,h)).convert("L")
    r,g,b=top.split()
    high=ImageChops.lighter(ImageChops.lighter(r,g),b)
    low=ImageChops.darker(ImageChops.darker(r,g),b)
    ink=ImageChops.subtract(high,low).point(lambda v:0 if v>42 else 255)
    for width,binary in ((1050,False),(1550,True)):
        band=top.convert("L")
        if binary:
            band=band.point(lambda v:255 if v>165 else 0)
        layers=[band,bottom]
        if binary and ink.getextrema()[0]==0:
            layers.append(ink.filter(ImageFilter.MinFilter(3)))
        # Pack the independent zones into one bounded OCR call per pass.
        pieces=[p.resize((width,max(1,round(width*p.height/w)))) for p in layers]
        page=Image.new("L",(width+32,sum(p.height+22 for p in pieces)+16),255)
        y=16
        for p in pieces:
            page.paste(p,(16,y))
            y+=p.height+22
        lines.append(recognize(page))
    from .local_ink import read_lines
    try:
        extra = read_lines(image)
        if len(original.strip())<20 and not any(labels(t) for t in lines):
            # Each scale contributes at most one vote for a numbered heading.
            wide = read_lines(image,wide=True)
            if sum(1 for v in wide if re.fullmatch(r"(?i)\s*class assignment (?:\d{1,2}|I)\s*",v))>=2:
                lines.extend(wide)
    except (OSError, ImportError, ValueError, RuntimeError, KeyError):
        # Optional model unavailable. Keep the independent system OCR passes.
        extra = []
    if extra:
        lines.append("\n".join(extra))
    result = consensus(lines)
    if "number" not in result and sum(bool(re.fullmatch(
            r"(?i)\s*class assignment I\s*",v)) for v in lines)>=2:
        result["unresolvedAssignment"]=True
    return result
