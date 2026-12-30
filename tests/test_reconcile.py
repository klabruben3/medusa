import unittest
from app.ai.reconcile import reconcile
from app.utils.documents import DocumentError


def guide():
    return {"guide": dict(code="MATH123", name="Maths", year=2026, evidence=[4], pages=20,
        unreadable=0, thresholds=dict(participationMin=40,examMin=40,finalMin=50),weights=[50,50])}


def plan(text="MATH123 2026\nMonday 13-Jul Lecture\n16:15-17:45 TEST 1 (LE_SU 2.1 - 2.2)"):
    return {"pages":[(1,text)],"blocks":[],"text":text}


class ReconcileTests(unittest.TestCase):
    def test_group_timetables_omit_disputed_slots(self):
        pages = [(i, f"MATH123 2025 (PM_{i})\n18-Feb Lecture\n{t}-17:45 TUT + TEST 2 (LE/SU 1.1 - 1.4)") for i,t in [(1,"09:15"),(2,"16:15")]]
        result = reconcile([{"pages":pages,"blocks":[],"text":pages[0][1]}],True)
        self.assertEqual(len(result.assessments),1)
        self.assertEqual(result.assessments[0].date,"2025-02-18")
        self.assertIsNone(result.assessments[0].time)

    def test_assessment_specific_marks(self):
        for label, expected in [("20",20), ("20%",-1), ("20 Maximum marks: 25",-1), ("20/50",-1)]:
            source = plan(f"""QAVR627 Document import verification
Semester, 1 February 2026 - 30 November 2026
Assessment 1: [50%] Maximum marks: {label}
Assessment 2: [50%] Maximum marks: 40
Module mark calculation: Assessment 1 (50%) + Assessment 2 (50%)
Complete a minimum of 60% of all assessments and achieve a final module mark of at least 50% to pass QAVR627.""")
            for scope in (True,False):
                r = reconcile([source],scope)
                rows = r.assessments if scope else r.module.assessments
                self.assertEqual([a.maxScore for a in rows], [expected,40])

    def test_guide_with_schedule_and_supplement(self):
        supplement=plan("MATH123 General Information 2026\nSemester Start: 2026-07-01\nSemester End: 2026-11-30\nLecturer: Dr Example")
        for src in ([guide(),plan(),supplement],[supplement,plan(),guide(),plan()]):
            m=reconcile(src,False).module
            self.assertEqual((m.semesterStart,m.lecturer,m.addedYear),("2026-07-01","Dr Example",2026))
            a,=m.assessments
            self.assertEqual((a.name,a.date,a.time,a.studyUnits,a.maxScore),("Class Test 1","2026-07-13","16:15","2.1 - 2.2",-1))

    def test_conflicts(self):
        for s in ("STAT123 2026\n13-Jul TEST 2","MATH123 2025\n13-Jul TEST 1",
                  "MATH123 2026\n14-Jul TEST 1","unknown"):
            with self.assertRaises(DocumentError):
                reconcile([guide(),plan(),plan(s)],False)

    def test_paper_and_plan(self):
        obj={"paper":"Class Test 1 Module code MATH123 Date: 13/07/2026 Max: 25 Time: 16:15"}
        a,=reconcile([obj,plan()],True).assessments
        self.assertEqual((a.date,a.time,a.maxScore,a.studyUnits),("2026-07-13","16:15",25,"2.1 - 2.2"))
        self.assertIsNone(reconcile([{"paper":"Mock "+obj["paper"]}],True))

    def test_deadline(self):
        a,=reconcile([plan("MATH123 Assessment plan 2026\nAssessment 1: Available: 1 July Deadline: 20 July @23:55 [15%]")],True).assessments
        self.assertEqual((a.date,a.dateAvailable,a.weight,a.time),("2026-07-20","2026-07-01",15,"23:55"))

    def test_weighted_plan(self):
        text = ("ABCD 123 2026 Semester 10 February – 20 May 2026\n"
                "Assessment 1: Essay [60%] Available: 12 March Deadline: 20 March\n"
                "Assessment 2: Portfolio [40%]\n"
                "Module mark calculation: Assessment 1 (60%) + Assessment 2 (40%)\n"
                "Complete a minimum of 80% of all assessments and achieve a final module mark "
                "of at least 50% to pass ABCD 123.")
        result = reconcile([plan(text)], False)
        self.assertEqual(result.module.passRequirements.minimumCompletionPercent, 80)
        first, second = result.module.assessments
        self.assertEqual((first.date, first.weight, first.maxScore), ("2026-03-20",60,-1))
        self.assertIsNone(second.date)
        with self.assertRaises(DocumentError):
            reconcile([plan(text.replace("60%", "30%", 1))], False)

    def test_sept_and_duration(self):
        src = plan("ABCD123 2026\n01-Sept Lecture\n10:00-12:00 TEST 2 (LE/SU 3-4)")
        header = {"paper":"ABCD123 Class Test 2 Duration/Tydsduur: 90 minutes 01/09/2026 Marks: 30"}
        item, = reconcile([src, header], True).assessments
        self.assertEqual((item.duration, item.maxScore, item.studyUnits), ("90 min",30,"3-4"))

    def test_optional_image_ocr_failure(self):
        from app.utils.documents import extract_source
        from reportlab.pdfgen.canvas import Canvas
        from reportlab.lib.utils import ImageReader
        from PIL import Image
        from unittest.mock import patch
        import io
        stream = io.BytesIO()
        canvas = Canvas(stream)
        canvas.drawString(20,700,"ABCD123 assessment plan 2026. See the timetable and check all dates with the department.")
        canvas.drawImage(ImageReader(Image.new("RGB",(200,200),"red")),20,200,200,200)
        canvas.showPage()
        canvas.showPage()
        canvas.drawImage(ImageReader(Image.new("RGB",(200,200),"red")),20,200,200,200)
        canvas.save()
        unavailable = DocumentError("No engine",503,"ocr_unavailable")
        with patch("app.utils.documents.ocr",side_effect=unavailable):
            src, notes = extract_source("test.pdf",stream.getvalue(),guide_review=True,assessment_only=True)
            self.assertIn("ABCD123",src["text"])
            self.assertTrue(any("Page 3 could not be read" in note for note in notes))
            self.assertTrue(any("blank page 2" in note for note in notes))
            self.assertTrue(any("unread images" in note for note in notes))
            with self.assertRaises(DocumentError):
                extract_source("test.pdf",stream.getvalue())
