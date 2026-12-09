"""Telegram formatting and sending, with a fake sender (no network)."""
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from insurebot import config, deals, telegram  # noqa: E402


def deal(**kw):
    base = dict(deal_id="x", source="rss:multifamilydive.com", published="2026-12-09",
                title="Harbor Group acquires 2,436-unit portfolio <for> $562M", link="https://ex.com/a?b=1&c=2",
                units=2436, price_usd=562_000_000, buyer="Harbor Group", seller="AH Realty Trust",
                qualifies="deal_1000", confidence="High")
    base.update(kw)
    return deals.Deal(**base)


class TelegramTest(unittest.TestCase):
    def test_deal_message(self):
        msg = telegram.format_deal(deal())
        self.assertIn("🎯 <b>BIG DEAL</b> · Confidence High", msg)
        self.assertIn("2,436 units · $562M", msg)
        self.assertIn("&lt;for&gt;", msg)                    # HTML escaped
        self.assertIn('href="https://ex.com/a?b=1&amp;c=2"', msg)
        self.assertIn("Manager: not named", msg)

    def test_verify_and_buyer_messages(self):
        msg = telegram.format_deal(deal(units=None, qualifies="verify_price", confidence="Low", price_usd=410_000_000))
        self.assertIn("⚠️ <b>VERIFY</b>", msg)
        self.assertIn("$410M with no unit count", msg)
        msg = telegram.format_deal(deal(units=254, qualifies="buyer_1000", buyer_total_units=10000))
        self.assertIn("the buyer owns about 10,000 units", msg)

    def test_summary(self):
        s = telegram.format_summary({"items": 120, "deal_like": 4, "new": 3, "qualifying": 0,
                                     "failed_feeds": ["https://bad.test"], "sec_on": False})
        self.assertIn("120 feed items checked", s)
        self.assertIn("SEC filings: off", s)
        self.assertIn("https://bad.test", s)

    def test_send_requires_config_and_survives_errors(self):
        calls = []
        self.assertFalse(telegram.send("hi", sender=lambda m, p: calls.append((m, p))))
        with mock.patch.object(config, "TELEGRAM_BOT_TOKEN", "t"), mock.patch.object(config, "TELEGRAM_CHAT_ID", "42"):
            self.assertTrue(telegram.send("hi", sender=lambda m, p: calls.append((m, p))))
            self.assertEqual(calls[0][1]["chat_id"], "42")

            def boom(m, p):
                raise OSError("bot123:SECRET in url")
            with self.assertLogs("insurebot.telegram", "WARNING") as logs:
                self.assertFalse(telegram.send("hi", sender=boom))
            self.assertNotIn("SECRET", "".join(logs.output))

    def test_chat_ids(self):
        res = {"result": [{"message": {"chat": {"id": 42, "first_name": "Ar"}}},
                          {"message": {"chat": {"id": 42, "first_name": "Ar"}}}]}
        self.assertEqual(telegram.chat_ids(sender=lambda m, p: res), [("42", "Ar")])


if __name__ == "__main__":
    unittest.main()
