import io
import shutil
import os
import unittest
from unittest.mock import AsyncMock, patch
from reportlab.pdfgen.canvas import Canvas
import httpx
from app.main import app, active_jobs
from app.utils.documents import DocumentError
from PIL import Image


def sample_page():
    stream = io.BytesIO()
    pdf = Canvas(stream)
    pdf.setFont("Helvetica", 24)
    pdf.drawString(45, 720, "Review photosynthesis before class")
    pdf.save()
    return stream.getvalue()


class IrisAttachments(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")
        self.addAsyncCleanup(self.client.aclose)
        self.auth = self.enterContext(patch("app.main.authorize", AsyncMock(return_value="student")))
        self.model = self.enterContext(patch("app.main.create_module", AsyncMock()))
        self.addCleanup(self.model.assert_not_called)
        self.addCleanup(active_jobs.clear)

    async def send(self, content, mime="image/jpeg"):
        return await self.client.post("/iris/attachments/text", content=content, headers={"Content-Type": mime})

    async def test_auth_before_file(self):
        self.auth.side_effect = DocumentError("expired", 401, "unauthorized")
        with patch("app.main.extract_source") as parser:
            self.assertEqual((await self.send(b"x")).status_code, 401)
            parser.assert_not_called()

    async def test_reject_and_cleanup(self):
        self.assertEqual((await self.send(b"x", "text/html")).status_code, 415)
        self.assertEqual((await self.send(b"")).status_code, 422)
        with patch("app.main.IRIS_MAX_BYTES", 4):
            self.assertEqual((await self.send(b"12345")).status_code, 413)
        self.assertFalse(active_jobs)
        active_jobs.add("student")
        self.assertEqual((await self.send(b"x")).status_code, 429)
        self.assertIn("student", active_jobs)

    async def test_review_limit_and_privacy(self):
        with patch("app.main.extract_source", return_value=({"text": "a"*8001}, ["private"])) as parser:
            response = await self.send(b"data", "image/png")
            parser.assert_called_once_with("page.png", b"data", "image/png")
        self.assertEqual(response.json(), {"text": "a"*8000, "truncated": True, "review": True})
        self.assertIn("no-store", response.headers["cache-control"])
        self.assertFalse(active_jobs)

    async def test_real_pdf(self):
        response = await self.send(sample_page(), "application/pdf")
        self.assertEqual(response.status_code, 200, response.text)
        self.assertIn("photosynthesis", response.json()["text"])

    async def test_bad_photo(self):
        response = await self.send(b"not an image")
        self.assertIn(response.status_code, (415, 422))
        self.assertNotIn("not an image", response.text)
        self.assertFalse(active_jobs)

    async def test_photo_reader(self):
        from app.utils.documents import extract_source
        page = io.BytesIO()
        Image.new("RGB", (1024, 480), "white").save(page, "PNG")
        with patch("app.main.extract_source", extract_source), patch(
            "app.utils.documents.ocr", return_value="Cell division and DNA"
        ) as recognize:
            response = await self.send(page.getvalue(), "image/png")
        recognize.assert_called_once()
        self.assertEqual(response.json()["text"], "Cell division and DNA")
        self.assertTrue(response.json()["review"])

    @unittest.skipUnless(shutil.which(os.getenv("TESSERACT_CMD", "tesseract")), "Tesseract required")
    async def test_optical_text(self):
        import pdfplumber
        with pdfplumber.open(io.BytesIO(sample_page())) as pdf:
            image = pdf.pages[0].to_image(resolution=150).original
            data = io.BytesIO()
            image.save(data, "JPEG")
        response = await self.send(data.getvalue(), "image/jpeg")
        self.assertIn("photosynthesis", response.json()["text"].lower())
