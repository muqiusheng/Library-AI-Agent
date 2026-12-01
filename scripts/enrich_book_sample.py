"""Sample an Excel catalog and save locally verified book metadata."""

import argparse
import csv
import hashlib
import html
import json
import random
import re
import shutil
import sys
import time
import threading
import unicodedata
from collections import Counter
from datetime import UTC, datetime
from io import BytesIO
from pathlib import Path
from urllib.parse import urlencode, urljoin, urlsplit
from urllib.robotparser import RobotFileParser

import httpx
from bs4 import BeautifulSoup
from openpyxl import load_workbook
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.pipelines.clean import normalize_isbn  # noqa: E402

AI = "https://www.aijiaocai.com"
PUBLISHERS = {
    "清华大学出版社": {"tup.com.cn", "tup.tsinghua.edu.cn", "wqbook.wqxuetang.com"},
    "机械工业出版社": {"cmpedu.com", "cmpbook.com", "cmpreading.com"},
    "人民邮电出版社": {"ptpress.com.cn", "epubit.com", "ryjiaoyu.com"},
    "电子工业出版社": {"phei.com.cn", "phei.cn"},
    "化学工业出版社": {"cip.com.cn"},
    "科学出版社": {"sciencep.com", "ecsp.com.cn", "book.sciencereading.cn", "ecsponline.com"},
    "中国水利水电出版社": {"waterpub.com.cn", "waterpub.com"},
    "东南大学出版社": {"seupress.com"},
}
NATIVE_PUBLISHERS = ("清华大学出版社", "机械工业出版社", "人民邮电出版社", "科学出版社")
SOURCES = ("publisher", "ituring", "epubit", "tenlong", "aijiaocai", "sanmin")
SOURCE_DOMAINS = {
    "aijiaocai": {"aijiaocai.com"},
    "ituring": {"ituring.com.cn"},
    "epubit": {"epubit.com"},
    "tenlong": {"tenlong.com.tw"},
    "sanmin": {"sanmin.com.tw"},
}
COVER_PLACEHOLDER = re.compile(
    r"default|placeholder|no[_-]?(?:cover|book|image|img)|/00000\.", re.I
)
TOC_NUMBER = re.compile(
    r"(?:第\s*[\d一二三四五六七八九十百]+\s*(?:[章节篇部课讲]|单元|單元)|"
    r"(?:项目|項目|任务|任務|单元|單元|模块|模塊|专题|專題|课题|課題|学习情境)\s*[\d一二三四五六七八九十]+|"
    r"\b\d+[.．]\d+|\b(?:chapter|part|unit|lesson|project)\s+[\divx]+)",
    re.I,
)


def now():
    return datetime.now(UTC).isoformat(timespec="seconds")


def write_json(path, value):
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    atomic_replace(temporary, path)


def atomic_replace(temporary, destination):
    """Windows readers/indexers can briefly deny replacement of an open file."""
    for attempt in range(10):
        try:
            temporary.replace(destination)
            return
        except PermissionError:
            if attempt == 9:
                raise
            time.sleep(0.05 * (attempt + 1))


