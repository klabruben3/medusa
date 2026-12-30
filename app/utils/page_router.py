"""Choose PDF pages in the isolated worker. No remote calls or filename inference."""
import re
from .documents import DocumentError, MAX_PAGES, MAX_TEXT

SCHEDULE = re.compile(r"\b(?:assessment plan|semester planning|semesterbeplanning|(?:planning|work|time|test|practical) ?schedule|timetable|due date|deadline)\b", re.I)
PAPER = re.compile(r"\b(?:type of assessment|modulekode|module code|(?:class |semester |tutorial )?test\s*\d+|examination opportunity|exam opportunity|opportunity exam information|exam (?:1st|2nd) opp)\b", re.I)
RELEVANT = re.compile(r"\b(?:exam\w*|assess\w*|marks?|test\w*|toets\w*|quiz\w*|assignments?|participation|grading|practical\w*|lecturer|office hours|contact details|semester|deadlines?|due dates?|study units?|module code|module information)\b", re.I)


def vector_cover(pdf, data, blocks, notes):
    """Avoid expanding thousands of handwritten pen paths into Python objects."""
    import pypdfium2 as pdfium
    from pypdfium2 import raw
    with pdfium.PdfDocument(data) as doc:
        page=doc[0]
        try:
            if raw.FPDFPage_CountObjects(page) < 60:
                return False
            layer=page.get_textpage()
            try:
                if layer.count_chars() >= 3:
                    return False
            finally:
                layer.close()
        finally:
            page.close()
    from .documents import render, ocr, scan_header
    with render(pdf.pages[0]) as raster:
        text=ocr(raster)
        scan_header(blocks,raster,text)
    blocks.paper=text[:2100]
    blocks.pages=[(1,text)]
    blocks.scanned_paper=True
    blocks.ocr_text(text,1)
    notes.append("Only the handwritten cover was read. Verify the heading and provide the schedule separately.")
    return True


def select_pages(pdf, data, blocks, notes):
    """Return selected 1-based page numbers, or None to keep standard layout handling."""
    if len(pdf.pages) > 300:
        raise DocumentError("Use a shorter PDF containing the cover, grading and schedule pages.", 413, "too_many_pages")
    if vector_cover(pdf,data,blocks,notes):
        return set()
    from ..ai.marking import normalize_sitting
    first = normalize_sitting(pdf.pages[0].extract_text() or "")
    if len(pdf.pages) > MAX_PAGES and not SCHEDULE.search(first[:700]):
        raise DocumentError("This long PDF needs a recognizable guide or schedule. Upload the relevant pages separately.",
                            413, "too_many_pages")
    # An undated question booklet is not evidence for a scheduled sitting.
    # Avoid OCR of the question body when an explicit cover identifies only the paper.
    if (re.search(r"(?i)\bexam (?:1st|2nd) opp\b", first)
            and re.search(r"\b[A-Z]{4}\s?\d{3}\b",first) and "Paper" in first
            and not re.search(r"\b20\d{2}\b",first) and not SCHEDULE.search(first)):
        footer = next((line for line in first.splitlines()
                       if re.search(r"(?i)\bexam (?:1st|2nd) opp\b",line)), "")
        blocks.paper = (footer[:240]+"\n"+first)[:2100]
        for line in blocks.paper.splitlines():
            blocks.add(line,1)
        notes.append("Undated exam paper. No sitting date was inferred from its filename.")
        return set()
    if PAPER.search(first[:1600]) and not SCHEDULE.search(first[:1600]) and (
        re.search(r"(?i)type of assessment|duration|tydsduur|total marks|maximum marks|examiner", first[:1600])
        and re.search(r"\b[A-Z]{3,6} ?\d{3}\b", first[:1600])
    ):
        # Question diagrams, answer sheets and worked examples are not assessment metadata.
        blocks.paper = first[:2100]
        for line in blocks.paper.splitlines():
            blocks.add(line, 1)
        notes.append("Used the paper header on p. 1. Check the sitting, date and marks before adding it.")
        return set()
    if len(pdf.pages) <= 8:
        return None
    import pypdfium2 as pdfium
    chosen, sparse, budget = set(), [], 0
    with pdfium.PdfDocument(data) as doc:
        if len(doc) != len(pdf.pages):
            raise DocumentError("The PDF readers disagree on the page count. Export the PDF again.")
        for number, page in enumerate(doc, 1):
            try:
                layer = page.get_textpage()
                try:
                    if layer.count_chars() > 30000:
                        raise DocumentError("A page is too dense. Upload a shorter export.", 413, "text_too_large")
                    text = layer.get_text_bounded()
                finally:
                    layer.close()
            finally:
                page.close()
            budget += len(text)
            if budget > MAX_TEXT * 8:
                raise DocumentError("Use a shorter guide or schedule.", 413, "text_too_large")
            if len(text.strip()) < 24:
                sparse.append(number)
            elif number == 1 or SCHEDULE.search(text.replace("_", " ")) or RELEVANT.search(text) or re.search(r"(?i)studiegids_|study guide_", text):
                chosen.add(number)
    if not chosen and len(sparse) > 6:
        # A scan may still have a dated first-page paper header. Bound the work.
        from .documents import render, ocr
        with render(pdf.pages[0]) as raster:
            header = ocr(raster)
            from .documents import scan_header
            scan_header(blocks,raster,header)
        if getattr(blocks,"ink_header",None) or (PAPER.search(header[:1600]) and re.search(r"\b[A-Z]{4} ?\d{3}\b", header[:1600])):
            blocks.paper = header[:2100]
            blocks.scanned_paper = True
            blocks.ocr_text(blocks.paper, 1)
            notes.append("Only the scanned cover was read. Check the date, sitting and marks against the image.")
            return set()
        raise DocumentError("This scan needs a searchable export or just the cover and assessment pages.", 422, "scan_needs_selection")
    chosen.update(sparse[:6])
    if not chosen or len(chosen) > 40:
        raise DocumentError("Select the cover, module information and assessment pages for review.", 413, "too_many_pages")
    notes.append(f"Screened {len(pdf.pages)} pages. Selected PDF pages " +
                 ", ".join(map(str, sorted(chosen))) + ". Check for missing items on omitted pages.")
    if len(sparse) > 6:
        notes.append(f"Skipped {len(sparse)-6} pages with little searchable text. Upload relevant scans separately.")
    return chosen
