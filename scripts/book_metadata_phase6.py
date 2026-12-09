"""Lossless Phase 6 TOC repair and conservative official-source upgrades."""

import copy
import re
import unicodedata
from collections import Counter

TAG = "phase6_reopen_v1"
OFFICIAL = (
    "清华大学出版社", "电子工业出版社", "人民邮电出版社", "化学工业出版社",
    "北京大学出版社", "中国人民大学出版社", "西安电子科技大学出版社",
    "北京邮电大学出版社", "北京理工大学出版社", "北京航空航天大学出版社",
    "机械工业出版社", "科学出版社", "中国铁道出版社",
)
NEW_PUBLISHERS = ("电子科技大学出版社", "西安交通大学出版社", "天津大学出版社", "中国水利水电出版社")
POLLUTION = re.compile(
    r"加入[购購]物[车車]|立即[购購][买買]|[会會][员員]登[录入]|网[站頁]地图|網站地圖|"
    r"Copyright\s*©|ICP[备備]\s*\d+|您(?:当前|當前)的位置|"
    r"内容简介|编辑推荐|作者简介|本书配套资源|音视频资源|在线试读|精彩书摘", re.I
)
TRUNCATED = re.compile(r"[-–—/:：]\s*$|(?:^|\n)\s*\d+(?:[.．]\d+)+\s*$")
EXPLICIT_OMISSION = re.compile(r"(?m)^\s*(?:\.{3,}|…+)\s*$")
INLINE_MARKUP = re.compile(r"</?(?:i|b|em|strong|sup|sub)\b[^>]*>", re.I)
# Insert only. A decimal marker must begin at a token boundary, never inside a
# number, a dotted IPv4 address, a version, or a filename.
BOUNDARY = re.compile(
    r"第\s*[一二三四五六七八九十百零〇\d]+\s*(?:篇|部|章|节|讲|课)|"
    r"(?:项目|任务|实训|实验|案例)\s*[一二三四五六七八九十百零〇\d]+|"
    r"(?<![\w.．])\d{1,3}[.．]\d{1,3}(?:[.．]\d{1,3})?(?![\d.．])(?=[\s\u4e00-\u9fff])|"
    r"附录\s*[A-Z\d]|参考文献"
)


def nonempty_lines(text):
    return [line for line in text.splitlines() if line.strip()]


def lossless_linebreaks(text):
    if len(nonempty_lines(text)) != 1:
        return text
    positions = [m.start() for m in BOUNDARY.finditer(text) if m.start() > 0]
    if not positions:
        return text
    for position in reversed(positions):
        text = text[:position] + "\n" + text[position:]
    return text


def classify_level(text, fallback):
    lines = [unicodedata.normalize("NFKC", x).strip() for x in nonempty_lines(text)]
    if re.search(r"(?m)^\s*[A-Z]?\d+[.．]\d+|^\s*\d{2}-\d{2}\b|^\s*EX\d+_\d+", "\n".join(lines), re.I):
        return "detailed"
    units = sum(bool(re.match(
        r"(?:实训|实例|实验|案例|NO\.)\s*[零一二三四五六七八九十百\d]+|"
        r"[A-Z]\d+课|\d{2,3}\s*\D|第\s*\d+(?:[～~—-]\d+)?小时|"
        r"第[一二三四五六七八九十\d]+计|\d+\s+[A-Za-z]", line, re.I)) for line in lines)
    if fallback != "unknown":
        return fallback
    if units >= 2:
        # Unnumbered subordinate entries with page references establish detail.
        pages = sum(bool(re.search(r"(?:\s|/)\d{1,4}\s*$", line)) for line in lines)
        return "detailed" if len(lines) >= units * 2 and pages >= 4 else "chapter_only"
    if len(lines) >= 10 and max(map(len, lines)) < 100 and not any("。" in line for line in lines):
        # Dedicated published TOCs with unnumbered headings (not prose).
        return "detailed"
    return fallback


def degraded(row):
    toc = row.get("toc")
    return bool(toc and (
        toc.get("completeness") == "excerpt"
        or "toc:suspected_truncation" in row.get("review_reasons", [])
        or toc.get("level") == "chapter_only"
        or len(nonempty_lines(toc["text"])) == 1
    ))


def eligible(row, adapters):
    return bool(row.get("toc") and row["toc"].get("source") != "publisher"
                and any(adapters.publisher_key(row).startswith(p) for p in OFFICIAL) and degraded(row))


def upgrade_reason(old, new, result):
    if not new or result.get("status") != "matched" or result.get("match", {}).get("basis") != "primary_isbn_exact":
        return None
    text = new["text"]
    if (new.get("completeness") == "excerpt" or TRUNCATED.search(text) or EXPLICIT_OMISSION.search(text)
            or POLLUTION.search(text) or any("。" in line and len(line) > 100 for line in text.splitlines())):
        return None
    old_len, new_len = len(old["text"]), len(text)
    if (old.get("completeness") == "excerpt" or TRUNCATED.search(old["text"])) and new_len > old_len:
        return "longer_untruncated_official_toc"
    if (old.get("level") == "chapter_only" and new.get("level") == "detailed"
            and (new_len >= old_len * 1.2 or new_len >= old_len + 300)):
        return "chapter_to_detailed_official_toc"
    if len(nonempty_lines(old["text"])) == 1 and len(nonempty_lines(text)) >= 3 and new_len >= old_len * .95:
        return "single_line_to_structured_official_toc"
    return None


