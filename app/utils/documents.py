"""Normalize native text, tables and selective OCR without retaining source files."""
import io
import json
import logging
import os
import re
import statistics
import warnings as python_warnings
import zipfile
from pathlib import Path
from xml.etree import ElementTree

import pdfplumber
from PIL import Image
from pdfminer.pdfdocument import PDFPasswordIncorrect

# These parsers can include malformed document tokens/metadata in their warnings.
for parser_logger in ("pdfminer", "pdfplumber"):
    logging.getLogger(parser_logger).setLevel(logging.CRITICAL)

MAX_FILE_BYTES = 50 * 1024 * 1024
MAX_TOTAL_BYTES = 100 * 1024 * 1024
MAX_FILES = 10
MAX_PAGES = 100
MAX_TEXT = 180_000
MAX_BLOCK_TEXT = 12_000
MAX_IMAGE_PIXELS = 25_000_000


class DocumentError(ValueError):
    def __init__(self, message, status=422, code="invalid_document"):
        super().__init__(message)
        self.status, self.code = status, code



def compact_grid(image):
    """Make single-line summary rows readable without the ruled grid."""
    w, h = image.size
    if not (320 <= w <= 2200 and 160 <= h <= 3200):
        return None
    gray = image.convert("RGB").getchannel("G")
    dark = gray.point(lambda v: 255 if v < 105 else 0)
    projection = dark.resize((1, h), Image.Resampling.BOX)
    rules = [y for y in range(h) if projection.getpixel((0, y)) > 195]
    spans = [(a + 1, b) for a, b in zip(rules, rules[1:]) if 12 <= b-a <= 90]
    if len(spans) < 6:
        return None
    short = statistics.median(sorted(b-a for a,b in spans)[:5])
    # The top border can be obscured by a banner. Include a possible header.
    if rules[0] > short + 1:
        spans.insert(0, (rules[0]-int(short), rules[0]))
    strips = []
    for a,b in spans:
        if b-a > short * 1.35:
            continue
        band = gray.crop((0, a, w, b))
        # Remove vertical borders. Keep normal character strokes.
        columns = dark.crop((0, a, w, b)).resize((w, 1), Image.Resampling.BOX)
        for x in range(w):
            if columns.getpixel((x, 0)) > 222:
                band.paste(255, (x, 0, x+1, b-a))
        ink = band.point(lambda v: min(255, round(v * 1.16)))
        if ink.resize((1, 1), Image.Resampling.BOX).getpixel((0, 0)) > 130:
            strips.append(ink)
    height = sum(s.height+10 for s in strips)+10
    if len(strips) < 3 or (w+20)*height > 650000:
        return None
    out = Image.new("L", (w+20, height), 255)
    y = 10
    for strip in strips:
        out.paste(strip, (10, y))
        y += strip.height+10
    return out.resize((out.width*4, out.height*4), Image.Resampling.LANCZOS)


def ocr(image, *, grid=False):
    import pytesseract
    if image.width * image.height > MAX_IMAGE_PIXELS:
        raise DocumentError("Image is too large to process safely.", 413, "image_too_large")
    if os.name == "nt" and not os.getenv("TESSERACT_CMD"):
        import shutil
        if not shutil.which("tesseract"):
            try:
                from .windows_ocr import recognize
                return recognize(image)
            except (ImportError, RuntimeError, OSError, ValueError) as exc:
                raise DocumentError("Local OCR unavailable. Use a searchable export.", 503, "ocr_unavailable") from exc
    if os.getenv("TESSERACT_CMD"):
        pytesseract.pytesseract.tesseract_cmd = os.environ["TESSERACT_CMD"]
    try:
        return pytesseract.image_to_string(image, lang="eng" if grid else os.getenv("OCR_LANGUAGES", "eng"),
                                          config="--psm 6" if grid else "-c preserve_interword_spaces=1", timeout=65 if grid else 45)
    except pytesseract.TesseractNotFoundError as exc:
        raise DocumentError("OCR is temporarily unavailable. Try a searchable PDF.", 503, "ocr_unavailable") from exc
    except (RuntimeError, pytesseract.TesseractError) as exc:
        raise DocumentError("OCR could not finish. Try a clearer or smaller document.", 422, "ocr_failed") from exc


