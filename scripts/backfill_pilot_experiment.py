"""Standalone zero-budget backfill pilot experiment (read-only against full outputs)."""

import argparse
import csv
import hashlib
import json
import random
import re
import sys
import time
from collections import defaultdict
from io import BytesIO
from pathlib import Path
from urllib.parse import urlencode, urljoin, urlsplit

import httpx
from bs4 import BeautifulSoup
from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
FULL_METADATA = ROOT / "outputs/book-metadata-full-6621-20261130/metadata.jsonl"
FULL_CACHE = ROOT / "outputs/book-metadata-full-6621-20261130/cache"
PILOT_DIR = ROOT / "outputs/book-metadata-backfill-pilot-20261201"
SEED = 20261201
UA = "BookPath-metadata-pilot/2.0"

sys.path.insert(0, str(ROOT / "scripts"))
import enrich_book_sample as adapters  # noqa: E402

B5_KEYWORDS = [
    ("水利水电", "中国水利水电出版社"),
    ("化学工业", "化学工业出版社"),
    ("北京理工", "北京理工大学出版社"),
    ("西安电子", "西安电子科技大学出版社"),
    ("中国电力", "中国电力出版社"),
    ("中国铁道", "中国铁道出版社"),
    ("北京大学", "北京大学出版社"),
    ("北京航空", "北京航空航天大学出版社"),
    ("华中科技", "华中科技大学出版社"),
    ("东南大学", "东南大学出版社"),
    ("北京邮电", "北京邮电大学出版社"),
]


def clean_pub(name):
    return (name or "").rstrip(",，").strip()


def classify_bucket(row):
    pub = clean_pub(row.get("publisher_name"))
    has_cov = bool(row.get("cover"))
    has_toc = bool(row.get("toc"))
    if (
        has_toc
        and not has_cov
        and any(
            row[s].get("cover_status") == "access_restricted"
            for s in adapters.SOURCES
        )
    ):
        return "B1_人邮异步_已有目录仅CDN403缺封面"
    if "电子工业" in pub or "Electronics Industry" in pub:
        return "B2_电子工业出版社_POST未适配"
    if "机械工业" in pub or "China Machine Press" in pub:
        return "B3_机械工业出版社_教育网未命中"
    if "人民邮电" in pub:
        return "B4_人民邮电_其他缺项"
    for kw, _ in B5_KEYWORDS:
        if kw in pub:
            return "B5_次头部11家大社_无官网适配"
    head_title = (row.get("title") or "").split("=")[0].strip()
    if re.match(r"^[A-Za-z0-9\s:,\-\'\"\(\)\+\#\.\/]+$", head_title):
        return "B6_外文或影印计算机书"
    return "B7_其他165家中小高校社长尾"


