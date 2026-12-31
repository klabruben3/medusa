import io
import unittest
from unittest.mock import patch

from reportlab.pdfgen.canvas import Canvas
from app.utils.documents import DocumentError, extract_source
from app.ai.direct_schedule import guide_draft


def guide(pages=123, extra="", title="ALGEBRA II"):
    data = io.BytesIO()
    pdf = Canvas(data)
    pdf.drawString(20, 760, "ABCD 123 " + title)
    pdf.drawString(20, 720, "Faculty of Natural and Agricultural Sciences")
    pdf.drawString(20, 690, "Study guide compiled by: Staff 2026 edition. Review date 2024.")
    pdf.showPage()
    for n in range(2, pages):
        pdf.drawString(20, 730, "Prerequisite MATH101. Try scoring 90% on this exercise.")
        pdf.showPage()
    pdf.drawString(20, 730, "Minimum participation mark of 40%, minimum examination mark of 35%")
    pdf.drawString(20, 700, "and minimum module mark of 50%.")
    pdf.drawString(20, 670, "The participation mark will count 60% and the examination mark 40%.")
    pdf.drawString(20, 640, extra)
    pdf.save()
    return data.getvalue()


class GuideTests(unittest.TestCase):
    def test_bilingual_overview_with_pass_rules_across_pages(self):
        data = io.BytesIO()
        pdf = Canvas(data)
        for line in ("ABCD123 STATISTICS Faculty Natural and Agricultural Sciences",
                     "MOD saamgestel deur | MOD compiled by: Staff 2025-uitgawe 2025 edition."):
            pdf.drawString(20, 730 if line.startswith("ABCD") else 690, line)
        pdf.showPage()
        for _ in range(7):
            pdf.drawString(20, 700, "Example exercise. Calculate the 75% quartile.")
            pdf.showPage()
        pdf.drawString(20, 700, "Admission requires a participation mark of at least 35%.")
        pdf.showPage()
        pdf.drawString(20, 700, "Participation mark and exam mark in a 50:50 ratio.")
        pdf.drawString(20, 660, "A minimum exam mark of 40% and a final mark of 50% are required to pass the module.")
        pdf.save()
        for only in (False, True):
            src, _ = extract_source("file.pdf", data.getvalue(), guide_review=True, assessment_only=only)
            g = src["guide"]
            self.assertEqual(g["thresholds"], dict(participationMin=35, examMin=40, finalMin=50))
            self.assertEqual(tuple(g["weights"]), (50, 50))
            self.assertEqual(g["evidence"], [9, 10])

    def test_conflicting_ratio(self):
        with self.assertRaises(DocumentError) as err:
            extract_source("file.pdf", guide(3, "Participation mark and exam mark in a 50:50 ratio."), guide_review=True)
        self.assertEqual(err.exception.code, "conflicting_guide_rules")

    def test_rules_at_end_and_no_ocr(self):
        with patch("app.utils.documents.ocr", side_effect=AssertionError):
            src, _ = extract_source("file.pdf", guide(), guide_review=True)
        result = guide_draft(src["guide"])
        self.assertIn("123 of 123", result.warnings[0])
        m = result.module
        self.assertEqual((m.code, m.name, m.addedYear), ("ABCD123", "Algebra II", 2026))
        self.assertEqual((m.passRequirements.examMin, m.finalMarkFormula.participationWeight), (35, 60))
        self.assertFalse(m.assessments or m.semesterStart or m.semesterEnd)

    def test_viewable_pdf_restricting_extraction(self):
        from reportlab.lib.pdfencrypt import StandardEncryption
        data = io.BytesIO()
        pdf = Canvas(data, encrypt=StandardEncryption("", ownerPassword="fixture", canCopy=0))
        pdf.drawString(40, 700, "Example")
        pdf.save()
        with self.assertRaises(DocumentError) as err:
            extract_source("restricted.pdf", data.getvalue(), guide_review=True)
        self.assertEqual(err.exception.code, "extraction_restricted")

    def test_ambiguous_grading(self):
        with self.assertRaises(DocumentError) as err:
            extract_source("file.pdf", guide(3, "Minimum participation mark of 55%"), guide_review=True)
        self.assertEqual(err.exception.code, "conflicting_guide_rules")

    def test_other_paths_still_bounded(self):
        with self.assertRaises(DocumentError) as err:
            extract_source("file.pdf", guide())
        self.assertEqual(err.exception.code, "too_many_pages")
        # Assessment imports can use screened guide metadata alongside a timetable.
        opts = dict(assessment_only=True, guide_review=True)
        source, _ = extract_source("file.pdf", guide(), **opts)
        self.assertIn("guide", source)
        for data in (guide(title="--- 999"), guide(301)):
            with self.assertRaises(DocumentError) as err:
                extract_source("file.pdf", data, **opts)
            self.assertEqual(err.exception.code, "too_many_pages")

    def test_no_guess_for_unrecognised_long_pdf(self):
        with self.assertRaises(DocumentError) as err:
            extract_source("file.pdf", guide(title="--- 999"), guide_review=True)
        self.assertEqual(err.exception.code, "too_many_pages")
