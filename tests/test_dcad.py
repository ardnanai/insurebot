"""Run with: python -m unittest discover -s tests
Uses a small fake DCAD ZIP, so it needs no network."""
import csv
import io
import sys
import tempfile
import unittest
import zipfile
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from insurebot import dcad  # noqa: E402


def _csv(rows):
    buf = io.StringIO()
    w = csv.writer(buf)
    for r in rows:
        w.writerow(r)
    return buf.getvalue()


def make_zip(path: Path, owners: dict[str, tuple[str, str]]):
    """owners: account -> (owner name, deed date mm/dd/yyyy)."""
    account_info = [["ACCOUNT_NUM", "OWNER_NAME1", "OWNER_NAME2", "DEED_TXFR_DATE",
                     "STREET_NUM", "FULL_STREET_NAME", "PROPERTY_CITY", "PROPERTY_ZIPCODE"]]
    for acct, (owner, deed) in owners.items():
        account_info.append([acct, owner, "", deed, "100", "MAIN ST", "DALLAS", "75201-1234"])
    appraisal = [["ACCOUNT_NUM", "APPRAISAL_YR", "SPTD_CODE"],
                 ["A1", "2027", "B11"], ["A2", "2027", "B11"], ["A3", "2027", "A11"],
                 ["A4", "2027", "B12"], ["A5", "2027", "B11"]]
    com = [["ACCOUNT_NUM", "PROPERTY_NAME", "NUM_UNITS", "BLDG_CLASS_DESC"],
           ["A1", "Alpha Flats", "120", "B"], ["A1", "Alpha Flats", "100", "B"],  # 2 buildings -> 220
           ["A2", "Bravo Court", "24", "C"],                                        # too small
           ["A4", "Charlie Park", "300", "A"]]
    # A5 has no COM_DETAIL row -> units unknown, kept and flagged
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr("ACCOUNT_INFO.CSV", _csv(account_info))
        zf.writestr("ACCOUNT_APPRL_YEAR.CSV", _csv(appraisal))
        zf.writestr("COM_DETAIL.CSV", _csv(com))


class DcadTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.today = date(2026, 12, 8)

    def test_load_filters_multifamily_and_sums_units(self):
        z = self.tmp / "z.zip"
        make_zip(z, {"A1": ("ALPHA OWNER LLC", "11/20/2026"), "A2": ("B", "01/01/2020"),
                     "A3": ("HOME OWNER", "11/30/2026"), "A4": ("C", "01/01/2019"),
                     "A5": ("E", "10/01/2026")})
        props = dcad.load_multifamily(z)
        self.assertEqual(set(props), {"A1", "A2", "A4", "A5"})  # A3 is single-family
        self.assertEqual(props["A1"].units, 220)
        self.assertEqual(props["A1"].deed_date, "2026-11-20")
        self.assertEqual(props["A1"].address, "100 MAIN ST")
        self.assertEqual(props["A1"].zip, "75201")
        self.assertEqual(props["A1"].prop_name, "Alpha Flats")
        self.assertIsNone(props["A5"].units)

    def test_first_run_uses_recent_deeds_only(self):
        z = self.tmp / "z.zip"
        make_zip(z, {"A1": ("ALPHA OWNER LLC", "11/20/2026"), "A2": ("B", "11/25/2026"),
                     "A4": ("C", "01/01/2019"), "A5": ("E", "10/01/2026")})
        events = dcad.find_sales(dcad.load_multifamily(z), None, self.today, lookback_days=90)
        by = {e.account: e for e in events}
        self.assertIn("A1", by)
        self.assertNotIn("A2", by)  # 24 units, under the 50 minimum
        self.assertNotIn("A4", by)  # old deed
        self.assertEqual(by["A5"].reasons, ["recent_deed", "units_unknown"])

    def test_owner_change_caught_even_with_old_deed_date(self):
        z1, z2 = self.tmp / "w1.zip", self.tmp / "w2.zip"
        make_zip(z1, {"A4": ("CHARLIE HOLDINGS, LLC", "01/01/2019")})
        make_zip(z2, {"A4": ("NEW BUYER LP", "01/01/2019")})
        prev = dcad.load_multifamily(z1)
        dcad.save_snapshot(prev, date(2026, 12, 1), self.tmp)
        snap = dcad.latest_snapshot(before=self.today, data_dir=self.tmp)
        events = dcad.find_sales(dcad.load_multifamily(z2), dcad.load_snapshot(snap), self.today)
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0].reasons, ["owner_changed"])
        self.assertEqual(events[0].previous_owner, "CHARLIE HOLDINGS, LLC")

    def test_punctuation_only_owner_change_is_ignored(self):
        z1, z2 = self.tmp / "w1.zip", self.tmp / "w2.zip"
        make_zip(z1, {"A4": ("CHARLIE HOLDINGS, LLC", "01/01/2019")})
        make_zip(z2, {"A4": ("Charlie Holdings LLC", "01/01/2019")})
        events = dcad.find_sales(dcad.load_multifamily(z2), dcad.load_multifamily(z1), self.today)
        self.assertEqual(events, [])

    def test_events_file_written(self):
        z = self.tmp / "z.zip"
        make_zip(z, {"A1": ("ALPHA OWNER LLC", "11/20/2026")})
        events = dcad.find_sales(dcad.load_multifamily(z), None, self.today)
        path = dcad.write_events(events, self.today, self.tmp)
        with open(path) as f:
            rows = list(csv.DictReader(f))
        self.assertEqual(rows[0]["account"], "A1")
        self.assertEqual(rows[0]["reasons"], "recent_deed")

    def test_date_formats(self):
        for raw in ("11/20/2026", "2026-11-20", "20-NOV-26", "20261120", "11/20/2026 00:00:00"):
            self.assertEqual(dcad.parse_date(raw), "2026-11-20", raw)
        self.assertEqual(dcad.parse_date("garbage"), "")

    def test_inspect_lists_matches(self):
        z = self.tmp / "z.zip"
        make_zip(z, {"A1": ("X", "11/20/2026")})
        report = dcad.inspect_zip(z)
        self.assertIn("account.deed_date -> ACCOUNT_INFO.CSV:DEED_TXFR_DATE", report)
        self.assertIn("commercial.units -> COM_DETAIL.CSV:NUM_UNITS", report)


if __name__ == "__main__":
    unittest.main()
