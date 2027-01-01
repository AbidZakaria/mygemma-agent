#!/usr/bin/env python3
"""Tests for agent.py, focused on the screenshot / vision helper path.

Standard library only. Runs against a fake Ollama server on a free local port,
so it needs no GPU, no models and takes no real screenshots.

    python -m unittest test_agent -v
"""

import contextlib
import io
import json
import os
import shutil
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import agent  # noqa: E402

PNG = b"\x89PNG\r\n\x1a\nfake"


class FakeOllama:
    """Answers /api/show and /api/chat like Ollama does, from scripted replies."""

    def __init__(self):
        self.caps = {"MyGemma": ["completion", "tools"], "qwen3.5:0.8b": ["completion", "vision"]}
        self.main_replies = []        # dicts with content and tool_calls, one per streamed main-model call
        self.helper_reply = "A browser window titled Todo. The Save button is missing."
        self.helper_failures = 0      # the next N helper calls answer HTTP 500
        self.reject_images = False    # main model refuses pictures like a text-only model
        self.requests = []
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def send(self, code, body, ndjson=False):
                data = body if isinstance(body, bytes) else json.dumps(body).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/x-ndjson" if ndjson else "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_POST(self):
                payload = json.loads(self.rfile.read(int(self.headers["Content-Length"])) or b"{}")
                fake.requests.append((self.path, payload))
                if self.path == "/api/show":
                    caps = fake.caps.get(payload.get("model"))
                    if caps is None:
                        return self.send(404, {"error": "model '%s' not found" % payload.get("model")})
                    return self.send(200, {"capabilities": caps})
                if self.path != "/api/chat":
                    return self.send(404, {"error": "unknown path"})
                if payload.get("stream") is False:
                    if fake.helper_failures > 0:
                        fake.helper_failures -= 1
                        return self.send(500, {"error": "runner crashed"})
                    return self.send(200, {"message": {"role": "assistant", "content": fake.helper_reply},
                                           "done": True})
                if fake.reject_images and any(m.get("images") for m in payload["messages"]):
                    return self.send(400, {"error": "model does not support multimodal requests"})
                reply = fake.main_replies.pop(0) if fake.main_replies else {"content": "Done."}
                msg = {"role": "assistant", "content": reply.get("content", "")}
                if reply.get("tool_calls"):
                    msg["tool_calls"] = reply["tool_calls"]
                lines = [{"message": msg, "done": False},
                         {"message": {"role": "assistant", "content": ""}, "done": True,
                          "eval_count": 5, "eval_duration": 10 ** 8, "prompt_eval_count": 100}]
                return self.send(200, b"".join(json.dumps(x).encode() + b"\n" for x in lines), ndjson=True)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = "http://127.0.0.1:%d" % self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()

    def chats(self, stream):
        return [p for path, p in self.requests if path == "/api/chat" and p.get("stream") is stream]


def call(name, **args):
    return {"function": {"name": name, "arguments": args}}


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="agent-test-")
        self.fake = FakeOllama()
        self.addCleanup(self.fake.close)
        self.addCleanup(shutil.rmtree, self.tmp, True)
        for target, value in (("LOG_DIR", Path(self.tmp) / "logs"),
                              ("CONFIG_PATH", Path(self.tmp) / "mygemma_agent.json"),
                              ("IS_WIN", True)):
            p = mock.patch.object(agent, target, value)
            p.start()
            self.addCleanup(p.stop)
        shot = mock.patch.object(agent, "take_shot", return_value=(PNG, 800, 600, "the window 'Todo'"))
        self.take_shot = shot.start()
        self.addCleanup(shot.stop)

    def cfg(self, **over):
        c = dict(agent.DEFAULTS)
        c["vision"] = dict(agent.DEFAULTS["vision"], timeout=10)
        c.update(host=self.fake.url, footer="off", mode="auto", allowed_folders=[self.tmp],
                 review_before_done=False, max_steps=6, _vision=True, _helper="qwen3.5:0.8b")
        c.update(over)
        return c

    def make_agent(self, **over):
        return agent.Agent(self.cfg(**over), self.tmp)

    def run_turn(self, a, text="check the app"):
        with contextlib.redirect_stdout(io.StringIO()):
            a.run_turn(text)

    def tool_results(self, a):
        return [m["content"] for m in a.history if m["role"] == "tool"]


