import unittest
from app.ai.reconcile import reconcile
from app.utils.documents import DocumentError


def guide():
    return {"guide": dict(code="MATH123", name="Maths", year=2026, evidence=[4], pages=20,
        unreadable=0, thresholds=dict(participationMin=40,examMin=40,finalMin=50),weights=[50,50])}


def plan(text="MATH123 2026\nMonday 13-Jul Lecture\n16:15-17:45 TEST 1 (LE_SU 2.1 - 2.2)"):
    return {"pages":[(1,text)],"blocks":[],"text":text}


class ReconcileTests(unittest.TestCase):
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
