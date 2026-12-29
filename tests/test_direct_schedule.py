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

    def test_study_guide_prerequisites_and_parenthesized_marks(self):
        guide = ("ABCD123 APPLIED MATHEMATICS Natural and Agricultural Sciences Study guide compiled by: "
                 "Staff 2026 edition. Review date 2025. Prerequisites MATH111, PHYS111 Additional resources "
                 "final module mark of at least 50% Each of the following marks will be 50% of the final mark: "
                 "• Participation mark (A minimum of 40% to obtain admission to the examination.) "
                 "• Examination mark (Sub minimum of 35%)")
        module = direct_schedule([{"text": guide}], False).module
        self.assertEqual((module.code, module.name, module.addedYear), ("ABCD123", "Applied Mathematics", 2026))
        req = module.passRequirements
        self.assertEqual((req.participationMin, req.examMin, req.finalMin), (40, 35, 50))
        self.assertEqual((module.finalMarkFormula.participationWeight, module.finalMarkFormula.examWeight), (50, 50))
        self.assertFalse(module.assessments or module.semesterStart or module.semesterEnd)
        row = ["", "Prerequisites", "", "MATH111, PHYS111", "", ""]
        native = guide.replace("Prerequisites MATH111, PHYS111", json.dumps({"rows": [row]}))
        self.assertEqual(direct_schedule([{"text": native}], False).module, module)
        self.assertIsNone(direct_schedule([{"text": native.replace("Prerequisites", "Courses")}], False))
        for tail in (" PHYS111", " 2024 edition", " Examination sub-minimum: 45%"):
            self.assertIsNone(direct_schedule([{"text": guide + tail}], False))
        self.assertIsNone(direct_schedule([{"text": guide}], True))
        self.assertIsNone(direct_schedule([{"text": guide.replace("will be 50%", "will be 60%")}], False).module.finalMarkFormula)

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

    def test_reordered_guide_and_rules(self):
        header = "\n".join(["STAT 210", "Module title: Sampling methods", "Lecturer: Dr Example",
                            "Email: example@example.org", "Office: A12", "Consultation hours: Tue 10",
                            "Semester start: 2027-02-01", "Semester end: 2027-05-31",
                            "Exam admission: 40%", "Exam subminimum: 35%", "Final minimum: 50%",
                            "Final module mark: 55% PM + 45% exam"])
        cols = ["Marks", "Activity", "Units", "Weight (%)", "Deadline"]
        a = ["25", "Quiz 1", "2", "12,5%", "10 Mar 2027"]
        b = ["75", "Practical 1", "3-4", "87.5%", "2027-03-21"]
        data = sources(header, [cols, a, cols, b])
        m = direct_schedule(data, False).module
        self.assertEqual((m.code, m.lecturer, m.office, m.email, m.consultationHours),
                         ("STAT210", "Dr Example", "A12", "example@example.org", "Tue 10"))
        self.assertEqual([c.weight for c in m.participationFormula.components], [12.5, 87.5])
        self.assertEqual([c.componentId for c in m.participationFormula.components], [i.id for i in m.assessments])
        self.assertEqual((m.finalMarkFormula.participationWeight, m.finalMarkFormula.examWeight), (55, 45))
        rules = m.passRequirements
        self.assertEqual((rules.participationMin, rules.examMin, rules.finalMin), (40, 35, 50))
        for bad in [header + "\nLecturer: Different", header.replace("55%", "54%"),
                    header + "\nABC123", header.replace("40%", "140%")]:
            self.assertIsNone(direct_schedule(sources(bad, [cols, a, b]), False))
        for rows in [[a, a], [a], [a, b[:-1]], [a, b[:-1]+["2027-06-12"]]]:
            self.assertIsNone(direct_schedule(sources(header, [cols]+rows), False))

    def test_scan_alignment_and_missing_year(self):
        text = "Assessment   Date   Total marks   Study units\nAssignment 3   18 April 2027   80   3-6"
        data = sources("SCI215", [])
        block = data[0]["blocks"][1]
        block.update(metadata={"origin": "ocr"}, content=text)
        a, = direct_schedule(data, True).assessments
        self.assertEqual((a.name, a.date, a.maxScore, a.weight, a.studyUnits),
                         ("Assignment 3", "2027-04-18", 80, -1, "3-6"))
        for bad in [text.replace(" 2027", ""), text.replace("18 April", "31 April"),
                    text.replace("80", "8O"), text.replace("Date", "Date   Date")]:
            block["content"] = bad
            self.assertIsNone(direct_schedule(data, True))

    async def test_unreviewed_account_never_opens_client_even_without_key(self):
        from app.ai.generate_module import create_assessments, create_module
        with patch.dict("os.environ", {}, clear=True), patch("app.ai.generate_module.AsyncGroq") as client:
            for extract in (create_module, create_assessments):
                with self.assertRaises(DocumentError) as error:
                    await extract([])
                self.assertEqual(error.exception.code, "provider_review_required")
            client.assert_not_called()