class ConfigTests(Base):
    def test_partial_browser_block_keeps_defaults(self):
        agent.CONFIG_PATH.write_text(json.dumps({"browser": {"city": "oran"}}), encoding="utf-8")
        cfg = agent.load_config()
        self.assertEqual(cfg["browser"]["city"], "oran")
        self.assertTrue(cfg["browser"]["close_tab"])

    def test_partial_vision_block_keeps_defaults(self):
        agent.CONFIG_PATH.write_text(json.dumps({"vision": {"model_name": "other:1b"}}), encoding="utf-8")
        cfg = agent.load_config()
        self.assertEqual(cfg["vision"]["model_name"], "other:1b")
        self.assertEqual(cfg["vision"]["timeout"], agent.DEFAULTS["vision"]["timeout"])
        self.assertIsNot(cfg["vision"], agent.DEFAULTS["vision"])

    def test_bad_vision_value_falls_back_to_defaults(self):
        agent.CONFIG_PATH.write_text(json.dumps({"vision": "yes"}), encoding="utf-8")
        self.assertEqual(agent.load_config()["vision"], agent.DEFAULTS["vision"])

    def test_missing_file_is_created_with_defaults(self):
        cfg = agent.load_config()
        self.assertTrue(agent.CONFIG_PATH.exists())
        self.assertEqual(cfg["model"], "MyGemma")
        self.assertEqual(cfg["vision"]["model_name"], "qwen3.5:0.8b")

    def test_shipped_config_names_an_existing_key_layout(self):
        shipped = json.loads(Path(HERE, "mygemma_agent.json").read_text(encoding="utf-8"))
        self.assertIsInstance(shipped.get("vision", {}), dict)


class FindHelperTests(Base):
    def test_found(self):
        self.assertEqual(agent.find_vision_helper(self.cfg()), ("qwen3.5:0.8b", ""))

    def test_model_not_installed(self):
        cfg = self.cfg()
        cfg["vision"]["model_name"] = "qwen3-vl:0.8b"
        name, why = agent.find_vision_helper(cfg)
        self.assertEqual(name, "")
        self.assertIn("ollama pull qwen3-vl:0.8b", why)

    def test_model_without_vision(self):
        cfg = self.cfg()
        cfg["vision"]["model_name"] = "MyGemma"
        name, why = agent.find_vision_helper(cfg)
        self.assertEqual(name, "")
        self.assertIn("cannot see images", why)

    def test_disabled(self):
        cfg = self.cfg()
        cfg["vision"]["enabled"] = False
        self.assertEqual(agent.find_vision_helper(cfg)[0], "")
        self.assertEqual(self.fake.requests, [])

    def test_separate_model_url(self):
        other = FakeOllama()
        self.addCleanup(other.close)
        cfg = self.cfg()
        cfg["vision"]["model_url"] = other.url
        self.assertEqual(agent.find_vision_helper(cfg)[0], "qwen3.5:0.8b")
        self.assertEqual(len(other.requests), 1)
        self.assertEqual(self.fake.requests, [])


class DescribeImageTests(Base):
    def test_sends_picture_question_and_no_thinking(self):
        text = agent.describe_image(self.cfg(), "QUJD", "is the Save button visible?")
        self.assertEqual(text, self.fake.helper_reply)
        (p,) = self.fake.chats(False)
        self.assertEqual(p["model"], "qwen3.5:0.8b")
        self.assertIs(p["think"], False)
        self.assertEqual(p["messages"][0]["images"], ["QUJD"])
        self.assertIn("is the Save button visible?", p["messages"][0]["content"])
        self.assertEqual(p["options"]["num_ctx"], 4096)

    def test_retries_then_succeeds(self):
        self.fake.helper_failures = 1
        self.assertEqual(agent.describe_image(self.cfg(), "QUJD"), self.fake.helper_reply)
        self.assertEqual(len(self.fake.chats(False)), 2)

    def test_gives_up_after_max_retry(self):
        self.fake.helper_failures = 5
        with self.assertRaises(agent.VisionError) as ctx:
            agent.describe_image(self.cfg(), "QUJD")
        self.assertIn("runner crashed", str(ctx.exception))
        self.assertEqual(len(self.fake.chats(False)), agent.DEFAULTS["vision"]["max_retry"])

    def test_empty_answer_is_an_error(self):
        self.fake.helper_reply = "<think></think>  "
        with self.assertRaises(agent.VisionError):
            agent.describe_image(self.cfg(), "QUJD")

    def test_no_server(self):
        cfg = self.cfg()
        cfg["vision"].update(model_url="http://127.0.0.1:9", max_retry=1)
        with self.assertRaises(agent.VisionError):
            agent.describe_image(cfg, "QUJD")


