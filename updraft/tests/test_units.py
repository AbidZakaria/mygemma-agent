"""Fast tests with no model and no clicking:  py -3.12 -m unittest discover -s updraft\\tests -p "test_units.py" """
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from updraft import safety, winapi  # noqa: E402
from updraft.commands import ParseError, parse, parse_line  # noqa: E402
from updraft.eyes import Element, Screen  # noqa: E402
from updraft.router import route  # noqa: E402


class FakeApps:
    names = {"notepad": "notepad.exe", "discord": "Discord", "brave": "Brave"}

    def find(self, name):
        n = name.lower().strip()
        return ("app", self.names[n]) if n in self.names else None


def el(i, kind, name, **kw):
    return Element(id=i, kind=kind, name=name, value=kw.get("value", ""), detail="", rect=(0, 0, 10, 10),
                   focused=kw.get("focused", False), enabled=True, password=kw.get("password", False),
                   toggled=None, selected=False, patterns=set(), editable=True, raw=None, source="uia")


def scr(title, app, els=()):
    return Screen(1, title, app, list(els), [], "uia", 0)


class Parse(unittest.TestCase):
    def test_basic(self):
        self.assertEqual(parse_line("click 5").id, 5)
        c = parse_line('type 3 "hello world"')
        self.assertEqual((c.op, c.id, c.text), ("type", 3, "hello world"))
        c = parse_line('type "hi there"')
        self.assertEqual((c.op, c.id, c.text), ("type", None, "hi there"))
        self.assertEqual(parse_line("key ctrl+s").text, "ctrl+s")
        self.assertEqual(parse_line('open "notepad"').text, "notepad")
        self.assertEqual(parse_line('done "ok"').op, "done")

    def test_forgiving(self):
        self.assertEqual(parse_line("1. click #7 (the Save button)").id, 7)
        self.assertEqual(parse_line("- `key: Ctrl + S`").text, "ctrl+s")
        self.assertEqual(parse_line("press enter").op, "key")
        self.assertEqual(parse_line("wait 30").text, "10.0")  # capped
        self.assertEqual(parse_line("scroll 4 up").text, "up")
        self.assertEqual(parse_line("type 2 hello").text, "hello")
        self.assertEqual(parse_line('type 2 "say \\"hi\\""').text, 'say "hi"')

    def test_chatter_and_errors(self):
        self.assertIsNone(parse_line("Sure! Here is what I'll do:"))
        self.assertIsNone(parse_line(""))
        with self.assertRaises(ParseError):
            parse_line("click the button")
        cmds, errs = parse("click 1\nokay\nclick x\nkey enter")
        self.assertEqual([c.op for c in cmds], ["click", "key"])
        self.assertEqual(len(errs), 1)

    def test_combo(self):
        self.assertEqual(winapi.parse_combo("ctrl+shift+t"), [0x11, 0x10, 0x54])
        with self.assertRaises(ValueError):
            winapi.parse_combo("ctrl+banana")


