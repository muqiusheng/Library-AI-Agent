"""Offline acceptance checks for Phase 6 rules."""

import tempfile
from pathlib import Path

import httpx
import pytest

import book_metadata_phase6 as p6
import enrich_book_sample as m


def test_lossless_formatting_and_idempotence():
    old = "第1章 入门 1.1 概述 1.1.1 环境 第2章 网络 IPv4 192.168.1.1 附录A 参考文献"
    fixed = p6.lossless_linebreaks(old)
    assert fixed.replace("\n", "") == old
    assert "192.168.1.1" in fixed
    assert "\n第2章" in fixed
    assert p6.lossless_linebreaks(fixed) == fixed
    result, changed = p6.repair_source({"toc": {"text": old, "url": "https://example.test/toc"}}, m)
    assert changed and result["toc"]["raw_text"] == old
    html = "第1章 入门<br/>1.1 概述<br/>第2章 应用"
    result, _ = p6.repair_source({"toc": {"text": html, "url": "https://example.test/toc"}}, m)
    assert result["toc"]["text"] == "第1章 入门\n1.1 概述\n第2章 应用"
    assert result["toc"]["raw_text"] == html


@pytest.mark.parametrize("text,level", [
    ("A01课 基础\nA01.1 概述\nA02课 提高", "detailed"),
    ("01 入门\n01-01 开始\n02-01 继续", "detailed"),
    ("实验一 入门\n实验二 进阶\n实验三 总结", "chapter_only"),
    ("1 Graphics 25\n2 Hardware 33\n3 Software 59", "chapter_only"),
    ("001 开始 1\n002 继续 2\n003 完成 3", "chapter_only"),
    ("这是一段内容简介。" * 10, "unknown"),
])
def test_verified_classification_patterns(text, level):
    assert m.toc_record(text, "https://example.test/toc")["level"] == level


def test_only_strict_improvements_accepted():
    old = {"text": "第1章 基础\n第2章 提高", "level": "chapter_only", "completeness": "unchecked"}
    result = {"status": "matched", "match": {"basis": "primary_isbn_exact"}}
    new = {"text": "第1章 基础\n1.1 基础概念\n1.2 应用\n第2章 提高\n2.1 综合实践", "level": "detailed", "completeness": "unchecked"}
    assert p6.upgrade_reason(old, new, result)
    assert not p6.upgrade_reason(old, old, result)
    for bad in (None, {**new, "text": new["text"] + "\n2.1.5"},
                {**new, "text": new["text"] + "\n加入购物车"},
                {**new, "text": new["text"] + "\n……\n第8章 结尾"},
                {**new, "completeness": "excerpt"}):
        assert not p6.upgrade_reason(old, bad, result)
    assert not p6.upgrade_reason(old, new, {"status": "version_unverified"})


def test_stopped_robots_never_request_book():
    with tempfile.TemporaryDirectory() as temporary:
        client = m.CachedClient(Path(temporary), 2.5)
        calls = []
        def respond(request):
            calls.append(str(request.url))
            return httpx.Response(405, request=request)
        client.client.close()
        client.client = httpx.Client(transport=httpx.MockTransport(respond))
        with pytest.raises(m.SourceUnavailable):
            client.get("https://example.test/book")
        with pytest.raises(m.SourceUnavailable):
            client.get("https://example.test/book2")
        assert calls == ["https://example.test/robots.txt"]
        client.close()


def test_disallow_stops_origin():
    with tempfile.TemporaryDirectory() as temporary:
        client = m.CachedClient(Path(temporary), 2.5)
        client.client.close()
        client.client = httpx.Client(transport=httpx.MockTransport(
            lambda req: httpx.Response(200, text="User-agent: *\nDisallow: /", request=req)))
        with pytest.raises(m.SourceUnavailable):
            client.get("https://example.test/book")
        assert client.stopped_hosts["example.test"][0] == "robots_disallowed"
        client.close()