class ScreenshotToolTests(Base):
    def test_helper_path_returns_text_and_attaches_no_picture(self):
        a = self.make_agent()
        self.fake.main_replies = [
            {"tool_calls": [call("screenshot", window="Todo", delay=0, question="is Save visible?")]},
            {"content": "The Save button is missing, I will add it."},
        ]
        self.run_turn(a)
        (result,) = self.tool_results(a)
        self.assertTrue(result.startswith("OK: screenshot of the window 'Todo'"))
        self.assertIn("Save button is missing", result)
        self.assertFalse(any(m.get("images") for m in a.history))
        last_main = self.fake.chats(True)[-1]
        self.assertFalse(any(m.get("images") for m in last_main["messages"]))
        self.assertIn("Save button is missing", last_main["messages"][-1]["content"])
        self.assertIn("is Save visible?", self.fake.chats(False)[0]["messages"][0]["content"])
        self.assertEqual(a.stats.shots, 1)
        log = [json.loads(x) for x in a.log_path.read_text(encoding="utf-8").splitlines()]
        shot = [r for r in log if r["event"] == "screenshot"][0]
        self.assertEqual(shot["helper"], "qwen3.5:0.8b")
        self.assertIn("Save button", shot["seen"])
        self.assertEqual(len(list((agent.LOG_DIR / "shots").glob("*.png"))), 1)

    def test_helper_failure_is_a_tool_error_not_a_crash(self):
        a = self.make_agent()
        self.fake.helper_failures = 99
        self.fake.main_replies = [{"tool_calls": [call("screenshot", delay=0)]}, {"content": "OK, reading files instead."}]
        self.run_turn(a)
        (result,) = self.tool_results(a)
        self.assertTrue(result.startswith("Error: the screenshot was taken but the vision model failed"))
        self.assertEqual(a.stats.errors, 1)

    def test_direct_path_unchanged_for_a_vision_main_model(self):
        a = self.make_agent(_helper="")
        self.fake.main_replies = [{"tool_calls": [call("screenshot", delay=0)]}, {"content": "Looks fine."}]
        self.run_turn(a)
        self.assertIn("attached in the next message", self.tool_results(a)[0])
        self.assertEqual(self.fake.chats(False), [])
        pictures = [m for m in self.fake.chats(True)[-1]["messages"] if m.get("images")]
        self.assertEqual(len(pictures), 1)

    def test_text_only_main_model_falls_back_to_helper(self):
        a = self.make_agent(_helper="")
        self.fake.reject_images = True
        self.fake.main_replies = [
            {"tool_calls": [call("screenshot", delay=0)]},
            {"tool_calls": [call("screenshot", delay=0)]},
            {"content": "Fixed."},
        ]
        self.run_turn(a)
        self.assertEqual(a.cfg["_helper"], "qwen3.5:0.8b")
        self.assertTrue(a.screenshots_on())
        self.assertFalse(any(m.get("images") for m in a.history))
        self.assertIn("Save button is missing", self.tool_results(a)[-1])

    def test_text_only_main_model_without_helper_turns_screenshots_off(self):
        a = self.make_agent(_helper="")
        a.cfg["vision"]["model_name"] = "missing:1b"
        self.fake.reject_images = True
        self.fake.main_replies = [{"tool_calls": [call("screenshot", delay=0)]}, {"content": "OK."}]
        self.run_turn(a)
        self.assertFalse(a.screenshots_on())
        self.assertNotIn("screenshot", [t["function"]["name"] for t in a.tools()])

    def test_list_windows_does_not_call_any_model(self):
        a = self.make_agent()
        with mock.patch.object(agent, "win_windows", return_value=[(1, "Todo - Brave"), (2, "cmd")]):
            out = a.tool_screenshot({"window": "list"})
        self.assertIn("Todo - Brave", out)
        self.assertEqual(self.fake.requests, [])
        self.take_shot.assert_not_called()

    def test_tools_and_prompt_follow_the_mode(self):
        a = self.make_agent()
        self.assertIn("A small vision model looks at it", a.system_text())
        self.assertIn("qwen3.5:0.8b describes", a.vision_status())
        a.cfg["_helper"] = ""
        self.assertIn("shows you a picture", a.system_text())
        a.cfg["_vision"] = False
        self.assertNotIn("screenshot", [t["function"]["name"] for t in a.tools()])
        self.assertNotIn("screenshot(", a.system_text())
        self.assertTrue(a.vision_status().startswith("off"))

    def test_vision_command(self):
        a = self.make_agent()
        with contextlib.redirect_stdout(io.StringIO()) as out:
            a.command("/vision off")
        self.assertFalse(a.screenshots_on())
        self.assertIn("switched off with /vision off", out.getvalue())
        with contextlib.redirect_stdout(io.StringIO()) as out:
            a.command("/vision on")
        self.assertTrue(a.screenshots_on())
        self.assertIn("qwen3.5:0.8b describes", out.getvalue())


