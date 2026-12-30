import unittest
from unittest.mock import patch
from app.ai.marking import table_total, verified_maximum, TableConflict, cover_evidence
from app.ai.reconcile import reconcile
from app.utils.documents import DocumentError
from app.utils.ink_header import consensus, labels
from app.utils.local_ink import read_lines


class MarkingTests(unittest.TestCase):
    def test_layouts(self):
        for row in ["Totaal / Total 2 10 8 20 Punt / Mark",
                    "Totaal/\n2 10 8 20\nTotal\nPunt/",
                    "20 Total/ 2 10 8 Totaal Examiner Mark",
                    "20 Total/ Totaal 2 10 8 Examiner Mark"]:
            self.assertEqual(table_total(row),20)

    def test_inconsistent_and_irrelevant_marks(self):
        with self.assertRaises(TableConflict):
            verified_maximum("Totaal / Total 5 10 15 Punt",25)
        with self.assertRaises(TableConflict):
            table_total("Totaal/Total 5 10 17 Punt")
        for note in ("Question 1 [5 marks]", "Score 8/10", "Signed 10", "Question 1 2 3 4 10"):
            self.assertNotIn("maximum",cover_evidence({"text":note}))

    def test_disputed_paper_keeps_identity_only(self):
        paper={"paper":"MATH123 Exam 1st opp Total/ Totaal 5 4 10 Mark"}
        draft=reconcile([paper],True)
        self.assertEqual(draft.assessments[0].name,"Exam 1")
        self.assertEqual(draft.assessments[0].maxScore,-1)
        with self.assertRaises(DocumentError):
            reconcile([paper,paper],True)

    def test_reference_blocked(self):
        for s in [{"text":"MATH123 Class Test 1 2024\nMemorandum"},
                  {"filename":"quiz_3_memo.pdf","text":"MATH123 Quiz 3 2024"}]:
            with self.assertRaises(DocumentError) as e:
                reconcile([s],True)
            self.assertEqual(e.exception.code,"reference_only")

    def test_no_guessing_from_bad_scans(self):
        self.assertEqual(consensus(["Class 3", "Class 4","Class 3"]),{})
        self.assertEqual(consensus(["Class 3", "Class 3"]),{"number":3})
        self.assertEqual(consensus(["MTHSIII","MTHSIII"]),{})
        self.assertNotIn("maximum",labels("Class 1 Question 2 [5 marks]"))
        self.assertFalse(labels("See page two\nA complete memorandum will be provided.").get("reference"))

    def test_model_optional(self):
        with patch.dict("os.environ",{"MEDUSA_INK_MODEL":""}):
            self.assertEqual(read_lines(None),[])

    def test_scan_variants_are_not_merged(self):
        for readings in (["Tutorial 4","Tutorial test 1a"], ["Tutorial 3b","Tutorial 3b"]):
            fields=consensus(readings)
            self.assertNotIn("number",fields)
            with self.assertRaises(DocumentError) as exc:
                reconcile([{"paper":"MATH123 Tutorial 4","inkHeader":fields,"scannedPaper":True}],True)
            self.assertEqual(exc.exception.code,"partial_scan")
        self.assertEqual(consensus(["Tutorial 4","Tutorial 4"]),{"number":4})
