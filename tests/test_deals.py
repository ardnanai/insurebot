"""Deal-news collector tests. Feeds and SEC are faked; no network."""
import json
import sys
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from insurebot import config, deals  # noqa: E402

RSS = b"""<?xml version="1.0"?><rss version="2.0" xmlns:dc="http://purl.org/dc/elements/1.1/"><channel>
<title>Test</title><link>https://example.com</link><description>t</description>
<item><title>Harbor Group International acquires 2,436-unit apartment portfolio for $562M</title>
<link>https://example.com/a</link><pubDate>Tue, 17 Mar 2026 10:00:00 GMT</pubDate>
<description>&lt;p&gt;The 11-property portfolio was acquired from AH Realty Trust. The communities will be managed by Harbor Management.&lt;/p&gt;</description></item>
<item><title>Griffis Residential buys 254-unit community in Nashville</title>
<link>https://example.com/b</link><pubDate>Wed, 18 Mar 2026 10:00:00 GMT</pubDate>
<description>Griffis, which owns nearly 10,000 units, purchased the property from Smith Family Trust.</description></item>
<item><title>Small Owner LLC buys 40-unit building</title><link>https://example.com/c</link>
<description>A local investor purchased the apartment building.</description></item>
<item><title>Developer breaks ground on 300 apartments</title><link>https://example.com/d</link>
<description>Construction starts on a new multifamily project.</description></item>
<item><title>Blue Fund closes acquisition of Sunbelt apartment portfolio for $410 million</title>
<link>https://example.com/e</link><description>Terms were not disclosed beyond the price.</description></item>
</channel></rss>"""

ATOM = b"""<?xml version="1.0"?><feed xmlns="http://www.w3.org/2005/Atom"><title>t</title>
<entry><title>Acme REIT acquires 1,150 apartment homes in Phoenix</title><link href="https://example.com/atom1"/>
<updated>2026-12-01T12:00:00Z</updated><summary>Acme REIT purchased three communities.</summary></entry></feed>"""

EFTS = {"hits": {"hits": [{"_id": "0001234567-26-000123:d12345d8k.htm",
                           "_source": {"ciks": ["0001234567"], "display_names": ["Big Apartment REIT  (BAR)  (CIK 0001234567)"],
                                       "file_date": "2026-12-07", "form": "8-K"}}]}}
FILING = b"<html><body>On December 5, 2026, the Company acquired a portfolio of 12 apartment communities totaling 3,104 units from Seller Capital LP for $780 million.</body></html>"


class Fake:
    def __init__(self, routes):
        self.routes, self.calls = routes, []

    def __call__(self, url, headers):
        self.calls.append((url, headers))
        for key, body in self.routes.items():
            if key in url:
                if isinstance(body, Exception):
                    raise body
                return body
        raise OSError("no route " + url)


class ExtractTest(unittest.TestCase):
    def test_portfolio_headline(self):
        x = deals.extract("Harbor Group International acquires 2,436-unit apartment portfolio for $562M",
                          "acquired from AH Realty Trust. The communities will be managed by Harbor Management.")
        self.assertEqual(x["units"], 2436)
        self.assertEqual(x["price_usd"], 562_000_000)
        self.assertEqual(x["buyer"], "Harbor Group International")
        self.assertEqual(x["seller"], "AH Realty Trust")
        self.assertEqual(x["manager"], "Harbor Management")

    def test_buyer_size_kept_apart_from_deal_size(self):
        x = deals.extract("Griffis Residential buys 254-unit community in Nashville",
                          "Griffis, which owns nearly 10,000 units, purchased the property.")
        self.assertEqual(x["units"], 254)
        self.assertEqual(x["buyer_total_units"], 10000)

    def test_billion(self):
        self.assertEqual(deals.extract("X to acquire Y apartment REIT for $3.4 billion", "")["price_usd"],
                         3_400_000_000)


class FalsePositiveTest(unittest.TestCase):
    def test_homebuilder_filing_is_not_an_apartment_deal(self):
        body = ("Backlog at quarter end was 11,292 homes valued at $10.84 billion. "
                "Income from unconsolidated entities rose. The Company acquired land from Unconsolidated Entities.")
        x = deals.extract("Toll Brothers, Inc. 8-K (2026-12-07)", body, strict=True)
        self.assertIsNone(x["units"])
        self.assertIsNone(x["price_usd"])
        self.assertEqual(x["seller"], "")

    def test_strict_still_reads_real_apartment_purchase(self):
        body = "On December 5, 2026, the Company acquired 12 apartment communities totaling 3,104 units for $780 million."
        x = deals.extract("Big REIT 8-K", body, strict=True)
        self.assertEqual((x["units"], x["price_usd"]), (3104, 780_000_000))

    def test_homes_without_apartment_word_ignored_in_news_too(self):
        x = deals.extract("Builder closes sale of 1,200 homes in Texas", "The homebuilder sold lots.")
        self.assertIsNone(x["units"])


class RunTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.today = date(2026, 12, 9)

    def run_once(self, fetch, feeds=("https://feed.test/rss",), sec_email=""):
        with mock.patch.object(config, "FEEDS", list(feeds)), mock.patch.object(config, "SEC_CONTACT_EMAIL", sec_email):
            return deals.run(self.today, fetch=fetch, data_dir=self.tmp)

    def test_rules(self):
        q, path, _ = self.run_once(Fake({"feed.test": RSS}))
        by = {d.link.rsplit("/", 1)[-1]: d for d in q}
        self.assertEqual(by["a"].qualifies, "deal_1000")
        self.assertEqual(by["a"].confidence, "High")
        self.assertEqual(by["b"].qualifies, "buyer_1000")    # small deal, big buyer
        self.assertEqual(by["e"].qualifies, "verify_price")  # $410M, no unit count
        self.assertEqual(by["e"].confidence, "Low")
        self.assertNotIn("c", by)   # 40 units, unknown small buyer
        self.assertNotIn("d", by)   # construction, not a purchase
        self.assertTrue(path.exists())

    def test_learned_buyer_qualifies_later_small_deal(self):
        self.run_once(Fake({"feed.test": RSS}))
        later = RSS.replace(b"https://example.com/b", b"https://example.com/b2").replace(
            b"Griffis Residential buys 254-unit", b"Griffis Residential buys 180-unit").replace(
            b"which owns nearly 10,000 units, ", b"")
        q, _, _ = self.run_once(Fake({"feed.test": later}))
        g = [d for d in q if d.link.endswith("/b2")]
        self.assertEqual(g[0].qualifies, "known_buyer")
        self.assertEqual(g[0].buyer_total_units, 10000)

    def test_forget_buyer(self):
        self.run_once(Fake({"feed.test": RSS}))
        path = self.tmp / "deals" / "known_buyers.csv"
        self.assertIn("griffis residential", deals.load_known_buyers(path))
        self.assertEqual(deals.forget_buyer(path, "Griffis Residential, LLC"), 1)
        self.assertNotIn("griffis residential", deals.load_known_buyers(path))

    def test_no_repeats_across_runs_and_dupes_merged(self):
        self.run_once(Fake({"feed.test": RSS}))
        q, _, _ = self.run_once(Fake({"feed.test": RSS}))
        self.assertEqual(q, [])
        twin = RSS.replace(b"https://example.com/a", b"https://other.test/a")
        tmp2 = Path(tempfile.mkdtemp())
        with mock.patch.object(config, "FEEDS", ["https://f1.test", "https://f2.test"]), \
                mock.patch.object(config, "SEC_CONTACT_EMAIL", ""):
            q, _, _ = deals.run(self.today, fetch=Fake({"f1.test": RSS, "f2.test": twin}), data_dir=tmp2)
        a = [d for d in q if d.units == 2436]
        self.assertEqual(len(a), 1)
        self.assertEqual(a[0].other_links, "https://other.test/a")

    def test_atom_and_broken_feed(self):
        q, _, stats = self.run_once(Fake({"atom.test": ATOM, "broken.test": OSError("down")}),
                                    feeds=("https://atom.test", "https://broken.test"))
        self.assertEqual(stats["failed_feeds"], ["https://broken.test"])
        self.assertEqual(stats["items"], 1)
        self.assertEqual(q[0].units, 1150)
        self.assertEqual(q[0].published, "2026-12-01")

    def test_sec_skips_earnings_8k(self):
        efts = json.loads(json.dumps(EFTS))
        efts["hits"]["hits"][0]["_source"]["items"] = ["2.02", "9.01"]
        fake = Fake({"efts.sec.gov": json.dumps(efts).encode(), "Archives/edgar": FILING})
        q, _, _ = self.run_once(fake, feeds=(), sec_email="ops@example.com")
        self.assertEqual(q, [])
        self.assertFalse(any("Archives" in c[0] for c in fake.calls))  # filing never downloaded

    def test_sec_needs_email_and_sends_it(self):
        fake = Fake({"efts.sec.gov": json.dumps(EFTS).encode(), "Archives/edgar": FILING})
        q, _, _ = self.run_once(fake, feeds=())
        self.assertEqual(q, [])
        self.assertEqual(fake.calls, [])
        q, _, _ = self.run_once(fake, feeds=(), sec_email="ops@example.com")
        self.assertEqual(q[0].units, 3104)
        self.assertEqual(q[0].buyer, "Big Apartment REIT")
        self.assertEqual(q[0].link, "https://www.sec.gov/Archives/edgar/data/1234567/000123456726000123/d12345d8k.htm")
        self.assertEqual(fake.calls[0][1]["User-Agent"], "Insurebot ops@example.com")


if __name__ == "__main__":
    unittest.main()