class SourceUnavailable(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status


class CachedClient:
    """One sequential HTTP session with per-host pacing, cache, and bounded retries."""

    def __init__(self, output, interval):
        self.cache = output / "cache"
        self.cache.mkdir(exist_ok=True)
        self.output = output
        self.interval = interval
        self.last_request = {}
        self.stopped_hosts = {}
        self.robots = {}
        self.counts = Counter()
        self.response_times = {}
        self.host_locks = {}
        self.session_forms = {}
        self.client = httpx.Client(
            timeout=httpx.Timeout(20, connect=12),
            follow_redirects=True,
            headers={"User-Agent": "BookPath-metadata-pilot/2.0"},
        )

    def close(self):
        self.client.close()

    def _send(self, method, url, **kwargs):
        host = urlsplit(url).netloc
        time.sleep(max(0, self.last_request.get(host, 0) + self.interval - time.monotonic()))
        started = time.monotonic()
        self.last_request[host] = started
        self.counts["network_requests"] += 1
        status = "request_error"
        try:
            response = self.client.request(method, url, **kwargs)
            status = response.status_code
            self.counts["downloaded_bytes"] += len(response.content)
        except httpx.TransportError:
            status = "transport_error"
            raise
        finally:
            with (self.output / "requests.log").open("a", encoding="utf-8") as log:
                log.write(
                    json.dumps(
                        {
                            "time": now(),
                            "method": method,
                            "url": url,
                            "status": status,
                            "seconds": round(time.monotonic() - started, 2),
                        }
                    )
                    + "\n"
                )
        return response

    def request(self, method, url, **kwargs):
        # Books may run concurrently, but every host remains strictly sequential.
        lock = self.host_locks.setdefault(urlsplit(url).netloc, threading.RLock())
        with lock:
            return self._request_locked(method, url, **kwargs)

    def _request_locked(self, method, url, **kwargs):
        refresh_cache = kwargs.pop("refresh_cache", False)
        cache_kwargs = dict(kwargs)
        if "headers" in cache_kwargs:
            cache_kwargs["headers"] = {k: v for k, v in cache_kwargs["headers"].items()
                                       if k.casefold() not in {"requestverificationtoken", "cookie"}}
        key = hashlib.sha256(json.dumps([method, url, cache_kwargs], sort_keys=True).encode()).hexdigest()
        metadata = self.cache / (key + ".json")
        body = self.cache / (key + ".bin")
        if not refresh_cache and metadata.exists() and body.exists():
            cached = json.loads(metadata.read_text(encoding="utf-8"))
            self.response_times[cached["url"]] = cached.get("fetched_at")
            self.counts["cache_hits"] += 1
            return httpx.Response(
                cached.get("status_code", 200),
                content=body.read_bytes(),
                headers=cached["headers"],
                request=httpx.Request(method, cached["url"]),
            )
        host = urlsplit(url).netloc
        if host in self.stopped_hosts:
            raise SourceUnavailable(*self.stopped_hosts[host])
        if host not in self.robots:
            robots_url = urljoin(url, "/robots.txt")
            rules = RobotFileParser()
            try:
                response = self._send("GET", robots_url)
                if response.status_code in (401, 403, 429):
                    self.stopped_hosts[host] = (
                        "access_restricted",
                        f"robots HTTP {response.status_code}",
                    )
                    raise SourceUnavailable(*self.stopped_hosts[host])
                lines = (
                    response.text.splitlines()
                    if response.is_success and "<html" not in response.text[:300].lower()
                    else []
                )
                rules.parse(lines)
            except httpx.TransportError as error:
                self.stopped_hosts[host] = ("request_error", "robots request failed")
                raise SourceUnavailable(*self.stopped_hosts[host]) from error
            self.robots[host] = rules
        if not self.robots[host].can_fetch("BookPath-metadata-pilot", url):
            raise SourceUnavailable("robots_disallowed", "URL disallowed by robots.txt")
        crawl_delay = self.robots[host].crawl_delay("BookPath-metadata-pilot") or self.robots[host].crawl_delay("*")
        if crawl_delay:
            self.interval = max(self.interval, crawl_delay)
        for attempt in range(2):
            try:
                response = self._send(method, url, **kwargs)
            except httpx.TransportError as error:
                if attempt == 0:
                    self.counts["retries"] += 1
                    time.sleep(2)
                    continue
                self.stopped_hosts[host] = ("request_error", str(error))
                raise SourceUnavailable(*self.stopped_hosts[host]) from error
            if response.status_code in (401, 403, 429):
                self.stopped_hosts[host] = ("access_restricted", f"HTTP {response.status_code}")
                raise SourceUnavailable(*self.stopped_hosts[host])
            if response.status_code >= 500 and attempt == 0:
                self.counts["retries"] += 1
                time.sleep(3)
                continue
            if response.status_code >= 500:
                self.stopped_hosts[host] = ("server_unavailable", f"HTTP {response.status_code} after bounded retry")
                raise SourceUnavailable(*self.stopped_hosts[host])
            response.raise_for_status()
            if "html" in response.headers.get("content-type", ""):
                title = BeautifulSoup(response.content, "lxml").title
                if title and re.search(
                    r"Just a moment|安全验证|访问验证|人机验证", title.get_text(), re.I
                ):
                    self.stopped_hosts[host] = ("access_restricted", "verification page")
                    raise SourceUnavailable(*self.stopped_hosts[host])
                if urlsplit(str(response.url)).path.casefold() == "/error":
                    raise SourceUnavailable("server_unavailable", "Source returned its application error page")
            temporary_body = body.with_suffix(".bin.tmp")
            temporary_body.write_bytes(response.content)
            atomic_replace(temporary_body, body)
            fetched_at = now()
            self.response_times[str(response.url)] = fetched_at
            write_json(
                metadata,
                {
                    "url": str(response.url),
                    "fetched_at": fetched_at,
                    "headers": {"content-type": response.headers.get("content-type", "")},
                },
            )
            return response

    def get(self, url, **kwargs):
        return self.request("GET", url, **kwargs)

    def post(self, url, **kwargs):
        return self.request("POST", url, **kwargs)


def read_sample(path, size, seed):
    workbook = load_workbook(path, read_only=True)
    try:
        rows = iter(workbook.active.values)
        headers = next(rows)
        book_rows = [
            (line, dict(zip(headers, row, strict=True)))
            for line, row in enumerate(rows, start=2)
            if row[headers.index("题名")]
        ]
    finally:
        workbook.close()
    books = []
    chosen = book_rows if size is None else random.Random(seed).sample(book_rows, size)
    for line, row in chosen:
        isbn10, isbn13, _ = normalize_isbn(row.get("ISBN"))
        if isbn10 and not isbn13:
            prefix = "978" + isbn10[:9]
            checksum = sum(int(digit) * (1, 3)[index % 2] for index, digit in enumerate(prefix))
            isbn13 = prefix + str(-checksum % 10)
        books.append(
            {
                "row": line,
                "catalog_id": str(row["序号"]),
                "title": str(row["题名"]),
                "publisher": str(row.get("出版社") or ""),
                "year": str(row.get("出版年") or ""),
                "volume": str(row.get("卷期") or ""),
                "isbn": isbn13,
                "isbn10": isbn10,
                "isbn_raw": str(row.get("ISBN")) if row.get("ISBN") is not None else None,
                "isbn_invalid": normalize_isbn(row.get("ISBN"))[2],
                "author": str(row.get("责任者") or ""),
            }
        )
    return len(book_rows), books


def publisher_domains(book):
    return next(
        (domains for name, domains in PUBLISHERS.items() if name in publisher_key(book)), set()
    )


def publisher_key(book):
    value = book.get("publisher_name") or book["publisher"]
    if "china machine press" in value.casefold():
        return "机械工业出版社"
    if "tsinghua university press" in value.casefold():
        return "清华大学出版社"
    if "publishing house of electronics industry" in value.casefold():
        return "电子工业出版社"
    return value


def allowed(url, domains):
    target = urlsplit(url)
    return target.scheme in {"https", "http"} and any(
        target.hostname == domain or (target.hostname or "").endswith("." + domain)
        for domain in domains
    )


def page(client, url, **kwargs):
    response = client.get(url, **kwargs)
    response.raise_for_status()
    return BeautifulSoup(response.content, "lxml"), str(response.url)


def links(soup, base, pattern):
    return list(
        dict.fromkeys(
            urljoin(base, element["href"])
            for element in soup.select("a[href]")
            if re.search(pattern, element["href"], re.I)
        )
    )


def query(url, **params):
    return f"{url}?{urlencode(params)}"


def source_candidates(client, book, source):
    if source == "publisher":
        return publisher_candidates(client, book)
    if source == "aijiaocai":
        return aijiaocai_candidates(client, book)
    if source == "tenlong":
        return [f"https://www.tenlong.com.tw/products/{book['isbn']}"]
    if source == "sanmin":
        soup, base = page(
            client, query("https://www.sanmin.com.tw/search/index/", ct="ISBN", qu=book["isbn"])
        )
        result_books = BeautifulSoup(
            "".join(str(item) for item in soup.select(".sProduct")), "lxml"
        )
        return links(result_books, base, r"/product/index/\d+")
    return platform_candidates(client, book, source)


def platform_candidates(client, book, source):
    terms = [book["isbn"], re.split(r"\s+[=/]\s+", book["title"])[0]]
    for term in dict.fromkeys(terms):
        if source == "ituring":
            try:
                response = client.get(
                    query("https://api.ituring.com.cn/api/Search/Books", q=term, page=1)
                )
            except httpx.HTTPStatusError as error:
                if error.response.status_code == 404:
                    continue
                raise
            items = response.json()
            if not isinstance(items, list):
                raise SourceUnavailable(
                    "unexpected_response", "Turing search did not return a list"
                )
            matches = [
                f"https://www.ituring.com.cn/book/details/{item['id']}"
                for item in items
                if normalize_isbn(item.get("isbn"))[1] == book["isbn"]
            ]
        else:
            response = client.get(
                query(
                    "https://www.epubit.com/pubcloud/operation/front/portal/search",
                    keyword=term,
                    type="ubook",
                    page=1,
                    row=20,
                ),
                headers={"X-Requested-With": "XMLHttpRequest", "Origin-Domain": "www.epubit.com"},
            )
            payload = response.json()
            if not payload.get("success"):
                raise SourceUnavailable("unexpected_response", str(payload.get("msg")))
            matches = [
                f"https://www.epubit.com/bookDetails?id={item.get('code') or item.get('id')}"
                for item in payload.get("data", {}).get("records", [])[:3]
            ]
        if matches:
            return matches
    return []


def source_page(client, url, source):
    if source in ("ituring", "epubit"):
        return platform_page(client, url, source)
    return page(client, url)


def chapter_list_html(entries):
    parts = []
    for entry in entries:
        name = entry.get("name") or entry.get("subject") or entry.get("title") or ""
        if name:
            parts.append(f"<p>{html.escape(name)}</p>")
        parts.append(chapter_list_html(entry.get("children") or []))
    return "".join(parts)


def platform_page(client, url, source):
    catalog_url = None
    if source == "ituring":
        identifier = url.rstrip("/").split("/")[-1]
        api_url = f"https://api.ituring.com.cn/api/Book/{identifier}"
        data = client.get(api_url).json()
        title, isbn = data.get("name") or "", data.get("isbn") or ""
        image = (
            f"https://file.ituring.com.cn/LargeCover/{data['coverKey']}"
            if data.get("coverKey")
            else ""
        )
        catalog = data.get("contentTable") or ""
        if not catalog:
            chapters = (data.get("ebook") or {}).get("chapters", [])
            catalog = chapter_list_html(chapters)
    else:
        identifier = urlsplit(url).query.removeprefix("id=")
        api_url = query(
            "https://www.epubit.com/pubcloud/content/front/portal/getUbookDetail", code=identifier
        )
        headers = {"X-Requested-With": "XMLHttpRequest", "Origin-Domain": "www.epubit.com"}
        response = client.get(api_url, headers=headers).json()
        if not response.get("success"):
            raise SourceUnavailable("unexpected_response", str(response.get("msg")))
        data = response.get("data") or {}
        title, isbn = data.get("name") or "", data.get("isbn") or ""
        images = data.get("logoUrlList") or []
        image = images[0] if images else data.get("fullLogoUrl") or data.get("logoUrl") or ""
        catalog_url = query(
            "https://www.epubit.com/pubcloud/content/front/portal/getBookCatalog", code=identifier
        )
        catalog = ""
    markup = (
        f'<article id="book-metadata"><h1>{html.escape(title)}</h1>'
        f'<p>ISBN: {html.escape(isbn)}</p><img src="{html.escape(image, quote=True)}"></article>'
        f'<div id="book-toc">{catalog}</div>'
    )
    soup = BeautifulSoup(markup, "lxml")
    soup["metadata_api"] = api_url
    if catalog_url:
        soup["toc_api"] = catalog_url
    return soup, url


def empty_result(status="not_attempted"):
    return {"status": status, "detail_url": None, "cover": None, "toc": None, "errors": []}


def selected_assets(row):
    return {
        kind: next(
            (
                {**row[source][kind], "source": source}
                for source in SOURCES
                if row[source].get(kind)
            ),
            None,
        )
        for kind in ("cover", "toc")
    }


def toc_record(text, url):
    return {
        "text": text,
        "url": url,
        "fetched_at": now(),
        "method": "published_text",
        "level": "detailed" if re.search(r"\b\d+[.．\ue010]\d+|(?:条目|條目|\bitem)\s*\d+", text, re.I) else "chapter_only" if TOC_NUMBER.search(text) else "unknown",
        "completeness": "excerpt"
        if re.search(r"(?:\.{3,}|…+)\s*$|目录节选|目錄節選|部分目录|查看完整目录|完整目錄請|(?:^|\n)\s*\d+(?:[.．]\d+)+\s*$", text)
        else "unchecked",
    }


def aijiaocai_candidates(client, book):
    soup, base = page(client, query(f"{AI}/textbook/list", keyword=book["isbn"]))
    return links(soup, base, r"/textbook/details\?textbook_id=\d+")


def publisher_candidates(client, book):
    publisher = publisher_key(book)
    isbn = book["isbn"]
    if "清华大学出版社" in publisher:
        search = "https://www.tup.com.cn/booksCenter/booklist"
        lock = client.host_locks.setdefault(urlsplit(search).netloc, threading.RLock())
        with lock:
            if search not in client.session_forms:
                soup, base = page(client, search, refresh_cache=True)
                token = soup.select_one("input[name='__RequestVerificationToken']")
                if not token:
                    raise httpx.RequestError("Tsinghua search form did not return a token")
                client.session_forms[search] = (base, token["value"])
            base, token_value = client.session_forms[search]
        response = client.post(
            base,
            params={"handler": "SearchData"},
            data={"keyword": isbn, "pageIndex": 0, "pageSize": 10},
            headers={"RequestVerificationToken": token_value, "Referer": base},
        )
        response.raise_for_status()
        try:
            html = response.json().get("tbody") or ""
        except ValueError as error:
            raise httpx.RequestError("Tsinghua book search returned no JSON") from error
        return links(BeautifulSoup(html, "html.parser"), base, r"(?:^|/)book_\d+\.html")
    if "机械工业出版社" in publisher:
        soup, base = page(client, query("https://www.cmpedu.com/so.htm", KEY=isbn, S="BOOK"))
        return links(soup, base, r"/books/book/\d+\.htm")
    if "人民邮电出版社" in publisher:
        soup, base = page(client, query("https://www.ryjiaoyu.com/search", q=isbn))
        return links(soup, base, r"/book/details/\d+")
    if "科学出版社" in publisher:
        soup, base = page(client, query("https://www.ecsponline.com/search.php", keywords=isbn))
        return links(soup, base, r"goods\.php\?id=\d+")
    if "电子工业出版社" in publisher:
        # Discover the current public search form instead of inventing an endpoint.
        soup, base = page(client, "https://www.phei.com.cn/")
        form = soup.find("form", action=re.compile(r"search", re.I))
        if not form:
            raise SourceUnavailable("source_unconfigured", "Official homepage has no supported public search form")
        target = urljoin(base, form.get("action", ""))
        field = form.select_one("input[name][type='text'], input[name][type='search']")
        if not field or not allowed(target, {"phei.com.cn"}):
            raise SourceUnavailable("source_unconfigured", "Official search form requires adapter review")
        params = {e['name']:e.get('value','') for e in form.select("input[name][type='hidden']")}
        params[field['name']] = isbn
        if form.get('method','get').lower() != 'get':
            raise SourceUnavailable("source_unconfigured", "Official search form requires a POST adapter")
        detail, final = page(client, query(target, **params))
        return links(detail, final, r"(?:book|goods|detail|wssd_index).*?(?:id|bookid)=\w+")
    return []


def text_key(value):
    return re.sub(
        r"[^\w\u4e00-\u9fff]", "", unicodedata.normalize("NFKC", value).casefold()
    ).strip()


def title_agrees(soup, title, isbn):
    # The first labeled ISBN belongs to the primary book. Recommendation ISBNs
    # elsewhere on the page must never authorize downloading a different book.
    region = soup.select_one("#book-metadata, .ProdAttr") or soup
    front = unicodedata.normalize("NFKC", region.get_text(" ", strip=True))
    match = re.search(
        r"(?:I\s*S\s*B\s*N(?:\s*[-－]?\s*1[03])?|书\s*号)\s*[:：]?\s*"
        r"([\dXx][\dXx\s\-‐‑–—]{8,30})",
        front,
        re.I,
    )
    if not match:
        return False
    number = re.sub(r"[^\dXx]", "", match[1]).upper()
    if len(number) not in (10, 13):
        return False
    isbn10, isbn13, invalid = normalize_isbn(number)
    if invalid:
        return False
    if isbn10:
        prefix = "978" + isbn10[:9]
        isbn13 = prefix + str(
            -sum(int(digit) * (1, 3)[i % 2] for i, digit in enumerate(prefix)) % 10
        )
    if isbn13 != isbn:
        return False
    heading = soup.select_one("h1, #book-metadata h2")
    source_title = heading.get_text(" ", strip=True) if heading else ""
    edition_pattern = r"第\s*(\d+)\s*版"
    requested_edition = re.search(edition_pattern, unicodedata.normalize("NFKC", title))
    actual_edition = re.search(edition_pattern, unicodedata.normalize("NFKC", source_title))
    if requested_edition and actual_edition and requested_edition[1] != actual_edition[1]:
        return False
    requested_volume = re.search(r"([上中下])\s*[册冊卷]", title)
    actual_volume = re.search(r"([上中下])\s*[册冊卷]", source_title)
    return not (requested_volume and actual_volume and requested_volume[1] != actual_volume[1])


def cover_candidate(soup, base, isbn):
    domain = urlsplit(base).hostname or ""
    image = soup.select_one(f"img[src*='{isbn}'], img[data-src*='{isbn}']")
    if image is None and domain.endswith("aijiaocai.com"):
        image = soup.select_one("li.item-cur img")
    if image is None and domain.endswith(("tup.com.cn", "tup.tsinghua.edu.cn")):
        image = soup.select_one(
            "img[src*='/upload/bigbookimg/'], img[data-src*='/upload/smallbookimg/']"
        )
    if image is None and domain.endswith("cmpedu.com"):
        image = soup.select_one("img[src*='s.cmpedu.com/images/upload']")
    if image is None and domain.endswith("ryjiaoyu.com"):
        image = soup.select_one("img[src*='!smallcover']")
    if image is None:
        image = soup.select_one("#book-metadata img")
    if image:
        source = image.get("data-src") or image.get("src")
        if source:
            return urljoin(base, source)
    for selector in ("meta[property='og:image']", "meta[name='twitter:image']"):
        match = soup.select_one(selector)
        if match and match.get("content"):
            return urljoin(base, match["content"])
    return None


def toc_text(element):
    if element is None:
        return None
    lines = []
    clean = BeautifulSoup(str(element), "lxml")
    for node in clean.select("script, style, nav, footer, form, button"):
        node.decompose()
    raw_text = clean.get_text("\n", strip=True).replace("__eol__", "\n")
    raw_text = re.sub(r"<br\s*/?>", "\n", raw_text, flags=re.I)
    for line in raw_text.splitlines():
        line = line.strip()
        if line and line not in ("目录", "目錄", "目次", "目錄大綱"):
            lines.append(line)
    text = "\n".join(lines)
    numbered = TOC_NUMBER.findall(unicodedata.normalize("NFKC", text))
    return text if len(text) >= 20 and len(numbered) >= 2 else None


def contents(client, soup, base):
    if soup.get("toc_api"):
        payload = client.get(
            soup["toc_api"],
            headers={"X-Requested-With": "XMLHttpRequest", "Origin-Domain": "www.epubit.com"},
        ).json()
        if not payload.get("success"):
            raise SourceUnavailable("unexpected_response", str(payload.get("msg")))
        data = payload.get("data") or {}
        catalog = data.get("bookCatalog") or chapter_list_html(data.get("catalog") or [])
        text = toc_text(BeautifulSoup(f"<div>{catalog}</div>", "lxml").div)
        return text, base
    if (urlsplit(base).hostname or "").endswith("sanmin.com.tw"):
        for section in soup.select(".IntroSection"):
            heading = section.select_one("h2")
            if heading and heading.get_text(strip=True) in ("目次", "目錄", "目錄大綱"):
                return toc_text(section.select_one(".SectionBody")), base
        return None, None
    for node in soup.select(".tpml, #CHAPTERLIST, .catalogue-main, #book-toc"):
        text = toc_text(node)
        if text:
            return text, base
    heading = soup.select_one("#Intro5")
    if heading:
        text = toc_text(heading.find_next_sibling(class_="SectionBody"))
        if text:
            return text, base
    linked = links(soup, base, r"(?:^|/)bookcatalog\?")
    if linked:
        detail, final = page(client, linked[0])
        direct = toc_text(detail.select_one(".sub_0130 .article"))
        if direct:
            return direct, final
        heading = detail.find(string=re.compile(r"^\s*图书目录\s*$"))
        if heading:
            for parent in list(heading.parents)[:5]:
                result = toc_text(parent)
                if result:
                    return result, final
    for heading in soup.find_all(
        string=re.compile(r"^\s*(?:目\s*录|目錄|目次|目錄大綱|图书目录|章节目录)\s*$")
    ):
        node = heading.parent
        for candidate in (node.find_next_sibling(), node.parent.find_next_sibling(), node.parent):
            result = toc_text(candidate)
            if result and len(result) < 60000:
                return result, base
    return None, None


def save_cover(client, url, detail_url, output, source, book):
    if COVER_PLACEHOLDER.search(urlsplit(url).path):
        return None
    response = client.get(url, headers={"Referer": detail_url})
    response.raise_for_status()
    with Image.open(BytesIO(response.content)) as image:
        width, height = image.size
        if min(image.size) < 50 or height < width:
            return None
        extension = {"JPEG": "jpg", "PNG": "png", "WEBP": "webp", "GIF": "gif"}.get(image.format)
        image.verify()
    if not extension:
        return None
    relative = Path("covers", source, f"{book['isbn']}-{book['row']}.{extension}")
    destination = output / relative
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_bytes(response.content)
    return {
        "path": relative.as_posix(),
        "url": url,
        "detail_url": detail_url,
        "sha256": hashlib.sha256(response.content).hexdigest(),
        "width": width,
        "height": height,
        "fetched_at": client.response_times.get(str(response.url)),
    }


def collect(client, book, source, output, extra_urls, previous=None, needs=None):
    domains = publisher_domains(book) if source == "publisher" else SOURCE_DOMAINS[source]
    result = {**empty_result("not_found"), **(previous or {}), "errors": list((previous or {}).get("errors", [])), "checked_at": now()}
    result["query_context"] = {"isbn": book["isbn"], "catalog_title": book["title"]}
    needs = {"cover", "toc"} if needs is None else set(needs)
    if not book["isbn"]:
        result["status"] = "no_isbn"
        return result
    if source in ("ituring", "epubit") and "人民邮电出版社" not in publisher_key(book):
        result["status"] = "not_applicable"
        return result
    manifest = extra_urls.get(book["isbn"], {})
    known_detail = result["detail_url"]
    candidates = (
        [known_detail, *manifest.get(source, [])] if known_detail else manifest.get(source, [])
    )
    if not domains:
        result["status"] = "source_unconfigured"
        return result
    if not known_detail:
        try:
            candidates = list(
                dict.fromkeys([*candidates, *source_candidates(client, book, source)])
            )
            result["status"] = "not_found"
        except (httpx.HTTPError, SourceUnavailable, ValueError) as error:
            result["errors"].append(str(error))
            result["status"] = getattr(error, "status", "request_error")
    result["candidate_urls"] = list(dict.fromkeys(candidates))
    for url in [url for url in candidates if allowed(url, domains)][:3]:
        try:
            soup, final = source_page(client, url, source)
            if not allowed(final, domains) or not title_agrees(soup, book["title"], book["isbn"]):
                result["status"] = "version_unverified"
                heading = soup.select_one("h1, #book-metadata h2")
                result.setdefault("rejected_candidates", []).append({"url": final,
                    "title": heading.get_text(" ", strip=True) if heading else None,
                    "reason": "primary_isbn_or_explicit_edition_volume_not_verified"})
                continue
        except (httpx.HTTPError, SourceUnavailable, ValueError) as error:
            result["errors"].append(str(error))
            result["status"] = getattr(error, "status", "request_error")
            continue
        result["detail_url"] = final
        result["status"] = "matched"
        heading = soup.select_one("h1, #book-metadata h2")
        result["match"] = {
            "basis": "primary_isbn_exact",
            "page_title": heading.get_text(" ", strip=True) if heading else "",
            "title_variant": heading is None
            or text_key(re.split(r"[：:＝=]", book["title"])[0])
            not in text_key(heading.get_text()),
        }
        if soup.get("metadata_api"):
            result["metadata_api"] = soup["metadata_api"]
        if "cover" in needs and not result["cover"]:
            try:
                image = cover_candidate(soup, final, book["isbn"])
                if image:
                    result["cover"] = save_cover(client, image, final, output, source, book)
                result["cover_status"] = "found" if result["cover"] else "missing_or_placeholder"
            except (httpx.HTTPError, SourceUnavailable, OSError, SyntaxError) as error:
                result["cover_status"] = getattr(error, "status", "request_error")
                result["errors"].append(f"cover: {error}")
        if "toc" in needs and not result["toc"]:
            try:
                text, toc_url = contents(client, soup, final)
                if text:
                    result["toc"] = toc_record(text, toc_url)
                    result["toc"]["fetched_at"] = client.response_times.get(soup.get("toc_api") or soup.get("metadata_api") or toc_url)
                image_toc = any(node.select_one("img") for node in soup.select(".tpml, #CHAPTERLIST, .catalogue-main, #book-toc"))
                result["toc_status"] = "found" if text else "requires_local_ocr_review" if image_toc else "no_extractable_text"
            except (httpx.HTTPError, SourceUnavailable, ValueError, TypeError) as error:
                result["toc_status"] = getattr(error, "status", "request_error")
                result["errors"].append(f"toc: {error}")
        needs = {kind for kind in needs if not result[kind]}
        if not needs:
            break
    if result["detail_url"]:
        result["status"] = "matched"
    elif (
        result["status"] == "not_found"
        and source == "publisher"
        and not any(name in publisher_key(book) for name in NATIVE_PUBLISHERS)
    ):
        result["status"] = "no_official_url"
    return result


def summarize(rows):
    def counts(items):
        metrics = {
            "cover": sum(cover for cover, _, _ in items),
            "toc": sum(toc for _, toc, _ in items),
            "both": sum(cover and toc for cover, toc, _ in items),
        }
        return {
            "counts": metrics,
            "rates_percent": {
                key: round(100 * value / len(items), 2) if items else 0
                for key, value in metrics.items()
            },
            "statuses": dict(Counter(status for _, _, status in items)),
        }

    sources = {}
    for source in SOURCES:
        sources[source] = counts(
            [
                (bool(row[source]["cover"]), bool(row[source]["toc"]), row[source]["status"])
                for row in rows
            ]
        )
    sources["combined"] = counts(
        [
            (bool(selected_assets(row)["cover"]), bool(selected_assets(row)["toc"]), "total")
            for row in rows
        ]
    )
    return sources


def validate_assets(output, rows):
    fingerprints = {}
    covers = 0
    for row in rows:
        for source in SOURCES:
            cover = row[source]["cover"]
            if not cover:
                continue
            file = output / cover["path"]
            digest = hashlib.sha256(file.read_bytes()).hexdigest()
            if digest != cover["sha256"] or COVER_PLACEHOLDER.search(cover["url"]):
                raise ValueError(f"Invalid cover for {row['isbn']}")
            with Image.open(file) as image:
                image.verify()
            fingerprints.setdefault(digest, set()).add(row["isbn"])
            covers += 1
    return {
        "verified_cover_files": covers,
        "excluded_placeholder_files": sum(
            bool(row[source].get("rejected_cover")) and row[source].get("rejected_cover_reason", "placeholder") == "placeholder"
            for row in rows for source in SOURCES
        ),
        "excluded_wrong_book_images": sum(row[source].get("rejected_cover_reason") == "wrong_book_image"
                                           for row in rows for source in SOURCES),
        "same_image_multiple_isbns": [
            sorted(isbns) for isbns in fingerprints.values() if len(isbns) > 1
        ],
    }


def emit(output, rows, workbook, population, seed, client, baseline_summary=None):
    for row in rows:
        row.update(selected_assets(row))
    temporary = output / "metadata.jsonl.tmp"
    temporary.write_text(
        "".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows), encoding="utf-8"
    )
    atomic_replace(temporary, output / "metadata.jsonl")
    fields = ["row", "catalog_id", "title", "publisher_name", "isbn", "isbn_raw", "isbn10", "author", "year", "volume", "record_id", "reused", "missing_fields", "review_reasons", "termination_reason"]
    with (output / "results.csv.tmp").open("w", newline="", encoding="utf-8-sig") as file:
        writer = csv.writer(file)
        selected_fields = [
            "cover_source",
            "cover_path",
            "toc_source",
            "toc_url",
            "toc_chars",
            "both_found",
            "toc_level",
            "toc_completeness",
        ]
        writer.writerow(
            fields
            + selected_fields
            + [
                f"{source}_{key}"
                for source in SOURCES
                for key in ("status", "detail_url", "cover_url", "cover_path", "toc_url")
            ]
        )
        for row in rows:
            values = [row.get(field) for field in fields]
            cover, toc = row.get("cover") or {}, row.get("toc") or {}
            values.extend(
                [
                    cover.get("source"),
                    cover.get("path"),
                    toc.get("source"),
                    toc.get("url"),
                    len(toc.get("text", "")),
                    bool(cover and toc),
                    toc.get("level"),
                    toc.get("completeness"),
                ]
            )
            for source in SOURCES:
                result = row[source]
                cover = result["cover"] or {}
                values.extend(
                    [
                        result["status"],
                        result["detail_url"],
                        cover.get("url"),
                        cover.get("path"),
                        (result["toc"] or {}).get("url"),
                    ]
                )
            writer.writerow(values)
    atomic_replace(output / "results.csv.tmp", output / "results.csv")
    summary = {
        "workbook": str(workbook.resolve()),
        "population": population,
        "sample": len(rows),
        "seed": seed,
        "sources": summarize(rows),
        "network": dict(client.counts),
        "stopped_hosts": client.stopped_hosts,
        "updated_at": now(),
        "directory_completeness": "Published text availability; completeness requires review",
    }
    if baseline_summary:
        baseline_counts = baseline_summary["sources"]["combined"]["counts"]
        current = summary["sources"]["combined"]["counts"]
        summary["baseline_counts"] = baseline_counts
        summary["additional_books"] = {key: current[key] - baseline_counts[key] for key in current}
    publishers = {}
    for row in rows:
        group = publishers.setdefault(
            (row["publisher_name"] or "").rstrip(",，"),
            {
                "sample": 0,
                "cover": 0,
                "toc": 0,
                "both": 0,
            },
        )
        group["sample"] += 1
        group["cover"] += bool(row["cover"])
        group["toc"] += bool(row["toc"])
        group["both"] += bool(row["cover"] and row["toc"])
    summary["publishers"] = publishers
    write_json(output / "summary.json", summary)
    return summary


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("workbook", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--size", type=int, default=100)
    parser.add_argument("--seed", type=int, default=20261130)
    parser.add_argument("--urls", type=Path, help="ISBN-keyed JSON of verified candidate URLs")
    parser.add_argument("--sample", type=Path, help="Reuse the exact saved sample")
    parser.add_argument("--baseline", type=Path, help="Prior output directory to reuse and compare")
    parser.add_argument("--all", action="store_true", help="Process every row of the mandated catalog")
    parser.add_argument("--reuse-from", type=Path, action="append", default=[], help="Import prior results without changing the input scope")
    parser.add_argument("--validate-only", action="store_true", help="Rebuild and verify full outputs without network requests")
    parser.add_argument("--workers", type=int, default=8, help="Full-run book workers; each host remains serialized")
    parser.add_argument("--recover-connection-refused", action="store_true", help="After connectivity recovers, reopen only WinError 10061 failures; retain access restrictions")
    parser.add_argument("--sources", default=",".join(SOURCES))
    parser.add_argument("--interval", type=float, default=2.5)
    parser.add_argument("--sample-only", action="store_true")
    parser.add_argument("--resume", action="store_true")
    parser.add_argument("--retry-publisher", action="store_true")
    parser.add_argument("--retry-aijiaocai", action="store_true")
    parser.add_argument("--retry-source", action="append", choices=SOURCES, default=[])
    parser.add_argument("--refresh-source", action="append", choices=SOURCES, default=[])
    args = parser.parse_args()
    source_names = args.sources.split(",")
    if any(source not in SOURCES for source in source_names):
        parser.error("--sources contains an unknown source")
    if args.interval < 2.5:
        parser.error("--interval must be at least 2.5 seconds")
    if args.all:
        if args.baseline or args.sample:
            parser.error("--all cannot be combined with --baseline or --sample; use --reuse-from")
        from book_metadata_full import run_full
        return run_full(args, sys.modules[__name__])
    if args.reuse_from or args.validate_only or args.recover_connection_refused:
        parser.error("--reuse-from, --validate-only, and --recover-connection-refused require --all")
    baseline_summary = None
    if args.baseline:
        if args.baseline.resolve() == args.output.resolve():
            parser.error("Baseline and output directories must differ")
        baseline_summary = json.loads((args.baseline / "summary.json").read_text(encoding="utf-8"))
        population = baseline_summary["population"]
        books = json.loads((args.baseline / "sample.json").read_text(encoding="utf-8"))
        args.seed = baseline_summary["seed"]
    else:
        population, books = read_sample(args.workbook, args.size, args.seed)
    if args.sample:
        provided = json.loads(args.sample.read_text(encoding="utf-8"))
        if args.baseline and [(book["row"], book["isbn"]) for book in provided] != [
            (book["row"], book["isbn"]) for book in books
        ]:
            parser.error("Comparison sample must match the baseline sample")
        books = provided
    args.output.mkdir(parents=True, exist_ok=True)
    write_json(args.output / "sample.json", books)
    if args.sample_only:
        return
    extra_urls = json.loads(args.urls.read_text(encoding="utf-8-sig")) if args.urls else {}
    existing = {}
    existing_dir = (
        args.output if args.resume and (args.output / "metadata.jsonl").exists() else args.baseline
    )
    if existing_dir:
        for line in (existing_dir / "metadata.jsonl").read_text(encoding="utf-8").splitlines():
            entry = json.loads(line)
            existing[(entry["row"], entry["isbn"])] = entry
    baseline_records = {}
    if args.baseline:
        for line in (args.baseline / "metadata.jsonl").read_text(encoding="utf-8").splitlines():
            entry = json.loads(line)
            baseline_records[(entry["row"], entry["isbn"])] = entry
    rows = []
    for book in books:
        old = existing.get((book["row"], book["isbn"]), {})
        baseline = baseline_records.get((book["row"], book["isbn"]), {})
        row = {**book, "publisher_name": book["publisher"]}
        row["completed_sources"] = old.get("completed_sources", [])
        for source in SOURCES:
            row[source] = old.get(source, empty_result())
            if not row[source].get("toc") and baseline.get(source, {}).get("toc"):
                row[source]["toc"] = {**baseline[source]["toc"], "reused": True}
            cover = row[source].get("cover")
            if cover and COVER_PLACEHOLDER.search(urlsplit(cover["url"]).path):
                row[source]["rejected_cover"] = cover
                row[source]["cover"] = None
                row[source]["cover_status"] = "missing_or_placeholder"
            rejected = row[source].get("rejected_cover")
            if rejected:
                relative = Path(rejected["path"])
                if relative.is_absolute() or ".." in relative.parts:
                    raise ValueError("Invalid rejected cover path")
                if relative.parts[0] == "covers":
                    destination = Path("cache", "rejected-covers", source, relative.name)
                    if not all(
                        (args.output / path).resolve().is_relative_to(args.output.resolve())
                        for path in (relative, destination)
                    ):
                        raise ValueError("Rejected cover path is outside the output directory")
                    (args.output / destination).parent.mkdir(parents=True, exist_ok=True)
                    (args.output / relative).replace(args.output / destination)
                    rejected["path"] = destination.as_posix()
            for kind in ("cover", "toc"):
                asset = row[source].get(kind)
                if not asset:
                    continue
                asset.setdefault("source", source)
                if kind == "toc":
                    asset["text"] = asset["text"].replace("__eol__", "\n")
                if existing_dir and existing_dir.resolve() != args.output.resolve():
                    asset["reused"] = True
                    if kind == "cover":
                        relative = Path(asset["path"])
                        if relative.is_absolute() or ".." in relative.parts:
                            raise ValueError("Invalid baseline cover path")
                        destination = args.output / relative
                        destination.parent.mkdir(parents=True, exist_ok=True)
                        shutil.copyfile(existing_dir / relative, destination)
                if kind == "cover":
                    image = args.output / asset["path"]
                    asset.setdefault("sha256", hashlib.sha256(image.read_bytes()).hexdigest())
        rows.append(row)
    client = CachedClient(args.output, args.interval)
    if args.resume and (args.output / "summary.json").exists():
        saved = json.loads((args.output / "summary.json").read_text(encoding="utf-8"))
        client.counts.update(saved.get("network", {}))
        client.stopped_hosts.update(
            {
                host: reason
                for host, reason in saved.get("stopped_hosts", {}).items()
                if reason[0] == "access_restricted"
            }
        )
    try:
        for source in source_names:
            for index, (book, row) in enumerate(zip(books, rows, strict=True), start=1):
                assets = selected_assets(row)
                needs = {kind for kind in ("cover", "toc") if not assets[kind]}
                previous = row[source]
                if source in args.refresh_source and previous["detail_url"]:
                    needs.add("toc")
                    previous = {**previous, "toc": None}
                retry = (source == "publisher" and args.retry_publisher) or (
                    source == "aijiaocai" and args.retry_aijiaocai
                )
                retry = retry or source in args.retry_source
                retry = retry or source in args.refresh_source
                if not needs or (source in row["completed_sources"] and not retry):
                    continue
                row[source] = collect(
                    client,
                    book,
                    source,
                    args.output,
                    extra_urls,
                    previous=previous,
                    needs=needs,
                )
                if source not in row["completed_sources"]:
                    row["completed_sources"].append(source)
                emit(
                    args.output,
                    rows,
                    args.workbook,
                    population,
                    args.seed,
                    client,
                    baseline_summary,
                )
                print(
                    f"{source} {index}/{len(books)} {book['isbn']}: {row[source]['status']}",
                    flush=True,
                )
            summary = emit(
                args.output, rows, args.workbook, population, args.seed, client, baseline_summary
            )
            print(f"{source} totals: {summary['sources']['combined']['counts']}", flush=True)
        summary["validation"] = validate_assets(args.output, rows)
        write_json(args.output / "summary.json", summary)
        print(json.dumps(summary, ensure_ascii=False), flush=True)
    finally:
        client.close()


if __name__ == "__main__":
    main()
