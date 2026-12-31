"""Screen searchable guides before rendering pages. Runs only in the isolated parser."""
import re

PAGE_LIMIT = 300
COVER = re.compile(
    r"^([A-Z]{4}) ?(\d{3}) (?:(?:EC|PEC|PVMEC) )?([A-Z][A-Z &,-]{3,110}?) "
    r"(?:Faculty (?:of )?)?Natural and Agricultural Sciences "
    r"(?:Study guide|Module Overview Document|(?:MOD saamgestel deur \| )?MOD) compiled by:")

AF_COVER = re.compile(
    r"^([A-Z]{4})\s?(\d{3})\s+(?:(?:AC|PVAC|PAC) )?([A-ZÀ-Ü &,-]{3,110}?) "
    r"(?:Fakulteit (?:vir |van )?)?(?:Natuur-? en Landbouwetenskappe|Landbou-? en Natuurwetenskappe) "
    r"(?:Studiegids|Module-oorsigdokument) (?:saamgestel|opgestel) deur:?", re.I)

RULES = {
    "participationMin": (
        r"(?:minimum deelnamepunt van |deelnamepunt van minstens |deelnamepunt van nie minder nie as )(\d{1,2})%",
        r"participation mark of at least (\d{1,2})%",
        r"(?:minimum participation mark of|participation mark of not less than|"
        r"participation mark[: (]+a minimum of) (\d{1,2})%",
    ),
    "examMin": (
        r"minimum eksamenpunt van (\d{1,2})%",
        r"(?:exam|examination) mark of at least (\d{1,2})%",
        r"(?:minimum exam(?:ination)? mark of|examination mark of not less than|"
        r"examination mark \(sub minimum of|examination: a sub-minimum of) (\d{1,2})%",
        r"sub-?minimum of (\d{1,2})% (?:to pass|in) the examination",
    ),
    "finalMin": (
        r"final mark of (\d{1,2})% (?:is|are) required to pass the module\b",
        r"minimum modulepunt van (\d{1,2})%",
        r"(?:minimum module mark of|module mark of not less than|final module mark of at least) (\d{1,2})%",
        r"sub-?minimum of (\d{1,2})% to pass the module",
    ),
}


def screen_guide(data, pdf):
    if not 1 <= len(pdf.pages) <= PAGE_LIMIT:
        return None
    # Prefer spatial reading order for covers. Content streams can put the
    # copyright footer before the module heading.
    first = pdf.pages[0]
    cover = " ".join((first.extract_text() or "").split())
    match = COVER.match(cover[:420]) or AF_COVER.match(cover[:420])
    years = set(re.findall(r"\b(20\d\d)[ -](?:edition|uitgawe)\b", cover, re.I))
    years.update(re.findall(r"\buitgawe[: ]+([12]\d{3})\b",cover,re.I))
    if not match or len(years) != 1:
        return None
    code = match[1] + match[2]
    values = {key: set() for key in RULES}
    splits, evidence, unreadable = set(), [], 0
    import pypdfium2 as pdfium
    with pdfium.PdfDocument(data) as doc:
        if len(doc) != len(pdf.pages):
            return None
        for index in range(len(doc)):
            page = doc[index]
            try:
                layer = page.get_textpage()
                try:
                    if layer.count_chars() > 30000:
                        return None
                    text = " ".join(layer.get_text_bounded().split())
                finally:
                    layer.close()
            finally:
                page.close()
            if len(text) < 30:
                unreadable += 1
                continue
            if index and re.search(r"(?:Study guide|Module Overview Document|MOD) compiled by:", text):
                return None
            if "%" not in text and "ratio" not in text.lower():
                continue
            low = re.sub(r"\s+%", "%", text.lower())
            found = False
            for key, patterns in RULES.items():
                for pattern in patterns:
                    for number in re.findall(pattern, low):
                        values[key].add(int(number))
                        found = True
            for a, b in re.findall(r"participation mark and (?:the )?exam(?:ination)? mark in a "
                                   r"(\d{1,3})\s*:\s*(\d{1,3}) ratio\b", low):
                if int(a) + int(b) == 100:
                    splits.add((int(a), int(b)))
                    found = True
            for a, b in re.findall(r"participation mark will count (\d{1,3})% and the examination mark (\d{1,3})%", low):
                splits.add((int(a), int(b)))
                found = True
            if (re.search(r"(?:participation|examination) mark.{0,110}?\bratio (?:of )?1 *: *1\b", low)
                    or re.search(r"each of the following marks will be 50% of the final mark: .{0,5}participation mark.{0,125}examination mark", low)
                    or re.search(r"participation mark \(50%\).{0,10}final examination mark \(50%\)", low)):
                splits.add((50, 50))
                found = True
            for a,b in re.findall(r"deelnamepunt (?:tel |sal )?(?:dan )?(\d{1,3})%.{0,42}eksamenpunt (?:tel |sal )?(\d{1,3})%", low):
                if int(a)+int(b)==100:
                    splits.add((int(a),int(b)))
                    found=True
            if found:
                evidence.append(index+1)
    if not evidence:
        return None
    from .documents import DocumentError
    if any(len(v) > 1 for v in values.values()) or len(splits) > 1:
        raise DocumentError("Conflicting grading rules. Upload the applicable assessment plan separately.",
                            422, "conflicting_guide_rules")
    if not all(values.values()):
        return None
    weights = splits.pop() if splits else None
    if weights and sum(weights) != 100:
        weights = None
    title = " ".join(word if word in ("I", "II", "III", "IV") else word.title() for word in match[3].split())
    return dict(code=code, name=title, year=int(years.pop()), pages=len(pdf.pages),
                evidence=evidence, unreadable=unreadable, weights=weights,
                thresholds={key: next(iter(v)) for key, v in values.items()})
