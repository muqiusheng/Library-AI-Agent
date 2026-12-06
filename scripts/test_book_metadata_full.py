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
                self.assertEqual(collect.call_count, 21)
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
                self.assertEqual(collect.call_count, 21)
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

    def test_image_cdn_skips_robots_403_but_stops_on_image_403(self):
        calls = []

        def respond(request):
            calls.append(request.url.path)
            if request.url.path == "/robots.txt":
                return httpx.Response(403, request=request)
            if request.url.path == "/ok.jpg":
                return httpx.Response(200, content=b"img-bytes", headers={"content-type": "image/jpeg"}, request=request)
            return httpx.Response(403, request=request)

        with tempfile.TemporaryDirectory() as temporary, patch.object(adapters.time, "sleep"):
            client = adapters.CachedClient(Path(temporary), 2.5)
            client.client.close()
            client.client = httpx.Client(transport=httpx.MockTransport(respond))
            res = client.get("https://cdn-tiny.ryjiaoyu.com/ok.jpg", skip_robots=True)
            self.assertEqual(res.status_code, 200)
            self.assertNotIn("/robots.txt", calls)
            with self.assertRaises(adapters.SourceUnavailable) as ctx:
                client.get("https://cdn-tiny.ryjiaoyu.com/blocked.jpg", skip_robots=True)
            self.assertEqual(ctx.exception.status, "access_restricted")
            client.close()

    def test_phei_post_search_adapter(self):
        def respond(request):
            if request.url.path == "/robots.txt":
                return httpx.Response(200, text="User-agent: *\nAllow: /", request=request)
            if request.method == "POST" and "/module/goods/searchkey.jsp" in request.url.path:
                return httpx.Response(
                    200,
                    text='<a href="/module/goods/wssd_content.jsp?bookid=59196">Book</a>',
                    headers={"content-type": "text/html"},
                    request=request,
                )
            return httpx.Response(404, request=request)

        with tempfile.TemporaryDirectory() as temporary, patch.object(adapters.time, "sleep"):
            client = adapters.CachedClient(Path(temporary), 2.5)
            client.client.close()
            client.client = httpx.Client(transport=httpx.MockTransport(respond))
            urls = adapters.publisher_candidates(client, {"publisher": "电子工业出版社", "isbn": "9787121421334"})
            self.assertEqual(urls, ["https://www.phei.com.cn/module/goods/wssd_content.jsp?bookid=59196"])
            client.close()

    def test_dangdang_filters_secondhand_and_requires_primary_isbn(self):
        search_html = (
            '<ul class="bigimg">'
            '<li><a href="//product.dangdang.com/12500001.html">Python实战 9787121400001 非全新 实拍图</a></li>'
            '<li><a href="//product.dangdang.com/29420627.html">Python实战 9787121400001 正版</a></li>'
            '</ul>'
        )
        with tempfile.TemporaryDirectory() as temporary, patch.object(adapters.time, "sleep"):
            client = adapters.CachedClient(Path(temporary), 2.5)
            client.client.close()
            client.client = httpx.Client(
                transport=httpx.MockTransport(
                    lambda req: httpx.Response(200, text="User-agent: *\nAllow: /" if req.url.path == "/robots.txt" else search_html,
                                               headers={"content-type": "text/html"}, request=req)
                )
            )
            urls = adapters.dangdang_candidates(client, {"isbn": "9787121400001", "title": "Python实战"})
            self.assertEqual(urls, ["https://product.dangdang.com/29420627.html"])
            client.close()
        bad_soup = adapters.BeautifulSoup(
            '<h1>Python实战（九成新实拍图）</h1><div id="detail_describe">ISBN：9787121400001</div>', "lxml"
        )
        self.assertFalse(adapters.title_agrees(bad_soup, "Python实战", "9787121400001"))
        good_soup = adapters.BeautifulSoup(
            '<h1>Python实战</h1><div id="detail_describe">国际标准书号ISBN：9787121400001</div>', "lxml"
        )
        self.assertTrue(adapters.title_agrees(good_soup, "Python实战", "9787121400001"))

    def test_source_cooldown_recovers_before_permanent_stop(self):
        books = [{"row": n + 2, "catalog_id": str(n), "title": "Test", "publisher": "Test publisher",
                  "year": "2025", "volume": "", "isbn": "9787111670407", "isbn10": None,
                  "isbn_raw": "9787111670407", "isbn_invalid": None, "author": None} for n in range(4)]
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary); workbook = root / "fixture.xlsx"; workbook.write_bytes(b"fixture")
            output = root / "output"
            args = SimpleNamespace(workbook=workbook, output=output, sources=",".join(adapters.SOURCES),
                                   seed=1, resume=True, validate_only=False, sample_only=False,
                                   reuse_from=[], interval=2.5, urls=None, workers=1, cooldown_seconds=0.01)
            sanmin_calls = 0

            def fake_collect(client, book, source, *a, **kw):
                nonlocal sanmin_calls
                if source == "sanmin":
                    sanmin_calls += 1
                    if sanmin_calls <= 3:
                        return {**adapters.empty_result("request_error"), "errors": ["transient disconnect"]}
                return adapters.empty_result("not_found")

            with patch.object(full, "WORKBOOK", workbook), patch.object(full, "OUTPUT", output), \
                 patch.object(full, "EXPECTED", 4), patch.object(adapters, "read_sample", return_value=(4, books)), \
                 patch.object(adapters, "collect", side_effect=fake_collect), contextlib.redirect_stdout(io.StringIO()):
                full.run_full(args, adapters)
            rows = full.read_jsonl(output / "metadata.jsonl")
            self.assertEqual(sanmin_calls, 4)
            self.assertEqual(rows[-1]["sanmin"]["status"], "not_found")

    def test_reopen_backfill_preserves_existing_assets_and_tenlong_restriction(self):
        books = [
            {"row": 2, "catalog_id": "0", "title": "Complete", "publisher": "电子工业出版社",
             "year": "2025", "volume": "", "isbn": "9787121400001", "isbn10": None,
             "isbn_raw": "9787121400001", "isbn_invalid": None, "author": None},
            {"row": 3, "catalog_id": "1", "title": "Missing", "publisher": "电子工业出版社",
             "year": "2025", "volume": "", "isbn": "9787121400002", "isbn10": None,
             "isbn_raw": "9787121400002", "isbn_invalid": None, "author": None},
        ]
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary); workbook = root / "fixture.xlsx"; workbook.write_bytes(b"fixture")
            output = root / "output"; output.mkdir()
            fp = full.digest(workbook)
            full.adapters_dummy = None
            adapters.write_json(output / "input-manifest.json", {
                "path": str(workbook.resolve()), "sha256": fp, "size_bytes": 7, "count": 2,
                "started_at": "2026-12-01T00:00:00+00:00", "started_epoch": time.time(),
            })
            adapters.write_json(output / "client-state.json", {
                "network": {},
                "stopped_hosts": {
                    "www.tenlong.com.tw": ["access_restricted", "HTTP 403"],
                    "cdn-tiny.ryjiaoyu.com": ["access_restricted", "robots HTTP 403"],
                    "www.sanmin.com.tw": ["request_error", "Server disconnected"],
                },
                "source_stops": {"sanmin": "Three consecutive source failures"},
                "source_failures": {"sanmin": 3},
            })
            old_sources = ("publisher", "ituring", "epubit", "tenlong", "aijiaocai", "sanmin")
            for idx, book in enumerate(books):
                cov = {"path": "covers/publisher/ok.jpg", "url": "https://ex/ok.jpg", "sha256": "abc"} if idx == 0 else None
                toc = {"text": "第1章 a\n1.1 b\n第2章 c", "url": "https://ex/b", "level": "detailed", "completeness": "unchecked"}
                for s in old_sources:
                    res = adapters.empty_result("not_found")
                    if s == "publisher":
                        res = {"status": "matched" if idx == 0 else "source_unconfigured", "detail_url": "https://ex/b",
                               "cover": cov, "toc": toc if idx == 0 else None, "errors": []}
                    elif s == "sanmin" and idx == 1:
                        res = adapters.empty_result("source_suspended")
                    full.append_event(output / "progress.jsonl", {
                        "event": "source", "key": [book["row"], book["isbn"]], "input_sha256": fp, "source": s, "result": res,
                    })
                full.append_event(output / "progress.jsonl", {"event": "complete", "key": [book["row"], book["isbn"]], "input_sha256": fp})

            args = SimpleNamespace(workbook=workbook, output=output, sources=",".join(adapters.SOURCES),
                                   seed=1, resume=True, validate_only=False, sample_only=False,
                                   reuse_from=[], interval=2.5, urls=None, workers=1, reopen_backfill=True)
            calls = []

            def fake_collect(client, book, source, *a, **kw):
                calls.append((book["row"], source))
                return adapters.empty_result("not_found")

            with patch.object(full, "WORKBOOK", workbook), patch.object(full, "OUTPUT", output), \
                 patch.object(full, "EXPECTED", 2), patch.object(adapters, "read_sample", return_value=(2, books)), \
                 patch.object(adapters, "collect", side_effect=fake_collect), \
                 patch.object(adapters, "validate_assets", return_value={"verified_cover_files": 0}), \
                 contextlib.redirect_stdout(io.StringIO()):
                full.run_full(args, adapters)
            self.assertFalse(any(row_id == 2 for row_id, _ in calls))
            self.assertEqual(sorted(calls), [(3, "dangdang"), (3, "publisher"), (3, "sanmin")])
            state = json.loads((output / "client-state.json").read_text(encoding="utf-8"))
            self.assertEqual(state["stopped_hosts"], {"www.tenlong.com.tw": ["access_restricted", "HTTP 403"]})

    def test_phei_pure_toc_tab_and_placeholder_hash_blocked(self):
        phei_html = (
            '<div class="book_content_inner_title"><p>内容简介</p><p>目&nbsp;录</p><p>配套资源</p></div>'
            '<div class="book_inner_content">内容简介第1部分</div>'
            '<div class="book_inner_content"><textarea>第1章 概论\n1.1 基础\n第2章 实践</textarea></div>'
            '<div class="book_inner_content">本书配套资源下载</div>'
        )
        soup = adapters.BeautifulSoup(phei_html, "lxml")
        with tempfile.TemporaryDirectory() as temporary:
            client = adapters.CachedClient(Path(temporary), 2.5)
            text, url = adapters.contents(client, soup, "https://www.phei.com.cn/module/goods/wssd_content.jsp?bookid=1")
            self.assertIsNotNone(text)
            self.assertIn("第1章 概论", text)
            self.assertNotIn("内容简介", text)
            self.assertNotIn("配套资源", text)
            from PIL import Image
            import io
            buf = io.BytesIO()
            Image.new("RGB", (200, 250)).save(buf, format="JPEG")
            img_bytes = buf.getvalue()
            with patch.object(adapters, "PLACEHOLDER_SHA256", {adapters.hashlib.sha256(img_bytes).hexdigest()}), \
                 patch.object(client, "get", return_value=httpx.Response(200, content=img_bytes, request=httpx.Request("GET", "https://img3m3.ddimg.cn/1.jpg"))):
                res = adapters.save_cover(client, "https://img3m3.ddimg.cn/1.jpg", "https://product.dangdang.com/1.html", Path(temporary), "dangdang", {"isbn": "9787000000001", "row": 1})
                self.assertIsNone(res)
            client.close()

    def test_xduph_adapter_hyphen_search_cover_and_pure_toc(self):
        search_html = '<a href="BookDetail.aspx?doi=abc-123">数据结构</a>'
        detail_html = (
            '<h1>数据结构与算法分析</h1>'
            '<div class="book_info"><ul><li>I S B N：978-7-5606-5974-9</li></ul></div>'
            '<img src="ShowPic.aspx?path=%5cbook%5cabc.png&ptype=1 &vpath=1">'
            '<div class="intro">内容简介：第1章介绍...第2章介绍...</div>'
            '<ul id="catalogul"><li>第1章 绪论</li><li>1.1 概述</li><li>第2章 线性表</li></ul>'
        )
        seen_keywords = []

        def respond(request):
            if request.url.path == "/robots.txt":
                return httpx.Response(200, text="User-agent: *\nAllow: /", request=request)
            if "BookListContent.aspx" in request.url.path:
                seen_keywords.append(request.url.params.get("keyword"))
                return httpx.Response(200, text=search_html, headers={"content-type": "text/html"}, request=request)
            if "BookDetail.aspx" in request.url.path:
                return httpx.Response(200, text=detail_html, headers={"content-type": "text/html"}, request=request)
            return httpx.Response(404, request=request)

        with tempfile.TemporaryDirectory() as temporary, patch.object(adapters.time, "sleep"):
            client = adapters.CachedClient(Path(temporary), 2.5)
            client.client.close()
            client.client = httpx.Client(transport=httpx.MockTransport(respond))
            book = {"publisher": "西安电子科技大学出版社", "isbn": "9787560659749", "isbn_raw": "978-7-5606-5974-9", "title": "数据结构与算法分析"}
            urls = adapters.publisher_candidates(client, book)
            self.assertEqual(seen_keywords, ["978-7-5606-5974-9"])
            self.assertEqual(urls, ["https://www.xduph.com/Pages/BookDetail.aspx?doi=abc-123"])
            soup, base = adapters.source_page(client, urls[0], "publisher")
            self.assertTrue(adapters.title_agrees(soup, book["title"], book["isbn"]))
            cov = adapters.cover_candidate(soup, base, book["isbn"])
            self.assertEqual(cov, "https://www.xduph.com/Pages/ShowPic.aspx?path=%5cbook%5cabc.png&ptype=1&vpath=1")
            toc, toc_url = adapters.contents(client, soup, base)
            self.assertIn("第1章 绪论", toc)
            self.assertNotIn("内容简介", toc)
            # Ensure empty #catalogul never falls back to intro text
            no_toc_soup = adapters.BeautifulSoup('<h1>数据结构</h1><div class="book_info">ISBN: 978-7-5606-5974-9</div><div class="head_div">目录</div><div>第1章 假简介\n1.1 假内容</div>', "lxml")
            self.assertEqual(adapters.contents(client, no_toc_soup, base), (None, None))
            # Ensure prose preface misfiled inside ul#catalogul (without line-leading chapter headings) is rejected
            preface_soup = adapters.BeautifulSoup(
                '<h1>立体视觉</h1><div class="book_info">ISBN: 978-7-5606-7643-2</div>'
                '<ul id="catalogul"><p>本书系统介绍了立体视觉技术。全书共8章。第1章为绪论，第2章为特征提取，第3章为相机标定。</p><p>作 者</p></ul>',
                "lxml",
            )
            self.assertEqual(adapters.contents(client, preface_soup, base), (None, None))
            client.close()

    def test_bitpress_adapter_base64_search_cover_and_no_intro_fallback(self):
        detail_html = (
            '<div class="bookxq_title">Python程序设计教程</div>'
            '<div class="bookxq_detail">作\u2003\u2003者：测试作者</div>'
            '<div class="bookxq_detail">标准书号：978-7-5682-9603-8</div>'
            '<img src="/uploads/books/9787568296038/9787568296038_B.jpg?v=123">'
            '<div class="layui-tabs-body">本书共分15个模块：第1部分为基础，第2部分为应用。</div>'
            '<div class="bookxq_ml">暂无目录</div>'
        )
        seen_params = []

        def respond(request):
            if request.url.path == "/robots.txt":
                return httpx.Response(404, text="Not Found", request=request)
            if "search_books.php" in request.url.path:
                seen_params.append(request.url.params.get("param"))
                return httpx.Response(200, text='<a href="/books/show.php?param=aWQ9MjAzNzM=">Book</a>', headers={"content-type": "text/html"}, request=request)
            if "show.php" in request.url.path:
                return httpx.Response(200, text=detail_html, headers={"content-type": "text/html"}, request=request)
            return httpx.Response(404, request=request)

        with tempfile.TemporaryDirectory() as temporary, patch.object(adapters.time, "sleep"):
            client = adapters.CachedClient(Path(temporary), 2.5)
            client.client.close()
            client.client = httpx.Client(transport=httpx.MockTransport(respond))
            book = {"publisher": "北京理工大学出版社有限责任公司", "isbn": "9787568296038", "title": "Python程序设计教程"}
            urls = adapters.publisher_candidates(client, book)
            self.assertEqual(urls, ["https://www.bitpress.com.cn/books/show.php?param=aWQ9MjAzNzM="])
            self.assertTrue(seen_params[0])
            soup, base = adapters.source_page(client, urls[0], "publisher")
            self.assertTrue(adapters.title_agrees(soup, book["title"], book["isbn"]))
            self.assertEqual(
                adapters.cover_candidate(soup, base, book["isbn"]),
                "https://www.bitpress.com.cn/uploads/books/9787568296038/9787568296038_B.jpg?v=123",
            )
            self.assertEqual(adapters.contents(client, soup, base), (None, None))
            client.close()

    def test_buaapress_adapter_json_search_placeholder_and_no_intro_fallback(self):
        detail_html = (
            '<h1>图书 专区</h1>'
            '<h1 class="book-name">MicroPython实战</h1>'
            '<div class="book-detail-info">ISBN 978-7-5124-3678-7</div>'
            '<div class="swiper-slide"><img src="https://service.buaapress.com.cn/_mz/editor/attached/image/2022/cover.png"></div>'
            '<div id="section1">内容简介 第1章 简介\n第2章 简介</div>'
        )
        noimg_html = (
            '<h1 class="book-name">汇编语言</h1>'
            '<div class="book-detail-info">ISBN 978-7-5124-3386-1</div>'
            '<div class="swiper-slide"><img src="https://service.buaapress.com.cn/images/noimg-420x420.jpg"></div>'
            '<div id="section2"><p>第1章 概论</p><p>1.1 指令</p><p>第2章 寻址</p></div>'
        )

        def respond(request):
            if request.url.path == "/robots.txt":
                return httpx.Response(404, text="Not Found", request=request)
            if "/getBooksByType/" in request.url.path:
                if request.url.path.endswith("/9787512434981"):
                    return httpx.Response(400, json={"code": "0", "status": "error", "msg": "BookNotFounded"}, request=request)
                return httpx.Response(200, json={"code": "1", "data": {"book_list": [{"book_url": "http://service.buaapress.com.cn/mzs/book/detail/id/7551"}]}}, request=request)
            if request.url.path.endswith("/7551"):
                return httpx.Response(200, text=detail_html, headers={"content-type": "text/html"}, request=request)
            return httpx.Response(404, request=request)

        with tempfile.TemporaryDirectory() as temporary, patch.object(adapters.time, "sleep"):
            client = adapters.CachedClient(Path(temporary), 2.5)
            client.client.close()
            client.client = httpx.Client(transport=httpx.MockTransport(respond))
            self.assertEqual(
                adapters.publisher_candidates(client, {"publisher": "北京航空航天大学出版社", "isbn": "9787512434981", "title": "NotFound"}),
                [],
            )
            book = {"publisher": "北京航空航天大学出版社", "isbn": "9787512436787", "title": "MicroPython实战"}
            urls = adapters.publisher_candidates(client, book)
            self.assertEqual(urls, ["https://service.buaapress.com.cn/mzs/book/detail/id/7551"])
            soup, base = adapters.source_page(client, urls[0], "publisher")
            self.assertTrue(adapters.title_agrees(soup, book["title"], book["isbn"]))
            self.assertEqual(
                adapters.cover_candidate(soup, base, book["isbn"]),
                "https://service.buaapress.com.cn/_mz/editor/attached/image/2022/cover.png",
            )
            self.assertEqual(adapters.contents(client, soup, base), (None, None))
            soup2 = adapters.BeautifulSoup(noimg_html, "lxml")
            self.assertTrue(adapters.COVER_PLACEHOLDER.search(adapters.cover_candidate(soup2, base, "9787512433861")))
            toc2, _ = adapters.contents(client, soup2, base)
            self.assertIn("第1章 概论", toc2)
            client.close()

    def test_sanmin_host_interval_and_http_405_stop(self):
        sleep_calls = []

        def respond(request):
            if request.url.path == "/robots.txt":
                return httpx.Response(200, text="User-agent: *\nAllow: /", request=request)
            if request.url.path == "/ok":
                return httpx.Response(200, text="ok", headers={"content-type": "text/plain"}, request=request)
            return httpx.Response(405, request=request)

        with tempfile.TemporaryDirectory() as temporary, patch.object(adapters.time, "sleep", side_effect=lambda s: sleep_calls.append(s)):
            client = adapters.CachedClient(Path(temporary), 2.5)
            client.client.close()
            client.client = httpx.Client(transport=httpx.MockTransport(respond))
            client.get("https://www.sanmin.com.tw/ok")
            self.assertTrue(any(s >= 3.0 for s in sleep_calls))
            with self.assertRaises(adapters.SourceUnavailable) as ctx:
                client.get("https://www.sanmin.com.tw/blocked")
            self.assertEqual(ctx.exception.status, "access_restricted")
            self.assertIn("HTTP 405", client.stopped_hosts["www.sanmin.com.tw"][1])
            client.close()

    def test_reopen_phase2_idempotent_and_preserves_complete_and_restricted(self):
        books = [
            {"row": 2, "catalog_id": "0", "title": "Complete", "publisher": "西安电子科技大学出版社",
             "year": "2025", "volume": "", "isbn": "9787560600001", "isbn10": None,
             "isbn_raw": "9787560600001", "isbn_invalid": None, "author": None},
            {"row": 3, "catalog_id": "1", "title": "MissingXduph", "publisher": "西安电子科技大学出版社",
             "year": "2025", "volume": "", "isbn": "9787560600002", "isbn10": None,
             "isbn_raw": "9787560600002", "isbn_invalid": None, "author": None},
            {"row": 4, "catalog_id": "2", "title": "MissingPhei", "publisher": "电子工业出版社",
             "year": "2025", "volume": "", "isbn": "9787121400003", "isbn10": None,
             "isbn_raw": "9787121400003", "isbn_invalid": None, "author": None},
        ]
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary); workbook = root / "fixture.xlsx"; workbook.write_bytes(b"fixture")
            output = root / "output"; output.mkdir()
            fp = full.digest(workbook)
            adapters.write_json(output / "input-manifest.json", {
                "path": str(workbook.resolve()), "sha256": fp, "size_bytes": 7, "count": 3,
                "started_at": "2026-12-01T00:00:00+00:00", "started_epoch": time.time(),
            })
            adapters.write_json(output / "client-state.json", {
                "network": {},
                "stopped_hosts": {
                    "www.tenlong.com.tw": ["access_restricted", "HTTP 403"],
                    "product.dangdang.com": ["access_restricted", "HTTP 405"],
                    "www.sanmin.com.tw": ["request_error", "EOF"],
                },
                "source_stops": {"sanmin": "Repeated failures", "dangdang": "HTTP 405"},
                "source_failures": {"sanmin": 3, "dangdang": 3},
            })
            for idx, book in enumerate(books):
                cov = {"path": "covers/publisher/ok.jpg", "url": "https://ex/ok.jpg", "sha256": "abc"} if idx == 0 else None
                toc = {"text": "第1章 a\n1.1 b\n第2章 c", "url": "https://ex/b", "level": "detailed", "completeness": "unchecked"}
                for s in adapters.SOURCES:
                    res = adapters.empty_result("not_found")
                    if s == "publisher":
                        if idx == 0:
                            res = {"status": "matched", "detail_url": "https://ex/b", "cover": cov, "toc": toc, "errors": []}
                        elif idx == 1:
                            res = adapters.empty_result("source_unconfigured")
                        else:
                            res = adapters.empty_result("server_unavailable")
                    elif s == "sanmin" and idx == 1:
                        res = adapters.empty_result("source_suspended")
                    elif s == "dangdang" and idx in (1, 2):
                        res = adapters.empty_result("source_suspended")
                    elif s == "tenlong":
                        res = adapters.empty_result("access_restricted")
                    full.append_event(output / "progress.jsonl", {
                        "event": "source", "key": [book["row"], book["isbn"]], "input_sha256": fp, "source": s, "result": res,
                    })
                full.append_event(output / "progress.jsonl", {"event": "complete", "key": [book["row"], book["isbn"]], "input_sha256": fp})

            args = SimpleNamespace(workbook=workbook, output=output, sources=",".join(adapters.SOURCES),
                                   seed=1, resume=True, validate_only=False, sample_only=False,
                                   reuse_from=[], interval=2.5, urls=None, workers=1, reopen_phase2=True)
            calls = []

            def fake_collect(client, book, source, *a, **kw):
                calls.append((book["row"], source))
                return adapters.empty_result("not_found")

            with patch.object(full, "WORKBOOK", workbook), patch.object(full, "OUTPUT", output), \
                 patch.object(full, "EXPECTED", 3), patch.object(adapters, "read_sample", return_value=(3, books)), \
                 patch.object(adapters, "collect", side_effect=fake_collect), \
                 patch.object(adapters, "validate_assets", return_value={"verified_cover_files": 0}), \
                 contextlib.redirect_stdout(io.StringIO()):
                full.run_full(args, adapters)
                self.assertEqual(sorted(calls), [(3, "publisher"), (3, "sanmin"), (4, "publisher")])
                calls.clear()
                # Re-running --reopen-phase2 must be idempotent
                full.run_full(args, adapters)
                self.assertEqual(calls, [])
            state = json.loads((output / "client-state.json").read_text(encoding="utf-8"))
            self.assertIn("www.tenlong.com.tw", state["stopped_hosts"])
            self.assertIn("product.dangdang.com", state["stopped_hosts"])
            self.assertNotIn("www.sanmin.com.tw", state["stopped_hosts"])
            self.assertEqual(state["source_stops"], {"dangdang": "HTTP 405"})
            self.assertNotIn("sanmin", state["source_stops"])
            client_tmp = adapters.CachedClient(output, 2.5)
            client_tmp.close()

    def test_51eds_adapter_list_isbn_filter_cover_and_pure_toc_tab(self):
        list_html = (
            '<ul>'
            '<li><a href="../tMaterial/searchTeachingMaterialDetail.action?teachingMaterialId=8751">Java程序设计</a> 书号：9787113336080</li>'
            '<li><a href="../tMaterial/searchTeachingMaterialDetail.action?teachingMaterialId=6688">Java程序设计</a> 书号：9787113277666</li>'
            '</ul>'
        )
        detail_html = (
            '<div class="course-detail-right"><p class="course-title">Java程序设计</p>'
            '<span class="textbook-info-left">书号：9787113277666</span></div>'
            '<img src="../common/searchBinaryFile.action?fileId=37634">'
            '<div class="textbook-introduce-nav"><span>内容简介</span><span>前言</span><span>目录</span><span>作者介绍</span></div>'
            '<ul>'
            '<li>本书第1章介绍...第2章介绍...</li>'
            '<li>前言：本书编写过程中...</li>'
            '<li>第1章 Java概述\n1.1 语言特点\n第2章 面向对象</li>'
            '<li>张三，教授</li>'
            '</ul>'
        )

        def respond(request):
            if request.url.path == "/robots.txt":
                return httpx.Response(404, text="Not Found", request=request)
            if "seatchTeachingMaterialList.action" in request.url.path:
                return httpx.Response(200, text=list_html, headers={"content-type": "text/html"}, request=request)
            if "searchTeachingMaterialDetail.action" in request.url.path:
                return httpx.Response(200, text=detail_html, headers={"content-type": "text/html"}, request=request)
            return httpx.Response(404, request=request)

        with tempfile.TemporaryDirectory() as temporary, patch.object(adapters.time, "sleep"):
            client = adapters.CachedClient(Path(temporary), 2.5)
            client.client.close()
            client.client = httpx.Client(transport=httpx.MockTransport(respond))
            book = {"publisher": "中国铁道出版社有限公司", "isbn": "9787113277666", "title": "Java程序设计:云课版"}
            urls = adapters.publisher_candidates(client, book)
            self.assertEqual(urls, ["https://www.51eds.com/tdjy/tMaterial/searchTeachingMaterialDetail.action?teachingMaterialId=6688"])
            soup, base = adapters.source_page(client, urls[0], "publisher")
            self.assertTrue(adapters.title_agrees(soup, book["title"], book["isbn"]))
            self.assertEqual(
                adapters.cover_candidate(soup, base, book["isbn"]),
                "https://www.51eds.com/tdjy/common/searchBinaryFile.action?fileId=37634",
            )
            toc, _ = adapters.contents(client, soup, base)
            self.assertIn("第1章 Java概述", toc)
            self.assertNotIn("张三，教授", toc)
            self.assertNotIn("前言：", toc)
            client.close()

    def test_sinobook_adapter_post_isbn_cover_and_pure_toc_row(self):
        search_html = '<a href="bookdetail.cfm?iBookNo=1069058">Python网络爬虫框架Scrapy</a>'
        detail_html = (
            '<table class="tblBrow"><tr><td class="tdbname">Python网络爬虫框架Scrapy从入门到精通</td></tr>'
            '<tr><td>ISBN：978-7-301-32022-8</td></tr></table>'
            '<img src="../../press/pd/301/bkimg/1069058.jpg">'
            '<table>'
            '<tr><td class="tdCaptionD">章节目录：</td></tr>'
            '<tr><td>第1章 Scrapy框架简介\n1.1 Scrapy简介\n第2章 爬虫知识</td></tr>'
            '<tr><td class="tdCaptionD">内容试读：</td></tr>'
            '<tr><td>欢迎来到Scrapy的世界，第1章内容非常精彩，第2章同样精彩。</td></tr>'
            '</table>'
        )
        seen_keywords = []

        def respond(request):
            if request.url.path == "/robots.txt":
                return httpx.Response(404, text="Not Found", request=request)
            if request.method == "POST" and "book.cfm" in request.url.path:
                seen_keywords.append(request.content.decode("utf-8"))
                return httpx.Response(200, text=search_html, headers={"content-type": "text/html"}, request=request)
            if "bookdetail.cfm" in request.url.path:
                return httpx.Response(200, text=detail_html, headers={"content-type": "text/html"}, request=request)
            return httpx.Response(404, request=request)

        with tempfile.TemporaryDirectory() as temporary, patch.object(adapters.time, "sleep"):
            client = adapters.CachedClient(Path(temporary), 2.5)
            client.client.close()
            client.client = httpx.Client(transport=httpx.MockTransport(respond))
            book = {"publisher": "北京大学出版社", "isbn": "9787301320228", "isbn_raw": "978-7-301-32022-8", "title": "Python网络爬虫框架Scrapy从入门到精通"}
            urls = adapters.publisher_candidates(client, book)
            self.assertIn("978-7-301-32022-8", seen_keywords[0])
            self.assertEqual(urls, ["https://www.sinobook.com.cn/b2c/scrp/bookdetail.cfm?iBookNo=1069058"])
            soup, base = adapters.source_page(client, urls[0], "publisher")
            self.assertTrue(adapters.title_agrees(soup, book["title"], book["isbn"]))
            self.assertEqual(
                adapters.cover_candidate(soup, base, book["isbn"]),
                "https://www.sinobook.com.cn/press/pd/301/bkimg/1069058.jpg",
            )
            toc, _ = adapters.contents(client, soup, base)
            self.assertIn("第1章 Scrapy框架简介", toc)
            self.assertNotIn("欢迎来到Scrapy的世界", toc)
            empty_toc_soup = adapters.BeautifulSoup(
                detail_html.replace("第1章 Scrapy框架简介\n1.1 Scrapy简介\n第2章 爬虫知识", ""),
                "lxml",
            )
            self.assertEqual(adapters.contents(client, empty_toc_soup, base), (None, None))
            client.close()

    def test_reopen_phase3_idempotent_and_preserves_complete_and_restricted(self):
        books = [
            {"row": 2, "catalog_id": "0", "title": "Complete", "publisher": "北京大学出版社",
             "year": "2025", "volume": "", "isbn": "9787301000001", "isbn10": None,
             "isbn_raw": "978-7-301-00000-1", "isbn_invalid": None, "author": None},
            {"row": 3, "catalog_id": "1", "title": "MissingPKU", "publisher": "北京大学出版社",
             "year": "2025", "volume": "", "isbn": "9787301000002", "isbn10": None,
             "isbn_raw": "978-7-301-00000-2", "isbn_invalid": None, "author": None},
            {"row": 4, "catalog_id": "2", "title": "MissingRailway", "publisher": "中国铁道出版社有限公司",
             "year": "2025", "volume": "", "isbn": "9787113000003", "isbn10": None,
             "isbn_raw": "978-7-113-00000-3", "isbn_invalid": None, "author": None},
        ]
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary); workbook = root / "fixture.xlsx"; workbook.write_bytes(b"fixture")
            output = root / "output"; output.mkdir()
            fp = full.digest(workbook)
            adapters.write_json(output / "input-manifest.json", {
                "path": str(workbook.resolve()), "sha256": fp, "size_bytes": 7, "count": 3,
                "started_at": "2026-12-01T00:00:00+00:00", "started_epoch": time.time(),
            })
            adapters.write_json(output / "client-state.json", {
                "network": {},
                "stopped_hosts": {
                    "www.tenlong.com.tw": ["access_restricted", "HTTP 403"],
                    "product.dangdang.com": ["access_restricted", "HTTP 405"],
                    "www.sanmin.com.tw": ["request_error", "EOF"],
                },
                "source_stops": {"dangdang": "HTTP 405"},
                "source_failures": {"dangdang": 3},
            })
            for idx, book in enumerate(books):
                cov = {"path": "covers/publisher/ok.jpg", "url": "https://ex/ok.jpg", "sha256": "abc"} if idx == 0 else None
                toc = {"text": "第1章 a\n1.1 b\n第2章 c", "url": "https://ex/b", "level": "detailed", "completeness": "unchecked"}
                for s in adapters.SOURCES:
                    res = adapters.empty_result("not_found")
                    if s == "publisher":
                        if idx == 0:
                            res = {"status": "matched", "detail_url": "https://ex/b", "cover": cov, "toc": toc, "errors": []}
                        else:
                            res = adapters.empty_result("source_unconfigured")
                    elif s == "sanmin" and idx == 1:
                        res = adapters.empty_result("request_error")
                    elif s == "dangdang" and idx in (1, 2):
                        res = adapters.empty_result("source_suspended")
                    elif s == "tenlong":
                        res = adapters.empty_result("access_restricted")
                    full.append_event(output / "progress.jsonl", {
                        "event": "source", "key": [book["row"], book["isbn"]], "input_sha256": fp, "source": s, "result": res,
                    })
                full.append_event(output / "progress.jsonl", {"event": "complete", "key": [book["row"], book["isbn"]], "input_sha256": fp})

            args = SimpleNamespace(workbook=workbook, output=output, sources=",".join(adapters.SOURCES),
                                   seed=1, resume=True, validate_only=False, sample_only=False,
                                   reuse_from=[], interval=2.5, urls=None, workers=1, reopen_phase3=True)
            calls = []

            def fake_collect(client, book, source, *a, **kw):
                calls.append((book["row"], source))
                return adapters.empty_result("not_found")

            with patch.object(full, "WORKBOOK", workbook), patch.object(full, "OUTPUT", output), \
                 patch.object(full, "EXPECTED", 3), patch.object(adapters, "read_sample", return_value=(3, books)), \
                 patch.object(adapters, "collect", side_effect=fake_collect), \
                 patch.object(adapters, "validate_assets", return_value={"verified_cover_files": 0}), \
                 contextlib.redirect_stdout(io.StringIO()):
                full.run_full(args, adapters)
                self.assertEqual(sorted(calls), [(3, "publisher"), (3, "sanmin"), (4, "publisher")])
                calls.clear()
                full.run_full(args, adapters)
                self.assertEqual(calls, [])
            state = json.loads((output / "client-state.json").read_text(encoding="utf-8"))
            self.assertIn("www.tenlong.com.tw", state["stopped_hosts"])
            self.assertIn("product.dangdang.com", state["stopped_hosts"])
            self.assertNotIn("www.sanmin.com.tw", state["stopped_hosts"])
            self.assertEqual(state["source_stops"], {"dangdang": "HTTP 405"})

    def test_buptpress_adapter_post_token_search_cover_and_pure_toc_block(self):
        seen_data = []
        token = "48E7A4DA67D682EFB722BBE0B28A0645"
        search_html = (
            '<html><body><div class="list">'
            '<a href="/StaticPage/bookcontent_19C5491B9103A7FB.html">微机原理与接口技术</a>'
            "</div></body></html>"
        )
        detail_html = """
        <html><head><meta http-equiv="Content-Type" content="text/html; charset=gb2312" /></head><body>
          <span class="s_bookName">微机原理与接口技术――基于Proteus仿真</span>
          <div class="right_list_count">
            书名： 微机原理与接口技术――基于Proteus仿真
            I S B N: 978-7-5635-6328-9
          </div>
          <img src="/bookimages/7419.jpg" />
          <div class="book_introduce">
            <p class="p_zdsa">内容简介</p>
            <div class="book_introduce_count">第1章 绝不应被误抓成目录的简介正文\n1.1 伪条目__PUA__</div>
          </div>
          <div class="book_introduce">
            <p class="p_zdsa">目录介绍</p>
            <div class="book_introduce_count">目录\n第1章 微型计算机基础知识概述 1\n1.1 微机的基本结构 1\n第2章 微处理器 14\n10.2.1 案例10__PUA__1的实现 240</div>
          </div>
        </body></html>
        """
        detail_bytes = detail_html.encode("gb18030").replace(b"__PUA__", b"\xaa\xb2")

        def respond(request):
            if request.url.path == "/robots.txt":
                return httpx.Response(200, text="User-agent: *\nDisallow: /b2ccms/\n", request=request)
            if request.url.path == "/Handler/bookcenter.ashx":
                seen_data.append(request.content.decode("utf-8"))
                return httpx.Response(200, text=token, request=request)
            if request.url.path == f"/StaticPage/search_{token}.html":
                return httpx.Response(200, text=search_html, request=request)
            if request.url.path == "/StaticPage/bookcontent_19C5491B9103A7FB.html":
                return httpx.Response(200, content=detail_bytes, headers={"Content-Type": "text/html; charset=gb2312"}, request=request)
            return httpx.Response(404, request=request)

        with tempfile.TemporaryDirectory() as temporary, patch.object(adapters.time, "sleep"):
            client = adapters.CachedClient(Path(temporary), 2.5)
            client.client.close()
            client.client = httpx.Client(transport=httpx.MockTransport(respond))
            book = {
                "publisher": "北京邮电大学出版社",
                "isbn": "9787563563289",
                "isbn_raw": "978-7-5635-6328-9",
                "title": "微机原理与接口技术:基于Proteus仿真",
            }
            urls = adapters.publisher_candidates(client, book)
            self.assertEqual(urls, ["https://www.buptpress.com/StaticPage/bookcontent_19C5491B9103A7FB.html"])
            self.assertIn("978-7-5635-6328-9", seen_data[0])
            soup, base = adapters.source_page(client, urls[0], "publisher")
            self.assertTrue(adapters.title_agrees(soup, book["title"], book["isbn"]))
            self.assertEqual(
                adapters.cover_candidate(soup, base, book["isbn"]),
                "https://www.buptpress.com/bookimages/7419.jpg",
            )
            toc, _ = adapters.contents(client, soup, base)
            self.assertIn("第1章 微型计算机基础知识概述 1", toc)
            self.assertIn("第2章 微处理器 14", toc)
            self.assertIn("案例10", toc)
            self.assertNotIn("绝不应被误抓成目录的简介正文", toc)
            no_toc_soup = adapters.BeautifulSoup(detail_html.replace("目录介绍", "作者简介"), "lxml")
            self.assertEqual(adapters.contents(client, no_toc_soup, base), (None, None))
            client.close()

    def test_reopen_phase4_idempotent_and_preserves_complete_and_restricted(self):
        books = [
            {"row": 2, "catalog_id": "0", "title": "CompleteBUPT", "publisher": "北京邮电大学出版社",
             "year": "2021", "volume": "", "isbn": "9787563500001", "isbn10": None,
             "isbn_raw": "978-7-5635-0000-1", "isbn_invalid": None, "author": None},
            {"row": 3, "catalog_id": "1", "title": "MissingBUPT", "publisher": "北京邮电大学出版社",
             "year": "2021", "volume": "", "isbn": "9787563500002", "isbn10": None,
             "isbn_raw": "978-7-5635-0000-2", "isbn_invalid": None, "author": None},
            {"row": 4, "catalog_id": "2", "title": "OtherPress", "publisher": "中国水利水电出版社",
             "year": "2021", "volume": "", "isbn": "9787517000003", "isbn10": None,
             "isbn_raw": "978-7-5170-0000-3", "isbn_invalid": None, "author": None},
        ]
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary); workbook = root / "fixture.xlsx"; workbook.write_bytes(b"fixture")
            output = root / "output"; output.mkdir()
            fp = full.digest(workbook)
            adapters.write_json(output / "input-manifest.json", {
                "path": str(workbook.resolve()), "sha256": fp, "size_bytes": 7, "count": 3,
                "started_at": "2026-12-01T00:00:00+00:00", "started_epoch": time.time(),
            })
            adapters.write_json(output / "client-state.json", {
                "network": {},
                "stopped_hosts": {
                    "www.tenlong.com.tw": ["access_restricted", "HTTP 403"],
                    "www.sinobook.com.cn": ["access_restricted", "HTTP 403"],
                    "www.buptpress.com": ["request_error", "timeout"],
                },
                "source_stops": {"dangdang": "HTTP 405"},
                "source_failures": {"dangdang": 3},
            })
            for idx, book in enumerate(books):
                cov = {"path": "covers/publisher/ok.jpg", "url": "https://ex/ok.jpg", "sha256": "abc"} if idx == 0 else None
                toc = {"text": "第1章 a\n1.1 b\n第2章 c", "url": "https://ex/b", "level": "detailed", "completeness": "unchecked"} if idx == 0 else None
                for s in adapters.SOURCES:
                    res = adapters.empty_result("not_found")
                    if s == "publisher":
                        if idx == 0:
                            res = {"status": "matched", "detail_url": "https://ex/b", "cover": cov, "toc": toc, "errors": []}
                        else:
                            res = adapters.empty_result("source_unconfigured")
                    elif s == "dangdang" and idx in (1, 2):
                        res = adapters.empty_result("source_suspended")
                    elif s == "tenlong":
                        res = adapters.empty_result("access_restricted")
                    full.append_event(output / "progress.jsonl", {
                        "event": "source", "key": [book["row"], book["isbn"]], "input_sha256": fp, "source": s, "result": res,
                    })
                full.append_event(output / "progress.jsonl", {"event": "complete", "key": [book["row"], book["isbn"]], "input_sha256": fp})

            args = SimpleNamespace(workbook=workbook, output=output, sources=",".join(adapters.SOURCES),
                                   seed=1, resume=True, validate_only=False, sample_only=False,
                                   reuse_from=[], interval=2.5, urls=None, workers=1, reopen_phase4=True)
            calls = []

            def fake_collect(client, book, source, *a, **kw):
                calls.append((book["row"], source))
                return adapters.empty_result("not_found")

            with patch.object(full, "WORKBOOK", workbook), patch.object(full, "OUTPUT", output), \
                 patch.object(full, "EXPECTED", 3), patch.object(adapters, "read_sample", return_value=(3, books)), \
                 patch.object(adapters, "collect", side_effect=fake_collect), \
                 patch.object(adapters, "validate_assets", return_value={"verified_cover_files": 0}), \
                 contextlib.redirect_stdout(io.StringIO()):
                full.run_full(args, adapters)
                self.assertEqual(calls, [(3, "publisher")])
                calls.clear()
                full.run_full(args, adapters)
                self.assertEqual(calls, [])
            state = json.loads((output / "client-state.json").read_text(encoding="utf-8"))
            self.assertIn("www.tenlong.com.tw", state["stopped_hosts"])
            self.assertIn("www.sinobook.com.cn", state["stopped_hosts"])
            self.assertNotIn("www.buptpress.com", state["stopped_hosts"])
            self.assertEqual(state["source_stops"], {"dangdang": "HTTP 405"})


if __name__ == "__main__":
    unittest.main()
