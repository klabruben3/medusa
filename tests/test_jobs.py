import asyncio
import unittest
from unittest.mock import AsyncMock, patch
import httpx
from app.main import app, active_jobs, extraction_jobs
from app.types.schema import ExtractionResult
from app.utils.documents import DocumentError
from test_pipeline import sample


class JobTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        active_jobs.clear()
        extraction_jobs.clear()
        self.client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")

    async def asyncTearDown(self):
        tasks = [j["task"] for j in extraction_jobs.values()]
        for task in tasks:
            if not task.done():
                task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        active_jobs.clear()
        extraction_jobs.clear()
        await self.client.aclose()

    async def test_assessment_brief_without_module_or_formula(self):
        from app.ai.generate_module import AssessmentDraft
        item = sample().assessments[0]
        item.score, item.completed = 9, True
        item.studyUnits = "Unit 3"
        response = AssessmentDraft(code="", assessments=[item], warnings=[], conflicts=[])
        with patch("app.main.authorize", new=AsyncMock(return_value="owner")), \
             patch("app.main.extract_source", return_value=({"text": "Unit 3"}, [])), \
             patch("app.ai.generate_module.collect_evidence", new=AsyncMock(return_value=({"grading": []}, []))), \
             patch("app.ai.generate_module.run_worker", new=AsyncMock(return_value=response)) as worker:
            invalid = await self.client.post("/extractions?scope=anything")
            self.assertEqual(invalid.status_code, 400)
            started = await self.client.post("/extractions?scope=assessments", files={"files": ("brief.pdf", b"fixture")})
            job_id = started.json()["jobId"]
            await extraction_jobs[job_id]["task"]
            result = (await self.client.get("/extractions/" + job_id)).json()["result"]
            self.assertFalse(started.json()["durable"])
            self.assertTrue(worker.await_args.kwargs["assessment_only"])
            self.assertNotIn("module", result)
            row = result["assessments"][0]
            self.assertEqual(row["studyUnits"], "Unit 3")
            self.assertNotIn("score", row)
            self.assertNotIn("completed", row)

    async def test_pdf_through_assessment_schema(self):
        import io
        from types import SimpleNamespace
        from reportlab.pdfgen import canvas
        from app.ai.generate_module import AssessmentDraft
        buf = io.BytesIO()
        pdf = canvas.Canvas(buf)
        pdf.drawString(36, 600, "ABC123 Test 2 - Units 3 to 5 - 20 percent - 40 marks")
        pdf.save()
        item = sample().assessments[0]
        item.name, item.studyUnits, item.weight, item.maxScore = "Test 2", "Units 3 to 5", 20, 40
        draft = AssessmentDraft(code="ABC123", assessments=[item], warnings=[], conflicts=[])
        async def complete(client, purpose, messages, schema, limit):
            self.assertIn("Units 3 to 5", messages[-1]["content"])
            self.assertEqual(schema["title"], "AssessmentDraft")
            msg = SimpleNamespace(content=draft.model_dump_json())
            return SimpleNamespace(choices=[SimpleNamespace(finish_reason="stop", message=msg)])
        with patch("app.main.authorize", new=AsyncMock(return_value="owner")), patch("app.ai.generate_module.complete", new=complete):
            started = await self.client.post("/extractions?scope=assessments", files={"files": ("test.pdf", buf.getvalue(), "application/pdf")})
            job_id = started.json()["jobId"]
            await extraction_jobs[job_id]["task"]
            result = (await self.client.get("/extractions/" + job_id)).json()["result"]
            self.assertEqual(result["assessments"][0]["weight"], 20)

    async def test_owner_polling_no_extra_quota_and_upload_cleanup(self):
        handles = []
        async def process(files, job_id):
            handles.extend(f.file for f in files)
            return ExtractionResult(module=sample())
        with patch("app.main.authorize", new=AsyncMock(return_value="owner")) as auth, patch("app.main.process_documents", side_effect=process):
            started = await self.client.post("/extractions", files={"files": ("x.pdf", b"fixture")})
            self.assertEqual(started.status_code, 202, started.text)
            job_id = started.json()["jobId"]
            await extraction_jobs[job_id]["task"]
            polled = await self.client.get("/extractions/" + job_id)
            self.assertEqual(polled.json()["status"], "completed")
            self.assertEqual(polled.json()["result"]["module"]["code"], "ABC123")
            self.assertEqual(sum(c.kwargs.get("consume_quota", True) for c in auth.call_args_list), 1)
            self.assertTrue(all(h.closed for h in handles))
            self.assertNotIn("owner", active_jobs)
            auth.return_value = "different-user"
            denied = await self.client.get("/extractions/" + job_id)
            self.assertEqual(denied.status_code, 404)
            self.assertNotIn("ABC123", denied.text)

    async def test_failure_closes_upload_and_preserves_safe_error(self):
        handles = []
        async def process(files, job_id):
            handles.extend(f.file for f in files)
            raise DocumentError("Missing facts", 422, "missing_facts")
        with patch("app.main.authorize", new=AsyncMock(return_value="owner")), patch("app.main.process_documents", side_effect=process):
            started = await self.client.post("/extractions", files={"files": ("x.pdf", b"fixture")})
            job_id = started.json()["jobId"]
            await extraction_jobs[job_id]["task"]
            result = await self.client.get("/extractions/" + job_id)
            self.assertEqual(result.json()["error"]["code"], "missing_facts")
            self.assertTrue(all(h.closed for h in handles))

    async def test_busy_request_cannot_release_existing_admission(self):
        active_jobs.add("owner")
        with patch("app.main.authorize", new=AsyncMock(return_value="owner")) as auth:
            response = await self.client.post("/extractions", files={"files": ("x.pdf", b"fixture")})
            self.assertEqual(response.status_code, 429)
            self.assertIn("owner", active_jobs)
            self.assertEqual(auth.await_count, 1)
            self.assertFalse(auth.call_args.kwargs["consume_quota"])

    async def test_grading_issues_are_available_only_to_job_owner(self):
        failure = DocumentError('Review grading rules.', 422, 'invalid_grading')
        failure.issues = [dict(code='participation_weights', message='Participation weights must total 100%.')]
        with patch('app.main.authorize', new=AsyncMock(return_value='owner')) as auth, patch('app.main.process_documents', new=AsyncMock(side_effect=failure)):
            started = await self.client.post('/extractions', files={'files': ('x.pdf', b'fixture')})
            job_id = started.json()['jobId']
            await extraction_jobs[job_id]['task']
            result = await self.client.get('/extractions/' + job_id)
            self.assertEqual(result.json()['error']['issues'], failure.issues)
            auth.return_value = 'other-user'
            denied = await self.client.get('/extractions/' + job_id)
            self.assertEqual(denied.status_code, 404)
            self.assertNotIn('participation_weights', denied.text)

    async def test_restart_or_unknown_job_is_explicit(self):
        with patch("app.main.authorize", new=AsyncMock(return_value="owner")):
            response = await self.client.get("/extractions/unknown")
            self.assertEqual(response.status_code, 404)
            self.assertEqual(response.json()["code"], "job_not_found")

    async def test_durable_completion_stays_server_side_and_failure_preserves_polling(self):
        handles = []
        async def process(files, job_id):
            handles.extend(f.file for f in files)
            return ExtractionResult(module=sample())
        async def admit(request, job_id, count):
            return {"id": job_id, "proof": "private-fixture-capability"}
        async def complete(job):
            self.assertTrue(all(handle.closed for handle in handles))
            self.assertEqual(job["status"], "completed")
            return completion_available
        with patch("app.main.authorize", new=AsyncMock(return_value="owner")) as auth, patch("app.main.process_documents", side_effect=process), patch("app.main.job_journal.start", new=AsyncMock(side_effect=admit)) as start, patch("app.main.job_journal.finish", new=AsyncMock(side_effect=complete)) as finish:
            for completion_available in (True, False):
                response = await self.client.post("/extractions", files={"files": ("x.pdf", b"fixture")})
                self.assertEqual(response.status_code, 202)
                self.assertTrue(response.json()["durable"])
                self.assertNotIn("private-fixture", response.text)
                job_id = response.json()["jobId"]
                await extraction_jobs[job_id]["task"]
                polled = await self.client.get("/extractions/" + job_id)
                self.assertEqual(polled.json()["status"], "completed")
                self.assertNotIn("private-fixture", polled.text)
                self.assertNotIn("journal", polled.text)
                self.assertNotIn("owner", active_jobs)
            self.assertEqual(start.await_count, 2)
            self.assertEqual(finish.await_count, 2)
            self.assertEqual(sum(call.kwargs.get("consume_quota", True) for call in auth.call_args_list), 2)
