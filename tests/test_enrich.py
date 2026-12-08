"""Module 2 tests. No network: web lookups use a fake fetch function."""
import csv
import sys
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from insurebot import config, dcad, enrich  # noqa: E402


def prop(acct, owner, mailing, units=200, **kw):
    return dcad.Property(account=acct, owner=owner, owner_mailing=mailing, units=units,
                         deed_date="2026-11-20", address=f"{acct} MAIN ST", city="DALLAS", zip="75201", **kw)


def sale(p):
    return dcad.SaleEvent(**{k: getattr(p, k) for k in dcad.SNAPSHOT_FIELDS}, reasons=["recent_deed"],
                          detected_on="2026-12-08")


class FakeFetch:
    def __init__(self, socrata_rows=None, comptroller=None, fail=False):
        self.socrata_rows, self.comptroller, self.fail, self.calls = socrata_rows or [], comptroller, fail, []

    def __call__(self, url, headers):
        self.calls.append((url, headers))
        if self.fail:
            raise OSError("network down")
        if "data.texas.gov" in url:
            return self.socrata_rows
        return self.comptroller


class EnrichTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.cache = enrich.Cache(self.tmp / "cache.json")
        sponsor = "C/O ACME CAPITAL, 500 COMMERCE ST STE 900, DALLAS, TX, 75202"
        self.props = {
            "A1": prop("A1", "OAK CREEK OWNER LLC", sponsor, 300),
            "A2": prop("A2", "ELM PARK OWNER LLC", sponsor.replace("C/O ACME CAPITAL, ", ""), 150),
            "A3": prop("A3", "PINE VIEW LP", "500 Commerce St. Ste 900, Dallas, TX, 75202-1111", 80),
            "A4": prop("A4", "SOLO OWNER LLC", "PO BOX 12, PLANO, TX, 75093", 60),
        }

    def test_mailing_key_ignores_case_punctuation_and_zip4(self):
        self.assertEqual(enrich.mailing_key(self.props["A2"].owner_mailing),
                         enrich.mailing_key("500 Commerce St. STE 900, Dallas, TX, 75202"))
        self.assertEqual(enrich.mailing_key("DALLAS, TX"), "")

    def test_portfolio_counts_shared_mailing_address(self):
        rows = enrich.enrich_events([sale(self.props["A1"]), sale(self.props["A4"])], self.props,
                                    fetch=None, cache=self.cache)
        a1, a4 = rows
        self.assertEqual(a1.portfolio_props, 3)
        self.assertEqual(a1.portfolio_units, 530)
        self.assertEqual(set(a1.portfolio_accounts.split("|")), {"A2", "A3"})
        self.assertEqual(a4.portfolio_props, 1)
        self.assertEqual(a1.care_of, "ACME CAPITAL")

    def test_links_present(self):
        links = enrich.research_links(sale(self.props["A1"]))
        self.assertTrue(links["maps"].startswith("https://www.google.com/maps/search/?api=1&query="))
        self.assertIn("ACME+CAPITAL", links["linkedin_people"])

    def test_franchise_lookup_parsed_and_cached(self):
        f = FakeFetch(socrata_rows=[{"taxpayer_number": "32012345678", "taxpayer_name": "OAK CREEK OWNER LLC",
                                     "secretary_of_state_sos_or_coa_file_number": "0804123456",
                                     "taxpayer_address": "500 COMMERCE ST", "taxpayer_city": "DALLAS",
                                     "taxpayer_state": "TX", "taxpayer_zip": "75202"}])
        r = enrich.enrich_events([sale(self.props["A1"])], self.props, fetch=f, cache=self.cache)[0]
        self.assertEqual(r.taxpayer_number, "32012345678")
        self.assertEqual(r.sos_file_number, "0804123456")
        self.assertIn("taxpayer_name", f.calls[0][0])
        enrich.enrich_events([sale(self.props["A1"])], self.props, fetch=f, cache=self.cache)
        self.assertEqual(len(f.calls), 1)  # second run served from cache

    def test_quotes_in_names_are_escaped(self):
        f = FakeFetch()
        enrich.franchise_record("O'NEIL APARTMENTS LLC", f, self.cache)
        self.assertIn("O%27%27NEIL", f.calls[0][0])

    def test_officers_only_with_api_key(self):
        f = FakeFetch(socrata_rows=[{"taxpayer_number": "32012345678"}],
                      comptroller={"data": {"registeredAgentName": "CT CORPORATION SYSTEM",
                                            "officerInfo": [{"name": "JANE DOE", "title": "MANAGER"},
                                                            {"name": "ACME GP LLC", "title": "MEMBER"}]}})
        r = enrich.enrich_events([sale(self.props["A1"])], self.props, fetch=f, cache=self.cache)[0]
        self.assertEqual(r.officers, "")  # no key -> skipped
        with mock.patch.object(config, "COMPTROLLER_API_KEY", "test-key"):
            cache2 = enrich.Cache(self.tmp / "c2.json")
            r = enrich.enrich_events([sale(self.props["A1"])], self.props, fetch=f, cache=cache2)[0]
        self.assertEqual(r.registered_agent, "CT CORPORATION SYSTEM")
        self.assertEqual(r.officers, "JANE DOE (MANAGER); ACME GP LLC (MEMBER)")
        self.assertEqual(f.calls[-1][1], {"x-api-key": "test-key"})

    def test_network_failure_does_not_stop_run(self):
        r = enrich.enrich_events([sale(self.props["A1"])], self.props, fetch=FakeFetch(fail=True),
                                 cache=self.cache)[0]
        self.assertEqual(r.portfolio_props, 3)
        self.assertEqual(r.taxpayer_number, "")

    def test_write_and_reload(self):
        events = [sale(self.props["A1"])]
        rows = enrich.enrich_events(events, self.props, fetch=None, cache=self.cache)
        path = enrich.write_enriched(events, rows, date(2026, 12, 8), self.tmp)
        with open(path) as f:
            out = list(csv.DictReader(f))
        self.assertEqual(out[0]["portfolio_props"], "3")
        self.assertTrue(out[0]["link_maps"])
        ev = dcad.write_events(events, date(2026, 12, 8), self.tmp)
        self.assertEqual(enrich.load_events(ev)[0].reasons, ["recent_deed"])


if __name__ == "__main__":
    unittest.main()
