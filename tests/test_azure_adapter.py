import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch
from uuid import uuid4
import httpx
from app import main
from app.ai import azure_ocr as azure
from app.ai.azure_layout import proposal
from app.ai.document_proposals import Target
from app.utils.documents import DocumentError


def result(*pages):
    return dict(status="succeeded", analyzeResult=dict(modelId="prebuilt-layout", pages=[
        dict(pageNumber=i, lines=[dict(content=x) for x in lines])
        for i, lines in enumerate(pages, 1)]))


class Azure(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        env = patch.dict(os.environ, dict(AZURE_OCR_KEY="fake", AZURE_OCR_OWNER="qa",
            AZURE_OCR_LEDGER=str(Path(folder.name)/"cap.db"), ACADEMIQ_AZURE_MODE="synthetic-f0"))
        env.start()
        self.addCleanup(env.stop)
        self.target = Target("qa", str(uuid4()), str(uuid4()), "identity")
        self.lines = ["ART101", "Art History", "Study period begins Monday"]

    def test_conflict(self):
        for pages in [([*self.lines], ["AB123 | Other"]), (["ART101"], self.lines[1:]),
                      (self.lines[:2],)]:
            p = proposal(self.target, "test", len(pages), result(*pages))
            self.assertIsNone(p["identity"]["module_code"]["value"])

    async def test_block(self):
        with self.assertRaises(DocumentError):
            azure.configuration("wrong")
        with patch.dict(os.environ, {"ACADEMIQ_AZURE_MODE": ""}), self.assertRaises(DocumentError):
            azure.configuration("qa")
        with self.assertRaises(DocumentError):
            await azure.extract(self.target,b"unknown")
        def redirect(req):
            self.assertEqual(req.method,"POST")
            return httpx.Response(202, headers={"Operation-Location":"https://example.invalid/foo"})
        with self.assertRaises(ValueError):
            await azure.submit(b"x",httpx.MockTransport(redirect))

    async def test_job(self):
        data=b"%PDF-test"
        digest=azure.hashlib.sha256(data).hexdigest()
        def handler(req):
            self.assertEqual(req.headers["Ocp-Apim-Subscription-Key"],"fake")
            if req.method=="POST":
                self.assertEqual(str(req.url),azure.URL)
                return httpx.Response(202,headers={"Operation-Location":azure.BASE+azure.MODEL+"/analyzeResults/abc"})
            return httpx.Response(200,json=result(self.lines))
        submit=azure.submit
        async def offline(payload,transport):
            with patch.object(azure.asyncio,"sleep",AsyncMock()):
                return await submit(payload,httpx.MockTransport(handler))
        auth=AsyncMock(return_value="qa")
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app),base_url="http://local") as cl:
            with patch.object(main,"authorize",auth),patch.object(azure,"submit",offline),patch.dict(azure.TRIAL,{digest:["trial.pdf",1]}):
                response=await cl.post("/document-proposals",params=dict(provider="azure",draft=self.target.draft,scope="identity",request_id=self.target.job),files={"files":("trial.pdf",data,"application/pdf")})
                self.assertEqual(response.status_code,202,response.text)
                job=response.json()["jobId"]
                await main.extraction_jobs[job]["task"]
                url="/extractions/"+job
                body=(await cl.get(url)).json()
                self.assertEqual(body["status"],"completed",body)
                self.assertNotIn("assessments",body["result"])
                self.assertEqual(body["result"]["identity"]["module_code"]["value"],"ART101")
                auth.return_value="other"
                self.assertEqual((await cl.get(url)).status_code,404)
                with self.assertRaises(DocumentError) as err:
                    await azure.extract(self.target,data)
                self.assertEqual(err.exception.status,409)

    def test_guide_scope_and_page_limits(self):
        digest = "a" * 64
        with patch.dict(os.environ, {"AZURE_GUIDE_SHA256": digest}):
            self.assertFalse(azure.approved_guide(digest, "identity"))
            self.assertFalse(azure.approved_guide("b" * 64, "full"))
            self.assertTrue(azure.approved_guide(digest, "full"))
        with patch.dict(os.environ, {"AZURE_GUIDE_SHA256": ",".join([digest]*3)}):
            self.assertFalse(azure.approved_guide(digest, "full"))
        target = Target("qa", "session", "draft", "full")
        self.assertEqual(azure.guide_result(target, result(["a"], ["b"]))["guidePages"], [["a"], ["b"]])
        for pages in [(["a"],), (["a"], []), (["a"], ["b"], ["c"])]:
            with self.assertRaises(ValueError):
                azure.guide_result(target, result(*pages))
