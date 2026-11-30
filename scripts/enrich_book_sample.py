"""Sample an Excel catalog and save locally verified book metadata."""

import argparse
import csv
import json
import random
import re
import sys
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
from pathlib import Path
from urllib.parse import urlencode, urljoin, urlsplit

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


def read_sample(path, size, seed):
    workbook = load_workbook(path, read_only=True)
    try:
        rows = iter(workbook.active.values)
        headers = next(rows)
        book_rows = [
            (line, dict(zip(headers, row)))
            for line, row in enumerate(rows, start=2)
            if row[headers.index("题名")]
        ]
    finally:
        workbook.close()
    books = []
    for line, row in random.Random(seed).sample(book_rows, size):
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
            }
        )
    return len(book_rows), books


def publisher_domains(book):
    return next(
        (domains for name, domains in PUBLISHERS.items() if name in book["publisher"]), set()
    )


def allowed(url, domains):
    target = urlsplit(url)
    return target.scheme in {"https", "http"} and any(
        target.hostname == domain or (target.hostname or "").endswith("." + domain)
        for domain in domains
    )


def page(client, url, **kwargs):
    response = client.get(url, **kwargs)
    response.raise_for_status()
    return BeautifulSoup(response.content, "html.parser"), str(response.url)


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


def aijiaocai_candidates(client, book):
    soup, base = page(client, query(f"{AI}/textbook/list", keyword=book["isbn"]))
    return links(soup, base, r"/textbook/details\?textbook_id=\d+")