def sentences(text):
    pieces = re.split(r"(?<=[.!?])\s+(?=[A-ZÀ-Ü])", text)
    result = []
    for piece in pieces:
        if result and re.search(r"\b(?:Dr|Mr|Mrs|Ms|Prof|Sr|Jr|No|Fig|e\.g|i\.e|[A-Z])\.$", result[-1], re.I):
            result[-1] += " " + piece
        else:
            result.append(piece)
    return result


def text_kind(text):
    if re.search(r"(?m)^\s*(?:[-•●▪]|\d+[.)])\s", text):
        return "list"
    if re.search(r"[=∑∫√≤≥]|\b\S+@\S+|^\w[\w ]{0,35}:|\S+\s{3,}\S+", text):
        return "structured"
    if len(text) < 100 and not re.search(r"[.!?]$", text):
        return "heading"
    return "text"


class Blocks:
    def __init__(self, source):
        self.source, self.items, self.characters = source, [], 0

    def add(self, content, page, kind=None, origin="native", bbox=None):
        content = content.strip()
        if not content or not any(c.isalnum() for c in content):
            return
        kind = kind or text_kind(content)
        for piece in sentences(content) if kind == "text" else [content]:
            if len(piece) > MAX_BLOCK_TEXT:
                raise DocumentError("A document section is too large. Split the source document.", 413, "block_too_large")
            self.characters += len(piece)
            if self.characters > MAX_TEXT:
                raise DocumentError("Document text exceeds the extraction limit. Split the upload.", 413, "text_too_large")
            order = len(self.items)
            self.items.append(dict(id=f"b{order}", type="sentence" if kind == "text" else kind,
                                   content=piece, page=page, order=order, source_file=self.source,
                                   metadata={"origin": origin, **({"bbox": list(bbox)} if bbox else {})}))

    def ocr_text(self, text, page, bbox=None):
        for paragraph in re.split(r"\n\s*\n", text):
            # Preserve aligned OCR columns verbatim; do not invent cell relationships.
            kind = "table" if len(re.findall(r"\S {3,}\S", paragraph)) >= 2 else None
            self.add(paragraph, page, kind, "ocr", bbox)


def table_text(rows):
    if not rows or any(not isinstance(row, (list, tuple)) for row in rows):
        raise DocumentError("A table could not be read. Try exporting the document again.", 422, "malformed_table")
    if not any(cell and str(cell).strip() for row in rows for cell in row):
        return ""
    return json.dumps({"rows": [[cell or "" for cell in row] for row in rows]}, ensure_ascii=False)


def render(page, crop=None):
    if page.width * page.height * (150 / 72) ** 2 > MAX_IMAGE_PIXELS:
        raise DocumentError("PDF page is too large for OCR. Try a smaller page size.", 413, "image_too_large")
    return (page.crop(crop) if crop else page).to_image(resolution=150).original


def inside(char, bbox):
    x, y = (char["x0"] + char["x1"]) / 2, (char["top"] + char["bottom"]) / 2
    return bbox[0] <= x <= bbox[2] and bbox[1] <= y <= bbox[3]


def scan_header(blocks, raster, text):
    from .ink_header import read_header
    try:
        blocks.ink_header = read_header(raster, text, ocr)
    except DocumentError as exc:
        if exc.code not in ("ocr_failed","ocr_unavailable"):
            raise