class MainStartupTests(Base):
    def start(self, caps):
        self.fake.caps["MyGemma"] = caps
        agent.CONFIG_PATH.write_text(json.dumps({"host": self.fake.url, "footer": "off"}), encoding="utf-8")
        seen = {}

        def fake_repl(self_, first, once):
            seen["cfg"] = self_.cfg

        with mock.patch.object(agent.Agent, "repl", fake_repl), \
                mock.patch.object(sys, "argv", ["agent.py", "--cwd", self.tmp, "--allow", self.tmp]), \
                contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(agent.main(), 0)
        return seen["cfg"]

    def test_text_only_main_model_uses_helper(self):
        cfg = self.start(["completion", "tools"])
        self.assertTrue(cfg["_vision"])
        self.assertEqual(cfg["_helper"], "qwen3.5:0.8b")

    def test_vision_main_model_looks_itself(self):
        cfg = self.start(["completion", "tools", "vision"])
        self.assertTrue(cfg["_vision"])
        self.assertEqual(cfg["_helper"], "")
        self.assertFalse(any(p.get("model") == "qwen3.5:0.8b" for _path, p in self.fake.requests))

    def test_missing_helper_keeps_screenshots_off_with_reason(self):
        del self.fake.caps["qwen3.5:0.8b"]
        cfg = self.start(["completion", "tools"])
        self.assertFalse(cfg["_vision"])
        self.assertIn("ollama pull", cfg["_vision_why"])


def card(item_id, *parts):
    """One Marketplace card as Facebook renders it: a link with nested divs and spans."""
    inner = "".join('<div class="x1"><span style="color: red">%s</span></div>' % p for p in parts)
    return ('<a class="x1i10hfl" href="https://web.facebook.com/marketplace/item/%s/?ref=search&amp;t=1" role="link">'
            '<div><img src="x.jpg" alt="">%s</div></a>' % (item_id, inner))


MARKET_HTML = ("Version:0.9\r\nStartHTML:000\r\n<html><body><!--StartFragment-->"
               "<div>Marketplace</div><a href=\"/marketplace/\">Browse all</a>"
               + card("111", "Just listed", "DZD8,000", "Laptop Thomson", "Sidi Bel Abbès")
               + card("222", "DZD21", "Lenovo LOQ 15 RTX 4050", "Oran, Algeria")
               + card("333", "Free", "HP envy x360 panne", "Oran, Algeria")
               + card("444", "DZD11,500", "DZD115,000", "Dell pro 14 2025", "Oran, Algeria")
               + card("111", "DZD8,000", "Laptop Thomson", "Sidi Bel Abbès")       # same item twice
               + card("555", "DZD1", "Laptop 2024 edition", "Arzew")
               + "<!--EndFragment--></body></html>")


