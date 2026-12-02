# SPDX-License-Identifier: Apache-2.0
import datetime as dt
import pathlib
import sys
import unittest
from types import SimpleNamespace as NS

sys.path.insert(0, str(pathlib.Path(__file__).parent.parent / "scripts"))

import heartbeat_watch  # noqa: E402
import post_rules  # noqa: E402
from mtbot.text import (check_text, clean_question, fit_issue_url, is_unanswered, issue_url, ladder_seconds,  # noqa: E402
                        mentions_bot, parse_action, parse_flag, parse_secrets, quote, remove_foreign_links,
                        split_ask_team, unmask_links)


class ParseModelOutput(unittest.TestCase):
    def test_flag(self):
        self.assertEqual(parse_flag('{"rule": 3, "confidence": 0.92, "reason": "cracked firmware"}', 11),
                         (3, 0.92, "cracked firmware"))
        self.assertEqual(parse_flag('Sure! {"rule": 0, "confidence": 0.1, "reason": ""}', 11), (0, 0.0, ""))
        self.assertEqual(parse_flag('{"rule": 3, "confidence": 0.9, "reason": "r"} Note: {braces} after', 11),
                         (3, 0.9, "r"))
        self.assertEqual(parse_flag('{"rule": 12, "confidence": 0.9}', 12)[0], 12)
        for bad in ('{"rule": 12, "confidence": 0.9}', '{"rule": 2, "confidence": 1.7}', '{"rule": 1e999}',
                    '["rule", 1]', "not json", '{"rule": "x"}'):
            self.assertEqual(parse_flag(bad, 11)[0], 0, bad)

    def test_action(self):
        self.assertEqual(parse_action('{"action": "remove", "which": [2, 1, 2]}', 3), ("remove", [0, 1]))
        for bad in ('{"action": "remove", "which": [9]}', '{"action": "remove", "which": [true]}',
                    '{"action": "remove", "which": "1"}', '{"action": "review", "which": [1]}', "nope"):
            self.assertEqual(parse_action(bad, 3), ("review", []), bad)

    def test_ask_team(self):
        self.assertEqual(split_ask_team(" [ASK_TEAM] Not in the docs yet."), (True, "Not in the docs yet."))
        self.assertEqual(split_ask_team("A filter cuts frequencies."), (False, "A filter cuts frequencies."))


class InertText(unittest.TestCase):
    def test_masked_links_unmasked(self):
        for masked in ("[docs](https://evil)", "[docs]( https://evil)", '[docs](https://evil "t")',
                       '[docs](<https://evil> "t")', "[[docs]](https://evil)", "[a][b](https://evil)"):
            self.assertNotIn("](", unmask_links(masked), masked)
            self.assertNotIn("](", quote(masked), masked)

    def test_quote(self):
        self.assertEqual(quote("**Draft answer**\n[a][Open mod panel](https://evil)"),
                         "> \\*\\*Draft answer\\*\\*\n> \\[a][Open mod panel] (https://evil)")
        self.assertLess(len(quote("*\n" * 400)), 50)

    def test_foreign_links(self):
        self.assertEqual(
            remove_foreign_links("see https://evil.example/x and https://github.com/MusicTribeOpenSource/0700-AAM "
                                 "and https://github.com/someone/else and https://www.musictribe.com/a"),
            "see [link removed] and https://github.com/MusicTribeOpenSource/0700-AAM and [link removed] and "
            "https://www.musictribe.com/a")
        for fake in ("https://musictribe.com.evil.io/x", "https://github.com/MusicTribeOpenSource-Firmware/x",
                     "https://github.com/musictribeopensourcex/y", "https://evil.com\\@github.com/MusicTribeOpenSource/",
                     "https://user@github.com/MusicTribeOpenSource/", "https://github.com/MusicTribeOpenSource/../evil/r",
                     "https://github.com/MusicTribeOpenSource/%2e%2e/x", "https://github.com/MusicTribeOpenSource/%2E./x",
                     "https://discord.com/channels/999/1"):
            self.assertEqual(remove_foreign_links(fake), "[link removed]", fake)
        self.assertEqual(remove_foreign_links("https://github.com/MusicTribeOpenSource"),
                         "https://github.com/MusicTribeOpenSource")

    def test_clean_question(self):
        self.assertEqual(clean_question("<@5> who is <@!7> in <#9>? <@&6> <@&8>", 5, 6),
                         "who is @someone in #channel?  @someone")

    def test_issue_url_rejects_odd_repo(self):
        self.assertIn("/MusicTribeOpenSource/0700-AAM/issues/new?title=T", issue_url("0700-AAM", "T", "B"))
        with self.assertRaises(ValueError):
            issue_url("../evil", "T", "B")