@pytest.mark.parametrize("publisher,host", [
    ("电子科技大学出版社", "www.uestcp.com.cn"),
    ("西安交通大学出版社", "www.xjtupress.com"),
    ("天津大学出版社", "www.tjupress.com.cn"),
])
def test_new_official_adapters_primary_isbn_and_no_description_toc(publisher, host):
    isbn = "9787564793586"
    def respond(request):
        path = request.url.path
        if path == "/robots.txt":
            return httpx.Response(404, request=request)
        if host.endswith("uestcp.com.cn"):
            book = {"bookId": "7", "name": "嵌入式人工智能", "isbn": isbn,
                    "coverUrl": "/covers/book.jpg", "catalogue": "<p>第1章 入门</p><p>1.1 环境搭建</p><p>第2章 应用</p>",
                    "synopsis": "本书介绍人工智能。" * 30}
            return httpx.Response(200, json={"list": [book]} if path.endswith("/list") else book, request=request)
        if host.endswith("xjtupress.com"):
            if "search" in path:
                data = [{"id": 7, "type": 1, "title": "嵌入式人工智能"}, {"id": 999, "type": 2}]
            else:
                assert request.url.params.get("bookId") == "7"
                data = {"bookTitle": "嵌入式人工智能", "isbn": isbn, "bookImg": "/covers/book.jpg",
                        "bookCopyright": "第一版", "bookDesc": "第1章 假目录\n第2章 假目录"}
            return httpx.Response(200, json={"code": "10000", "data": data}, request=request)
        if path == "/booksearch":
            return httpx.Response(200, text='<a href="/book/detail/7">Book</a>', headers={"content-type": "text/html"}, request=request)
        return httpx.Response(200, text=f'<div class="details-header"><h4>嵌入式人工智能</h4></div>'
                              f'<div class="tushu_shuxing">ISBN: {isbn}</div>'
                              '<a class="lightbox-image"><img src="/attachments/book.jpg"></a>'
                              '<h3 class="tushu_neirong_title">内容介绍</h3><div>第1章 假目录\n第2章 假目录</div>',
                              headers={"content-type": "text/html"}, request=request)
    from unittest.mock import patch
    with tempfile.TemporaryDirectory() as temporary, patch.object(m.time, "sleep"):
        client = m.CachedClient(Path(temporary), 2.5)
        client.client.close()
        client.client = httpx.Client(transport=httpx.MockTransport(respond))
        book = {"publisher": publisher, "isbn": isbn, "title": "嵌入式人工智能"}
        urls = m.publisher_candidates(client, book)
        assert len(urls) == 1
        assert m.allowed(urls[0], m.publisher_domains(book))
        soup, base = m.source_page(client, urls[0], "publisher")
        assert m.title_agrees(soup, book["title"], isbn)
        assert not m.title_agrees(soup, book["title"], "9787302567387")
        assert m.cover_candidate(soup, base, isbn).endswith("book.jpg")
        text, _ = m.contents(client, soup, base)
        if host.endswith("uestcp.com.cn"):
            assert "1.1 环境搭建" in text and "本书" not in text
        else:
            assert text is None
        client.close()


def test_chinese_editions_and_numbered_volumes_conflict():
    def soup(title):
        return m.BeautifulSoup(f'<article id="book-metadata"><h1>{title}</h1><p>ISBN: 9787564793586</p></article>', "lxml")
    assert not m.title_agrees(soup("测试（第二版）"), "测试（第1版）", "9787564793586")
    assert m.title_agrees(soup("测试（第二版）"), "测试（第2版）", "9787564793586")
    assert not m.title_agrees(soup("测试 第2卷"), "测试 第1卷", "9787564793586")


def test_water_published_tree_is_not_description_prose():
    import json
    from unittest.mock import patch
    isbn = "9787517094685"
    tree = [{"name": "作者简介"}, {"name": "前言"},
            {"name": "模块一 基础", "children": [{"name": "高频核心考点001：信息系统"}, {"name": "高频核心考点002：生命周期"}]},
            {"name": "模块二 应用", "children": [{"name": "高频核心考点003：Wilson<i>-θ</i>积分"}]}]
    def respond(req):
        if req.url.path == "/robots.txt":
            return httpx.Response(404, request=req)
        if "advancedSearch/list" in req.url.path:
            return httpx.Response(200, json={"hits": [{"type": "Book", "source": {"ID": 7.0, "ISBN": isbn}}]}, request=req)
        assert req.url.path.endswith("/7.html")
        html = (f'<div class="bk-tit">系统集成项目管理工程师5小时学会考点速记法则</div><div class="isbn">ISBN：{isbn}</div>'
                '<div class="book-cover"><img src="/cover.jpg"></div><div>作者简介正文。' + '散文。' * 100 + '</div>'
                '<script>var dirTreeData = ' + json.dumps(tree, ensure_ascii=False) + ';</script>')
        return httpx.Response(200, text=html, headers={"content-type": "text/html"}, request=req)
    with tempfile.TemporaryDirectory() as temporary, patch.object(m.time, "sleep"):
        client = m.CachedClient(Path(temporary), 2.5)
        client.client.close()
        client.client = httpx.Client(transport=httpx.MockTransport(respond))
        book = {"publisher": "中国水利水电出版社", "isbn": isbn, "isbn_raw": "978-7-5170-9468-5",
                "title": "系统集成项目管理工程师5小时学会考点速记法则"}
        result = m.collect(client, book, "publisher", Path(temporary), {}, needs={"toc"})
        assert result["status"] == "matched"
        toc = result["toc"]
        assert toc["method"] == "published_directory_tree" and toc["level"] == "detailed"
        assert "高频核心考点003" in toc["text"]
        assert "Wilson-θ积分" in toc["text"] and "<i>" not in toc["text"]
        assert "Wilson<i>-θ</i>积分" in toc["raw_text"]
        assert "散文" not in toc["text"] and "作者简介正文" not in toc["text"]
        assert "作者简介" in toc["text"] and not p6.POLLUTION.search(p6.audit_text(toc))
        assert m.COVER_PLACEHOLDER.search("https://www.shuizhishi.cn/images/book404.png")
        client.close()


