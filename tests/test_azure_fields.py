import unittest

from app.ai.azure_layout import proposal
from app.ai.document_proposals import Target


def analyze(scope="full", duplicate=False, ambiguous=False):
    rows = [["Assessment", "Weight", "Due date", "Type", "Marks", "Time", "Opens"],
            ["Quiz A", "0.625%", "2027-03-05", "Class test", "10", "24:01", "2027-02-29"]]
    if duplicate:
        rows.append([*rows[1][:4], "40", "12:00", ""])
    if ambiguous:
        rows[0][-1] = "Maximum mark"
    cells = [dict(rowIndex=i, columnIndex=j, content=v)
             for i, row in enumerate(rows) for j, v in enumerate(row)]
    doc = dict(modelId="prebuilt-layout", pages=[dict(pageNumber=1, lines=[
        dict(content=s) for s in ("ABCD 123 | Synthetic Design", "Final minimum: 50%",
                                 "Exam minimum: 40%", "Exam minimum: 45%")])],
        tables=[dict(rowCount=len(rows), columnCount=7, cells=cells, boundingRegions=[dict(pageNumber=1)])])
    return proposal(Target("owner", "draft", "job", scope), "synthetic", 1, doc)


class AzureFieldTests(unittest.TestCase):
    def test_exact_fields(self):
        out = analyze()
        self.assertEqual(out["identity"]["module_code"]["value"], "ABCD 123")
        row = out["assessments"][0]
        self.assertEqual(row["weight_percent"], 0.625)
        self.assertEqual(row["details"]["values"], {"type": "class-test", "maxScore": 10})
        self.assertEqual(set(out["passSuggestions"]), {"finalMin"})

    def test_scope(self):
        self.assertNotIn("assessments", analyze("identity"))
        self.assertNotIn("identity", analyze("assessments"))
        for scope in ("identity", "assessments"):
            self.assertNotIn("passSuggestions", analyze(scope))

    def test_ambiguous_source(self):
        self.assertNotIn("details", analyze(duplicate=True)["assessments"][0])
        self.assertEqual(analyze(ambiguous=True)["assessments"], [])


class PairTests(unittest.TestCase):
    def test_require_row_evidence(self):
        from app.ai.azure_fields import recover_pair
        for label in ("Yes", "No"):
            values = ["Category", "Required", "Lab", "10%", "field-work", label]
            original = {"assessment":"Lab", "weight":"10%", "category required":"field-work "+label}
            row = original.copy()
            recover_pair(row, values)
            self.assertEqual(row["required"], label)
            self.assertEqual(row["category"], "field-work")
            for bad in (values[2:], values + ["Lab"], values[:-1], values[:3]+["20%"]+values[4:],
                        values[:4]+["Other"]+values[4:], values + values):
                row = original.copy()
                recover_pair(row, bad)
                self.assertEqual(row, original)
            row = dict(original, required="No")
            recover_pair(row, values)
            self.assertNotIn("category", row)
