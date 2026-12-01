"""LC NAF name splitting and match rule (scripts/reconcile.py).  python -m unittest discover tests

Pure functions only, no network.
"""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

from reconcile import (_person, collector_persons, date_conflict, forename_conflict, heading_years,  # noqa: E402
                       lc_heading_person)


def people(s):
    return sorted(_person(p) for p in collector_persons(s))


class Splitter(unittest.TestCase):
    def test_surname_first_and_suffix(self):
        self.assertEqual(people("Harvill, Alton M., Jr."), ["a m harvill"])
        self.assertEqual(people("E. S. Seay, Jr."), ["e s seay"])
        self.assertEqual(people("E. J. Seary Jr."), ["e j seary"])
        self.assertEqual(people("Massey, A. B."), ["a b massey"])
        self.assertEqual(people("Baldwin, Patrick"), ["p baldwin"])

    def test_several_people(self):
        self.assertEqual(people("Frank, Greg; Croy, Steve Q.; Bentley, Stan"), ["g frank", "s bentley", "s q croy"])
        self.assertEqual(people("C. Burrell; L. Mattingly, J. Harrison"), ["c burrell", "j harrison", "l mattingly"])
        self.assertEqual(people("Harville, Alton M., Jr.; Harvill, Barbara J."), ["a m harville", "b j harvill"])
        self.assertEqual(people("R. Kral & L. J. Uttal"), ["l j uttal", "r kral"])
        self.assertEqual(people("R. Kral and L.J. Uttal"), ["l j uttal", "r kral"])
        self.assertEqual(people("R. Kral with L. J. Uttal"), ["l j uttal", "r kral"])
        self.assertEqual(people("R. Kral et al."), ["r kral"])

    def test_initials(self):
        self.assertEqual(people("T.F. Wieboldt"), ["t f wieboldt"])
        self.assertEqual(people("DW Ogle"), ["d w ogle"])
        self.assertEqual(people("LENA ARTZ"), ["l artz"])  # all capitals: a word, not initials

    def test_no_fragment_is_a_person(self):
        for s in ("Harvill, Alton M., Jr.", "Frank, Greg; Croy, Steve Q.; Bentley, Stan", "Uttal, Leonard J."):
            for p in people(s):
                self.assertGreaterEqual(len(p.split()), 2, (s, p))
                self.assertNotIn(p, ("jr", "sr", "greg", "stan", "patrick"))


class MatchRule(unittest.TestCase):
    def test_heading(self):
        self.assertEqual(lc_heading_person("Massey, A. B. (Arthur Ballard), 1889-1982"), "a b massey")
        self.assertEqual(lc_heading_person("Owens, Cal, 1891-1987"), "c owens")

    def test_one_word_headings_never_match(self):
        for label in ("JR.", "Greg", "Stan", "Patrick", "Smith, 1900-"):
            self.assertEqual(lc_heading_person(label), "", label)

    def test_forename_conflict(self):
        self.assertEqual(forename_conflict("lena artz", "Artz, Lillian"), 1)
        self.assertEqual(forename_conflict("sherman foster", "Foster, S. (Steven), 1938-"), 1)
        self.assertEqual(forename_conflict("fred c. james", "James, Frederick C. (Frederick Calhoun)"), 0)
        self.assertEqual(forename_conflict("a. b. massey", "Massey, A. B. (Arthur Ballard), 1889-1982"), 0)
        self.assertEqual(forename_conflict("alton m. harvill", "Harvill, A. M. (Alton McCaleb), 1916-"), 0)

    def test_heading_years(self):
        self.assertEqual(heading_years("Mason, George C. (George Champlin), 1820-1894"), (1820, 1894, None, None))
        self.assertEqual(heading_years("Harrison, J. (John), active 1822-1832"), (None, None, 1822, 1832))
        self.assertEqual(heading_years("Davenport, A. B. (Amzi Benedict), 1817-"), (1817, None, None, None))
        self.assertEqual(heading_years("Stevens, C. E. (Charles E.)"), (None, None, None, None))

    def test_date_conflict(self):
        self.assertEqual(date_conflict("Mason, George C. (George Champlin), 1820-1894", {1935}), 1)  # after death
        self.assertEqual(date_conflict("Davenport, A. B. (Amzi Benedict), 1817-", {1962}), 1)  # age 145
        self.assertEqual(date_conflict("Harrison, J. (John), active 1822-1832", {1976}), 1)  # 144 years after
        self.assertEqual(date_conflict("Farr, E., 1938-", {1945}), 1)  # age 7
        self.assertEqual(date_conflict("Massey, A. B. (Arthur Ballard), 1889-1982", {1937, 1945}), 0)
        self.assertEqual(date_conflict("Stevens, C. E. (Charles E.)", {1993}), "")  # no dates, not checkable


if __name__ == "__main__":
    unittest.main()
