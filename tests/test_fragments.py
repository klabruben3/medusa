import unittest
from app.ai.reconcile import reconcile
from app.utils.documents import DocumentError


def sheet(text):
    return {"pages":[(1,text)], "text":text, "blocks":[]}


class PartialTests(unittest.TestCase):
    def test_distinct_sources_and_order(self):
        a=sheet("MATH123 Tutorial 4 2026 Max: 30 Weight: 12%")
        b=sheet("MATH123 Tutorial 4 2026 Due: 2026-04-06 Study units 2-3")
        for sources,mark,day in [([a,b],1,2),([b,a],2,1)]:
            draft=reconcile(sources,True)
            item,=draft.assessments
            self.assertEqual((item.maxScore,item.date,item.weight,item.studyUnits),(30,"2026-04-06",12,"2-3"))
            refs=draft.evidence[item.id]
            self.assertEqual(refs.sources["maxScore"],[mark])
            self.assertEqual(refs.sources["date"],[day])
            self.assertFalse(refs.needsDate)

    def test_partial_module(self):
        d=reconcile([sheet("MATH123 Tutorial 4 Max: 15")],False)
        self.assertTrue(d.incomplete)
        self.assertEqual((d.module.addedYear,d.module.name,d.module.participationFormula.minimumToPass),(0,"",-1))
        self.assertEqual(d.module.assessments[0].weight,-1)

    def test_no_transfer(self):
        base=sheet("MATH123 Tutorial 1 2026 Max: 25")
        for text in ("MATH123 Tutorial 1 2025", "MATH123 Tutorial 1", "MATH123 Tutorial 1 2026 Max: 12",
                     "MATH124 Tutorial 1 2026", "Tutorial 1 2026"):
            with self.subTest(text=text), self.assertRaises(DocumentError):
                reconcile([base,sheet(text)],True)
        result=reconcile([base,sheet("MATH123 Tutorial 2 2026 Weight: 20%")],True)
        self.assertEqual(result.assessments[0].weight,-1)
        self.assertEqual(result.assessments[1].maxScore,-1)

    def test_mock_and_inconsistent_exam(self):
        self.assertIsNone(reconcile([sheet("MATH123 Mock Test 2 2026")],True))
        with self.assertRaises(DocumentError):
            reconcile([{"paper":"MATH123 1st Exam Opportunity 2026 Total: 70 marks 2nd Exam Opportunity"}],True)

    def test_bilingual_and_no_inferred_day(self):
        d=reconcile([sheet("MATH123 Tutorial/Tutoriaal 3 September 2026\nStudy units 2.1 to 3.2. Bring complete answers.")],True)
        self.assertTrue(d.evidence[d.assessments[0].id].needsDate)
        self.assertEqual(d.assessments[0].studyUnits,"2.1-3.2")
        self.assertIsNone(d.assessments[0].date)

    def test_conflicting_years_leave_units_and_no_date(self):
        result=reconcile([sheet("MATH123 Tutorial3/Tutoriaal3 08/09/2026\nStudy units 4.1 to 4.7,\n1. Feedback 2025")],True)
        item,=result.assessments
        self.assertIsNone(item.date)
        self.assertEqual(item.studyUnits,"4.1-4.7")
        self.assertIsNone(result.evidence[item.id].year)

    def test_same_title_different_year_or_type(self):
        with self.assertRaises(DocumentError):
            reconcile([sheet("MATH123 Tutorial 1 2026 Max: 25"),sheet("MATH123 Tutorial 1 2025 Max: 25")],True)
        with self.assertRaises(DocumentError) as err:
            reconcile([sheet("MATH123 Tutorial 1 2026\nMemorandum")],True)
        self.assertEqual(err.exception.code,"reference_only")