def publisher_candidates(client, book):
    publisher = book["publisher"]
    isbn = book["isbn"]
    if "清华大学出版社" in publisher:
        search = "https://www.tup.com.cn/booksCenter/booklist"
        soup, base = page(client, search)
        token = soup.select_one("input[name='__RequestVerificationToken']")
        if not token:
            raise httpx.RequestError("Tsinghua search form did not return a token")
        response = client.post(
            base,
            params={"handler": "SearchData"},
            data={"keyword": isbn, "pageIndex": 0, "pageSize": 10},
            headers={"RequestVerificationToken": token["value"], "Referer": base},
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
    return []


def text_key(value):
    return re.sub(r"[^\w\u4e00-\u9fff]", "", value.casefold()).strip()


def title_agrees(soup, title, isbn):
    main_title = text_key(re.split(r"[：:＝=]", title)[0])
    if not main_title:
        return False
    front = soup.get_text(" ", strip=True)
    normalized = re.sub(r"[‐‑–—]", "-", front)
    # Related-book blocks can carry ISBNs as well. Require a labeled ISBN near this title.
    matches = re.finditer(
        r"(?:I\s*S\s*B\s*N(?:\s*[-－]?\s*1[03])?|书\s*号)\s*[:：]?\s*((?:\d[\s-]*){12}\d)",
        normalized,
        re.I,
    )
    return any(
        re.sub(r"\D", "", match[1]) == isbn
        and (
            main_title in text_key(normalized[max(0, match.start()-900):match.end()+220])
            or (soup.title is not None and main_title in text_key(soup.title.get_text()))
        )
        for match in matches
    )


def cover_candidate(soup, base, isbn):
    domain = urlsplit(base).hostname or ""
    image = soup.select_one(f"img[src*='{isbn}'], img[data-src*='{isbn}']")
    if image is None and domain.endswith("aijiaocai.com"):
        image = soup.select_one("li.item-cur img")
    if image is None and domain.endswith(("tup.com.cn", "tup.tsinghua.edu.cn")):
        image = soup.select_one("img[src*='/upload/bigbookimg/'], img[data-src*='/upload/smallbookimg/']")
    if image is None and domain.endswith("cmpedu.com"):
        image = soup.select_one("img[src*='s.cmpedu.com/images/upload']")
    if image is None and domain.endswith("ryjiaoyu.com"):
        image = soup.select_one("img[src*='!smallcover']")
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
    for line in element.get_text("\n", strip=True).splitlines():
        line = line.strip()
        if line and line != "目录":
            lines.append(line)
    text = "\n".join(lines)
    return text if len(text) >= 35 and re.search(r"第\s*[\d一二三四五六七八九十]+\s*[章节篇部]|\b\d+\.\d+|第[一二三四五六七八九十]+部分|Chapter\s+\d", text, re.I) else None


def contents(client, soup, base):
    node = soup.select_one(".tpml, #CHAPTERLIST, .catalogue-main .bookmenu")
    if node is not None:
        return toc_text(node), base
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
    for heading in soup.find_all(string=re.compile(r"^\s*(?:目\s*录|图书目录|章节目录)\s*$")):
        node = heading.parent
        for candidate in (node.find_next_sibling(), node.parent.find_next_sibling(), node.parent):
            result = toc_text(candidate)
            if result:
                return result, base
    return None, None


def save_cover(client, url, detail_url, output, source, book):
    if re.search(r"default|placeholder|no[_-]?cover|/00000\.", urlsplit(url).path, re.I):
        return None
    response = client.get(url, headers={"Referer": detail_url})
    response.raise_for_status()
    with Image.open(BytesIO(response.content)) as image:
        if min(image.size) < 50:
            return None
        extension = {"JPEG": "jpg", "PNG": "png", "WEBP": "webp", "GIF": "gif"}.get(image.format)
        image.verify()
    if not extension:
        return None
    relative = Path("covers", source, f"{book['isbn']}-{book['row']}.{extension}")
    destination = output / relative
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_bytes(response.content)
    return relative.as_posix()


def collect(client, book, source, output, extra_urls, known_detail=None):
    domains = {"aijiaocai.com"} if source == "aijiaocai" else publisher_domains(book)
    result = {"status": "not_found", "detail_url": None, "cover": None, "toc": None, "errors": []}
    if not book["isbn"]:
        result["status"] = "no_isbn"
        return result
    manifest = extra_urls.get(book["isbn"], {})
    candidates = [known_detail, *manifest.get(source, [])] if known_detail else manifest.get(source, [])
    if not domains:
        result["status"] = "no_official_url" if source in manifest else "source_unconfigured"
        return result
    if not known_detail:
        try:
            discover = aijiaocai_candidates if source == "aijiaocai" else publisher_candidates
            candidates = list(dict.fromkeys([*candidates, *discover(client, book)]))
        except httpx.HTTPError as error:
            result["errors"].append(str(error))
    for url in [url for url in candidates if allowed(url, domains)][:4]:
        try:
            soup, final = page(client, url)
            if not allowed(final, domains) or not title_agrees(soup, book["title"], book["isbn"]):
                continue
        except httpx.HTTPError as error:
            result["errors"].append(str(error))
            continue
        result["detail_url"] = final
        result["status"] = "matched"
        try:
            image = cover_candidate(soup, final, book["isbn"])
            if image and (path := save_cover(client, image, final, output, source, book)):
                result["cover"] = {"url": image, "path": path}
        except (httpx.HTTPError, OSError, SyntaxError) as error:
            result["errors"].append(f"cover: {error}")
        try:
            text, toc_url = contents(client, soup, final)
            if text:
                result["toc"] = {"url": toc_url, "text": text}
        except httpx.HTTPError as error:
            result["errors"].append(f"toc: {error}")
        break
    if result["status"] != "matched":
        if result["errors"]:
            result["status"] = "request_error"
        elif candidates:
            result["status"] = "unverified_candidates"
        elif source == "publisher" and not any(name in book["publisher"] for name in NATIVE_PUBLISHERS):
            result["status"] = "no_official_url" if source in manifest else "search_unavailable"
    return result


def summarize(rows):
    def counts(items):
        total = len(items)
        metrics = {
            "cover": sum(cover for cover, _, _ in items),
            "toc": sum(toc for _, toc, _ in items),
            "both": sum(cover and toc for cover, toc, _ in items),
        }
        return {
            "counts": metrics,
            "rates_percent": {key: round(100 * value / total, 2) for key, value in metrics.items()},
            "statuses": dict(Counter(status for _, _, status in items)),
        }

    sources = {}
    for source in ("aijiaocai", "publisher"):
        sources[source] = counts(
            [(bool(row[source]["cover"]), bool(row[source]["toc"]), row[source]["status"]) for row in rows]
        )
    sources["combined"] = counts(
        [
            (
                bool(row["aijiaocai"]["cover"] or row["publisher"]["cover"]),
                bool(row["aijiaocai"]["toc"] or row["publisher"]["toc"]),
                "total",
            )
            for row in rows
        ]
    )
    return sources


def emit(output, rows, workbook, population, seed):
    (output / "metadata.jsonl").write_text(
        "".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows), encoding="utf-8"
    )
    fields = ["row", "catalog_id", "title", "publisher_name", "isbn"]
    with (output / "results.csv").open("w", newline="", encoding="utf-8-sig") as file:
        writer = csv.writer(file)
        writer.writerow(fields + [
            f"{source}_{key}"
            for source in ("aijiaocai", "publisher")
            for key in ("status", "detail_url", "cover_url", "cover_path", "toc_url")
        ])
        for row in rows:
            values = [row.get(field) for field in fields]
            for source in ("aijiaocai", "publisher"):
                result = row[source]
                cover = result["cover"] or {}
                values.extend([
                    result["status"], result["detail_url"], cover.get("url"), cover.get("path"),
                    (result["toc"] or {}).get("url"),
                ])
            writer.writerow(values)
    summary = {
        "workbook": str(workbook.resolve()),
        "population": population,
        "sample": len(rows),
        "seed": seed,
        "sources": summarize(rows),
    }
    (output / "summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    print(json.dumps(summary, ensure_ascii=False), flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("workbook", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--size", type=int, default=100)
    parser.add_argument("--seed", type=int, default=20261130)
    parser.add_argument("--urls", type=Path, help="Optional ISBN-keyed JSON of official detail URLs")
    parser.add_argument("--sample-only", action="store_true")
    parser.add_argument("--resume", action="store_true", help="Keep completed source lookups and try new candidate URLs")
    parser.add_argument("--retry-publisher", action="store_true", help="Retry incomplete publisher results with --resume")
    parser.add_argument("--retry-aijiaocai", action="store_true", help="Revisit incomplete matched textbook pages")
    args = parser.parse_args()
    population, books = read_sample(args.workbook, args.size, args.seed)
    args.output.mkdir(parents=True, exist_ok=True)
    (args.output / "sample.json").write_text(
        json.dumps(books, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    if args.sample_only:
        return
    extra_urls = json.loads(args.urls.read_text(encoding="utf-8-sig")) if args.urls else {}
    existing = {}
    if args.resume and (args.output / "metadata.jsonl").exists():
        for line in (args.output / "metadata.jsonl").read_text(encoding="utf-8").splitlines():
            entry = json.loads(line)
            existing[(entry["row"], entry["isbn"])] = entry

    def run_source(source):
        records = []
        with httpx.Client(timeout=9, follow_redirects=True, headers={"User-Agent": "BookPath-metadata-pilot/1.0"}) as client:
            for index, book in enumerate(books, start=1):
                previous = existing.get((book["row"], book["isbn"]), {}).get(source)
                has_lookup = (
                    source in extra_urls.get(book["isbn"], {})
                    or (source == "publisher" and args.retry_publisher)
                    or (source == "aijiaocai" and args.retry_aijiaocai and previous and previous["detail_url"])
                )
                if previous and (not has_lookup or (previous["cover"] and previous["toc"])):
                    records.append(previous)
                    continue
                known_detail = (previous or {}).get("detail_url")
                result = collect(client, book, source, args.output, extra_urls, known_detail=known_detail)
                if previous and previous["detail_url"]:
                    result = {
                        **result,
                        "status": "matched",
                        "detail_url": result["detail_url"] or previous["detail_url"],
                        "cover": result["cover"] or previous["cover"],
                        "toc": result["toc"] or previous["toc"],
                    }
                records.append(result)
                if index % 10 == 0:
                    print(f"{source}: {index}/{len(books)}", flush=True)
                time.sleep(0.45)
        return records

    with ThreadPoolExecutor(max_workers=2) as pool:
        ai = pool.submit(run_source, "aijiaocai")
        publisher = pool.submit(run_source, "publisher")
        rows = [
            {**book, "publisher_name": book["publisher"], "aijiaocai": first, "publisher": second}
            for book, first, second in zip(books, ai.result(), publisher.result(), strict=True)
        ]
    emit(args.output, rows, args.workbook, population, args.seed)


if __name__ == "__main__":
    main()