class MarketplaceParseTests(unittest.TestCase):
    def test_cards(self):
        items = agent.parse_marketplace(MARKET_HTML)
        self.assertEqual([i["id"] for i in items], ["111", "222", "333", "444", "555"])
        first = items[0]
        self.assertEqual((first["title"], first["price"], first["place"]), ("Laptop Thomson", 8000, "Sidi Bel Abbès"))
        self.assertEqual(first["link"], "https://www.facebook.com/marketplace/item/111/")
        self.assertEqual((items[3]["price"], items[3]["old"]), (11500, 115000))
        self.assertEqual(items[2]["price"], 0)
        self.assertEqual(items[4]["title"], "Laptop 2024 edition")   # a number in the title is not a price

    def test_prices(self):
        for raw, want in (("DZD15,000", 15000), ("15 000 DA", 15000), ("DZD21", 21), ("Free", 0),
                          ("Gratuit", 0), ("Laptop", None), ("Oran, Algeria", None)):
            self.assertEqual(agent.parse_price(raw), want, raw)

    def test_price_notes_leave_short_prices_to_the_model(self):
        items = {i["id"]: i for i in agent.parse_marketplace(MARKET_HTML)}
        self.assertEqual(agent.price_note(items["111"]), "8,000 DA")
        self.assertIn("21,000 or more", agent.price_note(items["222"]))
        self.assertIn("no real price", agent.price_note(items["333"]))
        self.assertIn("no real price", agent.price_note(items["555"]))
        self.assertIn("was 115,000", agent.price_note(items["444"]))

    def test_format_limit(self):
        out = agent.format_listings(agent.parse_marketplace(MARKET_HTML), 2)
        self.assertEqual(len(out.splitlines()), 3)
        self.assertIn("(3 more listings not shown)", out)

    def test_not_a_marketplace_page(self):
        self.assertEqual(agent.parse_marketplace("<p>hello <a href='/x'>x</a></p>"), [])

    def test_url(self):
        self.assertEqual(agent.marketplace_url("pc portable", 15000),
                         "https://www.facebook.com/marketplace/search?query=pc%20portable&maxPrice=15000&exact=false")
        self.assertEqual(agent.marketplace_url("laptop", 15000, 5000, "Oran"),
                         "https://www.facebook.com/marketplace/oran/search?query=laptop&minPrice=5000&maxPrice=15000&exact=false")


class BrowserToolTests(Base):
    def setUp(self):
        super().setUp()
        p = mock.patch.object(agent, "read_page", return_value=("Marketplace ... laptop ...", MARKET_HTML,
                                                                  "Facebook - Brave"))
        self.read_page = p.start()
        self.addCleanup(p.stop)

    def test_marketplace_search_end_to_end(self):
        a = self.make_agent()
        self.fake.main_replies = [
            {"tool_calls": [call("marketplace_search", query="laptop", max_price=15000)]},
            {"content": "1. Laptop Thomson, 8,000 DA, https://www.facebook.com/marketplace/item/111/"},
        ]
        self.run_turn(a, "find me a laptop under 15000 dzd on facebook marketplace")
        (result,) = self.tool_results(a)
        self.assertTrue(result.startswith("OK: 5 listings"))
        self.assertIn("Laptop Thomson | 8,000 DA | Sidi Bel Abbès | https://www.facebook.com/marketplace/item/111/", result)
        url = self.read_page.call_args[0][0]
        self.assertIn("query=laptop", url)
        self.assertIn("maxPrice=15000", url)
        self.assertIn("marketplace_search", [t["function"]["name"] for t in self.fake.chats(True)[0]["tools"]])
        self.assertIn("Sellers in Algeria often write short prices", self.fake.chats(True)[0]["messages"][0]["content"])

    def test_ask_mode_without_answer_denies(self):
        a = self.make_agent(mode="ask")
        with mock.patch("builtins.input", side_effect=EOFError), contextlib.redirect_stdout(io.StringIO()):
            out = a.tool_marketplace({"query": "laptop"})
        self.assertTrue(out.startswith("DENIED"))
        self.read_page.assert_not_called()

    def test_browser_errors_become_tool_errors(self):
        a = self.make_agent()
        self.read_page.side_effect = agent.BrowseError("the browser is no longer in front")
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(a.tool_marketplace({"query": "laptop"}), "Error: the browser is no longer in front")

    def test_login_wall(self):
        a = self.make_agent()
        self.read_page.return_value = ("Log in to Facebook\nEmail or phone", "<p>Log in</p>", "Facebook")
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertIn("log in to Facebook", a.tool_marketplace({"query": "laptop"}))

    def test_browse_plain_page_and_bad_url(self):
        a = self.make_agent()
        self.read_page.return_value = ("Hello world " * 1000, "<p>Hello</p>", "Example - Brave")
        with contextlib.redirect_stdout(io.StringIO()):
            out = a.tool_browse({"url": "https://example.com"})
            self.assertIn("chars cut", out)
            self.assertTrue(a.tool_browse({"url": "example.com"}).startswith("Error: url must be"))
        self.assertEqual(self.read_page.call_count, 1)

    def test_empty_query(self):
        a = self.make_agent()
        self.assertTrue(a.tool_marketplace({"query": " "}).startswith("Error: query is empty"))

    def test_browser_off_hides_tools(self):
        a = self.make_agent()
        a.cfg["browser"] = dict(agent.DEFAULTS["browser"], enabled=False)
        names = [t["function"]["name"] for t in a.tools()]
        self.assertNotIn("marketplace_search", names)
        self.assertNotIn("marketplace_search", a.system_text())
        self.assertTrue(a.dispatch(call("browse", url="https://x.com")).startswith("Unknown tool"))

    def test_text_tool_call_fallback_knows_the_new_tools(self):
        calls = agent.text_tool_calls('{"name": "marketplace_search", "arguments": {"query": "laptop"}}')
        self.assertEqual(calls[0]["function"]["name"], "marketplace_search")


