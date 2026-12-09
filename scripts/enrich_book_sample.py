"""Sample an Excel catalog and save locally verified book metadata."""

import argparse
import base64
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
from urllib.parse import quote, urlencode, urljoin, urlsplit
from urllib.robotparser import RobotFileParser

import httpx
from bs4 import BeautifulSoup
from openpyxl import load_workbook
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.pipelines.clean import normalize_isbn  # noqa: E402

AI = "https://www.aijiaocai.com"
SINOBOOK_PUBLISHERS = (
    "北京大学出版社",
    "中国人民大学出版社",
    "武汉大学出版社",
    "重庆大学出版社",
    "天津大学出版社",
)
PUBLISHERS = {
    "电子科技大学出版社": {"uestcp.com.cn"},
    "西安交通大学出版社": {"xjtupress.com"},
    "天津大学出版社": {"tjupress.com.cn"},
    "清华大学出版社": {"tup.com.cn", "tup.tsinghua.edu.cn", "wqbook.wqxuetang.com"},
    "机械工业出版社": {"cmpedu.com", "cmpbook.com", "cmpreading.com"},
    "人民邮电出版社": {"ptpress.com.cn", "epubit.com", "ryjiaoyu.com"},
    "电子工业出版社": {"phei.com.cn", "phei.cn"},
    "化学工业出版社": {"cip.com.cn"},
    "科学出版社": {"sciencep.com", "ecsp.com.cn", "book.sciencereading.cn", "ecsponline.com"},
    "中国水利水电出版社": {"waterpub.com.cn", "waterpub.com", "shuizhishi.cn"},
    "东南大学出版社": {"seupress.com"},
    "西安电子科技大学出版社": {"xduph.com"},
    "北京理工大学出版社": {"bitpress.com.cn"},
    "北京航空航天大学出版社": {"buaapress.com.cn"},
    "北京邮电大学出版社": {"buptpress.com"},
    "中国铁道出版社": {"51eds.com"},
    "北京大学出版社": {"api.pup.cn", "pup.cn", "sinobook.com.cn"},
    "中国人民大学出版社": {"crup.com.cn", "sinobook.com.cn"},
    **{name: {"sinobook.com.cn"} for name in SINOBOOK_PUBLISHERS if name not in ("北京大学出版社", "中国人民大学出版社", "天津大学出版社")},
}
NATIVE_PUBLISHERS = (
    "电子科技大学出版社", "西安交通大学出版社", "天津大学出版社", "中国水利水电出版社",
    "清华大学出版社",
    "机械工业出版社",
    "人民邮电出版社",
    "科学出版社",
    "电子工业出版社",
    "化学工业出版社",
    "西安电子科技大学出版社",
    "北京理工大学出版社",
    "北京航空航天大学出版社",
    "北京邮电大学出版社",
    "中国铁道出版社",
    *SINOBOOK_PUBLISHERS,
)
SOURCES = ("publisher", "ituring", "epubit", "tenlong", "aijiaocai", "sanmin", "dangdang")
SOURCE_DOMAINS = {
    "aijiaocai": {"aijiaocai.com"},
    "ituring": {"ituring.com.cn"},
    "epubit": {"epubit.com"},
    "tenlong": {"tenlong.com.tw"},
    "sanmin": {"sanmin.com.tw"},
    "dangdang": {"dangdang.com"},
}
IMAGE_CDN_HOSTS = {
    "cdn-tiny.ryjiaoyu.com",
    "cdn.ptpress.cn",
    "img.aijiaocai.com",
    "s.cmpedu.com",
    "file.ituring.com.cn",
    "cdnec.sanmin.com.tw",
}
HOST_INTERVALS = {
    "www.sanmin.com.tw": 3.8,
    "cdnec.sanmin.com.tw": 3.8,
}
TRANSIENT_RETRY_HOSTS = {
    "www.phei.com.cn",
    "www.sanmin.com.tw",
    "search.dangdang.com",
    "product.dangdang.com",
    "www.xduph.com",
    "www.bitpress.com.cn",
    "service.buaapress.com.cn",
    "www.51eds.com",
    "www.sinobook.com.cn",
    "www.buptpress.com",
    "api.pup.cn",
    "www.cip.com.cn",
    "www.ptpress.com.cn",
    "www.crup.com.cn",
}
HEADING_SELECTORS = (".book-title > span", "h1.book-name", ".bookxq_title", "p.course-title", "td.tdbname", "span.s_bookName", "h1", "#book-metadata h2")
SECONDHAND_PATTERN = re.compile(r"非全新|几成新|\d成新|实拍图|正版旧书|二手书", re.I)
COVER_PLACEHOLDER = re.compile(
    r"default|placeholder|no[_-]?(?:cover|book|image|img)|noimg|img_lazy\.gif|no_image_book\.|/cover/default\.|/00000\.|/book404\.", re.I
)
PLACEHOLDER_SHA256 = {
    "e16ccc0f6184a954ecd3687365787d47a8696dbdfcef10228b57ad6e18b052b7",  # shuizhishi book404.png
    "45f36b45ac6df5498f654a3831b3ca6a57817dac6b3cfd717be3c7c3bbf3255c",  # dangdang 暂无图片
}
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
        self.readonly_caches = []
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
            follow_redirects=False,
            headers={"User-Agent": "BookPath-metadata-pilot/2.0"},
        )

    def close(self):
        self.client.close()

    def _send(self, method, url, **kwargs):
        host = urlsplit(url).netloc
        wait = max(self.interval, HOST_INTERVALS.get(host, 0.0))
        time.sleep(max(0, self.last_request.get(host, 0) + wait - time.monotonic()))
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
        redirect_depth = kwargs.pop("_redirect_depth", 0)
        refresh_cache = kwargs.pop("refresh_cache", False)
        skip_robots = kwargs.pop("skip_robots", False)
        cache_kwargs = dict(kwargs)
        if "headers" in cache_kwargs:
            cache_kwargs["headers"] = {k: v for k, v in cache_kwargs["headers"].items()
                                       if k.casefold() not in {"requestverificationtoken", "cookie"}}
        key = hashlib.sha256(json.dumps([method, url, cache_kwargs], sort_keys=True).encode()).hexdigest()
        metadata = self.cache / (key + ".json")
        body = self.cache / (key + ".bin")
        if not metadata.exists() or not body.exists():
            for cache in self.readonly_caches:
                if (cache / (key + ".json")).exists() and (cache / (key + ".bin")).exists():
                    metadata, body = cache / (key + ".json"), cache / (key + ".bin")
                    break
        if refresh_cache:
            metadata, body = self.cache / (key + ".json"), self.cache / (key + ".bin")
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
        # Phase 6 observes robots on image origins as well as detail origins.
        is_image_cdn = False
        if not is_image_cdn:
            if host not in self.robots:
                robots_url = urljoin(url, "/robots.txt")
                rules = RobotFileParser()
                try:
                    response = self._send("GET", robots_url)
                    for _ in range(5):
                        if not response.is_redirect:
                            break
                        robots_url = urljoin(str(response.url), response.headers["location"])
                        redirect_host = urlsplit(robots_url).netloc
                        if redirect_host in self.stopped_hosts:
                            raise SourceUnavailable(*self.stopped_hosts[redirect_host])
                        with self.host_locks.setdefault(redirect_host, threading.RLock()):
                            response = self._send("GET", robots_url)
                    if response.status_code in (401, 403, 405, 429):
                        self.stopped_hosts[host] = (
                            "access_restricted",
                            f"robots HTTP {response.status_code}",
                        )
                        raise SourceUnavailable(*self.stopped_hosts[host])
                    if response.is_redirect or response.status_code >= 500:
                        raise SourceUnavailable("request_error", "robots unavailable")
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
                self.stopped_hosts[host] = ("robots_disallowed", "URL disallowed by robots.txt")
                raise SourceUnavailable("robots_disallowed", "URL disallowed by robots.txt")
            crawl_delay = self.robots[host].crawl_delay("BookPath-metadata-pilot") or self.robots[host].crawl_delay("*")
            if crawl_delay:
                self.interval = max(self.interval, crawl_delay)
        max_attempts = 3 if host == "www.phei.com.cn" else 2
        req_kwargs = dict(kwargs)
        if host == "www.phei.com.cn" and "timeout" not in req_kwargs:
            req_kwargs["timeout"] = httpx.Timeout(30, connect=18)
        for attempt in range(max_attempts):
            try:
                response = self._send(method, url, **req_kwargs)
            except httpx.TransportError as error:
                if attempt + 1 < max_attempts:
                    self.counts["retries"] += 1
                    time.sleep(3 * (attempt + 1))
                    continue
                if host not in TRANSIENT_RETRY_HOSTS and host not in IMAGE_CDN_HOSTS:
                    self.stopped_hosts[host] = ("request_error", str(error))
                raise SourceUnavailable("request_error", str(error)) from error
            if response.status_code in (401, 403, 405, 429):
                self.stopped_hosts[host] = ("access_restricted", f"HTTP {response.status_code}")
                raise SourceUnavailable(*self.stopped_hosts[host])
            if response.is_redirect:
                depth = redirect_depth
                if depth >= 5:
                    raise SourceUnavailable("request_error", "too many redirects")
                target = urljoin(str(response.url), response.headers["location"])
                redirected = dict(kwargs)
                redirected.pop("params", None)
                redirected.pop("data", None)
                redirected.pop("json", None)
                redirected["_redirect_depth"] = depth + 1
                return self.request("GET", target, **redirected)
            if response.status_code >= 500 and attempt + 1 < max_attempts:
                self.counts["retries"] += 1
                time.sleep(3 * (attempt + 1))
                continue
            if response.status_code >= 500:
                if host not in TRANSIENT_RETRY_HOSTS and host not in IMAGE_CDN_HOSTS:
                    self.stopped_hosts[host] = ("server_unavailable", f"HTTP {response.status_code} after bounded retry")
                raise SourceUnavailable("server_unavailable", f"HTTP {response.status_code} after bounded retry")
            response.raise_for_status()
            if "html" in response.headers.get("content-type", ""):
                title = BeautifulSoup(response.content, "lxml").title
                if title and re.search(
                    r"Just a moment|安全验证|访问验证|人机验证|滑动", title.get_text(), re.I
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
    value = (book.get("publisher_name") or book.get("publisher") or "").strip().rstrip(",， ")
    lowered = value.casefold()
    if "china machine press" in lowered:
        return "机械工业出版社"
    if "tsinghua university press" in lowered:
        return "清华大学出版社"
    if "publishing house of electronics industry" in lowered:
        return "电子工业出版社"
    if "southeast university press" in lowered:
        return "东南大学出版社"
    if "china electric power press" in lowered:
        return "中国电力出版社"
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
    if (urlsplit(str(response.url)).hostname or "").endswith("buptpress.com"):
        return BeautifulSoup(response.content.decode("gb18030", errors="replace"), "lxml"), str(response.url)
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
    if source == "dangdang":
        return dangdang_candidates(client, book)
    return platform_candidates(client, book, source)


def dangdang_candidates(client, book):
    isbn = book["isbn"]
    soup, base = page(client, query("https://search.dangdang.com/", key=isbn, act="input"))
    candidates = []
    seen = set()
    for li in soup.select("ul.bigimg li")[:8]:
        a = li.select_one("a[href*='product.dangdang.com']")
        if not a:
            continue
        snippet = li.get_text(" ", strip=True)
        if SECONDHAND_PATTERN.search(snippet):
            continue
        href = a["href"]
        if href.startswith("//"):
            href = "https:" + href
        href = urljoin(base, href).split("#")[0].split("?")[0]
        if href in seen:
            continue
        seen.add(href)
        pid_m = re.search(r"/(\d+)\.html", href)
        pid = int(pid_m.group(1)) if pid_m else 99999999999
        has_isbn = isbn in re.sub(r"[-－]", "", snippet)
        candidates.append(((0 if has_isbn else 1, 0 if pid < 100000000 else 1, pid), href))
    candidates.sort(key=lambda item: item[0])
    return [href for _, href in candidates[:3]]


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


def _api_markup(title, isbn, image, catalog_html, edition=None):
    edition_line = f"<p>版次: {html.escape(str(edition))}</p>" if edition else ""
    return (
        f'<article id="book-metadata"><h1>{html.escape(title or "")}</h1>'
        f'<p>ISBN: {html.escape(isbn or "")}</p>{edition_line}'
        f'<img src="{html.escape(image or "", quote=True)}"></article>'
        f'<div id="book-toc">{catalog_html or ""}</div>'
    )


def _format_isbn_hyphen(isbn, raw_isbn="", prefix_len=3):
    raw_clean = (raw_isbn or "").strip()
    if raw_clean and "-" in raw_clean and re.sub(r"[^\dXx]", "", raw_clean).upper() == isbn:
        return raw_clean
    if isbn and len(isbn) == 13 and isbn.startswith("9787"):
        return f"{isbn[:3]}-{isbn[3]}-{isbn[4:4 + prefix_len]}-{isbn[4 + prefix_len:12]}-{isbn[12]}"
    return isbn


def source_page(client, url, source):
    if source in ("ituring", "epubit"):
        return platform_page(client, url, source)
    if source == "publisher":
        parsed = urlsplit(url)
        host = parsed.hostname or ""
        if host.endswith(("uestcp.com.cn", "xjtupress.com", "tjupress.com.cn", "shuizhishi.cn")):
            from book_metadata_phase6 import source_page as phase6_page
            return phase6_page(client, url, sys.modules[__name__])
        if host.endswith("ptpress.com.cn") and "/api/app-api/" in parsed.path:
            payload = client.get(url, headers={"tenant-id": "1", "Accept": "application/json"}).json()
            data = payload.get("data") or {}
            title = data.get("name") or ""
            isbn = data.get("isbn") or ""
            edition = data.get("edition") or ""
            image = data.get("logoUrl") or ""
            catalog = data.get("bookDirectory") or ""
            if catalog and not re.search(r"<(?:p|br|div|li|ul|ol|span|strong|b)\b", catalog, re.I):
                catalog = html.escape(catalog).replace("\r\n", "\n").replace("\n", "<br/>")
            soup = BeautifulSoup(_api_markup(title, isbn, image, catalog, edition=edition), "lxml")
            soup["metadata_api"] = url
            return soup, url
        if host == "api.pup.cn" and "/pkusite-web/book/get" in parsed.path:
            payload = client.get(url).json()
            data = payload.get("obj") or {}
            title = (data.get("bookTitle") or "").strip()
            version = str(data.get("bookVersion") or "").strip()
            if version.isdigit() and int(version) > 0 and "版" not in title:
                title = f"{title}（第{version}版）"
            isbn = data.get("bookIsbn") or ""
            cover_path = (data.get("bookCover") or "").strip()
            image = (
                cover_path
                if cover_path.startswith(("http://", "https://"))
                else f"https://api.pup.cn/filestore/{cover_path.lstrip('/')}"
                if cover_path
                else ""
            )
            catalog = html.escape(data.get("bookCatalog") or "").replace("\r\n", "\n").replace("\n", "<br/>")
            soup = BeautifulSoup(_api_markup(title, isbn, image, catalog), "lxml")
            soup["metadata_api"] = url
            return soup, url
        if host.endswith("cip.com.cn") and "/api/portal/books/" in parsed.path:
            payload = client.get(
                url,
                headers={"Referer": "https://www.cip.com.cn/html/book-detail.html", "Accept": "application/json"},
            ).json()
            data = payload.get("Data") or {}
            title = data.get("BookName") or ""
            isbn = data.get("IsbnSerialCode") or data.get("IsbnCode") or ""
            image = (data.get("CoverImage") or data.get("ThumbnailImage") or "").strip()
            if not image:
                book_code = (
                    (data.get("InitBookCode") or "").strip()
                    or (data.get("SpBookCode") or "").strip()
                    or (data.get("BookCode") or "").strip()
                )
                if book_code:
                    image = f"https://www.cip.com.cn/res/image?cd={book_code}&w=760&h=1080"
            catalog = html.escape(data.get("Catalog") or "").replace("\r\n", "\n").replace("\n", "<br/>")
            soup = BeautifulSoup(_api_markup(title, isbn, image, catalog), "lxml")
            soup["metadata_api"] = url
            return soup, url
    soup, final = page(client, url)
    if source == "dangdang":
        raw_html = str(soup)
        match = re.search(r"var\s+prodSpuInfo\s*=\s*(\{.*?\});", raw_html)
        if match:
            soup["dangdang_spu"] = match.group(1)
    return soup, final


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
    from book_metadata_phase6 import classify_level

    level = "detailed" if re.search(r"\b\d+[.．\ue010]\d+|(?:条目|條目|\bitem)\s*\d+", text, re.I) else "chapter_only" if TOC_NUMBER.search(text) else "unknown"
    return {
        "text": text,
        "url": url,
        "fetched_at": now(),
        "method": "published_text",
        "level": classify_level(text, level),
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
    if publisher.startswith(("电子科技大学出版社", "西安交通大学出版社", "天津大学出版社", "中国水利水电出版社")):
        from book_metadata_phase6 import candidates
        return candidates(client, book, sys.modules[__name__])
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
        ry_urls = links(soup, base, r"/book/details/\d+")
        pt_urls = []
        pt_terms = []
        raw_isbn = (book.get("isbn_raw") or "").strip()
        if raw_isbn and "-" in raw_isbn and re.sub(r"[^\dXx]", "", raw_isbn).upper() == isbn:
            pt_terms.append(raw_isbn)
        if isbn and isbn.startswith("9787115") and len(isbn) == 13:
            pt_terms.append(_format_isbn_hyphen(isbn, raw_isbn=raw_isbn, prefix_len=3))
        if isbn:
            pt_terms.append(isbn)
        for term in dict.fromkeys(pt_terms):
            response = client.get(
                query(
                    "https://www.ptpress.com.cn/api/app-api/ws/bookInfo/getAppBookInfoList",
                    pageNo=1,
                    pageSize=8,
                    keyword=term,
                ),
                headers={"tenant-id": "1", "Accept": "application/json"},
            )
            payload = response.json()
            records = (payload.get("data") or {}).get("list") or []
            for item in records[:3]:
                code = (item.get("code") or "").strip()
                if code:
                    pt_urls.append(
                        query("https://www.ptpress.com.cn/api/app-api/ws/bookInfo/getAppBookInfo", code=code)
                    )
            if pt_urls:
                break
        return list(dict.fromkeys([*ry_urls, *pt_urls]))
    if "化学工业出版社" in publisher:
        api_url = f"https://www.cip.com.cn/api/portal/books/{isbn}"
        response = client.get(
            api_url,
            headers={"Referer": "https://www.cip.com.cn/html/book-detail.html", "Accept": "application/json"},
        )
        payload = response.json()
        if payload.get("Success") and payload.get("Data"):
            return [api_url]
        return []
    if "科学出版社" in publisher:
        soup, base = page(client, query("https://www.ecsponline.com/search.php", keywords=isbn))
        return links(soup, base, r"goods\.php\?id=\d+")
    if "电子工业出版社" in publisher:
        response = client.post(
            "https://www.phei.com.cn/module/goods/searchkey.jsp",
            data={"searchKey": isbn, "goodtype": ""},
        )
        response.raise_for_status()
        soup = BeautifulSoup(response.content, "lxml")
        return links(soup, str(response.url), r"(?:wssd_content|book|goods|detail).*?(?:id|bookid)=\w+")
    if "西安电子科技大学出版社" in publisher:
        terms = []
        raw_isbn = (book.get("isbn_raw") or "").strip()
        if raw_isbn and "-" in raw_isbn and re.sub(r"[^\dXx]", "", raw_isbn).upper() == isbn:
            terms.append(raw_isbn)
        if isbn and isbn.startswith("97875606") and len(isbn) == 13:
            terms.append(f"{isbn[:3]}-{isbn[3]}-{isbn[4:8]}-{isbn[8:12]}-{isbn[12]}")
        if isbn:
            terms.append(isbn)
        for term in dict.fromkeys(terms):
            soup, base = page(client, query("https://www.xduph.com/Pages/BookListContent.aspx", keyword=term))
            found = links(soup, base, r"BookDetail\.aspx\?doi=[^\"'&\s]+")
            if found:
                return found
        return []
    if "北京理工大学出版社" in publisher:
        raw = f"page=1&nPageSize=24&search_value={isbn}"
        param = base64.b64encode(quote(raw, safe="").encode("utf-8")).decode("ascii")
        soup, base = page(client, query("https://www.bitpress.com.cn/books/search_books.php", param=param))
        return links(soup, base, r"/books/show\.php\?param=[^\"'&\s]+")
    if "北京航空航天大学出版社" in publisher:
        try:
            response = client.get(
                f"https://service.buaapress.com.cn/mzs/book/getBooksByType/pid/0/cid/0/keyword/{isbn}"
            )
        except httpx.HTTPStatusError as error:
            if error.response.status_code == 400:
                return []
            raise
        payload = response.json()
        items = (payload.get("data") or {}).get("book_list") or []
        urls = []
        for item in items:
            raw_url = (item.get("book_url") or "").strip()
            if raw_url:
                normalized = urljoin("https://service.buaapress.com.cn", raw_url)
                if normalized.startswith("http://service.buaapress.com.cn/"):
                    normalized = "https://" + normalized[len("http://"):]
                urls.append(normalized)
        return list(dict.fromkeys(urls))
    if "中国铁道出版社" in publisher:
        stem = re.split(r"[：:＝=]", book["title"])[0].strip()
        term = stem if len(stem) >= 3 else book["title"]
        soup, base = page(
            client,
            query("https://www.51eds.com/tdjy/tMaterial/seatchTeachingMaterialList.action", keyWord=term),
        )
        matched = []
        for a in soup.select("a[href*='searchTeachingMaterialDetail.action']"):
            box = (
                a.find_parent("li")
                or a.find_parent("div", class_=re.compile(r"item|list|book", re.I))
                or (a.parent.parent if a.parent else None)
            )
            if box and isbn in re.sub(r"[-－\s]", "", box.get_text()):
                matched.append(urljoin(base, a["href"]))
        return list(dict.fromkeys(matched))
    if "北京大学出版社" in publisher:
        pup_urls = []
        try:
            response = client.get(
                query("https://api.pup.cn/pkusite-web/book/index", bookIsbn=isbn, pageNum=1, pageSize=5)
            )
            payload = response.json()
            items = payload.get("obj") or []
            pup_urls = [
                query("https://api.pup.cn/pkusite-web/book/get", bookId=item["bookId"])
                for item in items[:3]
                if item.get("bookId")
            ]
        except httpx.HTTPStatusError as error:
            if error.response.status_code != 404:
                raise
        if pup_urls:
            return pup_urls
        if "www.sinobook.com.cn" in client.stopped_hosts:
            return []
    if "中国人民大学出版社" in publisher:
        terms = []
        raw_isbn = (book.get("isbn_raw") or "").strip()
        if raw_isbn and "-" in raw_isbn and re.sub(r"[^\dXx]", "", raw_isbn).upper() == isbn:
            terms.append(raw_isbn)
        if isbn and isbn.startswith("9787300") and len(isbn) == 13:
            terms.append(_format_isbn_hyphen(isbn, raw_isbn=raw_isbn, prefix_len=3))
        if isbn:
            terms.append(isbn)
        crup_urls = []
        for term in dict.fromkeys(terms):
            response = client.post(
                "http://www.crup.com.cn/Book/BindCourseList",
                data={"Keywords": term, "Page": "1", "OrderByType": "1", "Type": ""},
            )
            response.raise_for_status()
            models = response.json().get("model") or []
            exact = [
                m for m in models
                if m.get("ID") and normalize_isbn(m.get("ISBN"))[1] == isbn
            ]
            for item in (exact or models)[:3]:
                if item.get("ID"):
                    crup_urls.append(f"http://www.crup.com.cn/Book/TextDetail?doi={item['ID']}")
            if crup_urls:
                return list(dict.fromkeys(crup_urls))
        if "www.sinobook.com.cn" in client.stopped_hosts:
            return []
    if any(p in publisher for p in SINOBOOK_PUBLISHERS):
        terms = []
        raw_isbn = (book.get("isbn_raw") or "").strip()
        if raw_isbn and "-" in raw_isbn and re.sub(r"[^\dXx]", "", raw_isbn).upper() == isbn:
            terms.append(raw_isbn)
        if isbn:
            terms.append(isbn)
        for term in dict.fromkeys(terms):
            response = client.post(
                "https://www.sinobook.com.cn/b2c/scrp/book.cfm?sFieldName=ISBN&name1=2",
                data={"sKeyword": term, "aaa": ""},
            )
            response.raise_for_status()
            soup = BeautifulSoup(response.content, "lxml")
            found = links(soup, str(response.url), r"bookdetail\.cfm\?iBookNo=\d+")
            if found:
                return found
        return []
    if "北京邮电大学出版社" in publisher:
        terms = []
        raw_isbn = (book.get("isbn_raw") or "").strip()
        if raw_isbn and "-" in raw_isbn and re.sub(r"[^\dXx]", "", raw_isbn).upper() == isbn:
            terms.append(raw_isbn)
        if isbn and isbn.startswith("97875635") and len(isbn) == 13:
            terms.append(f"{isbn[:3]}-{isbn[3]}-{isbn[4:8]}-{isbn[8:12]}-{isbn[12]}")
        if isbn:
            terms.append(isbn)
        for term in dict.fromkeys(terms):
            response = client.post(
                "https://www.buptpress.com/Handler/bookcenter.ashx",
                data={"type": "1", "search": f"1+{term}"},
            )
            response.raise_for_status()
            token = response.text.strip()
            if not re.fullmatch(r"[A-Za-z0-9]{16,64}", token):
                continue
            soup, base = page(client, f"https://www.buptpress.com/StaticPage/search_{token}.html")
            found = links(soup, base, r"/StaticPage/bookcontent_[A-Za-z0-9]+\.html")
            if found:
                return found
        return []
    return []


def text_key(value):
    return re.sub(
        r"[^\w\u4e00-\u9fff]", "", unicodedata.normalize("NFKC", value).casefold()
    ).strip()


def primary_heading(soup):
    for selector in HEADING_SELECTORS:
        node = soup.select_one(selector)
        if node:
            return node
    return None


def title_agrees(soup, title, isbn):
    # The first labeled ISBN belongs to the primary book. Recommendation ISBNs
    # elsewhere on the page must never authorize downloading a different book.
    heading = primary_heading(soup)
    source_title = heading.get_text(" ", strip=True) if heading else ""
    if source_title and SECONDHAND_PATTERN.search(source_title):
        return False
    dangdang_zones = soup.select("#detail_describe, .messbox_info")
    if dangdang_zones:
        front = unicodedata.normalize(
            "NFKC",
            " ".join(el.get_text(" ", strip=True) for el in [*( [heading] if heading else [] ), *dangdang_zones]),
        )
        compact = re.sub(r"[-－\s]", "", front)
        isbn10_expected = None
        if isbn and isbn.startswith("978") and len(isbn) == 13:
            body9 = isbn[3:12]
            total = sum((10 - i) * int(d) for i, d in enumerate(body9))
            chk = (11 - (total % 11)) % 11
            isbn10_expected = body9 + ("X" if chk == 10 else str(chk))
        if not ((isbn and isbn in compact) or (isbn10_expected and isbn10_expected in compact)):
            return False
    else:
        regions = soup.select(
            "#book-metadata, .ProdAttr, .book_info, .bookxq_detail, .book-detail-info, .book-detail, .course-detail-right, table.tblBrow, .right_list_count"
        )
        front = unicodedata.normalize(
            "NFKC",
            " ".join(el.get_text(" ", strip=True) for el in regions) if regions else soup.get_text(" ", strip=True),
        )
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
    from book_metadata_phase6 import number_key
    edition_pattern = r"第\s*([零一二三四五六七八九十\d]+)\s*版"
    requested_edition = re.search(edition_pattern, unicodedata.normalize("NFKC", title))
    actual_edition = re.search(edition_pattern, unicodedata.normalize("NFKC", source_title))
    if requested_edition and actual_edition and number_key(requested_edition[1]) != number_key(actual_edition[1]):
        return False
    requested_volume = re.search(r"([上中下])\s*[册冊卷]", title)
    actual_volume = re.search(r"([上中下])\s*[册冊卷]", source_title)
    if requested_volume and actual_volume and requested_volume[1] != actual_volume[1]:
        return False
    volume_pattern = r"第\s*([零一二三四五六七八九十\d]+)\s*[卷册冊]"
    requested_part = re.search(volume_pattern, title)
    actual_part = re.search(volume_pattern, source_title)
    return not (requested_part and actual_part and number_key(requested_part[1]) != number_key(actual_part[1]))


def cover_candidate(soup, base, isbn):
    domain = urlsplit(base).hostname or ""
    image = soup.select_one(f"img[src*='{isbn}'], img[data-src*='{isbn}']")
    if image is None and domain.endswith("dangdang.com"):
        image = soup.select_one("#largePic, #main-img-slider img")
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
    if image is None and domain.endswith("xduph.com"):
        image = soup.select_one("img[src*='ShowPic.aspx'][src*='ptype=1']")
    if image is None and domain.endswith("bitpress.com.cn"):
        image = soup.select_one("img[src*='/uploads/books/']")
    if image is None and domain.endswith("buaapress.com.cn"):
        image = soup.select_one(".swiper-slide img, img[src*='editor/attached/image']")
    if image is None and domain.endswith("51eds.com"):
        image = soup.select_one("img[src*='searchBinaryFile.action']")
    if image is None and domain.endswith("sinobook.com.cn"):
        image = soup.select_one("img[src*='/bkimg/']")
    if image is None and domain.endswith("buptpress.com"):
        image = soup.select_one("img[src*='/bookimages/']")
    if image is None and domain.endswith("crup.com.cn"):
        image = soup.select_one("img[src*='/ShowPic/Show']")
    if image is None:
        image = soup.select_one("#book-metadata img")
    if image:
        source = image.get("data-src") or image.get("src")
        if source:
            if domain.endswith("xduph.com"):
                source = source.replace(" ", "")
            return urljoin(base, source)
    for selector in ("meta[property='og:image']", "meta[name='twitter:image']"):
        match = soup.select_one(selector)
        if match and match.get("content"):
            return urljoin(base, match["content"])
    return None


DEDICATED_TOC_PROSE_GUARD = re.compile(
    r"内容简介|编辑推荐|作者简介|本书具有以下特色|本书以[“\"]", re.I
)
DEDICATED_TOC_HEAD_PATTERN = re.compile(
    r"^(?:(?:实训|实例|实验|案例|项目|任务|专题|单元|模块)\s*[\d一二三四五六七八九十]+|"
    r"第\s*\d+\s*计|第\s*[一二三四五六七八九十]+\s*套|第\s*[IVX]+\s*部分|"
    r"[A-Z]\d{0,2}课|[A-Z]\d+(?:[.．]\d+)+|EX\d+_\d+)",
    re.I,
)
DEDICATED_TOC_NUM_LINE = re.compile(r"^(?:\d{1,3}\s+[\u4e00-\u9fffA-Za-z]|\d{2}-\d{2}\s+\S)")
DEDICATED_TOC_PAGE_TAIL = re.compile(r"(?:\s|[/\t]|\.{2,}|…+)(\d{1,4})\s*$")


def _looks_like_structured_toc(text):
    if DEDICATED_TOC_PROSE_GUARD.search(text):
        return False
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    if len(lines) < 4:
        return False
    lengths = [len(re.sub(r"\s+", "", ln)) for ln in lines]
    if lengths[0] > 100 or (sum(lengths) / len(lengths)) > 45:
        return False
    period_ratio = sum("。" in ln for ln in lines) / len(lines)
    if period_ratio >= 0.15:
        return False
    normalized_lines = [unicodedata.normalize("NFKC", ln) for ln in lines]
    if sum(bool(DEDICATED_TOC_HEAD_PATTERN.match(ln)) for ln in normalized_lines) >= 2:
        return True
    if sum(bool(DEDICATED_TOC_NUM_LINE.match(ln)) for ln in normalized_lines) >= 3:
        return True
    pages = []
    for ln in normalized_lines:
        match = DEDICATED_TOC_PAGE_TAIL.search(ln)
        if match:
            val = int(match.group(1))
            if 1 <= val <= 2500:
                pages.append(val)
    if len(pages) >= 4:
        non_decreasing = sum(b >= a for a, b in zip(pages, pages[1:]))
        if non_decreasing / (len(pages) - 1) >= 0.75:
            return True
    if (
        len(lines) >= 10
        and (sum(lengths) / len(lengths)) <= 25
        and max(lengths) <= 50
        and period_ratio == 0
        and sum(ln.endswith(("篇", "部分", "章", "节")) for ln in lines) >= 2
    ):
        return True
    return False


def toc_text(element, *, dedicated=False):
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
    if len(text) < 20:
        return None
    if any("。" in ln for ln in lines) and not _has_headed_toc_lines(text):
        if not (dedicated and _looks_like_structured_toc(text)):
            return None
    numbered = TOC_NUMBER.findall(unicodedata.normalize("NFKC", text))
    if len(numbered) >= 2:
        return text
    if dedicated and _looks_like_structured_toc(text):
        return text
    return None


def _has_headed_toc_lines(text):
    if not text:
        return False
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    headed_lines = sum(
        bool(re.match(r"^\s*(?:" + TOC_NUMBER.pattern + r")", unicodedata.normalize("NFKC", ln), re.I))
        for ln in lines
    )
    return headed_lines >= 2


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
        text = toc_text(BeautifulSoup(f"<div>{catalog}</div>", "lxml").div, dedicated=True)
        return text, base
    if soup.get("dangdang_spu"):
        try:
            spu = json.loads(soup["dangdang_spu"])
            cb = client.get(
                query(
                    "https://product.dangdang.com/index.php",
                    r="callback/detail",
                    productId=spu.get("productId") or "",
                    templateType=spu.get("template", "publish"),
                    describeMap=spu.get("describeMap") or "",
                    shopId=spu.get("shopId", "0"),
                    categoryPath=spu.get("categoryPath") or "",
                ),
                headers={"Referer": base},
            )
            payload = cb.json()
            cb_html = (payload.get("data") or {}).get("html", "")
            if cb_html:
                csoup = BeautifulSoup(cb_html, "lxml")
                cat = csoup.select_one("#catalog")
                if cat:
                    if cat.select_one("img"):
                        soup["has_image_toc"] = "1"
                    text = toc_text(cat.select_one("#catalog-show") or cat.select_one(".descrip") or cat)
                    if text:
                        return text, base
        except (ValueError, TypeError, httpx.HTTPError):
            return None, None
        return None, None
    if (urlsplit(base).hostname or "").endswith("phei.com.cn"):
        titles = soup.select(".book_content_inner_title p")
        divs = soup.select(".book_inner_content")
        for idx, p in enumerate(titles):
            if re.sub(r"\s+", "", p.get_text()) in {"目录", "图书目录"} and idx < len(divs):
                text = toc_text(divs[idx], dedicated=True)
                if text:
                    return text, base
        return None, None
    if (urlsplit(base).hostname or "").endswith("sanmin.com.tw"):
        for section in soup.select(".IntroSection"):
            heading = section.select_one("h2")
            if heading and heading.get_text(strip=True) in ("目次", "目錄", "目錄大綱"):
                return toc_text(section.select_one(".SectionBody"), dedicated=True), base
        return None, None
    host = urlsplit(base).hostname or ""
    if host.endswith("xduph.com"):
        text = toc_text(soup.select_one("ul#catalogul"), dedicated=True)
        if text and (_has_headed_toc_lines(text) or _looks_like_structured_toc(text)):
            return text, base
        return None, None
    if host.endswith("bitpress.com.cn"):
        text = toc_text(soup.select_one(".bookxq_ml"), dedicated=True)
        return (text, base) if text else (None, None)
    if host.endswith("buaapress.com.cn"):
        text = toc_text(soup.select_one("#section2"), dedicated=True)
        return (text, base) if text else (None, None)
    if host.endswith("51eds.com"):
        nav = soup.select_one(".textbook-introduce-nav")
        if nav:
            spans = nav.select("span")
            ul = nav.find_next_sibling("ul")
            lis = ul.find_all("li", recursive=False) if ul else []
            for sp, li in zip(spans, lis):
                if re.sub(r"\s+", "", sp.get_text()) in {"目录", "图书目录"}:
                    text = toc_text(li, dedicated=True)
                    return (text, base) if _has_headed_toc_lines(text) else (None, None)
        return None, None
    if host.endswith("sinobook.com.cn"):
        for td in soup.select("td.tdCaptionD"):
            if "目录" in re.sub(r"\s+", "", td.get_text()):
                tr_next = td.parent.find_next_sibling("tr") if td.parent else None
                text = toc_text(tr_next, dedicated=True)
                return (text, base) if _has_headed_toc_lines(text) else (None, None)
        return None, None
    if host.endswith("buptpress.com"):
        for box in soup.select("div.book_introduce"):
            label = box.select_one("p.p_zdsa")
            if label and re.sub(r"\s+", "", label.get_text()) in {"目录介绍", "目录", "图书目录"}:
                text = toc_text(box.select_one("div.book_introduce_count"), dedicated=True)
                return (text, base) if _has_headed_toc_lines(text) else (None, None)
        return None, None
    if host.endswith("crup.com.cn"):
        node = soup.select_one("div.dir-con[data-index='1']")
        if node is None:
            for cand in soup.select("div.dir-con"):
                first = next((ln.strip() for ln in cand.get_text("\n", strip=True).splitlines() if ln.strip()), "")
                if re.sub(r"\s+", "", first) in {"目录", "图书目录"}:
                    node = cand
                    break
        text = toc_text(node, dedicated=True)
        return (text, base) if text else (None, None)
    for node in soup.select(".tpml, #CHAPTERLIST, .catalogue-main, #book-toc"):
        text = toc_text(node, dedicated=True)
        if text:
            return text, base
    heading = soup.select_one("#Intro5")
    if heading:
        text = toc_text(heading.find_next_sibling(class_="SectionBody"), dedicated=True)
        if text:
            return text, base
    linked = links(soup, base, r"(?:^|/)bookcatalog\?")
    if linked:
        detail, final = page(client, linked[0])
        direct = toc_text(detail.select_one(".sub_0130 .article"), dedicated=True)
        if direct:
            return direct, final
        heading = detail.find(string=re.compile(r"^\s*图书目录\s*$"))
        if heading:
            for parent in list(heading.parents)[:5]:
                result = toc_text(parent, dedicated=True)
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
    response = client.get(url, headers={"Referer": detail_url}, skip_robots=True)
    response.raise_for_status()
    with Image.open(BytesIO(response.content)) as image:
        width, height = image.size
        if min(image.size) < 50 or height < width:
            return None
        extension = {"JPEG": "jpg", "PNG": "png", "WEBP": "webp", "GIF": "gif"}.get(image.format)
        image.verify()
    if not extension:
        return None
    digest = hashlib.sha256(response.content).hexdigest()
    if digest in PLACEHOLDER_SHA256:
        return None
    relative = Path("covers", source, f"{book['isbn']}-{book['row']}.{extension}")
    destination = output / relative
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_bytes(response.content)
    return {
        "path": relative.as_posix(),
        "url": url,
        "detail_url": detail_url,
        "sha256": digest,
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
    need_ptpress_fallback = (
        source == "publisher"
        and "人民邮电出版社" in publisher_key(book)
        and bool(needs)
        and bool(known_detail)
        and "ptpress.com.cn" not in known_detail
    )
    if not known_detail or need_ptpress_fallback:
        try:
            candidates = list(
                dict.fromkeys([*candidates, *source_candidates(client, book, source)])
            )
            if not known_detail:
                result["status"] = "not_found"
        except (httpx.HTTPError, SourceUnavailable, ValueError) as error:
            result["errors"].append(str(error))
            if not known_detail:
                result["status"] = getattr(error, "status", "request_error")
    result["candidate_urls"] = list(dict.fromkeys(candidates))
    for url in [url for url in candidates if allowed(url, domains)][:6]:
        try:
            soup, final = source_page(client, url, source)
            if not allowed(final, domains) or not title_agrees(soup, book["title"], book["isbn"]):
                result["status"] = "version_unverified"
                heading = primary_heading(soup)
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
        heading = primary_heading(soup)
        result["match"] = {
            "basis": "primary_isbn_exact",
            "page_title": heading.get_text(" ", strip=True) if heading else "",
            "title_variant": heading is None
            or text_key(re.split(r"[：:＝=]", book["title"])[0])
            not in text_key(heading.get_text()),
        }
        if soup.get("metadata_api"):
            result["metadata_api"] = soup["metadata_api"]
        if soup.get("toc_excerpt_rejected"):
            result["toc_completeness_note"] = soup["toc_excerpt_rejected"]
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
                    if soup.get("published_directory_tree"):
                        result["toc"]["method"] = "published_directory_tree"
                        result["toc"]["front_matter_headings"] = json.loads(soup["front_matter_headings"])
                        if soup.get("directory_raw_text") != text:
                            result["toc"]["raw_text"] = soup["directory_raw_text"]
                        if soup.get("directory_tree_detailed") == "True":
                            result["toc"]["level"] = "detailed"
                            result["toc"]["published_tree_has_children"] = True
                    result["toc"]["fetched_at"] = client.response_times.get(soup.get("toc_api") or soup.get("metadata_api") or toc_url)
                image_toc = bool(soup.get("has_image_toc")) or any(
                    node.select_one("img") for node in soup.select(".tpml, #CHAPTERLIST, .catalogue-main, #book-toc")
                )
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
    parser.add_argument("--reopen-backfill", action="store_true", help="Reopen missing records for CDN direct fetch, PHEI POST, Sanmin retry, and Dangdang fallback")
    parser.add_argument("--reopen-phase2", action="store_true", help="Reopen missing records for Phase 2 (Sanmin retry, PHEI retry, XDUPH/BITPRESS/BUAA official adapters)")
    parser.add_argument("--reopen-phase3", action="store_true", help="Reopen missing records for Phase 3 (51EDS railway, Sinobook university presses, and Sanmin/PHEI residual errors)")
    parser.add_argument("--reopen-phase4", action="store_true", help="Reopen missing records for Phase 4 (BUPT Press official adapter)")
    parser.add_argument("--reopen-phase5", action="store_true", help="Reopen missing records for Phase 5 (PUP/CIP/PTPRESS/CRUP official adapters and structured TOC parser fixes)")
    parser.add_argument("--reopen-phase6", action="store_true", help="Upgrade degraded third-party TOCs through official adapters; apply lossless formatting")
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
    if args.reuse_from or args.validate_only or args.recover_connection_refused or args.reopen_backfill or args.reopen_phase2 or args.reopen_phase3 or args.reopen_phase4 or args.reopen_phase5 or args.reopen_phase6:
        parser.error("--reuse-from, --validate-only, --recover-connection-refused, --reopen-backfill, and --reopen-phase2 through --reopen-phase6 require --all")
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
