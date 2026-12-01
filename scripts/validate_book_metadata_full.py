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
    fingerprints = defaultdict(list)
    contamination = re.compile(
        r"加入購物車|加入购物车|立即購買|立即购买|會員登入|会员登录|网站地图|網站地圖|"
        r"Copyright\s*©|ICP[备備]\s*\d+|您(?:当前|當前)的位置", re.I)
    for row in rows:
        for source in adapters.SOURCES:
            result = row[source]
            cover = result.get("cover")
            if cover:
                file = full.safe_path(output, cover["path"])
                assert cover["path"].startswith(f"covers/{source}/")
                assert full.digest(file) == cover["sha256"]
                assert not adapters.COVER_PLACEHOLDER.search(cover["url"])
                with Image.open(file) as image:
                    assert image.size == (cover["width"], cover["height"])
                    assert file.suffix.lower() == {"JPEG": ".jpg", "PNG": ".png", "WEBP": ".webp", "GIF": ".gif"}[image.format]
                    image.load()
                dimensions += 1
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
    duplicate_images = [items for items in fingerprints.values() if len({r["isbn"] for r in items}) > 1]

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
                original = previous[source].get(kind)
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
        if any("version_unverified" in r or "suspected_truncation" in r or "volume" in r for r in row["review_reasons"]):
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
    adapters.write_json(output / "audit-flags.json", {"toc_flags": flags, "shared_images": duplicate_images})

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