class BrowserGuardTests(unittest.TestCase):
    def test_keys_stop_when_the_browser_is_not_in_front(self):
        user32 = mock.Mock()
        user32.GetForegroundWindow.return_value = 999
        with mock.patch.object(agent, "_gdi", return_value=(None, None, user32, None, None)):
            with self.assertRaises(agent.BrowseError):
                agent.win_keys(123, agent.VK_CTRL, 0x57)
            user32.keybd_event.assert_not_called()
            user32.GetForegroundWindow.return_value = 123
            agent.win_keys(123, agent.VK_END)
            self.assertEqual(user32.keybd_event.call_count, 2)


DDG_HTML = """
<div class="result results_links"><h2 class="result__title">
  <a rel="nofollow" class="result__a" href="//duckduckgo.com/l/?uddg=https%3A%2F%2Fdocs.ollama.com%2Fcontext-length&amp;rut=x">Context <b>length</b> - Ollama</a></h2>
  <a class="result__snippet" href="#">Setting a larger <b>context</b> length uses more memory.</a></div>
<div class="result result--ad"><a class="result__a" href="https://duckduckgo.com/y.js?ad_domain=x">Ad</a></div>
<div class="result"><a class="result__a" href="https://ollama.com/library/gemma3">gemma3</a>
  <a class="result__snippet">128K context window.</a></div>
<div class="result"><a class="result__a" href="https://ollama.com/library/gemma3">gemma3 again</a></div>
"""

DDG_LITE = """<table><tr><td><a rel="nofollow" href="https://example.com/a" class='result-link'>Example A</a></td></tr>
<tr><td class='result-snippet'>Snippet <b>A</b></td></tr></table>"""