def test_phase6_reopens_complete_books_preserves_assets_and_resumes_once():
    import contextlib
    import copy
    import io
    import json
    import time
    from types import SimpleNamespace
    from unittest.mock import patch
    import book_metadata_full as full

    with tempfile.TemporaryDirectory() as temporary:
        root = Path(temporary)
        workbook = root / "catalogue.fixture"
        workbook.write_bytes(b"offline fixture only")
        output = root / "output"
        output.mkdir()
        backup = root / "output-backup-pre-phase6"
        backup.mkdir()
        fp = full.digest(workbook)
        books, baseline = [], []
        for index, publisher in enumerate(("人民邮电出版社", "电子工业出版社"), start=2):
            book = {"row": index, "catalog_id": str(index), "title": "测试", "publisher": publisher,
                    "year": "2022", "volume": "", "isbn": "9787564793586", "isbn10": None,
                    "isbn_raw": "978-7-5647-9358-6", "isbn_invalid": None, "author": "测试作者"}
            books.append(book)
            row = {**book, "publisher_name": publisher, "record_id": f"{fp[:16]}:excel:{index}",
                   "processing_complete": True, "completed_sources": list(m.SOURCES)}
            row.update({s: m.empty_result("not_found") for s in m.SOURCES})
            row["publisher"]["cover"] = {"path": "covers/publisher/fixture.jpg", "url": "https://example.test/c.jpg", "sha256": "fixture"}
            row["sanmin"]["toc"] = {"text": "第1章 基础\n第2章 应用", "url": "https://example.test/old",
                                     "level": "chapter_only", "completeness": "unchecked"}
            full.decorate(row, m)
            baseline.append(row)
            for source in m.SOURCES:
                full.append_event(output / "progress.jsonl", {"event": "source", "key": list(full.key(row)),
                                  "input_sha256": fp, "source": source, "result": row[source]})
            full.append_event(output / "progress.jsonl", {"event": "complete", "key": list(full.key(row)), "input_sha256": fp})
        m.write_json(output / "input-manifest.json", {"path": str(workbook), "sha256": fp, "started_at": m.now(),
                                                       "started_epoch": time.time(), "count": 2})
        (backup / "metadata.jsonl").write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in baseline), encoding="utf-8")
        m.write_json(backup / "phase6-backup-manifest.json", {"metadata.jsonl": full.digest(backup / "metadata.jsonl")})
        args = SimpleNamespace(workbook=workbook, output=output, sources=",".join(m.SOURCES), seed=1,
                               resume=True, validate_only=False, sample_only=False, reuse_from=[], interval=2.5,
                               urls=None, workers=1, reopen_phase6=True)
        calls = []
        def collect(client, book, source, *a, **kw):
            calls.append((book["row"], source))
            if book["row"] == 3:
                return m.empty_result("request_error")
            return {**m.empty_result("matched"), "match": {"basis": "primary_isbn_exact"},
                    "toc": m.toc_record("第1章 基础\n" + "1.1 基础知识\n" * 40 + "第2章 应用", "https://example.test/new")}
        with patch.object(full, "ROOT", root), patch.object(full, "WORKBOOK", workbook), \
             patch.object(full, "OUTPUT", output), patch.object(full, "EXPECTED", 2), \
             patch.object(m, "read_sample", return_value=(2, books)), patch.object(m, "collect", side_effect=collect), \
             patch.object(m, "validate_assets", return_value={}), contextlib.redirect_stdout(io.StringIO()):
            full.run_full(args, m)
            assert calls == [(2, "publisher"), (3, "publisher")]
            rows = full.read_jsonl(output / "metadata.jsonl")
            assert rows[0]["toc"]["source"] == "publisher"
            assert rows[0]["publisher"]["previous_toc"]["text"] == baseline[0]["toc"]["text"]
            assert rows[1]["toc"]["text"] == baseline[1]["toc"]["text"]
            assert all(r["cover"]["sha256"] == "fixture" for r in rows)
            calls.clear()
            full.run_full(args, m)
            assert calls == []