def extract_pdf(data, blocks, notes, *, assessment_only=False, guide_review=False):
    if not data.startswith(b"%PDF-"):
        raise DocumentError("The file is not a valid PDF.")
    with pdfplumber.open(io.BytesIO(data), strict_metadata=True) as pdf:
        if getattr(pdf.doc, "encryption", None):
            if not pdf.doc.is_extractable:
                raise DocumentError("This PDF restricts text extraction. Request an accessible copy or enter the module details manually.", 422, "extraction_restricted")
            raise DocumentError("Use an unencrypted PDF authorised for text extraction.", 422, "encrypted_pdf")
        if not pdf.pages:
            raise DocumentError("The PDF contains no pages.", 422, "empty_document")
        selected = None
        if guide_review and (not assessment_only or len(pdf.pages) > MAX_PAGES or
                             (len(pdf.pages) > 8 and "MOD compiled by:" in
                              " ".join((pdf.pages[0].extract_text() or "").split())[:420])):
            from .guide_screen import screen_guide
            guide = screen_guide(data, pdf)
            if guide:
                blocks.guide = guide
                blocks.add(guide["code"] + " " + guide["name"], 1)
                return
        if guide_review:
            from .page_router import select_pages
            selected = select_pages(pdf, data, blocks, notes)
            if selected == set():
                return
        if selected is None and len(pdf.pages) > MAX_PAGES:
            raise DocumentError(f"PDFs may contain at most {MAX_PAGES} pages.", 413, "too_many_pages")
        # A dated, searchable test section needs no OCR of question illustrations.
        if assessment_only:
            header = " ".join((pdf.pages[0].extract_text() or "").split())[:350]
            if re.search(r"SEMESTER TEST\s*[-–]\s*Session \d+ 20\d\d/\d\d/\d\d", header, re.I) and re.search(r"Section \d+ \([A-Za-z ]+\)", header):
                for number, page in enumerate(pdf.pages, 1):
                    if selected is not None and number not in selected:
                        continue
                    native = page.extract_text() or ""
                    for line in native.splitlines():
                        blocks.add(line, number)
                notes.append("Test section read from searchable text only. Check images and other sections separately.")
                return
        for number, page in enumerate(pdf.pages, 1):
            if selected is not None and number not in selected:
                continue
            native = page.extract_text() or ""
            if guide_review:
                if not hasattr(blocks, "pages"):
                    blocks.pages = []
                blocks.pages.append((number, native))
            if sum(c.isalnum() for c in native) < 3:
                with render(page) as raster:
                    if guide_review and raster.convert("L").getextrema() == (255, 255):
                        notes.append(f"Skipped blank page {number}.")
                        continue
                    try:
                        recognized = ocr(raster)
                        blocks.ocr_text(recognized, number)
                        if guide_review:
                            blocks.pages[-1] = (number, recognized)
                            if number == 1:
                                scan_header(blocks, raster, recognized)
                                blocks.scanned_paper = True
                            if number == 1 and assessment_only:
                                blocks.paper = recognized[:2100]
                                blocks.scanned_paper = True
                    except DocumentError as exc:
                        if (not guide_review or exc.code not in ("ocr_unavailable", "ocr_failed")
                                or not any(len(t.strip()) >= 80 for _, t in blocks.pages)):
                            raise
                        notes.append(f"Page {number} could not be read. Review the original before saving. "
                                     "The draft covers readable pages only.")
                        continue
                notes.append(f"{blocks.source}, page {number}: OCR was used; verify tables, dates and marks.")
                continue
            # Text-led slide decks use many vector lines and repeated background images.
            # Keep the rows for rules, without constructing unrelated diagram tables.
            if (guide_review and not assessment_only and blocks.pages
                    and re.fullmatch(r"[A-Z]{4} ?\d{3}", blocks.pages[0][1].strip().split("\n")[0].strip())
                    and len(pdf.pages) >= 8 and len(native.strip()) >= 35):
                for line in native.splitlines():
                    blocks.add(line, number)
                if page.images:
                    notes.append(f"Page {number} used searchable slide text. Check embedded images separately.")
                continue
            tables = page.find_tables()
            regions = [(t.bbox[1], t.bbox[0], table_text(t.extract()), "table", "native", t.bbox) for t in tables]
            filtered = page.filter(lambda obj: obj.get("object_type") != "char" or not any(inside(obj, t.bbox) for t in tables))
            lines = filtered.extract_text_lines()
            heights = [c.get("size", 0) for c in page.chars if c.get("size", 0) > 0]
            body_size = statistics.median(heights) if heights else 10
            paragraph, previous_bottom = [], 0

            def flush():
                if paragraph:
                    first, last = paragraph[0], paragraph[-1]
                    text = " ".join(line["text"] for line in paragraph)
                    regions.append((first["top"], first["x0"], text, None, "native",
                                    (first["x0"], first["top"], max(line["x1"] for line in paragraph), last["bottom"])))
                    paragraph.clear()

            for line in lines:
                kind = text_kind(line["text"])
                is_heading = any(c.get("size", 0) > body_size * 1.2 for c in line.get("chars", []))
                if line["top"] - previous_bottom > body_size * .8 or kind in {"list", "structured"} or is_heading:
                    flush()
                if kind in {"list", "structured"} or is_heading:
                    regions.append((line["top"], line["x0"], line["text"], "heading" if is_heading else kind,
                                    "native", (line["x0"], line["top"], line["x1"], line["bottom"])))
                else:
                    paragraph.append(line)
                previous_bottom = line["bottom"]
            flush()
            seen = set()
            # A searchable page with body text rarely needs OCR of logos and diagrams.
            skip_images = guide_review and len(native.strip()) > 300 and not re.search(
                r"(?i)assessment|schedule|timetable|deadline", native)
            if skip_images and page.images:
                notes.append(f"Page {number} used searchable text. Verify embedded figures separately.")
            for img in ([] if skip_images else page.images):
                bbox = (max(page.bbox[0], img["x0"]), max(page.bbox[1], img["top"]),
                        min(page.bbox[2], img["x1"]), min(page.bbox[3], img["bottom"]))
                width, height = bbox[2] - bbox[0], bbox[3] - bbox[1]
                if bbox in seen or min(width, height) < 35 or width * height < page.width * page.height * .01:
                    continue
                seen.add(bbox)
                if sum(inside(c, bbox) for c in page.chars) > 30 and width * height > page.width * page.height * .8:
                    continue  # Scanned background already covered by a native text layer.
                try:
                    text = ocr(render(page, bbox))
                except DocumentError as exc:
                    if not guide_review or exc.code not in ("ocr_unavailable", "ocr_failed") or len(native.strip()) < 40:
                        raise
                    notes.append(f"Page {number} has unread images. Only searchable text was used. Check the original.")
                    break
                regions.append((bbox[1], bbox[0], text, None, "ocr", bbox))
                notes.append(f"{blocks.source}, page {number}: image-region OCR was used; verify its content.")
            for _, _, text, kind, origin, bbox in sorted(regions, key=lambda r: (r[0], r[1])):
                if origin == "ocr":
                    blocks.ocr_text(text, number, bbox)
                else:
                    blocks.add(text, number, kind, origin, bbox)


