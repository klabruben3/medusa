import io
import multiprocessing
import os
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch

from app.utils.document_process import _run_parser, extract_source_isolated
from app.utils.documents import DocumentError


# Failure simulations use the production startup budget on Windows.
# Only the deliberate hang sets a short deadline.
def crash(connection, *_):
    os._exit(7)


def hang(connection, *_):
    time.sleep(30)


def malformed(connection, name, data, mime, scratch):
    (Path(scratch) / 'private-ocr.png').write_bytes(data)
    connection.send(('unknown', 'not a parser result'))
    connection.close()


class DocumentProcessTests(unittest.TestCase):
    def test_actual_searchable_pdf_preserves_text_and_source_provenance(self):
        from reportlab.pdfgen import canvas
        data = io.BytesIO()
        pdf = canvas.Canvas(data)
        pdf.drawString(40, 700, 'ABC123 Assessment plan. Class test: 40 marks. Weight: 100%.')
        pdf.save()
        source, notes = extract_source_isolated('plan.pdf', data.getvalue(), 'application/pdf')
        self.assertIn('40 marks', source['text'])
        self.assertTrue(source['blocks'])
        self.assertTrue(all(block['source_file'] == 'plan.pdf' for block in source['blocks']))
        self.assertEqual(notes, [])

    def test_known_document_rejection_preserves_status_and_code(self):
        with self.assertRaises(DocumentError) as result:
            extract_source_isolated('plan.exe', b'fixture', 'application/octet-stream')
        self.assertEqual(result.exception.status, 415)
        self.assertEqual(result.exception.code, 'unsupported_file')

    def test_crashed_native_child_is_a_retryable_failure_and_does_not_kill_the_parent(self):
        before = {child.pid for child in multiprocessing.active_children()}
        with self.assertRaises(DocumentError) as result:
            _run_parser('plan.pdf', b'private-fixture', worker=crash)
        self.assertEqual(result.exception.code, 'document_parser_unavailable')
        self.assertEqual(result.exception.status, 503)
        self.assertNotIn('private-fixture', str(result.exception))
        self.assertEqual({child.pid for child in multiprocessing.active_children()}, before)

    def test_hung_child_is_terminated_and_does_not_remain_after_timeout(self):
        before = {child.pid for child in multiprocessing.active_children()}
        with self.assertRaises(DocumentError) as result:
            _run_parser('plan.pdf', b'fixture', worker=hang, timeout=.2)
        self.assertEqual(result.exception.code, 'document_parse_timeout')
        self.assertEqual({child.pid for child in multiprocessing.active_children()}, before)

    def test_malformed_child_result_never_becomes_a_completed_document(self):
        with self.assertRaises(DocumentError) as result:
            _run_parser('plan.pdf', b'fixture', worker=malformed)
        self.assertEqual(result.exception.code, 'document_parser_unavailable')

    def test_private_ocr_scratch_is_removed_after_a_failed_child(self):
        created = []
        original = tempfile.TemporaryDirectory
        def temporary(*args, **kwargs):
            directory = original(*args, **kwargs)
            created.append(Path(directory.name))
            return directory
        with patch('app.utils.document_process.tempfile.TemporaryDirectory', side_effect=temporary):
            with self.assertRaises(DocumentError):
                _run_parser('plan.pdf', b'private-fixture', worker=malformed)
        self.assertTrue(created)
        self.assertTrue(all(not directory.exists() for directory in created))


class AssessmentReadTests(unittest.TestCase):
    def test_section_does_not_ocr_embedded_question_graphics(self):
        from reportlab.pdfgen.canvas import Canvas
        from PIL import Image
        from app.utils.documents import extract_source
        data = io.BytesIO()
        doc = Canvas(data)
        doc.drawString(40, 700, "STAT 210 SEMESTER TEST - Session 1 2025/04/16")
        doc.drawString(40, 680, "Section 2 (Python)")
        doc.drawInlineImage(Image.new("RGB", (210, 180), "red"), 40, 330)
        doc.save()
        with patch("app.utils.documents.ocr", side_effect=AssertionError("unnecessary OCR")):
            src, notes = extract_source("test.pdf", data.getvalue(), assessment_only=True)
        self.assertIn("2025/04/16", src["text"])
        self.assertIn("searchable text only", notes[0])

    def test_grid_keeps_heading_and_splits_out_summary(self):
        from PIL import Image, ImageDraw
        from app.utils.documents import compact_grid, extract_source
        img = Image.new("RGB", (520, 320), "white")
        self.assertIsNone(compact_grid(img))
        draw = ImageDraw.Draw(img)
        draw.text((5, 20), "STAT210", fill="black")
        for y in range(36, 310, 20):
            draw.line((0, y, 519, y), fill="black")
        self.assertLess(compact_grid(img).crop((0,0,500,90)).getextrema()[0], 80)
        data = io.BytesIO()
        img.save(data, format="PNG")
        with patch("app.utils.documents.ocr", return_value="STAT210 March SU1-SU3 TEST 1") as reader:
            _, notes = extract_source("test.png", data.getvalue(), assessment_only=True)
            self.assertEqual(reader.call_args.kwargs, {"grid": True})
            self.assertIn("single-line", notes[0])
        with patch("app.utils.documents.ocr", side_effect=["no matches", "full text"]):
            src, _ = extract_source("test.png", data.getvalue(), assessment_only=True)
            self.assertEqual(src["text"], "full text")