def repair_source(result, adapters):
    result = copy.deepcopy(result)
    toc = result.get("toc")
    if not toc:
        return result, False
    current = toc["text"]
    old = toc.get("raw_text", current) if toc.get("format_repair") == "phase6_lossless_linebreaks_v1" else current
    normalized = re.sub(r"<br\s*/?>", "\n", old, flags=re.I).replace("__eol__", "\n")
    markup_repair = toc.get("method") == "published_directory_tree" and bool(INLINE_MARKUP.search(normalized))
    if markup_repair:
        normalized = INLINE_MARKUP.sub("", normalized)
    fixed = lossless_linebreaks(normalized)
    if fixed != current:
        toc.setdefault("raw_text", old)
        if toc["raw_text"] != normalized:
            toc.setdefault("previous_text", normalized)
        toc["text"] = fixed
        toc["format_repair"] = "phase6_published_markup_plaintext_v1" if markup_repair else "phase6_lossless_linebreaks_v1"
    toc["level"] = "detailed" if toc.get("published_tree_has_children") else adapters.toc_record(toc["text"], toc.get("url"))["level"]
    return result, fixed != current


def candidates(client, book, m):
    pub = m.publisher_key(book)
    stem = re.split(r"[：:＝=]", book["title"])[0].strip()
    if pub.startswith("中国水利水电出版社"):
        raw = (book.get("isbn_raw") or "").strip()
        terms = [raw, book["isbn"]] if raw and m.normalize_isbn(raw)[1] == book["isbn"] else [book["isbn"]]
        for term in dict.fromkeys(terms):
            payload = client.get("https://www.shuizhishi.cn/knowledge/advancedSearch/list",
                                 params={"selectTypeStr": "all", "tabType": "advancedSearch", "sortType": "rate", "sortValue": "desc",
                                         "startTime": "", "endTime": "", "fieldItems": f"ISBN@{term}@and", "pi": 0, "ps": 15},
                                 headers={"X-Requested-With": "XMLHttpRequest", "Referer": "https://www.shuizhishi.cn/knowledge/v/advancedSearch/20.html"}).json()
            found = [f"https://www.shuizhishi.cn/knowledge/v/bookInfo/20/{int(item['source']['ID'])}.html"
                     for item in payload.get("hits", []) if item.get("type") == "Book"
                     and m.normalize_isbn((item.get("source") or {}).get("ISBN"))[1] == book["isbn"]]
            if found:
                return found
        return []
    if pub.startswith("电子科技大学出版社"):
        found = []
        for term in dict.fromkeys([book["isbn"], stem]):
            payload = client.get("https://www.uestcp.com.cn/api/v1/portal/website/book/list",
                                 params={"keyword": term, "nameAuthor": "", "pageSize": 20, "pageNum": 1}).json()
            for item in payload.get("list", []):
                if m.normalize_isbn(item.get("isbn"))[1] == book["isbn"]:
                    found.append(f"https://www.uestcp.com.cn/api/v1/portal/website/book/{item['bookId']}")
            if found:
                break
        return list(dict.fromkeys(found))
    if pub.startswith("西安交通大学出版社"):
        payload = client.post("https://www.xjtupress.com/manage/index/index/search", json={"keyword": stem}).json()
        if str(payload.get("code")) != "10000":
            return []
        return [m.query("https://www.xjtupress.com/manage/book/info", bookId=item["id"])
                for item in payload.get("data", []) if item.get("type") == 1 and item.get("id")]
    if pub.startswith("天津大学出版社"):
        response = client.post("https://www.tjupress.com.cn/booksearch", data={"title": stem})
        soup = m.BeautifulSoup(response.content, "lxml")
        return m.links(soup, str(response.url), r"/book/detail/")
    return []


def directory_html(nodes, m):
    return "".join("<p>" + m.html.escape(INLINE_MARKUP.sub("", node.get("name") or "")) + "</p>"
                   + directory_html(node.get("children") or [], m) for node in nodes)


def directory_names(nodes):
    return "\n".join(part for node in nodes for part in [node.get("name") or "", directory_names(node.get("children") or [])] if part)


