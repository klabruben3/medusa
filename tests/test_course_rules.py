import unittest
from app.ai.reconcile import reconcile
from app.ai.course_rules import groups
from app.utils.documents import DocumentError


def source(text):
    return dict(text=text, pages=[(1,text)],blocks=[])


class RulesTests(unittest.TestCase):
    def test_assessment_import_retains_maximum_source_not_group_weight(self):
        guide=source("STAT123 General Information 2026\nPM = 40% (8 weekly tests) + 60% (1 semester test)\n8 tests with a mark out of 10")
        timetable=source("STAT123 2026\n01-Apr Lecture\n11:00-12:00 TEST 2 (SU 1.1)")
        brief=reconcile([timetable,guide],True)
        item=brief.assessments[0]
        self.assertEqual((item.maxScore,item.weight),(10,-1))
        self.assertEqual(brief.evidence[item.id].sources["maxScore"],[2])

    def test_schedule_groups(self):
        guide=source("STAT123 General Information 2026\nExam admission: Participation mark of at least 40%.\n"
            "PM = 45% (2 weekly tests) + 15% (1 Matlab quiz) + 40% (1 semester test)\n"
            "1 ST with a mark out of 75\nMatlab Tutorial Release Submit Study units\n1 01-Apr 09-Apr 2.1\n")
        timetable=source("STAT123 2026\n01-Apr Lecture\n11:00-12:00 TEST 1 (SU 1.1)")
        for sources in ([guide,timetable],[timetable,guide],[guide,timetable,guide]):
            result=reconcile(sources,False)
            a,b=result.module.assessments
            self.assertEqual((a.dateAvailable,a.date,a.category),("2026-04-01","2026-04-09","Matlab"))
            self.assertEqual((b.weight,b.category),(-1,"Weekly tests"))
            x,y,z=result.gradingGroups
            self.assertEqual((x.assessmentIds,y.assessmentIds,z.maxScore),([b.id],[a.id],75))
            self.assertEqual(result.module.participationFormula.minimumToPass,40)

    def test_best_of(self):
        result=reconcile([source("STAT123\nProbability\nIntroductory Probability\nWork Schedule_STAT123_2025.pdf\n"
            "Exam admission: Participation mark of at least 40%.\nPass requirement: Exam mark of at least 40% "
            "AND final module mark of at least 50%.\n4 class tests (best 3) 100%")],False)
        group,=result.gradingGroups
        self.assertEqual((group.count,group.best,group.weight),(4,3,100))
        self.assertEqual(result.module.name,"Introductory Probability")

    def test_invalid_or_unrelated(self):
        self.assertEqual(groups("Test questions 50% (weekly tests) + 50% (semester test)"),{})
        with self.assertRaises(DocumentError):
            groups("PM = 50% (weekly tests) + 40% (semester test)")
        with self.assertRaises(DocumentError):
            reconcile([source("STAT123 General Information 2026\nPM = 100% (1 Matlab quiz)\n"
                      "Matlab Tutorial Release Submit Study units\n1 09-Apr 01-Apr 1")],False)

    def test_two_best_of_groups_and_links(self):
        guide = source("STAT123\nStatistics\nIntroductory Statistics\nModule information 2026\n"
                       "Marks\n4 Classtests (best 3 counts) 75%\n5 Quizzes (best 4 counts) 25%\n"
                       "PS: for exam admission participation mark has to be ≥ 40%\n"
                       "participation mark + exam mark\nFinale module mark =\n2\n"
                       "minimum of 40% (sub-\nminimum) in the exam and a final module mark of at least 50%")
        result=reconcile([guide,source("STAT123 2026\n02-Mar TEST 1")],False)
        a,b=result.gradingGroups
        self.assertEqual((a.count,a.best,a.weight,b.count,b.best,b.weight),(4,3,75,5,4,25))
        self.assertEqual(a.assessmentIds,[result.module.assessments[0].id])
        self.assertEqual(result.module.finalMarkFormula.examWeight,50)
        self.assertEqual(result.module.passRequirements.examMin,40)
        self.assertEqual(result.module.passRequirements.finalMin,50)

    def test_bilingual_cover(self):
        result=reconcile([{"paper":"STAT123 Test 2 MAKS/ 35 MAX: TYDSDUUR/ 70 minutes 25/03/2026 TYD/ 07:00"}],True)
        item,=result.assessments
        self.assertEqual((item.time,item.maxScore,item.duration),("07:00",35,"70 min"))

    def test_scan_does_not_invent_test_number(self):
        from app.ai.reconcile import paper
        raw="Test 21\nToets 2\nSTAT123\nDuration/\nTydsduur:\nMax/\nMaks:\nDate/\nDatum:\nTime/\nTyd:\n75 minutes/\n75 minute\n40\n05/04/2024\n07:30"
        result=paper(raw,scanned=True)
        item,=result.assessments
        self.assertEqual((item.name,item.duration,item.maxScore,item.time),("Test 2","75 min",40,"07:30"))
        self.assertIn("Verify",result.warnings[0])
        with self.assertRaises(DocumentError):
            paper(raw.replace("Toets 2","Toets 4"),scanned=True)
        self.assertEqual(paper("STAT123 Test 21 25 October 2022 25 Oktober 2022").assessments[0].name,"Test 21")
