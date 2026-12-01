"""Offline regression checks for full-catalog durability and scope isolation."""

import contextlib
import io
import json
import tempfile
import unittest
import threading
import time
import httpx
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import book_metadata_full as full
import enrich_book_sample as adapters


class FullRunTests(unittest.TestCase):
    def test_csrf_form_is_fresh_per_session_but_search_response_is_reusable(self):
        calls = {"forms": 0, "posts": 0}

        def respond(request):
            if request.url.path == "/robots.txt":
                return httpx.Response(200, text="User-agent: *\nAllow: /", request=request)
            if request.method == "GET":
                calls["forms"] += 1
                return httpx.Response(200, text=f'<input name="__RequestVerificationToken" value="token{calls["forms"]}">',
                                      headers={"content-type": "text/html", "set-cookie": f'sid=session{calls["forms"]}; Path=/'}, request=request)
            calls["posts"] += 1
            self.assertIn(f'sid=session{calls["forms"]}', request.headers.get("cookie", ""))
            self.assertEqual(request.headers["RequestVerificationToken"], f'token{calls["forms"]}')
            return httpx.Response(200, json={"tbody": '<a href="book_123.html">Book</a>'}, request=request)

        with tempfile.TemporaryDirectory() as temporary, patch.object(adapters.time, "sleep"):
            output = Path(temporary)
            book = {"publisher": "清华大学出版社", "isbn": "9787302567387"}
            for session in range(2):
                client = adapters.CachedClient(output, 2.5)
                client.client.close()
                client.client = httpx.Client(transport=httpx.MockTransport(respond))
                self.assertEqual(len(adapters.publisher_candidates(client, book)), 1)
                if session == 0:
                    self.assertEqual(len(adapters.publisher_candidates(client, {**book, "isbn": "9787302560128"})), 1)
                client.close()
            self.assertEqual(calls, {"forms": 2, "posts": 2})

    def test_transient_windows_replace_denial_is_retried(self):
        with tempfile.TemporaryDirectory() as temporary:
            destination = Path(temporary) / "state.json"
            original = Path.replace
            attempts = []

            def replace(path, target):
                attempts.append(path)
                if len(attempts) == 1:
                    raise PermissionError("transient Windows reader")
                return original(path, target)

            with patch.object(Path, "replace", new=replace), patch.object(adapters.time, "sleep"):
                adapters.write_json(destination, {"saved": True})
            self.assertTrue(json.loads(destination.read_text(encoding="utf-8"))["saved"])
            self.assertEqual(len(attempts), 2)

    def test_same_host_requests_are_serialized(self):
        with tempfile.TemporaryDirectory() as temporary:
            client = adapters.CachedClient(Path(temporary), 2.5)
            active = 0
            maximum = 0
            lock = threading.Lock()

            def send(*args, **kwargs):
                nonlocal active, maximum
                with lock:
                    active += 1
                    maximum = max(maximum, active)
                time.sleep(0.02)
                with lock:
                    active -= 1

            with patch.object(client, "_request_locked", side_effect=send):
                with ThreadPoolExecutor(max_workers=4) as pool:
                    list(pool.map(lambda _: client.get("https://example.test/book"), range(8)))
            client.close()
            self.assertEqual(maximum, 1)

    def test_torn_journal_retains_complete_events(self):
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "progress.jsonl"
            full.append_event(path, {"event": "saved"})
            with path.open("ab") as file:
                file.write(b'{"unfinished":')
            self.assertEqual(full.read_jsonl(path, repair=True), [{"event": "saved"}])
            full.append_event(path, {"event": "next"})
            self.assertEqual(len(full.read_jsonl(path)), 2)

    def test_full_resume_does_not_request_or_duplicate_completed_books(self):
        books = [{"row": n + 2, "catalog_id": str(n), "title": "Test book", "publisher": "Test publisher",
                  "year": "2025", "volume": "", "isbn": "9787111670407", "isbn10": None,
                  "isbn_raw": "9787111670407", "isbn_invalid": None, "author": None} for n in range(3)]
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            workbook = root / "fixture.xlsx"
            workbook.write_bytes(b"offline-test-fixture")
            output = root / "output"
            args = SimpleNamespace(workbook=workbook, output=output, sources=",".join(adapters.SOURCES),
                                   seed=1, resume=True, validate_only=False, sample_only=False,
                                   reuse_from=[], interval=2.5, urls=None)
            with patch.object(full, "WORKBOOK", workbook), patch.object(full, "OUTPUT", output), \
                 patch.object(full, "EXPECTED", 3), patch.object(adapters, "read_sample", return_value=(3, books)), \
                 patch.object(adapters, "collect", side_effect=lambda *a, **kw: adapters.empty_result("not_found")) as collect, \
                 contextlib.redirect_stdout(io.StringIO()):
                full.run_full(args, adapters)
                self.assertEqual(collect.call_count, 18)
                collect.reset_mock()
                full.run_full(args, adapters)
                collect.assert_not_called()
            rows = full.read_jsonl(output / "metadata.jsonl")
            self.assertEqual(len(rows), 3)
            self.assertEqual(len({r["record_id"] for r in rows}), 3)
            self.assertTrue(all(r["termination_reason"] for r in rows))
            summary = json.loads((output / "summary.json").read_text(encoding="utf-8"))
            self.assertTrue(summary["validation"]["statistics_recomputed"])

    def test_connection_recovery_reopens_failures_and_keeps_access_restrictions(self):
        books = [{"row": n+2, "catalog_id": str(n), "title": "Test", "publisher": "Test publisher",
                  "year": "2025", "volume": "", "isbn": "9787111670407", "isbn10": None,
                  "isbn_raw": "9787111670407", "isbn_invalid": None, "author": None} for n in range(3)]
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary); workbook = root / "fixture.xlsx"; workbook.write_bytes(b"fixture")
            output = root / "output"
            args = SimpleNamespace(workbook=workbook, output=output, sources=",".join(adapters.SOURCES),
                                   seed=1, resume=True, validate_only=False, sample_only=False,
                                   reuse_from=[], interval=2.5, urls=None, recover_connection_refused=False)

            def unavailable(*args, **kwargs):
                return {**adapters.empty_result("request_error"), "errors": ["[WinError 10061] Connection refused"]}

            with patch.object(full, "WORKBOOK", workbook), patch.object(full, "OUTPUT", output), \
                 patch.object(full, "EXPECTED", 3), patch.object(adapters, "read_sample", return_value=(3, books)), \
                 patch.object(adapters, "collect", side_effect=unavailable), contextlib.redirect_stdout(io.StringIO()):
                full.run_full(args, adapters)
            state_file = output / "client-state.json"
            state = json.loads(state_file.read_text(encoding="utf-8"))
            state["stopped_hosts"] = {"blocked.test": ["access_restricted", "HTTP 403"],
                                      "offline.test": ["request_error", "[WinError 10061] Connection refused"]}
            adapters.write_json(state_file, state)
            args.recover_connection_refused = True
            probe = httpx.Response(200, request=httpx.Request("GET", "https://www.tup.com.cn/robots.txt"))
            with patch.object(full, "WORKBOOK", workbook), patch.object(full, "OUTPUT", output), \
                 patch.object(full, "EXPECTED", 3), patch.object(adapters, "read_sample", return_value=(3, books)), \
                 patch.object(adapters.httpx, "get", return_value=probe), \
                 patch.object(adapters, "collect", side_effect=lambda *a, **kw: adapters.empty_result("not_found")) as collect, \
                 contextlib.redirect_stdout(io.StringIO()):
                full.run_full(args, adapters)
                self.assertEqual(collect.call_count, 18)
            state = json.loads(state_file.read_text(encoding="utf-8"))
            self.assertEqual(state["stopped_hosts"], {"blocked.test": ["access_restricted", "HTTP 403"]})
            self.assertTrue(all(r["processing_complete"] for r in full.read_jsonl(output / "metadata.jsonl")))

    def test_recommendation_isbn_cannot_authorize_main_book(self):
        soup = adapters.BeautifulSoup(
            '<article id="book-metadata"><h1>Other book</h1>ISBN: 9787111671503</article>'
            '<aside>ISBN: 9787111670407</aside>', "lxml")
        self.assertFalse(adapters.title_agrees(soup, "Requested", "9787111670407"))

    def test_detailed_does_not_imply_complete(self):
        result = adapters.toc_record("第1章 基础\n1.1 概述\n第2章 实践", "https://example.test/book")
        self.assertEqual(result["level"], "detailed")
        self.assertEqual(result["completeness"], "unchecked")

    def test_toc_keeps_numbered_web_application_chapters(self):
        element = adapters.BeautifulSoup('<div>第1章 Web应用<br>1.1 会员登录功能实现<br>1.2 网站地图<br>第2章 部署</div>', 'lxml').div
        text = adapters.toc_text(element)
        self.assertIn("1.1 会员登录功能实现", text)
        self.assertIn("1.2 网站地图", text)


if __name__ == "__main__":
    unittest.main()