def source_page(client, url, m):
    host = m.urlsplit(url).hostname or ""
    response = client.get(url)
    directory_tree = None
    if host.endswith("shuizhishi.cn"):
        original = m.BeautifulSoup(response.content, "lxml")
        heading, number = original.select_one(".bk-tit"), original.select_one(".isbn")
        if not heading or not number:
            raise ValueError("No primary Water Knowledge book identity")
        title = heading.get_text(" ", strip=True)
        isbn = re.sub(r"^\s*ISBN\s*[:：]\s*", "", number.get_text(" ", strip=True), flags=re.I)
        cover = original.select_one(".book-cover img")
        image = m.urljoin(url, cover.get("src") or "") if cover else ""
        match = re.search(r"var\s+dirTreeData\s*=\s*(\[[\s\S]*?\]);", response.text)
        directory_tree = m.json.loads(match[1]) if match else []
        catalog = directory_html(directory_tree, m)
    elif host.endswith("uestcp.com.cn"):
        data = response.json()
        title, isbn = data.get("name") or "", data.get("isbn") or ""
        edition = data.get("edition")
        if isinstance(edition, int) and edition > 0 and "版" not in title:
            title += f"（第{edition}版）"
        image = (data.get("coverUrl") or "").split(",")[0]
        catalog = data.get("catalogue") or ""
    elif host.endswith("xjtupress.com"):
        payload = response.json()
        data = payload.get("data") or {}
        if not isinstance(data, dict):
            raise ValueError("Official book detail is not an object")
        title, isbn = data.get("bookTitle") or "", data.get("isbn") or ""
        edition = data.get("bookCopyright") or ""
        if edition and "版" not in title:
            title += f"（{edition}）"
        image = data.get("bookImg") or ""
        # bookDesc/bookIntroduce are description fields, not dedicated TOCs.
        catalog = ""
    else:
        soup = m.BeautifulSoup(response.content, "lxml")
        title_node = soup.select_one(".details-header h4")
        if not title_node:
            raise ValueError("No primary Tianjin University Press book heading")
        title = title_node.get_text(" ", strip=True)
        attrs = " ".join(el.get_text(" ", strip=True) for el in soup.select(".tushu_shuxing"))
        match = re.search(r"ISBN\s*[:：]\s*([\d\-－\s]{13,30})", attrs, re.I)
        isbn = match[1].strip() if match else ""
        edition_match = re.search(r"版次[：:]\s*(\d+)版", attrs)
        if edition_match and "版" not in title:
            title += f"（第{edition_match[1]}版）"
        cover = soup.select_one("a.lightbox-image img[src*='/attachments/']")
        image = m.urljoin(url, cover["src"]) if cover else ""
        catalog = ""
        for heading in soup.select("h3.tushu_neirong_title"):
            if re.sub(r"\s+", "", heading.get_text()) in {"目录", "图书目录"}:
                node = heading.find_next_sibling()
                catalog = str(node) if node else ""
    if catalog and not re.search(r"<(?:p|br|div|li|ul|ol|span)\b", catalog, re.I):
        catalog = m.html.escape(catalog).replace("\n", "<br/>")
    published_text = m.BeautifulSoup(catalog, "lxml").get_text("\n", strip=True)
    omitted = bool(EXPLICIT_OMISSION.search(published_text))
    if omitted:
        catalog = ""
    soup = m.BeautifulSoup(m._api_markup(title, isbn, image, catalog), "lxml")
    soup["metadata_api"] = url
    if directory_tree is not None:
        soup["published_directory_tree"] = "1"
        soup["directory_tree_detailed"] = str(any(node.get("children") for node in directory_tree))
        soup["front_matter_headings"] = m.json.dumps([node["name"] for node in directory_tree
                                                    if node.get("name") in {"作者简介", "内容简介"}])
        soup["directory_raw_text"] = directory_names(directory_tree)
    if omitted:
        soup["toc_excerpt_rejected"] = "official_catalog_contains_explicit_omission"
    return soup, str(response.url)


def audit_text(toc):
    """A published TOC heading is not the introduction prose itself."""
    text = toc["text"]
    if toc.get("method") == "published_directory_tree":
        for heading in toc.get("front_matter_headings", []):
            if heading in {"作者简介", "内容简介"}:
                text = re.sub(r"(?m)^" + re.escape(heading) + r"\s*\n", "", text, count=1)
    return text


def number_key(value):
    if value.isdigit():
        return int(value)
    digits = {c: n for n, c in enumerate("零一二三四五六七八九")}
    if "十" in value:
        left, right = value.split("十", 1)
        return digits.get(left, 1) * 10 + digits.get(right, 0)
    return digits.get(value, value)


def metrics(rows):
    counts = Counter(total=len(rows), cover=0, toc=0, both=0, excerpt=0,
                     suspected_truncation=0, chapter_only=0, single_line=0, unknown=0)
    remaining = {k: [] for k in ("excerpt", "suspected_truncation", "chapter_only", "single_line", "unknown")}
    for row in rows:
        counts["cover"] += bool(row.get("cover"))
        counts["toc"] += bool(row.get("toc"))
        counts["both"] += bool(row.get("cover") and row.get("toc"))
        toc = row.get("toc")
        if not toc:
            continue
        flags = {"excerpt": toc.get("completeness") == "excerpt",
                 "suspected_truncation": bool(TRUNCATED.search(toc["text"])),
                 "chapter_only": toc.get("level") == "chapter_only",
                 "single_line": len(nonempty_lines(toc["text"])) == 1,
                 "unknown": toc.get("level") == "unknown"}
        for flag, active in flags.items():
            if active:
                counts[flag] += 1
                remaining[flag].append({k: row.get(k) for k in ("row", "isbn", "title", "publisher_name")})
    return {"counts": dict(counts), "remaining": remaining}