class Router(unittest.TestCase):
    apps = FakeApps()

    def r(self, text):
        return route(text, self.apps)

    def test_instant(self):
        self.assertEqual(self.r("open notepad").steps, [("open", "notepad")])
        self.assertEqual(self.r("Please open Notepad.").steps, [("open", "notepad")])
        self.assertEqual(self.r("go to youtube.com").steps, [("open", "youtube.com")])
        self.assertEqual(self.r("press ctrl s").steps, [("key", "ctrl+s")])
        self.assertEqual(self.r("hit enter").steps, [("key", "enter")])
        self.assertEqual(self.r("save").steps, [("key", "ctrl+s")])
        self.assertEqual(self.r("volume up 3").steps, [("key", "volumeup")] * 3)
        self.assertEqual(self.r("type hello there").steps, [("type", "hello there")])
        s = self.r("search youtube for lofi hip hop").steps[0]
        self.assertEqual(s, ("url", "https://www.youtube.com/results?search_query=lofi+hip+hop"))
        s = self.r("search for RX 570 drivers").steps[0]
        self.assertIn("RX+570+drivers", s[1])
        self.assertEqual(self.r("what time is it").steps[0][0], "say")

    def test_goes_to_model(self):
        for text in ("open the file menu", "open the View menu in notepad", "type hello into the search box",
                     "search for invoices in this folder", "open the latest email", "reply to john saying hi",
                     "turn on word wrap", "find the file called report", "open settings of discord and mute it",
                     "type good night into notepad", "type hello in discord", "write thanks in the chat"):
            self.assertIsNone(self.r(text), text)

    def test_open_then_model(self):
        r = self.r("open my fb account in brave and look for a laptop under 50000dzd with good battery life")
        self.assertEqual(r.steps, [("url", "https://www.facebook.com/marketplace/search/?query=laptop&maxPrice=50000")])
        self.assertTrue(r.then and r.answer_only)
        self.assertIn("laptop under 50000dzd with good battery life", r.then)
        self.assertNotIn("open my fb", r.then)
        r = self.r("search google for weather in london and tell me the temperature")
        self.assertEqual(r.steps[0], ("url", "https://www.google.com/search?q=weather+in+london"))
        self.assertTrue(r.answer_only)
        r = self.r("search youtube for lofi hip hop and play the first video")
        self.assertTrue(r.then and not r.answer_only)  # playing needs clicks
        self.assertIsNone(self.r("search youtube for tom and jerry").then)  # "and" inside the query
        self.assertEqual(self.r("search marketplace for iphone 13 under 80k").steps[0][1][-15:], "&maxPrice=80000")
        self.assertEqual(self.r("go to site.com/a?maxPrice=5").steps, [("open", "site.com/a?maxPrice=5")])
        self.assertEqual(self.r("type hello and press enter").steps, [("type", "hello"), ("key", "enter")])

    def test_listing_filter(self):
        from updraft.router import listings_only
        text = ("Home Goods\nDell latitude, DZD0, Westtown\nhp ProBook i3-10th 8/256, DZD1, Westtown\nHP laptop, DZD18,000, Southtown\n"
                "Dell i7, DZD0, reduced from DZD57,000\nLaptop dell vostro, DZD123, Northtown\nAcer Swift, DZD65,000")
        self.assertEqual(listings_only(text, 50000), "HP laptop, DZD18,000, Southtown")


class Safety(unittest.TestCase):
    def test_sends_and_deletes_wait(self):
        s = scr("general - Discord", "discord", [el(0, "button", "Send message")])
        self.assertEqual(safety.check(parse_line("click 0"), s.get(0), s)[0], "confirm")
        self.assertEqual(safety.check(parse_line("key enter"), None, s)[0], "confirm")
        s = scr("Downloads", "explorer", [el(0, "menuitem", "Delete")])
        self.assertEqual(safety.check(parse_line("click 0"), s.get(0), s)[0], "confirm")
        self.assertEqual(safety.check(parse_line("key delete"), None, s)[0], "confirm")

    def test_normal_things_run(self):
        s = scr("Untitled - Notepad", "notepad", [el(0, "menuitem", "Format"), el(1, "menuitem", "Replace...")])
        self.assertEqual(safety.check(parse_line("click 0"), s.get(0), s)[0], "ok")
        self.assertEqual(safety.check(parse_line("click 1"), s.get(1), s)[0], "ok")
        self.assertEqual(safety.check(parse_line("key enter"), None, s)[0], "ok")
        self.assertEqual(safety.check(parse_line('type "hello"'), None, s)[0], "ok")

    def test_passwords_and_terminals(self):
        s = scr("Sign in", "brave", [el(0, "edit", "Password", password=True, focused=True)])
        self.assertEqual(safety.check(parse_line('type 0 "x"'), s.get(0), s)[0], "block")
        self.assertEqual(safety.check(parse_line('type "x"'), None, s)[0], "block")
        s = scr("Windows PowerShell", "powershell")
        self.assertEqual(safety.check(parse_line('type "dir"'), None, s)[0], "confirm")
        self.assertEqual(safety.check(parse_line("key enter"), None, s)[0], "confirm")


if __name__ == "__main__":
    unittest.main()