def build_sample(seed=SEED):
    rng = random.Random(seed)
    rows = [json.loads(line) for line in FULL_METADATA.open(encoding="utf-8")]
    missing = [r for r in rows if r.get("missing_fields")]
    by_bucket = defaultdict(list)
    for r in missing:
        by_bucket[classify_bucket(r)].append(r)

    chosen = []
    # B1: 6 books covering publisher and epubit sources
    b1 = by_bucket["B1_人邮异步_已有目录仅CDN403缺封面"]
    b1_pub = [r for r in b1 if r["publisher"].get("cover_status") == "access_restricted"]
    b1_epu = [r for r in b1 if r["epubit"].get("cover_status") == "access_restricted" and r["publisher"].get("cover_status") != "access_restricted"]
    sel_b1 = rng.sample(b1_pub, min(3, len(b1_pub))) + rng.sample(b1_epu, min(3, len(b1_epu)))
    if len(sel_b1) < 6:
        rest = [r for r in b1 if r not in sel_b1]
        sel_b1.extend(rng.sample(rest, 6 - len(sel_b1)))
    chosen.extend(("B1_人邮异步_已有目录仅CDN403缺封面", r) for r in sel_b1)

    # B2: 10 books (3 toc_only, 7 both_missing)
    b2 = by_bucket["B2_电子工业出版社_POST未适配"]
    b2_toc = [r for r in b2 if r.get("toc") and not r.get("cover")]
    b2_both = [r for r in b2 if not r.get("toc") and not r.get("cover")]
    sel_b2 = rng.sample(b2_toc, 3) + rng.sample(b2_both, 7)
    chosen.extend(("B2_电子工业出版社_POST未适配", r) for r in sel_b2)

    # B3: 8 books (prefer non-textbook & sanmin suspended)
    b3 = by_bucket["B3_机械工业出版社_教育网未命中"]
    b3_nontb = [
        r for r in b3
        if not re.search(r"教材|教程|实训|实验|习题|上机", r["title"])
        and r["sanmin"]["status"] == "source_suspended"
    ]
    b3_other = [r for r in b3 if r not in b3_nontb]
    sel_b3 = rng.sample(b3_nontb, min(5, len(b3_nontb))) + rng.sample(b3_other, 8 - min(5, len(b3_nontb)))
    chosen.extend(("B3_机械工业出版社_教育网未命中", r) for r in sel_b3)

    # B4: 4 books (at least 2 epubit:version_unverified + 2 both_missing)
    b4 = by_bucket["B4_人民邮电_其他缺项"]
    b4_unv = [r for r in b4 if r["epubit"]["status"] == "version_unverified"]
    b4_both = [r for r in b4 if not r.get("cover") and not r.get("toc") and r not in b4_unv]
    sel_b4 = rng.sample(b4_unv, 2) + rng.sample(b4_both, 2)
    chosen.extend(("B4_人民邮电_其他缺项", r) for r in sel_b4)

    # B5: 11 books (1 per publisher)
    b5 = by_bucket["B5_次头部11家大社_无官网适配"]
    for kw, _ in B5_KEYWORDS:
        pool = [r for r in b5 if kw in clean_pub(r.get("publisher_name"))]
        chosen.append(("B5_次头部11家大社_无官网适配", rng.choice(pool)))

    # B6: 3 books
    b6 = by_bucket["B6_外文或影印计算机书"]
    chosen.extend(("B6_外文或影印计算机书", r) for r in rng.sample(b6, 3))

    # B7: 8 books from 8 distinct publishers
    b7 = by_bucket["B7_其他165家中小高校社长尾"]
    b7_shuffled = list(b7)
    rng.shuffle(b7_shuffled)
    seen_pubs = set()
    sel_b7 = []
    for r in b7_shuffled:
        p = clean_pub(r.get("publisher_name"))
        if p not in seen_pubs:
            seen_pubs.add(p)
            sel_b7.append(r)
        if len(sel_b7) == 8:
            break
    chosen.extend(("B7_其他165家中小高校社长尾", r) for r in sel_b7)

    assert len(chosen) == 50, f"Expected 50, got {len(chosen)}"
    assert len({r["row"] for _, r in chosen}) == 50, "Duplicate rows selected"

    records = []
    for bucket, r in chosen:
        src_summary = {
            s: {
                "status": r[s]["status"],
                "detail_url": r[s].get("detail_url"),
                "cover_status": r[s].get("cover_status"),
                "toc_status": r[s].get("toc_status"),
                "errors": r[s].get("errors", []),
                "rejected_candidates": r[s].get("rejected_candidates", []),
            }
            for s in adapters.SOURCES
        }
        records.append({
            "bucket": bucket,
            "row": r["row"],
            "record_id": r["record_id"],
            "catalog_id": r["catalog_id"],
            "isbn": r["isbn"],
            "isbn10": r.get("isbn10"),
            "title": r["title"],
            "publisher_name": clean_pub(r.get("publisher_name")),
            "author": r.get("author"),
            "year": r.get("year"),
            "volume": r.get("volume"),
            "has_cover": bool(r.get("cover")),
            "has_toc": bool(r.get("toc")),
            "missing_fields": r["missing_fields"],
            "sources": src_summary,
        })

    PILOT_DIR.mkdir(parents=True, exist_ok=True)
    (PILOT_DIR / "pilot-sample-50.json").write_text(
        json.dumps(records, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    with (PILOT_DIR / "pilot-sample-50.csv").open("w", newline="", encoding="utf-8-sig") as f:
        writer = csv.writer(f)
        writer.writerow([
            "bucket", "row", "record_id", "isbn", "title", "publisher_name",
            "year", "has_cover", "has_toc", "missing_fields",
            "publisher_status", "epubit_status", "aijiaocai_status", "sanmin_status",
        ])
        for rec in records:
            writer.writerow([
                rec["bucket"], rec["row"], rec["record_id"], rec["isbn"], rec["title"],
                rec["publisher_name"], rec["year"], rec["has_cover"], rec["has_toc"],
                ",".join(rec["missing_fields"]),
                rec["sources"]["publisher"]["status"],
                rec["sources"]["epubit"]["status"],
                rec["sources"]["aijiaocai"]["status"],
                rec["sources"]["sanmin"]["status"],
            ])
    print(f"Saved {len(records)} pilot records to {PILOT_DIR}")
    for b in sorted({r["bucket"] for r in records}):
        sub = [r for r in records if r["bucket"] == b]
        print(f"  {b}: {len(sub)} (miss_cov={sum(not r['has_cover'] for r in sub)}, miss_toc={sum(not r['has_toc'] for r in sub)})")


class PacedSession:
    """Sequential per-host HTTP client (>=2.5s) with read-only fallback to full cache."""

    def __init__(self, interval=2.5):
        self.interval = max(2.5, interval)
        self.last_request = {}
        self.client = httpx.Client(
            timeout=httpx.Timeout(18, connect=10),
            follow_redirects=True,
            headers={"User-Agent": UA},
        )

    def close(self):
        self.client.close()

    def get(self, url, **kwargs):
        return self.request("GET", url, **kwargs)

    def post(self, url, **kwargs):
        return self.request("POST", url, **kwargs)

    def request(self, method, url, **kwargs):
        host = urlsplit(url).netloc
        for attempt in range(2):
            wait = max(0.0, self.last_request.get(host, 0.0) + self.interval - time.monotonic())
            if wait > 0:
                time.sleep(wait)
            self.last_request[host] = time.monotonic()
            try:
                return self.client.request(method, url, **kwargs)
            except httpx.TransportError:
                if attempt == 0:
                    time.sleep(3)
                    continue
                raise


def validate_image_bytes(content):
    try:
        with Image.open(BytesIO(content)) as img:
            w, h = img.size
            fmt = img.format
            img.verify()
        if min(w, h) < 50 or h < w:
            return None, f"bad_dimensions_{w}x{h}"
        ext = {"JPEG": "jpg", "PNG": "png", "WEBP": "webp", "GIF": "gif"}.get(fmt)
        if not ext:
            return None, f"unsupported_format_{fmt}"
        return {"width": w, "height": h, "ext": ext, "bytes": len(content)}, None
    except Exception as exc:
        return None, f"image_decode_error:{exc}"


def inspect_cached_response(method, url, **kwargs):
    key = hashlib.sha256(json.dumps([method, url, kwargs], sort_keys=True).encode()).hexdigest()
    meta_p = FULL_CACHE / f"{key}.json"
    body_p = FULL_CACHE / f"{key}.bin"
    if meta_p.exists() and body_p.exists():
        return json.loads(meta_p.read_text(encoding="utf-8")), body_p.read_bytes()
    return None, None


def run_probes():
    sample = json.loads((PILOT_DIR / "pilot-sample-50.json").read_text(encoding="utf-8"))
    by_b = defaultdict(list)
    for r in sample:
        by_b[r["bucket"]].append(r)

    session = PacedSession(2.5)
    probes = {}
    try:
        # 1. Probe A: B1 direct image CDN check (without hitting /robots.txt)
        b1_results = []
        for rec in by_b["B1_人邮异步_已有目录仅CDN403缺封面"][:4]:
            detail_url = rec["sources"]["publisher"].get("detail_url") or rec["sources"]["epubit"].get("detail_url")
            src = "publisher" if rec["sources"]["publisher"].get("cover_status") == "access_restricted" else "epubit"
            img_url = None
            err = None
            try:
                if src == "publisher":
                    r = session.get(detail_url)
                    if r.status_code == 200:
                        soup = BeautifulSoup(r.content, "lxml")
                        img_url = adapters.cover_candidate(soup, str(r.url), rec["isbn"])
                    else:
                        err = f"detail_http_{r.status_code}"
                else:
                    code = urlsplit(detail_url).query.removeprefix("id=")
                    api = f"https://www.epubit.com/pubcloud/content/front/portal/getUbookDetail?{urlencode({'code': code})}"
                    r = session.get(api, headers={"X-Requested-With": "XMLHttpRequest", "Origin-Domain": "www.epubit.com"})
                    data = (r.json().get("data") or {}) if r.status_code == 200 else {}
                    imgs = data.get("logoUrlList") or []
                    img_url = imgs[0] if imgs else data.get("fullLogoUrl") or data.get("logoUrl")
                if img_url:
                    ir = session.get(img_url, headers={"Referer": detail_url})
                    info, v_err = validate_image_bytes(ir.content) if ir.status_code == 200 else (None, f"img_http_{ir.status_code}")
                    b1_results.append({"row": rec["row"], "isbn": rec["isbn"], "src": src, "detail_url": detail_url, "img_url": img_url, "img_status": ir.status_code, "image_valid": bool(info), "info": info or v_err})
                else:
                    b1_results.append({"row": rec["row"], "isbn": rec["isbn"], "src": src, "detail_url": detail_url, "error": err or "no_img_url"})
            except Exception as exc:
                b1_results.append({"row": rec["row"], "isbn": rec["isbn"], "src": src, "error": str(exc)})
        probes["A_ryjiaoyu_epubit_cdn_direct"] = b1_results

        # 2. Probe B: Sanmin recovery check
        sanmin_res = []
        for rec in (by_b["B3_机械工业出版社_教育网未命中"][:2] + by_b["B5_次头部11家大社_无官网适配"][:1]):
            url = f"https://www.sanmin.com.tw/search/index/?{urlencode({'ct': 'ISBN', 'qu': rec['isbn']})}"
            try:
                r = session.get(url)
                soup = BeautifulSoup(r.content, "lxml")
                title_txt = soup.title.get_text(strip=True) if soup.title else ""
                links = adapters.links(BeautifulSoup("".join(str(x) for x in soup.select(".sProduct")), "lxml"), str(r.url), r"/product/index/\d+")
                item = {"row": rec["row"], "isbn": rec["isbn"], "status": r.status_code, "page_title": title_txt[:60], "candidates": links[:2]}
                if links:
                    dr = session.get(links[0])
                    dsoup = BeautifulSoup(dr.content, "lxml")
                    agrees = adapters.title_agrees(dsoup, rec["title"], rec["isbn"])
                    cov = adapters.cover_candidate(dsoup, str(dr.url), rec["isbn"])
                    toc_txt = None
                    for sec in dsoup.select(".IntroSection"):
                        h = sec.select_one("h2")
                        if h and h.get_text(strip=True) in ("目次", "目錄", "目錄大綱"):
                            toc_txt = adapters.toc_text(sec.select_one(".SectionBody"))
                    item.update({"detail_status": dr.status_code, "agrees": agrees, "has_cover_url": bool(cov), "has_toc": bool(toc_txt)})
                sanmin_res.append(item)
            except Exception as exc:
                sanmin_res.append({"row": rec["row"], "isbn": rec["isbn"], "error": f"{type(exc).__name__}: {exc}"})
        probes["B_sanmin_connectivity"] = sanmin_res

        # 3. Probe C: PHEI (电子工业出版社)
        phei_res = {"form_inspect": None, "tests": []}
        try:
            r = session.get("https://www.phei.com.cn/")
            soup = BeautifulSoup(r.content, "lxml")
            forms = []
            for f in soup.find_all("form"):
                forms.append({
                    "action": f.get("action"),
                    "method": f.get("method"),
                    "inputs": [{"name": i.get("name"), "type": i.get("type"), "value": i.get("value")} for i in f.select("input")],
                })
            phei_res["form_inspect"] = {"status": r.status_code, "forms": forms[:3]}
            # Try search page if form found
            sform = soup.find("form", action=re.compile(r"search", re.I))
            if sform:
                action = urljoin(str(r.url), sform.get("action", ""))
                method = (sform.get("method") or "get").upper()
                inp = sform.select_one("input[name][type='text'], input[name][type='search'], input[name]:not([type='hidden'])")
                hidden = {e["name"]: e.get("value", "") for e in sform.select("input[name][type='hidden']")}
                for rec in by_b["B2_电子工业出版社_POST未适配"][:3]:
                    data = {**hidden, inp["name"]: rec["isbn"]} if inp else {"keyword": rec["isbn"]}
                    sr = session.request(method, action, data=data if method == "POST" else None, params=data if method == "GET" else None)
                    ssoup = BeautifulSoup(sr.content, "lxml")
                    dlinks = adapters.links(ssoup, str(sr.url), r"(?:book|goods|detail|wssd_index|zyjs).*?(?:id|bookid)=\w+|/book/\d+")
                    t_item = {"row": rec["row"], "isbn": rec["isbn"], "search_status": sr.status_code, "search_url": str(sr.url), "title": ssoup.title.get_text(strip=True)[:60] if ssoup.title else "", "links": dlinks[:3], "html_len": len(sr.content)}
                    if dlinks:
                        dr = session.get(dlinks[0])
                        dsoup = BeautifulSoup(dr.content, "lxml")
                        t_item["detail_status"] = dr.status_code
                        t_item["agrees"] = adapters.title_agrees(dsoup, rec["title"], rec["isbn"])
                        t_item["cover_url"] = adapters.cover_candidate(dsoup, str(dr.url), rec["isbn"])
                        t_item["toc_len"] = len((adapters.contents(session, dsoup, str(dr.url))[0]) or "")
                    phei_res["tests"].append(t_item)
        except Exception as exc:
            phei_res["error"] = f"{type(exc).__name__}: {exc}"
        probes["C_phei_official"] = phei_res

        # 4. Probe D: CMP (机械工业出版社 cmpbook.com & hzbook.com)
        cmp_res = []
        for site_name, url_tpl in [
            ("cmpbook", "https://www.cmpbook.com/search?keywords={isbn}"),
            ("cmpbook_so", "http://www.cmpbook.com/stackroom/search?keywords={isbn}"),
            ("hzbook", "https://www.hzbook.com/index.php/Index/search?keyword={isbn}"),
        ]:
            rec = by_b["B3_机械工业出版社_教育网未命中"][0]
            try:
                r = session.get(url_tpl.format(isbn=rec["isbn"]))
                soup = BeautifulSoup(r.content, "lxml")
                cmp_res.append({
                    "site": site_name, "url": str(r.url), "status": r.status_code,
                    "title": soup.title.get_text(strip=True)[:60] if soup.title else "",
                    "isbn_in_body": rec["isbn"] in r.text,
                    "html_len": len(r.content),
                })
            except Exception as exc:
                cmp_res.append({"site": site_name, "error": f"{type(exc).__name__}: {exc}"})
        probes["D_cmp_official_sites"] = cmp_res

        # 5. Probe E: Cross-publisher public aggregators
        test_cn = by_b["B5_次头部11家大社_无官网适配"][0]
        test_cn2 = by_b["B2_电子工业出版社_POST未适配"][4]
        test_en = by_b["B6_外文或影印计算机书"][0]

        agg_res = {}
        # E1: Dangdang
        dd = []
        for rec in [test_cn, test_cn2]:
            try:
                r = session.get(f"https://search.dangdang.com/?{urlencode({'key': rec['isbn'], 'act': 'input'})}")
                soup = BeautifulSoup(r.content, "lxml")
                title_txt = soup.title.get_text(strip=True) if soup.title else ""
                plinks = adapters.links(soup, str(r.url), r"product\.dangdang\.com/\d+\.html")
                item = {"isbn": rec["isbn"], "status": r.status_code, "title": title_txt[:60], "links": plinks[:2]}
                if plinks:
                    dr = session.get(plinks[0])
                    dsoup = BeautifulSoup(dr.content, "lxml")
                    item["detail_status"] = dr.status_code
                    item["detail_title"] = dsoup.title.get_text(strip=True)[:60] if dsoup.title else ""
                    item["has_img"] = bool(dsoup.select_one("#largePic, #main-img-slider img"))
                    item["isbn_in_detail"] = rec["isbn"] in dr.text
                dd.append(item)
            except Exception as exc:
                dd.append({"isbn": rec["isbn"], "error": f"{type(exc).__name__}: {exc}"})
        agg_res["dangdang"] = dd

        # E2: Kongfz
        kfz = []
        for rec in [test_cn, test_cn2]:
            try:
                r = session.get(f"https://search.kongfz.com/product_result/?{urlencode({'key': rec['isbn'], 'status': '0'})}")
                soup = BeautifulSoup(r.content, "lxml")
                kfz.append({
                    "isbn": rec["isbn"], "status": r.status_code,
                    "title": soup.title.get_text(strip=True)[:60] if soup.title else "",
                    "isbn_in_body": rec["isbn"] in r.text,
                    "html_len": len(r.content),
                })
            except Exception as exc:
                kfz.append({"isbn": rec["isbn"], "error": f"{type(exc).__name__}: {exc}"})
        agg_res["kongfz"] = kfz

        # E3: Douban
        db = []
        for rec in [test_cn]:
            try:
                r = session.get(f"https://book.douban.com/isbn/{rec['isbn']}/")
                soup = BeautifulSoup(r.content, "lxml")
                db.append({
                    "isbn": rec["isbn"], "status": r.status_code, "final_url": str(r.url),
                    "title": soup.title.get_text(strip=True)[:60] if soup.title else "",
                    "has_cover": bool(soup.select_one("#mainpic img")),
                    "has_toc_div": bool(soup.select_one("[id^='dir_'][id$='_full'], [id^='dir_'][id$='_short']")),
                })
            except Exception as exc:
                db.append({"isbn": rec["isbn"], "error": f"{type(exc).__name__}: {exc}"})
        agg_res["douban"] = db

        # E4: Open Library & Google Books
        ol_gb = []
        for rec in [test_en, test_cn]:
            isbn = rec["isbn"]
            try:
                r1 = session.get(f"https://openlibrary.org/api/books?{urlencode({'bibkeys': f'ISBN:{isbn}', 'format': 'json', 'jscmd': 'data'})}")
                d1 = r1.json() if r1.status_code == 200 else {}
                bdata = d1.get(f"ISBN:{isbn}", {})
                r2 = session.get(f"https://www.googleapis.com/books/v1/volumes?{urlencode({'q': f'isbn:{isbn}'})}")
                d2 = r2.json() if r2.status_code == 200 else {}
                ol_gb.append({
                    "isbn": isbn,
                    "ol_status": r1.status_code, "ol_found": bool(bdata),
                    "ol_cover": bool(bdata.get("cover")), "ol_toc": bool(bdata.get("table_of_contents")),
                    "gb_status": r2.status_code, "gb_total": d2.get("totalItems", 0),
                    "gb_has_thumb": bool((d2.get("items") or [{}])[0].get("volumeInfo", {}).get("imageLinks")),
                })
            except Exception as exc:
                ol_gb.append({"isbn": isbn, "error": f"{type(exc).__name__}: {exc}"})
        agg_res["openlibrary_googlebooks"] = ol_gb

        # E5: NLC OPAC (opac.nlc.cn)
        nlc = []
        for rec in [test_cn]:
            try:
                r = session.get(f"http://opac.nlc.cn/F/?{urlencode({'func': 'find-b', 'find_code': 'ISB', 'request': rec['isbn']})}")
                soup = BeautifulSoup(r.content, "lxml")
                nlc.append({
                    "isbn": rec["isbn"], "status": r.status_code, "final_url": str(r.url),
                    "title": soup.title.get_text(strip=True)[:60] if soup.title else "",
                    "isbn_in_body": rec["isbn"] in r.text,
                    "html_len": len(r.content),
                })
            except Exception as exc:
                nlc.append({"isbn": rec["isbn"], "error": f"{type(exc).__name__}: {exc}"})
        agg_res["nlc_opac"] = nlc

        probes["E_public_aggregators"] = agg_res

        # 6. Probe F: Offline diagnosis of B4 epubit version_unverified
        b4_diag = []
        for rec in by_b["B4_人民邮电_其他缺项"]:
            if rec["sources"]["epubit"]["status"] != "version_unverified":
                continue
            search_url = (
                "https://www.epubit.com/pubcloud/operation/front/portal/search?"
                + urlencode({"keyword": rec["isbn"], "type": "ubook", "page": 1, "row": 20})
            )
            meta, body = inspect_cached_response(
                "GET", search_url,
                headers={"X-Requested-With": "XMLHttpRequest", "Origin-Domain": "www.epubit.com"},
            )
            search_records = []
            if body:
                payload = json.loads(body)
                for item in payload.get("data", {}).get("records", [])[:3]:
                    search_records.append({"name": item.get("name"), "isbn": item.get("isbn"), "code": item.get("code") or item.get("id")})
            b4_diag.append({
                "row": rec["row"], "isbn": rec["isbn"], "title": rec["title"],
                "rejected_candidates": rec["sources"]["epubit"].get("rejected_candidates"),
                "cached_isbn_search_hits": len(search_records),
                "cached_search_top3": search_records,
            })
        probes["F_b4_epubit_offline_diag"] = b4_diag
    finally:
        session.close()

    (PILOT_DIR / "source-probes.json").write_text(
        json.dumps(probes, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    print(json.dumps(probes, ensure_ascii=False, indent=2))


def save_pilot_cover(session, img_url, referer, source_name, rec):
    if not img_url or adapters.COVER_PLACEHOLDER.search(urlsplit(img_url).path):
        return None, "placeholder_url"
    r = session.get(img_url, headers={"Referer": referer})
    if r.status_code != 200:
        return None, f"http_{r.status_code}"
    info, err = validate_image_bytes(r.content)
    if not info:
        return None, err
    cover_dir = PILOT_DIR / "covers" / source_name
    cover_dir.mkdir(parents=True, exist_ok=True)
    rel = Path("covers", source_name, f"{rec['isbn']}-{rec['row']}.{info['ext']}")
    (PILOT_DIR / rel).write_bytes(r.content)
    return {
        "path": rel.as_posix(),
        "url": img_url,
        "sha256": hashlib.sha256(r.content).hexdigest(),
        "width": info["width"],
        "height": info["height"],
    }, None


def eval_scheme_a(session, rec):
    """B1: direct CDN cover fetch bypassing /robots.txt 403."""
    t0 = time.monotonic()
    try:
        pub_s = rec["sources"]["publisher"]
        epu_s = rec["sources"]["epubit"]
        if pub_s.get("cover_status") == "access_restricted" and pub_s.get("detail_url"):
            detail_url = pub_s["detail_url"]
            r = session.get(detail_url)
            if r.status_code != 200:
                return {"matched": False, "error": f"detail_http_{r.status_code}", "seconds": round(time.monotonic() - t0, 2)}
            soup = BeautifulSoup(r.content, "lxml")
            img_url = adapters.cover_candidate(soup, str(r.url), rec["isbn"])
        elif epu_s.get("cover_status") == "access_restricted" and epu_s.get("detail_url"):
            detail_url = epu_s["detail_url"]
            code = urlsplit(detail_url).query.removeprefix("id=")
            api = f"https://www.epubit.com/pubcloud/content/front/portal/getUbookDetail?{urlencode({'code': code})}"
            r = session.get(api, headers={"X-Requested-With": "XMLHttpRequest", "Origin-Domain": "www.epubit.com"})
            if r.status_code != 200:
                return {"matched": False, "error": f"api_http_{r.status_code}", "seconds": round(time.monotonic() - t0, 2)}
            data = r.json().get("data") or {}
            imgs = data.get("logoUrlList") or []
            img_url = imgs[0] if imgs else data.get("fullLogoUrl") or data.get("logoUrl")
        else:
            return {"matched": False, "error": "not_applicable", "seconds": 0.0}
        cover, err = save_pilot_cover(session, img_url, detail_url, "scheme_a_cdn", rec)
        return {
            "matched": bool(cover),
            "cover": cover,
            "error": err,
            "seconds": round(time.monotonic() - t0, 2),
        }
    except Exception as exc:
        return {"matched": False, "error": f"{type(exc).__name__}: {exc}", "seconds": round(time.monotonic() - t0, 2)}


def eval_scheme_phei(session, rec):
    """Scheme C: phei.com.cn POST searchKey.jsp."""
    t0 = time.monotonic()
    try:
        r = session.post("https://www.phei.com.cn/module/goods/searchkey.jsp", data={"searchKey": rec["isbn"], "goodtype": ""})
        if r.status_code != 200:
            return {"matched": False, "error": f"search_http_{r.status_code}", "seconds": round(time.monotonic() - t0, 2)}
        soup = BeautifulSoup(r.content, "lxml")
        links = adapters.links(soup, str(r.url), r"(?:wssd_content|book|goods|detail).*?(?:id|bookid)=\w+")
        for durl in links[:3]:
            dr = session.get(durl)
            if dr.status_code != 200:
                continue
            dsoup = BeautifulSoup(dr.content, "lxml")
            if not adapters.title_agrees(dsoup, rec["title"], rec["isbn"]):
                continue
            cov_url = adapters.cover_candidate(dsoup, str(dr.url), rec["isbn"])
            cover, cov_err = save_pilot_cover(session, cov_url, str(dr.url), "phei", rec) if not rec["has_cover"] else (None, "already_has_cover")
            toc_txt, _ = (adapters.contents(session, dsoup, str(dr.url)) if not rec["has_toc"] else (None, None))
            return {
                "matched": True,
                "detail_url": str(dr.url),
                "cover": cover,
                "cover_err": cov_err if not cover else None,
                "toc_chars": len(toc_txt) if toc_txt else 0,
                "toc_preview": (toc_txt or "")[:120],
                "seconds": round(time.monotonic() - t0, 2),
            }
        return {"matched": False, "candidates": len(links), "error": "not_found_or_unverified", "seconds": round(time.monotonic() - t0, 2)}
    except Exception as exc:
        return {"matched": False, "error": f"{type(exc).__name__}: {exc}", "seconds": round(time.monotonic() - t0, 2)}


def eval_scheme_sanmin(session, rec):
    """Scheme B: sanmin.com.tw retry without permanent suspension."""
    t0 = time.monotonic()
    try:
        r = session.get(f"https://www.sanmin.com.tw/search/index/?{urlencode({'ct': 'ISBN', 'qu': rec['isbn']})}")
        if r.status_code in (401, 403, 429):
            return {"matched": False, "restricted": True, "error": f"http_{r.status_code}", "seconds": round(time.monotonic() - t0, 2)}
        soup = BeautifulSoup(r.content, "lxml")
        if soup.title and re.search(r"Just a moment|安全验证|访问验证|人机验证", soup.title.get_text(), re.I):
            return {"matched": False, "restricted": True, "error": "verification_page", "seconds": round(time.monotonic() - t0, 2)}
        result_books = BeautifulSoup("".join(str(x) for x in soup.select(".sProduct")), "lxml")
        links = adapters.links(result_books, str(r.url), r"/product/index/\d+")
        for durl in links[:2]:
            dr = session.get(durl)
            if dr.status_code != 200:
                continue
            dsoup = BeautifulSoup(dr.content, "lxml")
            if not adapters.title_agrees(dsoup, rec["title"], rec["isbn"]):
                continue
            cover, cov_err = (None, "already_has_cover")
            if not rec["has_cover"]:
                cov_url = adapters.cover_candidate(dsoup, str(dr.url), rec["isbn"])
                cover, cov_err = save_pilot_cover(session, cov_url, str(dr.url), "sanmin", rec)
            toc_txt = None
            if not rec["has_toc"]:
                for sec in dsoup.select(".IntroSection"):
                    h = sec.select_one("h2")
                    if h and h.get_text(strip=True) in ("目次", "目錄", "目錄大綱"):
                        toc_txt = adapters.toc_text(sec.select_one(".SectionBody"))
                        break
            return {
                "matched": True,
                "detail_url": str(dr.url),
                "cover": cover,
                "cover_err": cov_err if not cover else None,
                "toc_chars": len(toc_txt) if toc_txt else 0,
                "seconds": round(time.monotonic() - t0, 2),
            }
        return {"matched": False, "candidates": len(links), "error": "not_found", "seconds": round(time.monotonic() - t0, 2)}
    except Exception as exc:
        return {"matched": False, "error": f"{type(exc).__name__}: {exc}", "seconds": round(time.monotonic() - t0, 2)}


def dangdang_isbn_matches(html_text, soup, isbn, isbn10):
    # Check primary detail area (#detail_describe or #product_info or page title)
    clean_html = re.sub(r"[-－]", "", html_text)
    if isbn in clean_html:
        return True
    if isbn10 and isbn10 in clean_html:
        return True
    return False


def eval_scheme_dangdang(session, rec):
    """Scheme E-1: search.dangdang.com + product.dangdang.com + callback/detail."""
    t0 = time.monotonic()
    isbn = rec["isbn"]
    isbn10 = rec.get("isbn10")
    try:
        # Query without self-only filter first, inspect top candidates, prefer shopId==0 or 8-digit product IDs
        sr = session.get(f"https://search.dangdang.com/?{urlencode({'key': isbn, 'act': 'input'})}")
        if sr.status_code in (401, 403, 429):
            return {"matched": False, "restricted": True, "error": f"search_http_{sr.status_code}", "seconds": round(time.monotonic() - t0, 2)}
        ssoup = BeautifulSoup(sr.content, "lxml")
        if ssoup.title and re.search(r"安全验证|访问验证|人机验证|滑动", ssoup.title.get_text(), re.I):
            return {"matched": False, "restricted": True, "error": "verification_page", "seconds": round(time.monotonic() - t0, 2)}
        # Rank candidates: self-operated (shorter numeric ID < 100000000) or title containing ISBN or book title keyword
        candidates = []
        for li in ssoup.select("ul.bigimg li")[:6]:
            a = li.select_one("a[href*='product.dangdang.com']")
            if not a:
                continue
            href = a["href"]
            if href.startswith("//"):
                href = "https:" + href
            href = href.split("#")[0].split("?")[0]
            pid_m = re.search(r"/(\d+)\.html", href)
            pid = int(pid_m.group(1)) if pid_m else 99999999999
            li_txt = li.get_text(" ", strip=True)
            has_isbn_in_li = isbn in re.sub(r"[-－]", "", li_txt)
            # Prefer short self-operated IDs and items with ISBN in title/snippet
            score = (0 if has_isbn_in_li else 1, 0 if pid < 100000000 else 1, pid)
            if href not in [c[1] for c in candidates]:
                candidates.append((score, href))
        candidates.sort(key=lambda x: x[0])

        for _, durl in candidates[:3]:
            dr = session.get(durl)
            if dr.status_code in (401, 403, 429):
                return {"matched": False, "restricted": True, "error": f"detail_http_{dr.status_code}", "seconds": round(time.monotonic() - t0, 2)}
            if dr.status_code != 200:
                continue
            dsoup = BeautifulSoup(dr.content, "lxml")
            if dsoup.title and re.search(r"安全验证|访问验证|人机验证", dsoup.title.get_text(), re.I):
                return {"matched": False, "restricted": True, "error": "detail_verification_page", "seconds": round(time.monotonic() - t0, 2)}
            # Strict ISBN verification in primary product area (#product_info / #detail_describe / title)
            info_zone = "".join(
                el.get_text(" ", strip=True)
                for el in dsoup.select("h1, #detail_describe, .messbox_info, title")
            )
            if not dangdang_isbn_matches(info_zone, dsoup, isbn, isbn10):
                continue
            # Check edition/volume mismatch if specified
            h1 = dsoup.select_one("h1")
            src_title = h1.get_text(" ", strip=True) if h1 else ""
            req_ed = re.search(r"第\s*(\d+)\s*版", rec["title"])
            act_ed = re.search(r"第\s*(\d+)\s*版", src_title)
            if req_ed and act_ed and req_ed[1] != act_ed[1]:
                continue

            cover, cov_err = (None, "already_has_cover")
            if not rec["has_cover"]:
                img = dsoup.select_one("#largePic") or dsoup.select_one("#main-img-slider img")
                cov_url = (img.get("data-src") or img.get("src")) if img else None
                if cov_url and cov_url.startswith("//"):
                    cov_url = "https:" + cov_url
                cover, cov_err = save_pilot_cover(session, cov_url, durl, "dangdang", rec)

            toc_txt = None
            img_toc_count = 0
            m = re.search(r"var\s+prodSpuInfo\s*=\s*(\{.*?\});", dr.text)
            if not rec["has_toc"] and m:
                spu = json.loads(m.group(1))
                cb = session.get("https://product.dangdang.com/index.php", params={
                    "r": "callback/detail",
                    "productId": spu.get("productId"),
                    "templateType": spu.get("template", "publish"),
                    "describeMap": spu.get("describeMap", ""),
                    "shopId": spu.get("shopId", "0"),
                    "categoryPath": spu.get("categoryPath", ""),
                })
                if cb.status_code == 200:
                    try:
                        cb_html = (cb.json().get("data") or {}).get("html", "")
                    except ValueError:
                        cb_html = ""
                    if cb_html:
                        csoup = BeautifulSoup(cb_html, "lxml")
                        cat = csoup.select_one("#catalog")
                        if cat:
                            toc_txt = adapters.toc_text(cat.select_one("#catalog-show") or cat.select_one(".descrip") or cat)
                            img_toc_count = len(cat.select("img"))
            return {
                "matched": True,
                "detail_url": durl,
                "cover": cover,
                "cover_err": cov_err if not cover else None,
                "toc_chars": len(toc_txt) if toc_txt else 0,
                "img_toc_count": img_toc_count,
                "seconds": round(time.monotonic() - t0, 2),
            }
        return {"matched": False, "candidates": len(candidates), "error": "not_found_or_isbn_mismatch", "seconds": round(time.monotonic() - t0, 2)}
    except Exception as exc:
        return {"matched": False, "error": f"{type(exc).__name__}: {exc}", "seconds": round(time.monotonic() - t0, 2)}


def run_eval():
    sample = json.loads((PILOT_DIR / "pilot-sample-50.json").read_text(encoding="utf-8"))
    session = PacedSession(2.5)
    per_book = []
    sanmin_stopped = False
    dangdang_stopped = False

    try:
        for idx, rec in enumerate(sample, start=1):
            b = rec["bucket"]
            res = {
                "row": rec["row"], "bucket": b, "isbn": rec["isbn"], "title": rec["title"],
                "publisher_name": rec["publisher_name"],
                "orig_cover": rec["has_cover"], "orig_toc": rec["has_toc"],
                "schemes": {},
            }
            if b == "B1_人邮异步_已有目录仅CDN403缺封面":
                res["schemes"]["A_cdn_direct"] = eval_scheme_a(session, rec)
            if b == "B2_电子工业出版社_POST未适配":
                res["schemes"]["C_phei_post"] = eval_scheme_phei(session, rec)
            if not sanmin_stopped and rec["sources"]["sanmin"]["status"] != "matched":
                sm = eval_scheme_sanmin(session, rec)
                res["schemes"]["B_sanmin"] = sm
                if sm.get("restricted"):
                    sanmin_stopped = True
            if not dangdang_stopped:
                dd = eval_scheme_dangdang(session, rec)
                res["schemes"]["E1_dangdang"] = dd
                if dd.get("restricted"):
                    dangdang_stopped = True

            # Compute combined post-backfill status
            new_cov = rec["has_cover"] or any(bool(s.get("cover")) for s in res["schemes"].values())
            new_toc = rec["has_toc"] or any((s.get("toc_chars") or 0) > 0 for s in res["schemes"].values())
            has_img_toc = any((s.get("img_toc_count") or 0) > 0 for s in res["schemes"].values())
            res["post_cover"] = new_cov
            res["post_toc"] = new_toc
            res["post_both"] = new_cov and new_toc
            res["has_img_toc_for_ocr"] = (not new_toc) and has_img_toc
            per_book.append(res)
            print(f"[{idx}/50] row={rec['row']} {b[:2]} cov:{rec['has_cover']}->{new_cov} toc:{rec['has_toc']}->{new_toc} img_toc={has_img_toc}", flush=True)
    finally:
        session.close()

    # Aggregate statistics per scheme & overall
    scheme_stats = {}
    for sname in ["A_cdn_direct", "C_phei_post", "B_sanmin", "E1_dangdang"]:
        tested = [r for r in per_book if sname in r["schemes"]]
        need_cov = [r for r in tested if not r["orig_cover"]]
        need_toc = [r for r in tested if not r["orig_toc"]]
        got_cov = sum(bool(r["schemes"][sname].get("cover")) for r in need_cov)
        got_toc = sum((r["schemes"][sname].get("toc_chars") or 0) > 0 for r in need_toc)
        got_img_toc = sum((r["schemes"][sname].get("img_toc_count") or 0) > 0 for r in need_toc)
        times = [r["schemes"][sname].get("seconds", 0) for r in tested]
        restricted = sum(bool(r["schemes"][sname].get("restricted")) for r in tested)
        scheme_stats[sname] = {
            "tested_books": len(tested),
            "needed_cover": len(need_cov),
            "filled_cover": got_cov,
            "cover_fill_rate_pct": round(100 * got_cov / len(need_cov), 2) if need_cov else 0.0,
            "needed_toc": len(need_toc),
            "filled_text_toc": got_toc,
            "toc_fill_rate_pct": round(100 * got_toc / len(need_toc), 2) if need_toc else 0.0,
            "found_image_toc_for_ocr": got_img_toc,
            "avg_seconds_per_book": round(sum(times) / len(times), 2) if times else 0.0,
            "restricted_count": restricted,
        }

    bucket_summary = {}
    for b in sorted({r["bucket"] for r in per_book}):
        sub = [r for r in per_book if r["bucket"] == b]
        bucket_summary[b] = {
            "total": len(sub),
            "orig_both": sum(r["orig_cover"] and r["orig_toc"] for r in sub),
            "post_cover": sum(r["post_cover"] for r in sub),
            "post_toc": sum(r["post_toc"] for r in sub),
            "post_both": sum(r["post_both"] for r in sub),
            "image_toc_ocr_candidates": sum(r["has_img_toc_for_ocr"] for r in sub),
        }

    summary = {
        "total_sample": len(per_book),
        "orig_missing_cover": sum(not r["orig_cover"] for r in per_book),
        "orig_missing_toc": sum(not r["orig_toc"] for r in per_book),
        "post_filled_cover": sum(r["post_cover"] and not r["orig_cover"] for r in per_book),
        "post_filled_toc": sum(r["post_toc"] and not r["orig_toc"] for r in per_book),
        "post_both_complete": sum(r["post_both"] for r in per_book),
        "post_image_toc_ocr_candidates": sum(r["has_img_toc_for_ocr"] for r in per_book),
        "scheme_stats": scheme_stats,
        "bucket_summary": bucket_summary,
        "per_book": per_book,
    }
    (PILOT_DIR / "experiment-results.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    print("\n=== SCHEME STATS ===")
    print(json.dumps(scheme_stats, ensure_ascii=False, indent=2))
    print("\n=== BUCKET SUMMARY ===")
    print(json.dumps(bucket_summary, ensure_ascii=False, indent=2))


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=["sample", "probe", "eval"])
    args = parser.parse_args()
    if args.action == "sample":
        build_sample()
    elif args.action == "probe":
        run_probes()
    elif args.action == "eval":
        run_eval()


if __name__ == "__main__":
    main()