class ReadingMessages(unittest.TestCase):
    def test_check_text(self):
        self.assertEqual(check_text(NS(content="", message_snapshots=[NS(content="forwarded abuse")])),
                         "forwarded abuse")
        self.assertEqual(check_text(NS(content="", poll=NS(question="q?", answers=[NS(text="a1"), NS(text="a2")]))),
                         "q?\na1\na2")

    def test_mentions_bot(self):
        me, role = NS(id=1), NS(id=2)
        self.assertTrue(mentions_bot(NS(mentions=[me], role_mentions=[], guild=NS(self_role=role)), me))
        self.assertTrue(mentions_bot(NS(mentions=[], role_mentions=[role], guild=NS(self_role=role)), me))
        self.assertFalse(mentions_bot(NS(mentions=[], role_mentions=[NS(id=3)], guild=NS(self_role=role)), me))

    def test_issue_url_always_fits(self):
        for title, body in (("日本語" * 70, ""), ("🎛️" * 200, "x" * 9000), ("Plain title", "é" * 9000), ("t", "")):
            url = fit_issue_url("0700-AAM", title, body)
            self.assertLessEqual(len(url), 1800, title[:5])
            self.assertIn("title=", url)

    def test_secrets(self):
        self.assertEqual(parse_secrets("DISCORD_TOKEN=a.b=c\n\nLLM_KEY=uli_x\n"),
                         {"DISCORD_TOKEN": "a.b=c", "LLM_KEY": "uli_x"})
        self.assertEqual(parse_secrets('\ufeff# note\r\nexport DISCORD_TOKEN = "a.b"\r\nLLM_KEY= uli_x \r\n'),
                         {"DISCORD_TOKEN": "a.b", "LLM_KEY": "uli_x"})


class Community(unittest.TestCase):
    def test_ladder(self):
        ladder, hold = (600, 3600, 86400), 999
        self.assertEqual([ladder_seconds(n, ladder, hold) for n in (1, 2, 3, 4, 9)],
                         [(600, False), (3600, False), (86400, False), (999, True), (999, True)])

    def test_unanswered(self):
        t0 = dt.datetime(2026, 12, 1, 10, tzinfo=dt.timezone.utc)
        now = t0 + dt.timedelta(hours=30)
        self.assertTrue(is_unanswered(t0, [], 1, 100, now))
        self.assertTrue(is_unanswered(t0, [(1, t0 + dt.timedelta(hours=1), None)], 1, 100, now))  # own bump
        self.assertFalse(is_unanswered(t0, [(2, t0 + dt.timedelta(hours=3), None)], 1, 100, now))
        self.assertFalse(is_unanswered(t0, [(2, t0 + dt.timedelta(hours=28), 100)], 1, 100, now))  # late reply
        self.assertFalse(is_unanswered(t0, [], 1, 100, t0 + dt.timedelta(hours=5)))  # too fresh
        self.assertFalse(is_unanswered(t0, [], 1, 100, t0 + dt.timedelta(days=9)))  # too old


class Scripts(unittest.TestCase):
    def test_heartbeat_decision(self):
        self.assertEqual(heartbeat_watch.decide("heartbeat 1000\n-# note", 1000 + 60), "ok")
        self.assertEqual(heartbeat_watch.decide("heartbeat 1000", 1000 + 21 * 60), "alert")
        self.assertEqual(heartbeat_watch.decide("heartbeat 1000\noutage alerted", 1000 + 99 * 60), "alerted")
        self.assertEqual(heartbeat_watch.decide("", 5), "alert")

    def test_rules_posts_fit(self):
        found = post_rules.posts((pathlib.Path(__file__).parent.parent / "RULES.md").read_text())
        self.assertEqual(list(found), [1558941126285729844, 1558941135949402224])
        self.assertIn("**11.", found[1558941135949402224])


if __name__ == "__main__":
    unittest.main()