def read_image(data):
    with python_warnings.catch_warnings():
        python_warnings.simplefilter("error", Image.DecompressionBombWarning)
        image = Image.open(io.BytesIO(data))
        if image.width * image.height > MAX_IMAGE_PIXELS:
            image.close()
            raise DocumentError("Image is too large to process safely.", 413, "image_too_large")
        return image


def extract_source(name, data, mime=None, *, assessment_only=False, guide_review=False):
    name = name.replace("\\", "/").split("/")[-1][:180]  # Metadata, never a filesystem path.
    suffix = Path(name).suffix.lower()
    allowed = {".pdf": "application/pdf", ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
               ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg"}
    if suffix not in allowed or mime not in {None, "", "application/octet-stream", allowed.get(suffix)}:
        raise DocumentError("Supported files: PDF, DOCX, PNG and JPEG with matching file types.", 415, "unsupported_file")
    notes, blocks = [], Blocks(name)
    try:
        if suffix == ".pdf":
            extract_pdf(data, blocks, notes, assessment_only=assessment_only, guide_review=guide_review)
        elif suffix == ".docx":
            with zipfile.ZipFile(io.BytesIO(data)) as archive:
                if sum(item.file_size for item in archive.infolist()) > MAX_TOTAL_BYTES:
                    raise DocumentError("Expanded DOCX exceeds the document limit.", 413, "file_too_large")
                ns = {"w": "http://schemas.openxmlformats.org/wordprocessingml/2006/main"}
                body = ElementTree.fromstring(archive.read("word/document.xml")).find("w:body", ns)
                for element in body:
                    if element.tag.endswith("}tbl"):
                        rows = [[" ".join(n.text or "" for n in cell.findall(".//w:t", ns))
                                 for cell in row.findall("w:tc", ns)] for row in element.findall("w:tr", ns)]
                        blocks.add(table_text(rows), 0, "table")
                    else:
                        text = "".join(n.text or "" for n in element.findall(".//w:t", ns))
                        kind = "list" if element.find(".//w:numPr", ns) is not None else None
                        blocks.add(text, 0, kind)
                for item in archive.namelist():
                    if item.startswith("word/media/"):
                        with read_image(archive.read(item)) as img:
                            blocks.ocr_text(ocr(img), 0)
                        notes.append(f"{name}: embedded images used OCR; DOCX page numbers are unavailable.")
        else:
            with read_image(data) as img:
                if img.format != ("PNG" if suffix == ".png" else "JPEG"):
                    raise DocumentError("Image format does not match its extension.", 415, "unsupported_file")
                grid = compact_grid(img) if assessment_only else None
                if grid is not None:
                    summary = ocr(grid, grid=True)
                    if (re.search(r"\b[A-Z]{4}\s?\d{3}\b", summary)
                            and re.search(r"\bTEST\s*\d", summary, re.I)
                            and re.search(r"[S5$]U\s*\d", summary, re.I)):
                        blocks.ocr_text(summary, 1)
                        notes.append("Only single-line timetable summaries were read. Check longer rows separately.")
                if not blocks.items:
                    recognized = ocr(img)
                    blocks.ocr_text(recognized, 1)
                    if guide_review:
                        scan_header(blocks,img,recognized)
                        blocks.scanned_paper=True
                    if assessment_only and guide_review and re.search(r"(?i)module ?code|modulekode",recognized[:1000]):
                        blocks.paper=recognized[:2100]
                        blocks.scanned_paper=True
            notes.append(f"{name}: OCR was used; verify tables, dates and marks.")
    except DocumentError:
        raise
    except PDFPasswordIncorrect as exc:
        raise DocumentError("Password-protected PDFs are not supported.", 422, "encrypted_pdf") from exc
    except Exception as exc:
        if isinstance(exc.__context__, PDFPasswordIncorrect):
            raise DocumentError("Password-protected PDFs are not supported.", 422, "encrypted_pdf") from exc
        raise DocumentError("Could not read the document. Upload an unencrypted, readable file.") from exc
    if not blocks.items and getattr(blocks, "ink_header", None):
        from ..ai.marking import describe
        blocks.add(describe(blocks.ink_header) or "Unconfirmed activity",1,origin="ocr")
    if not blocks.items:
        raise DocumentError("No readable text was found in the document.", 422, "empty_document")
    return {**({"inkHeader": blocks.ink_header} if getattr(blocks,"ink_header",None) else {}),
            **({"pages": blocks.pages} if hasattr(blocks, "pages") else {}),
            **({"scannedPaper": True} if getattr(blocks, "scanned_paper", False) else {}),
            **({"paper": blocks.paper} if hasattr(blocks, "paper") else {}),
            **({"guide": blocks.guide} if hasattr(blocks, "guide") else {}),
            "filename": name, "blocks": blocks.items,
            "text": "\n".join(b["content"] for b in blocks.items)}, notes
