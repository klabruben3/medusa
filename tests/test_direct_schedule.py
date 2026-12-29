import json
import unittest
from unittest.mock import AsyncMock, patch
from app.ai.direct_schedule import direct_schedule
from app.utils.documents import DocumentError


def sources(header, rows):
    return [{"text": header, "blocks": [
        {"type": "text", "content": header},
        {"type": "table", "content": json.dumps({"rows": rows})}]}]


class DirectTests(unittest.IsolatedAsyncioTestCase):
    def test_window_and_deadline(self):
        data = sources("Planning Schedule ABC123 2026", [
            ["1", "2 – 6 March", "", "", "CT1 (2.3)\n& WA (2.4)", ""],
            ["Quiz 1: SU 9 (Friday, 6 Mar)"]])
        a,b,c = direct_schedule(data, True).assessments
        self.assertEqual((a.dateAvailable, a.dateEnd, a.date), ("2026-03-02", "2026-03-06", None))
        self.assertEqual((b.name,b.weight,b.maxScore), ("Assignment 1",-1,-1))
        self.assertEqual((c.date,c.studyUnits), ("2026-03-06","9"))
        self.assertIsNone(direct_schedule(data,False))
        self.assertIsNone(direct_schedule(data*2,True))

    def test_ambiguous_and_invalid_sources(self):
        for heading in ["ABC123", "ABC123 2026 2027", "ABC123 DEF123 2026"]:
            self.assertIsNone(direct_schedule(sources("Time Schedule "+heading,
                              [["1","1 - 4 Feb","","","WA (2)"]]),True))
        self.assertIsNone(direct_schedule(sources("Planning Schedule ABC123 2026",
                          [["Quiz 2: SU 4 (Monday, 30 Feb)"]]),True))

    def test_weighted_information_guide(self):
        data=sources("ABC123 - Algebra: Information Document 2026\nPrerequisites: ABC111.\n"
                     "Participation Mark 100% = (Tutorial Tests 10%) + (Semester Test 50%) + (Big Tests 40%).\n"
                     "Final Module Mark = (PM x 50%) + (Exam x 50%).",
                     [["Week 1","1 Feb - 4 Feb","","Big Test: Weeks 1-2","",""],
                      ["","","","(20%)"],["","1 Mar - 5 Mar","","Test: Weeks 1-4 (50%)"],
                      ["Week 8","2 Apr - 5 Apr","","Test: Week 5-7 (20%)"],
                      ["","1 Jun - 4 Jun","","Exam 1"]])
        m=direct_schedule(data,False).module
        self.assertEqual([a.weight for a in m.assessments],[10,50,20,20])
        self.assertEqual(m.assessments[-1].dateEnd,"2026-04-05")
        self.assertEqual(m.participationFormula.minimumToPass,0)
        self.assertIsNone(m.examDate)
        self.assertEqual(m.examOpportunities[0].start,"2026-06-01")

    async def test_review_refusal_only_uses_local_schedule(self):
        from app.main import process_documents
        from types import SimpleNamespace
        file=SimpleNamespace(read=AsyncMock(return_value=b"test"),filename="a.pdf",content_type="application/pdf")
        data=sources("Planning Schedule ABC123 2026",[["Quiz 1: SU 1 (Friday, 6 Mar)"]])[0]
        for b in data["blocks"]:
            b.update(page=1,metadata={"origin":"native"})
        with patch("app.main.blocking_job",new=AsyncMock(return_value=(data,[]))),patch(
            "app.main.create_assessments",new=AsyncMock(side_effect=DocumentError("blocked",503,"provider_review_required"))):
            result=await process_documents([file],assessment_only=True)
            self.assertEqual(result.assessments[0].date,"2026-03-06")


    def test_edition_and_thresholds_without_invented_dates(self):
        cover = ("STAT 210 PEC INTRODUCTION TO STATISTICS Faculty of Science 2025 edition. "
                 "final module mark of at least 50% Participation mark: A minimum of 40% "
                 "to obtain admission Examination sub-minimum: 35%")
        result = direct_schedule([{"text":cover}], False).module
        self.assertEqual((result.code, result.addedYear, result.semesterEnd), ("STAT210", 2025, ""))
        self.assertEqual(result.passRequirements.examMin, 35)
        self.assertIsNone(direct_schedule([{"text":cover + " 2024 edition"}], False))

    def test_section_and_units(self):
        paper = "STAT 210 SEMESTER TEST - Session 2 2025/04/16 Page 1 of 3 Section 2 (Python)"
        row = direct_schedule([{"text":paper}], True).assessments[0]
        self.assertEqual((row.date, row.maxScore, row.weight), ("2025-04-16", -1, -1))
        for s in [paper + " MATH305", paper.replace("04/16", "02/30")]:
            self.assertIsNone(direct_schedule([{"text":s}], True))
        plan = "STAT210 March SU1-SU3 TEST 1 April SU4-SU6 TEST 2"
        rows = direct_schedule([{"text":plan}], True).assessments
        self.assertEqual(len(rows), 2)
        self.assertIsNone(rows[0].date)
        self.assertIsNone(direct_schedule([{"text":plan + " May SU5-SU8 TEST 1"}], True))

    def test_grid_numeric_ocr_confusion_keeps_source_for_review(self):
        source = "STAT210\nMarch SU1-SU3 TEST 1\nApril SU4—SUG TEST 2\nMay SU7-SUB TEST 3"
        draft = direct_schedule([{"text":source}], True)
        self.assertEqual([x.studyUnits for x in draft.assessments], ["SU1–SU3", "SU4–SU6", "SU7–SU8"])
        self.assertTrue(any("SU4—SUG" in note for note in draft.warnings))

    def test_unclear_range_never_overwrites_study_units(self):
        source = "STAT210\nApril $U4-SU6 TEST 2\nMay SU?-SU3 TEST 3"
        draft = direct_schedule([{"text":source}], True)
        self.assertEqual([x.studyUnits for x in draft.assessments], ["SU4–SU6", None])
        self.assertTrue(any("unclear" in note for note in draft.warnings))

    def test_afrikaans_edition_uses_the_edition_not_review_date(self):
        cover = ("STAT 210 PAC INLEIDING TOT STATISTIEK Fakulteit Wetenskap "
                 "2025-uitgawe. Hersieningsdatum 2024. finale modulepunt van ten minste 50% "
                 "Deelnamepunt: minimum van 40% om toelating Eksamen-subminimum: 40%")
        mod = direct_schedule([{"text":cover}], False).module
        self.assertEqual((mod.addedYear, mod.name, mod.passRequirements.examMin),
                         (2025, "Inleiding Tot Statistiek", 40))

    def test_bilingual_work_schedule_does_not_duplicate_translations(self):
        row = ["28/07 – 01/08", "", "3", "", "Klastoets 1: 1.6 Class Test 1: 1.6"]
        draft = direct_schedule(sources("STAT210 Work Schedule 2025", [row]), True)
        self.assertEqual(len(draft.assessments), 1)
        test = draft.assessments[0]
        self.assertEqual((test.name, test.dateAvailable, test.dateEnd, test.studyUnits),
                         ("Class Test 1", "2025-07-28", "2025-08-01", "1.6"))
        row[0] = "28/07 – 01/07"
        self.assertIsNone(direct_schedule(sources("STAT210 Work Schedule 2025", [row]), True))
