"""Read-only full-catalog acceptance checks and reproducible audit samples."""

import codecs
import csv
import json
import re
import subprocess
from collections import Counter, defaultdict
from pathlib import Path

from PIL import Image

import book_metadata_full as full
import enrich_book_sample as adapters


def validate():
    output = full.OUTPUT
    manifest = json.loads((output / "input-manifest.json").read_text(encoding="utf-8"))
    population, books = adapters.read_sample(full.WORKBOOK, None, 20261130)
    assert manifest["path"] == str(full.WORKBOOK.resolve())
    assert manifest["sha256"] == full.digest(full.WORKBOOK)
    assert population == len(books) == full.EXPECTED
    rows = full.read_jsonl(output / "metadata.jsonl")
    assert len(rows) == full.EXPECTED
    expected = {full.key(b): b for b in books}
    assert len({r["record_id"] for r in rows}) == full.EXPECTED
    assert {full.key(r) for r in rows} == set(expected)
    for row in rows:
        book = expected[full.key(row)]
        assert all(row[k] == book[k] for k in ("row", "catalog_id", "title", "isbn", "isbn_raw"))
        assert row["publisher_name"] == (book["publisher"] or None)
        assert row["processing_complete"] and row["termination_reason"]
        if row["missing_fields"]:
            assert all(row[s]["status"] != "not_attempted" for s in adapters.SOURCES)
    csv_file = output / "results.csv"
    assert csv_file.read_bytes().startswith(codecs.BOM_UTF8)
    with csv_file.open(encoding="utf-8-sig", newline="") as stream:
        csv_rows = list(csv.DictReader(stream))
    assert len(csv_rows) == full.EXPECTED
    assert {r["record_id"] for r in csv_rows} == {r["record_id"] for r in rows}
    for row, flattened in zip(rows, csv_rows, strict=True):
        assert str(row["row"]) == flattened["row"]
        assert (row["cover"] or {}).get("path", "") == flattened["cover_path"]
        assert str(len((row["toc"] or {}).get("text", ""))) == flattened["toc_chars"]

    dimensions = 0
    toc_count = 0
    flags = []
    toc_mix_flags = []
    small_covers = []
    title_identity_warnings = []
    fingerprints = defaultdict(list)
    contamination = re.compile(
        r"加入購物車|加入购物车|立即購買|立即购买|會員登入|会员登录|网站地图|網站地圖|"
        r"Copyright\s*©|ICP[备備]\s*\d+|您(?:当前|當前)的位置", re.I)
    toc_mix_pattern = re.compile(
        r"内容简介|编辑推荐|作者简介|本书配套资源|音视频资源|在线试读|精彩书摘", re.I
    )
    for row in rows:
        for source in adapters.SOURCES:
            result = row[source]
            cover = result.get("cover")
            if cover:
                file = full.safe_path(output, cover["path"])
                assert cover["path"].startswith(f"covers/{source}/")
                assert full.digest(file) == cover["sha256"]
                assert not adapters.COVER_PLACEHOLDER.search(cover["url"])
                with Image.open(file) as verified_image:
                    verified_image.verify()
                with Image.open(file) as image:
                    assert image.size == (cover["width"], cover["height"])
                    assert file.suffix.lower() == {"JPEG": ".jpg", "PNG": ".png", "WEBP": ".webp", "GIF": ".gif"}[image.format]
                    image.load()
                dimensions += 1
                size_bytes = file.stat().st_size
                if size_bytes < 5120 or min(cover["width"], cover["height"]) < 150:
                    small_covers.append({
                        "row": row["row"],
                        "isbn": row["isbn"],
                        "source": source,
                        "path": cover["path"],
                        "bytes": size_bytes,
                        "width": cover["width"],
                        "height": cover["height"],
                        "sha256": cover["sha256"],
                    })
                fingerprints[cover["sha256"]].append({"row": row["row"], "isbn": row["isbn"],
                                                        "source": source, "path": cover["path"]})
            toc = result.get("toc")
            if toc:
                assert toc["text"] and toc["url"].startswith(("https://", "http://"))
                assert toc["method"] and toc["level"] in {"detailed", "chapter_only", "unknown"}
                assert toc["completeness"] in {"verified_full", "excerpt", "unchecked"}
                assert "__eol__" not in toc["text"] and not re.search(r"<br\s*/?>", toc["text"], re.I)
                toc_count += 1
                found = contamination.search(toc["text"])
                if found:
                    flags.append({"row": row["row"], "source": source, "issue": "possible_toc_contamination",
                                  "evidence": toc["text"][max(0, found.start()-70):found.end()+100]})
                from book_metadata_phase6 import audit_text
                mix_found = toc_mix_pattern.search(audit_text(toc))
                first_line = next((ln.strip() for ln in toc["text"].splitlines() if ln.strip()), "")
                first_compact = re.sub(r"\s+", "", first_line)
                long_intro_head = len(first_compact) > 120 and not adapters.TOC_NUMBER.search(first_line)
                if mix_found or long_intro_head:
                    toc_mix_flags.append({
                        "row": row["row"],
                        "isbn": row["isbn"],
                        "source": source,
                        "issue": "toc_mix_keyword" if mix_found else "long_unnumbered_first_line",
                        "evidence": (
                            toc["text"][max(0, mix_found.start()-50):mix_found.end()+80]
                            if mix_found
                            else first_line[:180]
                        ),
                    })
            match_info = result.get("match") or {}
            if match_info.get("title_variant") and (cover or toc):
                cat_stem = re.split(r"[：:＝=/(（]", row["title"])[0]
                page_title = match_info.get("page_title") or ""
                cat_cjk = set(re.findall(r"[\u4e00-\u9fff]", cat_stem))
                page_cjk = set(re.findall(r"[\u4e00-\u9fff]", page_title))
                is_cross_lang = (bool(cat_cjk) != bool(page_cjk))
                if not is_cross_lang:
                    cat_tokens = set(re.findall(r"[\u4e00-\u9fff]|[a-z0-9]{2,}", adapters.text_key(cat_stem)))
                    page_tokens = set(re.findall(r"[\u4e00-\u9fff]|[a-z0-9]{2,}", adapters.text_key(page_title)))
                    if cat_tokens:
                        overlap = len(cat_tokens & page_tokens)
                        ratio = overlap / len(cat_tokens)
                        if overlap < 2 and ratio < 0.25:
                            title_identity_warnings.append({
                                "row": row["row"],
                                "isbn": row["isbn"],
                                "source": source,
                                "catalog_title": row["title"],
                                "page_title": page_title,
                                "overlap": overlap,
                                "ratio": round(ratio, 3),
                            })
    duplicate_images = [items for items in fingerprints.values() if len({r["isbn"] for r in items}) > 1]
    assert not duplicate_images, "Different ISBNs share a cover image hash"

    old_dir = full.ROOT / "outputs/book-metadata-pilot-20261130-v2"
    old = full.read_jsonl(old_dir / "metadata.jsonl")
    assert len(old) == 100
    indexed = {full.key(r): r for r in rows}
    reused = Counter()
    for previous in old:
        current = indexed[full.key(previous)]
        assert current.get("reuse_origins")
        for source in adapters.SOURCES:
            for kind in ("cover", "toc"):
                original = (previous.get(source) or {}).get(kind)
                if not original:
                    continue
                asset = current[source].get(kind)
                assert asset and asset.get("reused")
                if kind == "cover":
                    assert asset["sha256"] == original["sha256"]
                else:
                    normalized = re.sub(r"<br\s*/?>", "\n", original["text"], flags=re.I).replace("__eol__", "\n")
                    assert normalized in {asset["text"], asset.get("previous_text"), asset.get("raw_text")}
                reused[kind] += 1
    assert (full.ROOT / "outputs/book-metadata-pilot-20261130/metadata.jsonl").exists()

    # Deterministic coverage of source, publisher, year, and flagged records.
    chosen = {}
    groups = defaultdict(list)
    for row in rows:
        if not row["cover"] and not row["toc"]:
            continue
        year = (re.search(r"\d{4}", row.get("year") or "") or ["unknown"])[0]
        for kind in ("cover", "toc"):
            if row[kind]:
                groups[("source", kind, row[kind]["source"])].append(row)
        groups[("publisher", row["publisher_name"])].append(row)
        groups[("year", year)].append(row)
    for group, items in sorted(groups.items(), key=lambda item: str(item[0])):
        fresh = [r for r in items if any(r[k] and not r[k].get("reused") for k in ("cover", "toc"))]
        for row in (fresh or items)[:2 if group[0] in {"source", "year"} else 1]:
            chosen[row["row"]] = row
    for row in rows:
        has_dangdang = any(row[k] and row[k].get("source") == "dangdang" for k in ("cover", "toc"))
        has_variant = any("title_variant" in r for r in row["review_reasons"])
        if has_dangdang or has_variant or any("version_unverified" in r or "suspected_truncation" in r or "volume" in r for r in row["review_reasons"]):
            if row["row"] not in chosen and len(chosen) < 160:
                chosen[row["row"]] = row
    sample = []
    for row in sorted(chosen.values(), key=lambda r: r["row"]):
        toc = row["toc"] or {}
        sample.append({k: row.get(k) for k in ("record_id", "row", "isbn", "title", "publisher_name", "year", "volume", "review_reasons")} | {
            "cover": row["cover"], "toc_source": toc.get("source"), "toc_url": toc.get("url"),
            "toc_level": toc.get("level"), "toc_completeness": toc.get("completeness"),
            "toc_chars": len(toc.get("text", "")), "toc_start": toc.get("text", "")[:300],
            "toc_end": toc.get("text", "")[-300:]})
    adapters.write_json(output / "audit-sample.json", sample)
    adapters.write_json(
        output / "audit-flags.json",
        {
            "toc_flags": flags,
            "shared_images": duplicate_images,
            "toc_mix_flags": toc_mix_flags,
            "small_covers": small_covers,
            "title_identity_warnings": title_identity_warnings,
        },
    )

    paths = ["metadata.jsonl", "results.csv", "progress.jsonl", "input.json", "input-manifest.json",
             "client-state.json", "launcher.json", "run.log", "sample.tmp", "covers/probe.jpg", "cache/probe.bin"]
    relative = [f"outputs/{output.name}/{name}" for name in paths]
    ignored = subprocess.run(["git", "check-ignore", "-z", "--stdin"], input=("\0".join(relative)+"\0").encode("utf-8"),
                             cwd=full.ROOT, capture_output=True, check=False)
    assert set(ignored.stdout.decode("utf-8").split("\0")) - {""} == set(relative)
    reviewable = subprocess.run(["git", "check-ignore", f"outputs/{output.name}/summary.json"],
                               cwd=full.ROOT, capture_output=True, check=False)
    assert reviewable.returncode == 1

    summary_path = output / "summary.json"
    summary = json.loads(summary_path.read_text(encoding="utf-8"))
    assert summary["sources"] == adapters.summarize(rows)
    assert summary["processed_count"] == len(rows)
    assert summary["directory_levels"] == dict(Counter(r["toc"]["level"] for r in rows if r["toc"]))
    assert summary["directory_completeness"] == dict(Counter(r["toc"]["completeness"] for r in rows if r["toc"]))
    review_file = output / "audit-review.json"
    reviews = json.loads(review_file.read_text(encoding="utf-8")) if review_file.exists() else {}
    resolved_flags = {(r["row"], r["source"]) for r in reviews.get("toc_flag_resolutions", [])}
    summary["acceptance"] = {
        "input_fingerprint_and_record_identity": True, "csv_bom_and_row_mapping": True,
        "image_dimensions_and_hashes_checked": dimensions, "source_tocs_checked": toc_count,
        "original_sample_records_mapped": len(old), "reused_source_assets_preserved": dict(reused),
        "historical_outputs_retained": True, "git_ignore_rules_verified": True,
        "stratified_sample_size": len(sample), "toc_contamination_flags": len(flags),
        "unresolved_toc_contamination_flags": sum((r["row"], r["source"]) not in resolved_flags for r in flags),
        "different_isbn_image_groups": len(duplicate_images),
        "toc_mix_warning_count": len(toc_mix_flags),
        "small_cover_warning_count": len(small_covers),
        "title_identity_warning_count": len(title_identity_warnings),
        "manual_toc_reviews": len({(r["row"], r["source"]) for group in reviews.get("toc_reviews", []) for r in group["records"]}),
        "manual_cover_reviews": len({r["row"] for r in reviews.get("cover_reviews", [])}),
    }
    request_count = 0
    hosts = Counter()
    malformed_request_lines = []
    from urllib.parse import urlsplit
    for number, line in enumerate((output / "requests.log").read_text(encoding="utf-8").splitlines(), start=1):
        try:
            event = json.loads(line)
        except ValueError:
            malformed_request_lines.append(number)
            continue
        request_count += 1
        hosts[urlsplit(event["url"]).netloc] += 1
    summary["network"]["logged_requests"] = request_count
    summary["network"]["malformed_historical_request_log_lines"] = malformed_request_lines
    summary["requests_by_host"] = dict(hosts)
    probe = output / "cache/tup-session-probe/probe-result.json"
    if probe.exists():
        summary["network"]["diagnostic_probe_requests"] = sum(r["counts"].get("network_requests", 0) for r in json.loads(probe.read_text(encoding="utf-8")))
    adapters.write_json(summary_path, summary)
    print(json.dumps(summary["acceptance"], ensure_ascii=False))


if __name__ == "__main__":
    validate()