class WebSearchTests(Base):
    def test_parse_html_page_unwraps_links_and_skips_ads_and_repeats(self):
        out = agent.parse_ddg(DDG_HTML)
        self.assertEqual([r["url"] for r in out], ["https://docs.ollama.com/context-length", "https://ollama.com/library/gemma3"])
        self.assertEqual(out[0]["title"], "Context length - Ollama")
        self.assertEqual(out[0]["snippet"], "Setting a larger context length uses more memory.")

    def test_parse_lite_page(self):
        self.assertEqual(agent.parse_ddg(DDG_LITE), [{"title": "Example A", "url": "https://example.com/a", "snippet": "Snippet A"}])

    def test_falls_back_to_lite_page(self):
        pages = iter([("<html>nothing here</html>", "text/html", ""), (DDG_LITE, "text/html", "")])
        with mock.patch.object(agent, "http_get", side_effect=lambda *a, **k: next(pages)) as get:
            self.assertEqual(len(agent.web_search("x")), 1)
        self.assertIn("lite.duckduckgo.com", get.call_args[0][0])

    def test_captcha_becomes_error(self):
        with mock.patch.object(agent, "http_get", return_value=("<form id=challenge-form>anomaly</form>", "text/html", "")):
            with self.assertRaises(agent.WebError) as e:
                agent.web_search("x")
        self.assertIn("captcha", str(e.exception))

    def test_web_search_end_to_end(self):
        a = self.make_agent()
        self.fake.main_replies = [
            {"tool_calls": [call("web_search", query="ollama context length")]},
            {"content": "It is set per model, see https://docs.ollama.com/context-length"},
        ]
        with mock.patch.object(agent, "http_get", return_value=(DDG_HTML, "text/html", "")):
            self.run_turn(a, "what is the ollama context length?")
        (result,) = self.tool_results(a)
        self.assertTrue(result.startswith("OK: 2 results"))
        self.assertIn("https://docs.ollama.com/context-length", result)
        self.assertIn("web_search", [t["function"]["name"] for t in self.fake.chats(True)[0]["tools"]])
        self.assertIn("call web_search", self.fake.chats(True)[0]["messages"][0]["content"])

    def test_fetch_page_text_and_paging(self):
        a = self.make_agent()
        a.cfg["web_search"] = dict(agent.DEFAULTS["web_search"], max_chars=500)
        html = ("<html><head><title>Doc</title><script>var x=1;</script></head><body><nav>menu</nav>"
                "<h1>Hello</h1>" + "<p>word word word</p>" * 100 + "</body></html>")
        with mock.patch.object(agent, "http_get", return_value=(html, "text/html; charset=utf-8", "https://x.com")), \
                contextlib.redirect_stdout(io.StringIO()):
            first = a.tool_fetch_page({"url": "https://x.com"})
            nxt = a.tool_fetch_page({"url": "https://x.com", "start": 500})
        self.assertTrue(first.startswith("OK: page 'Doc'"))
        self.assertIn("# Hello", first)
        self.assertNotIn("var x", first)
        self.assertNotIn("menu", first)
        self.assertIn("start=500", first)
        self.assertIn("from char 500", nxt)

    def test_fetch_page_refuses_binary_and_bad_url(self):
        a = self.make_agent()
        with mock.patch.object(agent, "http_get", return_value=("%PDF", "application/pdf", "")), \
                contextlib.redirect_stdout(io.StringIO()):
            self.assertIn("not a text page", a.tool_fetch_page({"url": "https://x.com/a.pdf"}))
        self.assertTrue(a.tool_fetch_page({"url": "x.com"}).startswith("Error: url must be"))

    def test_off_hides_tools(self):
        a = self.make_agent()
        a.cfg["web_search"] = dict(agent.DEFAULTS["web_search"], enabled=False)
        self.assertNotIn("web_search", [t["function"]["name"] for t in a.tools()])
        self.assertTrue(a.dispatch(call("web_search", query="x")).startswith("Unknown tool"))


FAKE_CLI = '''
import sys
text = open(sys.argv[1], encoding="utf-8").read()
for line in text.splitlines():
    print("-> Action(%r, {})" % line.split()[0])
    if "list apps" in line:
        print("Open windows (2):")
        print("  - Untitled - Notepad")
    if "boom" in line:
        print("Traceback (most recent call last):")
        print("  File x")
        print("ui_auto.engine.ActionError: text not found on screen: 'boom'")
        sys.exit(1)
    if "sleep" in line:
        import time; time.sleep(30)
'''

FAKE_PARSER = '''
class ParseError(Exception):
    pass
def parse_script(text):
    for i, line in enumerate(text.splitlines(), 1):
        if line.startswith("clik"):
            raise ParseError("line %d: unknown command: 'clik'" % i)
'''


class UiAutoTests(Base):
    def setUp(self):
        super().setUp()
        pkg = Path(self.tmp) / "uia" / "ui_auto"
        pkg.mkdir(parents=True)
        (pkg / "__init__.py").write_text("", encoding="utf-8")
        (pkg / "cli.py").write_text(FAKE_CLI, encoding="utf-8")
        (pkg / "parser.py").write_text(FAKE_PARSER, encoding="utf-8")
        p = mock.patch.object(agent, "find_ui_python", return_value=sys.executable)
        p.start()
        self.addCleanup(p.stop)

    def ui_agent(self, **over):
        a = self.make_agent()
        a.cfg["ui_auto"] = dict(agent.DEFAULTS["ui_auto"], engine_path=str(Path(self.tmp) / "uia"), **over)
        return a

    def run_ui(self, a, script, **kw):
        with contextlib.redirect_stdout(io.StringIO()):
            return a.tool_ui_auto(dict(script=script, **kw))

    def test_success_reports_steps_and_output_and_adds_panic_key(self):
        a = self.ui_agent()
        out = self.run_ui(a, 'open app "notepad"\nlist apps')
        self.assertTrue(out.startswith("OK: script finished, 2 steps"), out)
        self.assertIn("  - Untitled - Notepad", out)
        (saved,) = (agent.LOG_DIR / "ui_scripts").glob("*.uiscript")
        self.assertTrue(saved.read_text(encoding="utf-8").startswith("at f12 exit\n"))

    def test_failure_names_the_step_and_reason(self):
        out = self.run_ui(self.ui_agent(), 'open app "notepad"\nclick text "boom"')
        self.assertIn("stopped at step 2", out)
        self.assertIn("text not found on screen: 'boom'", out)
        self.assertNotIn("File x", out)

    def test_grammar_mistake_runs_nothing(self):
        out = self.run_ui(self.ui_agent(), 'open app "notepad"\nclik text "File"')
        self.assertIn("nothing was run", out)
        self.assertIn("line 2: unknown command", out)
        self.assertFalse((agent.LOG_DIR / "ui_scripts").exists())

    def test_keys_before_a_window_are_refused(self):
        a = self.ui_agent()
        self.assertTrue(self.run_ui(a, 'type "hi" and press enter').startswith("Refused"))
        self.assertTrue(self.run_ui(a, '// comment\nwait 1s\npress "ctrl+s"').startswith("Refused"))
        self.assertTrue(self.run_ui(a, 'focus app "notepad" and type "a and b"').startswith("OK"))

    def test_timeout_stops_the_script(self):
        out = self.run_ui(self.ui_agent(), 'open app "x"\nsleep', timeout=3)
        self.assertTrue(out.startswith("TIMEOUT after 3s"), out)

    def test_ask_mode_and_risky_execute(self):
        a = self.ui_agent()
        a.mode = "ask"
        with mock.patch("builtins.input", side_effect=EOFError):
            self.assertTrue(self.run_ui(a, 'open app "notepad"').startswith("DENIED"))
        a.mode = "auto"
        with mock.patch("builtins.input", side_effect=EOFError):
            self.assertTrue(self.run_ui(a, 'open app "x"\nx = clipboard\nexecute x with start << end >>').startswith("DENIED"))

    def test_hidden_when_engine_missing_or_off(self):
        a = self.ui_agent(engine_path=str(Path(self.tmp) / "nowhere"))
        self.assertNotIn("ui_auto", [t["function"]["name"] for t in a.tools()])
        self.assertNotIn("ui_auto(script", a.system_text())
        a = self.ui_agent()
        self.assertIn("ui_auto", [t["function"]["name"] for t in a.tools()])
        self.assertIn("14. Use ui_auto", a.system_text())
        a.cfg["ui_auto"]["enabled"] = False
        self.assertTrue(a.dispatch(call("ui_auto", script="list apps")).startswith("Unknown tool"))

    def test_python_candidates_reads_py_launcher(self):
        listing = (" -V:3.14 *        C:\\Users\\z\\Python\\pythoncore-3.14-64\\python.exe\n"
                   " -V:3.12          C:\\Program Files\\Python312\\python.exe\n")
        with mock.patch.object(agent.subprocess, "run", return_value=mock.Mock(stdout=listing)):
            out = agent.python_candidates("D:\\py\\python.exe")
        self.assertEqual(out[0], "D:\\py\\python.exe")
        self.assertIn("C:\\Program Files\\Python312\\python.exe", out)
        self.assertIn("C:\\Users\\z\\Python\\pythoncore-3.14-64\\python.exe", out)


class RegressionTests(unittest.TestCase):
    """Behaviour that existed before the vision helper and must not change."""

    def test_risky_commands_are_flagged(self):
        self.assertTrue(agent.risk_reason("del /s /q C:\\Users"))
        self.assertFalse(agent.risk_reason("dir"))

    def test_clip_keeps_head_and_tail(self):
        out = agent.clip("a" * 50 + "b" * 50, 20)
        self.assertTrue(out.startswith("a") and out.endswith("b"))
        self.assertIn("chars cut", out)

    def test_text_tool_calls_still_parse_screenshot(self):
        calls = agent.text_tool_calls('{"name": "screenshot", "arguments": {"window": "Todo"}}')
        self.assertEqual(calls[0]["function"]["name"], "screenshot")

    def test_post_chat_default_timeout_unchanged(self):
        client = mock.Mock()
        agent.post_chat(client, {"model": "m"})
        client.post.assert_called_once_with("/api/chat", {"model": "m"}, 900)


if __name__ == "__main__":
    unittest.main()
