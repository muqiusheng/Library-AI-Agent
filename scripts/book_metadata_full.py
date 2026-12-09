"""Full-catalog orchestration; source adapters live in enrich_book_sample.py."""

import copy
import csv
import hashlib
import json
import os
import shutil
import time
import threading
import traceback
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
WORKBOOK = ROOT / "resources/knowledge_base/books/可借_2021-2022_外文图书清单_已标注.xlsx"
OUTPUT = ROOT / "outputs/book-metadata-full-6621-20261130"
EXPECTED = 6621
JOURNAL_LOCK = threading.Lock()


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def key(row):
    return row["row"], row["isbn"]


def read_jsonl(path, repair=False):
    """A torn final journal line is discarded; corruption in the middle is fatal."""
    if not path.exists():
        return []
    records = []
    good_bytes = 0
    with path.open("rb") as stream:
        for line in stream:
            try:
                entry = json.loads(line)
            except (ValueError, UnicodeDecodeError):
                if stream.read(1):
                    raise ValueError(f"Corrupt journal before EOF: {path}")
                break
            if not line.endswith(b"\n") and repair:
                break
            records.append(entry)
            good_bytes += len(line)
    if repair and path.stat().st_size != good_bytes:
        with path.open("r+b") as stream:
            stream.truncate(good_bytes)
    return records


def append_event(path, event):
    with JOURNAL_LOCK:
        with path.open("a", encoding="utf-8", newline="\n") as stream:
            stream.write(json.dumps(event, ensure_ascii=False) + "\n")
            stream.flush()
            os.fsync(stream.fileno())


def safe_path(base, relative):
    path = (base / relative).resolve()
    if not path.is_relative_to(base.resolve()):
        raise ValueError(f"Asset escapes output: {relative}")
    return path


def import_assets(row, old, origin, output, m):
    if str(old.get("catalog_id")) != row["catalog_id"]:
        raise ValueError(f"Catalog ID mismatch at Excel row {row['row']}")
    if m.text_key(old["title"]) != m.text_key(row["title"]):
        raise ValueError(f"Title mismatch at Excel row {row['row']}")
    row["reuse_origins"] = list(dict.fromkeys([*row.get("reuse_origins", []), str(origin)]))
    for source in m.SOURCES:
        incoming = copy.deepcopy(old.get(source) or m.empty_result())
        current = row[source]
        if current["status"] == "not_attempted":
            row[source] = incoming
        else:
            incoming = {**incoming, **current}
            row[source] = incoming
        for kind in ("cover", "toc"):
            asset = copy.deepcopy((old.get(source) or {}).get(kind))
            if row[source].get(kind) and origin == output:
                continue
            if not asset or (current.get(kind) and current[kind].get("reused")):
                continue
            asset["source"] = source
            asset["reused"] = True
            asset.setdefault("fetched_at", None)
            if kind == "cover":
                if m.COVER_PLACEHOLDER.search(asset.get("url") or ""):
                    row[source]["rejected_cover"] = asset
                    row[source]["cover"] = None
                    continue
                file = safe_path(origin, asset["path"])
                if not file.exists():
                    row[source]["cover"] = None
                    continue
                actual = digest(file)
                if asset.get("sha256") and actual != asset["sha256"]:
                    raise ValueError(f"Reused image hash mismatch: {file}")
                with Image.open(file) as image:
                    width, height = image.size
                    extension = {"JPEG": "jpg", "PNG": "png", "WEBP": "webp", "GIF": "gif"}.get(image.format)
                    image.verify()
                if not extension or min(width, height) < 50:
                    row[source]["cover"] = None
                    continue
                relative = Path("covers", source, f"{row['isbn']}-{row['row']}.{extension}")
                target = output / relative
                target.parent.mkdir(parents=True, exist_ok=True)
                if target.resolve() != file.resolve():
                    shutil.copyfile(file, target)
                asset.update(path=relative.as_posix(), sha256=actual, width=width, height=height)
                if width > height:
                    asset["layout"] = "cover_spread_requires_review"
            else:
                asset["text"] = asset["text"].replace("__eol__", "\n")
                quality = m.toc_record(asset["text"], asset.get("url"))
                asset.setdefault("level", quality["level"])
                asset.setdefault("completeness", quality["completeness"])
            row[source][kind] = asset
        if source in old.get("completed_sources", []) and row[source]["status"] != "not_attempted":
            if source not in row["completed_sources"]:
                row["completed_sources"].append(source)


def decorate(row, m):
    row.update(m.selected_assets(row))
    row["reused"] = any(row[k] and row[k].get("reused") for k in ("cover", "toc"))
    row["missing_fields"] = [k for k in ("cover", "toc") if not row[k]]
    reasons = []
    for source in m.SOURCES:
        result = row[source]
        if result["status"] == "version_unverified":
            reasons.append(f"{source}:version_unverified")
        if result.get("match", {}).get("title_variant"):
            reasons.append(f"{source}:title_variant")
    if row["toc"] and row["toc"].get("completeness") != "verified_full":
        reasons.append("toc:" + row["toc"].get("completeness", "unchecked"))
    if row["toc"] and m.re.search(r"[-–—/:：]\s*$|(?:^|\n)\s*\d+(?:[.．]\d+)+\s*$", row["toc"]["text"]):
        reasons.append("toc:suspected_truncation")
    if row.get("volume"):
        reasons.append("catalog_volume:review")
    if row["cover"] and row["cover"].get("layout"):
        reasons.append("cover:spread")
    row["review_reasons"] = reasons
    row["termination_reason"] = (
        "both_fields_obtained" if not row["missing_fields"] else
        "invalid_or_missing_isbn" if not row["isbn"] else
        "all_applicable_sources_queried_or_terminal"
    ) if row.get("processing_complete") else None


def progress(output, rows, client, m, manifest):
    for row in rows:
        decorate(row, m)
    completed = [r for r in rows if r.get("processing_complete")]
    value = {
        "input_count": len(rows), "processed_count": len(completed),
        "counts": {k: sum(bool(r[k]) for r in rows) for k in ("cover", "toc")},
        "both": sum(bool(r["cover"] and r["toc"]) for r in rows),
        "network": dict(client.counts), "stopped_hosts": dict(client.stopped_hosts),
        "updated_at": m.now(), "input_sha256": manifest["sha256"],
    }
    m.write_json(output / "progress-summary.json", value)
    return value


def finish(output, rows, books, client, manifest, args, m):
    for row in rows:
        for source in m.SOURCES:
            row[source].setdefault("query_context", {"isbn": row["isbn"], "catalog_title": row["title"], "volume": row.get("volume") or None})
            toc = row[source].get("toc")
            if toc:
                toc.setdefault("method", "published_text")
                toc["text"] = m.re.sub(r"<br\s*/?>", "\n", toc["text"], flags=m.re.I).replace("__eol__", "\n")
                quality = m.toc_record(toc["text"], toc.get("url"))
                toc["level"] = "detailed" if toc.get("published_tree_has_children") else quality["level"]
                if toc.get("completeness", "unchecked") == "unchecked":
                    toc["completeness"] = quality["completeness"]
            if row[source]["status"] == "not_attempted":
                row[source]["skip_reason"] = "both_fields_already_obtained"
        for field in ("author", "year", "volume", "publisher_name", "isbn_raw"):
            if row.get(field) == "":
                row[field] = None
        decorate(row, m)
    summary = m.emit(output, rows, args.workbook, len(books), args.seed, client)
    summary.update(
        input_path=manifest["path"], input_sha256=manifest["sha256"],
        input_count=len(books), processed_count=sum(bool(r.get("processing_complete")) for r in rows),
        denominator=len(books), schema_version=3, started_at=manifest["started_at"],
        finished_at=m.now(), zero_budget=True,
        runtime_seconds=round(time.time() - manifest["started_epoch"], 1),
        directory_levels=dict(Counter(r["toc"]["level"] for r in rows if r["toc"])),
        directory_completeness=dict(Counter(r["toc"]["completeness"] for r in rows if r["toc"])),
        missing_fields={k: sum(not bool(r[k]) for r in rows) for k in ("cover", "toc")},
        manual_review_count=sum(bool(r["review_reasons"]) for r in rows),
        reuse={
            "mapped_records": sum(bool(r.get("reuse_origins")) for r in rows),
            "records_with_reused_assets": sum(r["reused"] for r in rows),
            "selected_assets": {k: sum(bool(r[k] and r[k].get("reused")) for r in rows) for k in ("cover", "toc")},
            "new_selected_assets": {k: sum(bool(r[k] and not r[k].get("reused")) for r in rows) for k in ("cover", "toc")},
            "any_reused_assets": {k: sum(any(r[s].get(k) and r[s][k].get("reused") for s in m.SOURCES) for r in rows) for k in ("cover", "toc")},
        },
        connection_recovery_records=sum(any(str(repair).startswith("connection_refused_recovery:")
                                            for repair in r.get("adapter_repairs", [])) for r in rows),
    )
    validation = m.validate_assets(output, rows)
    persisted = read_jsonl(output / "metadata.jsonl")
    with (output / "results.csv").open(encoding="utf-8-sig", newline="") as file:
        csv_rows = list(csv.DictReader(file))
    wanted = {(b["row"], b["isbn"]) for b in books}
    actual = {key(r) for r in persisted}
    if len(persisted) != EXPECTED or len(csv_rows) != EXPECTED or wanted != actual:
        raise ValueError("Final JSONL/CSV coverage mismatch")
    if len({r["record_id"] for r in persisted}) != EXPECTED:
        raise ValueError("Duplicate record IDs")
    if {int(r["row"]) for r in csv_rows} != {b["row"] for b in books}:
        raise ValueError("CSV row identity mismatch")
    if summary["processed_count"] != EXPECTED:
        raise ValueError("Unfinished books remain")
    for r in persisted:
        if not r["termination_reason"]:
            raise ValueError(f"Missing terminal reason: {r['record_id']}")
        if r["missing_fields"] and any(r[s]["status"] == "not_attempted" for s in m.SOURCES):
            raise ValueError(f"Unqueried source without a terminal reason: {r['record_id']}")
        toc = r["toc"]
        if toc and (not toc.get("url") or not toc.get("text") or "__eol__" in toc["text"]
                    or toc.get("level") not in {"chapter_only", "detailed", "unknown"}
                    or toc.get("completeness") not in {"verified_full", "excerpt", "unchecked"}):
            raise ValueError(f"Invalid TOC: {r['record_id']}")
    recomputed = m.summarize(persisted)
    if recomputed != summary["sources"]:
        raise ValueError("Summary differs from persisted rows")
    validation.update(
        jsonl_records=len(persisted), csv_records=len(csv_rows), unique_ids=len(actual),
        input_path_matches=args.workbook.resolve() == WORKBOOK.resolve(),
        input_sha256_matches=digest(WORKBOOK) == manifest["sha256"],
        statistics_recomputed=True,
        processed_all=True,
    )
    summary["validation"] = validation
    state = json.loads((output / "client-state.json").read_text(encoding="utf-8"))
    summary["source_suspensions"] = state.get("source_stops", {})
    summary["missing_reason_counts"] = dict(Counter(
        f"{source}:{r[source]['status']}" for r in rows if r["missing_fields"] for source in m.SOURCES
        if r[source]["status"] != "not_attempted"
    ))
    m.write_json(output / "summary.json", summary)
    return summary


def run_full(args, m):
    if args.workbook.resolve() != WORKBOOK.resolve():
        raise ValueError(f"Full input must be exactly {WORKBOOK}")
    if args.output.resolve() != OUTPUT.resolve():
        raise ValueError(f"Full output must be exactly {OUTPUT}")
    if args.sources.split(",") != list(m.SOURCES):
        raise ValueError("Full run must include all configured sources")
    reopen_phase6 = getattr(args, "reopen_phase6", False)
    phase6_original = {}
    if reopen_phase6:
        backup = OUTPUT.with_name(OUTPUT.name + "-backup-pre-phase6")
        hashes = json.loads((backup / "phase6-backup-manifest.json").read_text(encoding="utf-8"))
        for name, checksum in hashes.items():
            if digest(backup / name) != checksum:
                raise ValueError(f"Phase 6 backup checksum mismatch: {name}")
        phase6_original = {r["row"]: r for r in read_jsonl(backup / "metadata.jsonl")}
    population, books = m.read_sample(WORKBOOK, None, args.seed)
    if population != EXPECTED or len(books) != EXPECTED:
        raise ValueError(f"Expected {EXPECTED} input books, found {population}")
    output = args.output
    output.mkdir(parents=True, exist_ok=True)
    manifest_file = output / "input-manifest.json"
    fingerprint = digest(WORKBOOK)
    if manifest_file.exists():
        manifest = json.loads(manifest_file.read_text(encoding="utf-8"))
        if manifest["path"] != str(WORKBOOK.resolve()):
            raise ValueError("Checkpoint belongs to a different input file")
        if manifest["sha256"] != fingerprint:
            saved_input_file = output / "input.json"
            if not args.resume or not saved_input_file.exists():
                raise ValueError("Checkpoint belongs to a different input file")
            saved_books = json.loads(saved_input_file.read_text(encoding="utf-8"))
            core_fields = ("row", "catalog_id", "title", "isbn", "isbn_raw", "publisher", "year", "volume")
            if len(saved_books) != len(books) or any(
                tuple(a.get(field) for field in core_fields) != tuple(b.get(field) for field in core_fields)
                for a, b in zip(saved_books, books, strict=True)
            ):
                raise ValueError("Checkpoint belongs to a different input file")
            historical = manifest.setdefault("historical_sha256s", [])
            if manifest["sha256"] not in historical:
                historical.append(manifest["sha256"])
            manifest["sha256"] = fingerprint
            manifest["size_bytes"] = WORKBOOK.stat().st_size
            manifest["sha256_migrated_at"] = m.now()
            m.write_json(manifest_file, manifest)
        if not args.resume and not args.validate_only:
            raise ValueError("Output already initialized; use --resume")
    else:
        manifest = {"path": str(WORKBOOK.resolve()), "sha256": fingerprint,
                    "size_bytes": WORKBOOK.stat().st_size, "count": len(books),
                    "started_at": m.now(), "started_epoch": time.time()}
        m.write_json(manifest_file, manifest)
    m.write_json(output / "input.json", books)
    if args.sample_only:
        print(f"Validated full input: {len(books)} records, SHA256 {fingerprint}", flush=True)
        return
    rows = []
    by_key = {}
    for book in books:
        row = {**book, "publisher_name": book["publisher"],
               "record_id": f"{fingerprint[:16]}:excel:{book['row']}",
               "completed_sources": [], "processing_complete": False}
        row.update({source: m.empty_result() for source in m.SOURCES})
        by_key[key(book)] = row
        rows.append(row)
    journal = output / "progress.jsonl"
    events = read_jsonl(journal, repair=True)
    allowed_fingerprints = {fingerprint, *manifest.get("historical_sha256s", [])}
    for event in events:
        if event.get("input_sha256") not in allowed_fingerprints:
            raise ValueError("Journal input fingerprint mismatch")
        k = tuple(event["key"])
        if k not in by_key:
            raise ValueError(f"Unknown journal book: {k}")
        row = by_key[k]
        if event["event"] == "import":
            row.update(event["record"])
            row["record_id"] = f"{fingerprint[:16]}:excel:{row['row']}"
        elif event["event"] == "source":
            row[event["source"]] = event["result"]
            if event["source"] not in row["completed_sources"]:
                row["completed_sources"].append(event["source"])
        elif event["event"] == "complete":
            row["processing_complete"] = True
        elif event["event"] == "adapter_reset":
            row["processing_complete"] = False
            row["completed_sources"] = [s for s in row["completed_sources"] if s != event["source"]]
            row.setdefault("adapter_repairs", []).append(event["repair"])
    for row in rows:
        for source in m.SOURCES:
            row.setdefault(source, m.empty_result())
    state_file = output / "client-state.json"
    state = json.loads(state_file.read_text(encoding="utf-8")) if state_file.exists() else {}
    recovery = getattr(args, "recover_connection_refused", False)
    recovery_records = set()
    if recovery:
        # A fresh public robots request verifies connectivity without changing network settings.
        probe_url = "https://www.tup.com.cn/robots.txt"
        probe_sent_at = time.monotonic()
        probe = m.httpx.get(probe_url, timeout=15, follow_redirects=True,
                            headers={"User-Agent": "BookPath-metadata-pilot/2.0"})
        with (output / "recovery-probes.log").open("a", encoding="utf-8") as log:
            log.write(json.dumps({"time": m.now(), "url": probe_url, "status": probe.status_code}) + "\n")
        if probe.status_code != 200:
            raise ValueError(f"Connectivity probe failed: HTTP {probe.status_code}")
        repair_id = "connection_refused_recovery:" + m.now()
        for row in rows:
            assets = m.selected_assets(row)
            if assets["cover"] and assets["toc"]:
                continue
            for source in m.SOURCES:
                result = row[source]
                retryable = result["status"] in {"request_error", "source_suspended"} or any(
                    not assets[kind] and result.get(kind + "_status") == "request_error"
                    for kind in ("cover", "toc"))
                if retryable and "10061" in str(result.get("errors", [])):
                    row["processing_complete"] = False
                    row["completed_sources"] = [s for s in row["completed_sources"] if s != source]
                    row.setdefault("adapter_repairs", []).append(repair_id)
                    recovery_records.add(row["row"])
                    append_event(journal, {"event": "adapter_reset", "key": list(key(row)),
                                           "input_sha256": fingerprint, "source": source, "repair": repair_id})
        for host, reason in list(state.get("stopped_hosts", {}).items()):
            if reason[0] == "request_error" and "10061" in str(reason):
                del state["stopped_hosts"][host]
        for route, reason in list(state.get("source_stops", {}).items()):
            if "10061" in reason:
                del state["source_stops"][route]
                state.setdefault("source_failures", {})[route] = 0
        summary_file = output / "summary.json"
        if summary_file.exists():
            prior = json.loads(summary_file.read_text(encoding="utf-8"))
            prior["run_status"] = "recovering_connection_refused"
            prior.setdefault("validation", {})["processed_all"] = False
            prior["connection_recovery_records"] = len(recovery_records)
            m.write_json(summary_file, prior)
    # A controlled probe verified that old cached CSRF forms lacked the new session cookie.
    repair = "tup_session_form_v1"
    for row in rows:
        result = row["publisher"]
        if repair not in row.get("adapter_repairs", []) and "Tsinghua book search returned no JSON" in str(result.get("errors", [])):
            row["processing_complete"] = False
            row["completed_sources"] = [s for s in row["completed_sources"] if s != "publisher"]
            row.setdefault("adapter_repairs", []).append(repair)
            append_event(journal, {"event": "adapter_reset", "key": list(key(row)), "input_sha256": fingerprint,
                                   "source": "publisher", "repair": repair})
    for route, reason in list(state.get("source_stops", {}).items()):
        if route.startswith("publisher:清华大学出版") and "Tsinghua book search returned no JSON" in reason:
            del state["source_stops"][route]
            state.setdefault("source_failures", {})[route] = 0
    reopen_backfill = getattr(args, "reopen_backfill", False)
    backfill_records = set()
    if reopen_backfill:
        for cdn_host in ("cdn-tiny.ryjiaoyu.com", "cdn.ptpress.cn"):
            state.get("stopped_hosts", {}).pop(cdn_host, None)
        for transient_host in ("www.sanmin.com.tw", "cdnec.sanmin.com.tw", "www.phei.com.cn", "search.dangdang.com", "product.dangdang.com", "img.aijiaocai.com"):
            h_stop = state.get("stopped_hosts", {}).get(transient_host)
            if h_stop and h_stop[0] in {"request_error", "server_unavailable"}:
                del state["stopped_hosts"][transient_host]
        for route in list(state.get("source_stops", {})):
            if route in {"sanmin", "dangdang"} or route.startswith("publisher:电子工业"):
                del state["source_stops"][route]
                state.setdefault("source_failures", {})[route] = 0
        backfill_id = "backfill_v1"
        timeout_repair_id = "backfill_timeout_recovery_v2"
        for row in rows:
            assets = m.selected_assets(row)
            if assets["cover"] and assets["toc"]:
                continue
            reopened = []
            if backfill_id not in row.get("adapter_repairs", []):
                if not assets["cover"]:
                    for src in ("publisher", "epubit"):
                        if row[src].get("cover_status") == "access_restricted":
                            reopened.append(src)
                if row["publisher"]["status"] == "source_unconfigured" and "电子工业出版社" in m.publisher_key(row):
                    reopened.append("publisher")
                if row["sanmin"]["status"] == "source_suspended":
                    reopened.append("sanmin")
                if row["dangdang"]["status"] == "not_attempted":
                    reopened.append("dangdang")
                if reopened:
                    row["processing_complete"] = False
                    row["completed_sources"] = [s for s in row["completed_sources"] if s not in set(reopened)]
                    row.setdefault("adapter_repairs", []).append(backfill_id)
                    backfill_records.add(row["row"])
                    for src in dict.fromkeys(reopened):
                        append_event(journal, {"event": "adapter_reset", "key": list(key(row)),
                                               "input_sha256": fingerprint, "source": src, "repair": backfill_id})
            if timeout_repair_id not in row.get("adapter_repairs", []):
                t_reopened = [
                    src for src in ("publisher", "sanmin")
                    if (
                        row[src]["status"] in {"request_error", "server_unavailable"}
                        or (not assets["cover"] and row[src].get("cover_status") == "request_error")
                    )
                    and src in row["completed_sources"]
                ]
                if t_reopened:
                    row["processing_complete"] = False
                    row["completed_sources"] = [s for s in row["completed_sources"] if s not in set(t_reopened)]
                    row.setdefault("adapter_repairs", []).append(timeout_repair_id)
                    backfill_records.add(row["row"])
                    for src in t_reopened:
                        append_event(journal, {"event": "adapter_reset", "key": list(key(row)),
                                               "input_sha256": fingerprint, "source": src, "repair": timeout_repair_id})
        summary_file = output / "summary.json"
        if summary_file.exists() and backfill_records:
            prior = json.loads(summary_file.read_text(encoding="utf-8"))
            prior["run_status"] = "backfilling"
            prior.setdefault("validation", {})["processed_all"] = False
            prior["backfill_reopened_records"] = len(backfill_records)
            m.write_json(summary_file, prior)
    reopen_phase2 = getattr(args, "reopen_phase2", False)
    phase2_records = set()
    if reopen_phase2:
        for transient_host in (
            "www.sanmin.com.tw",
            "cdnec.sanmin.com.tw",
            "www.phei.com.cn",
            "www.xduph.com",
            "www.bitpress.com.cn",
            "service.buaapress.com.cn",
        ):
            h_stop = state.get("stopped_hosts", {}).get(transient_host)
            if h_stop and h_stop[0] != "access_restricted":
                del state["stopped_hosts"][transient_host]
        for route in list(state.get("source_stops", {})):
            if route == "sanmin" or route.startswith((
                "publisher:电子工业",
                "publisher:西安电子科技大学",
                "publisher:北京理工大学",
                "publisher:北京航空航天大学",
            )):
                del state["source_stops"][route]
        for route in list(state.get("source_failures", {})):
            if route == "sanmin" or route.startswith((
                "publisher:电子工业",
                "publisher:西安电子科技大学",
                "publisher:北京理工大学",
                "publisher:北京航空航天大学",
            )):
                state["source_failures"][route] = 0
        phase2_id = "phase2_reopen_v1"
        phase2_fix_id = "phase2_bitpress_buaa_fix_v1"
        new_pub_names = ("西安电子科技大学出版社", "北京理工大学出版社", "北京航空航天大学出版社")
        for row in rows:
            assets = m.selected_assets(row)
            if assets["cover"] and assets["toc"]:
                continue
            reopened = []
            repairs = row.get("adapter_repairs", [])
            pub_name = m.publisher_key(row)
            if phase2_id not in repairs:
                if (
                    row["sanmin"]["status"] in {"source_suspended", "request_error", "server_unavailable"}
                    or (not assets["cover"] and row["sanmin"].get("cover_status") == "request_error")
                ):
                    reopened.append("sanmin")
                if "电子工业出版社" in pub_name and row["publisher"]["status"] in {"request_error", "server_unavailable"}:
                    reopened.append("publisher")
                elif any(p in pub_name for p in new_pub_names) and row["publisher"]["status"] in {"source_unconfigured", "no_official_url"}:
                    reopened.append("publisher")
                if reopened:
                    row.setdefault("adapter_repairs", []).append(phase2_id)
            fix_reopened = []
            if phase2_fix_id not in repairs:
                if "北京理工大学出版社" in pub_name and row["publisher"]["status"] == "version_unverified":
                    fix_reopened.append("publisher")
                elif "北京航空航天大学出版社" in pub_name and row["publisher"]["status"] == "request_error":
                    fix_reopened.append("publisher")
                if fix_reopened:
                    row.setdefault("adapter_repairs", []).append(phase2_fix_id)
            all_reopened = list(dict.fromkeys([*reopened, *fix_reopened]))
            if all_reopened:
                row["processing_complete"] = False
                row["completed_sources"] = [s for s in row["completed_sources"] if s not in set(all_reopened)]
                phase2_records.add(row["row"])
                repair_tag = phase2_fix_id if fix_reopened and not reopened else phase2_id
                for src in all_reopened:
                    append_event(journal, {"event": "adapter_reset", "key": list(key(row)),
                                           "input_sha256": fingerprint, "source": src, "repair": repair_tag})
        summary_file = output / "summary.json"
        if summary_file.exists() and phase2_records:
            prior = json.loads(summary_file.read_text(encoding="utf-8"))
            prior["run_status"] = "phase2_backfilling"
            prior.setdefault("validation", {})["processed_all"] = False
            prior["phase2_reopened_records"] = len(phase2_records)
            m.write_json(summary_file, prior)
    reopen_phase3 = getattr(args, "reopen_phase3", False)
    phase3_records = set()
    if reopen_phase3:
        for transient_host in (
            "www.sanmin.com.tw",
            "cdnec.sanmin.com.tw",
            "www.phei.com.cn",
            "www.51eds.com",
            "www.sinobook.com.cn",
        ):
            h_stop = state.get("stopped_hosts", {}).get(transient_host)
            if h_stop and h_stop[0] != "access_restricted":
                del state["stopped_hosts"][transient_host]
        phase3_pub_prefixes = (
            "publisher:电子工业",
            "publisher:中国铁道",
            *(f"publisher:{name}" for name in m.SINOBOOK_PUBLISHERS),
        )
        for route in list(state.get("source_stops", {})):
            if route == "sanmin" or route.startswith(phase3_pub_prefixes):
                del state["source_stops"][route]
        for route in list(state.get("source_failures", {})):
            if route == "sanmin" or route.startswith(phase3_pub_prefixes):
                state["source_failures"][route] = 0
        phase3_id = "phase3_reopen_v1"
        for row in rows:
            assets = m.selected_assets(row)
            if assets["cover"] and assets["toc"]:
                continue
            repairs = row.get("adapter_repairs", [])
            if phase3_id in repairs:
                continue
            reopened = []
            if row["sanmin"]["status"] in {"request_error", "server_unavailable"}:
                reopened.append("sanmin")
            pub_name = m.publisher_key(row)
            if "电子工业出版社" in pub_name and row["publisher"]["status"] in {"request_error", "server_unavailable"}:
                reopened.append("publisher")
            elif ("中国铁道出版社" in pub_name or any(p in pub_name for p in m.SINOBOOK_PUBLISHERS)) and (
                row["publisher"]["status"] in {"source_unconfigured", "no_official_url"}
            ):
                reopened.append("publisher")
            if reopened:
                row["processing_complete"] = False
                row["completed_sources"] = [s for s in row["completed_sources"] if s not in set(reopened)]
                row.setdefault("adapter_repairs", []).append(phase3_id)
                phase3_records.add(row["row"])
                for src in dict.fromkeys(reopened):
                    append_event(journal, {"event": "adapter_reset", "key": list(key(row)),
                                           "input_sha256": fingerprint, "source": src, "repair": phase3_id})
        summary_file = output / "summary.json"
        if summary_file.exists() and phase3_records:
            prior = json.loads(summary_file.read_text(encoding="utf-8"))
            prior["run_status"] = "phase3_backfilling"
            prior.setdefault("validation", {})["processed_all"] = False
            prior["phase3_reopened_records"] = len(phase3_records)
            m.write_json(summary_file, prior)
    reopen_phase4 = getattr(args, "reopen_phase4", False)
    phase4_records = set()
    if reopen_phase4:
        h_stop = state.get("stopped_hosts", {}).get("www.buptpress.com")
        if h_stop and h_stop[0] != "access_restricted":
            del state["stopped_hosts"]["www.buptpress.com"]
        for route in list(state.get("source_stops", {})):
            if route.startswith("publisher:北京邮电"):
                del state["source_stops"][route]
        for route in list(state.get("source_failures", {})):
            if route.startswith("publisher:北京邮电"):
                state["source_failures"][route] = 0
        phase4_id = "phase4_reopen_v1"
        for row in rows:
            assets = m.selected_assets(row)
            if assets["cover"] and assets["toc"]:
                continue
            repairs = row.get("adapter_repairs", [])
            if phase4_id in repairs:
                continue
            pub_name = m.publisher_key(row)
            if "北京邮电大学出版社" in pub_name and row["publisher"]["status"] in {"source_unconfigured", "no_official_url"}:
                row["processing_complete"] = False
                row["completed_sources"] = [s for s in row["completed_sources"] if s != "publisher"]
                row.setdefault("adapter_repairs", []).append(phase4_id)
                phase4_records.add(row["row"])
                append_event(journal, {"event": "adapter_reset", "key": list(key(row)),
                                       "input_sha256": fingerprint, "source": "publisher", "repair": phase4_id})
        summary_file = output / "summary.json"
        if summary_file.exists() and phase4_records:
            prior = json.loads(summary_file.read_text(encoding="utf-8"))
            prior["run_status"] = "phase4_backfilling"
            prior.setdefault("validation", {})["processed_all"] = False
            prior["phase4_reopened_records"] = len(phase4_records)
            m.write_json(summary_file, prior)
    reopen_phase5 = getattr(args, "reopen_phase5", False)
    phase5_records = set()
    if reopen_phase5:
        for transient_host in (
            "api.pup.cn",
            "www.cip.com.cn",
            "www.ptpress.com.cn",
            "www.crup.com.cn",
            "www.phei.com.cn",
            "www.tup.com.cn",
            "www.xduph.com",
        ):
            h_stop = state.get("stopped_hosts", {}).get(transient_host)
            if h_stop and h_stop[0] != "access_restricted":
                del state["stopped_hosts"][transient_host]
        phase5_route_prefixes = (
            "publisher:北京大学",
            "publisher:化学工业",
            "publisher:人民邮电",
            "publisher:中国人民大学",
            "publisher:电子工业",
            "publisher:清华",
            "publisher:西安电子科技",
        )
        for route in list(state.get("source_stops", {})):
            if route.startswith(phase5_route_prefixes):
                del state["source_stops"][route]
        for route in list(state.get("source_failures", {})):
            if route.startswith(phase5_route_prefixes):
                state["source_failures"][route] = 0
        phase5_id = "phase5_reopen_v1"
        for row in rows:
            assets = m.selected_assets(row)
            if assets["cover"] and assets["toc"]:
                continue
            repairs = row.get("adapter_repairs", [])
            if phase5_id in repairs:
                continue
            pub_name = m.publisher_key(row)
            raw_pub = (row.get("publisher_name") or "").strip()
            should_reopen = False
            if any(p in pub_name for p in ("北京大学出版社", "化学工业出版社", "中国人民大学出版社", "人民邮电出版社")):
                should_reopen = True
            elif (
                any(p in pub_name for p in ("电子工业出版社", "清华大学出版社", "西安电子科技大学出版社"))
                and not assets["toc"]
                and row["publisher"]["status"] == "matched"
            ):
                should_reopen = True
            elif (
                raw_pub.endswith((",", "，"))
                and any(p in pub_name for p in m.NATIVE_PUBLISHERS)
                and row["publisher"]["status"] == "source_unconfigured"
            ):
                should_reopen = True
            if should_reopen:
                row["processing_complete"] = False
                row["completed_sources"] = [s for s in row["completed_sources"] if s != "publisher"]
                row.setdefault("adapter_repairs", []).append(phase5_id)
                phase5_records.add(row["row"])
                append_event(journal, {"event": "adapter_reset", "key": list(key(row)),
                                       "input_sha256": fingerprint, "source": "publisher", "repair": phase5_id})
        summary_file = output / "summary.json"
        if summary_file.exists() and phase5_records:
            prior = json.loads(summary_file.read_text(encoding="utf-8"))
            prior["run_status"] = "phase5_backfilling"
            prior.setdefault("validation", {})["processed_all"] = False
            prior["phase5_reopened_records"] = len(phase5_records)
            m.write_json(summary_file, prior)
    phase6_records = set()
    if reopen_phase6:
        import book_metadata_phase6 as phase6

        admitted_file = ROOT / "outputs/book-metadata-phase6-pilot-20261208/accepted-sources.json"
        admitted = {}
        if admitted_file.exists():
            admitted = json.loads(admitted_file.read_text(encoding="utf-8"))
            if not set(admitted).issubset(set(phase6.NEW_PUBLISHERS)):
                raise ValueError("Unknown Phase 6 admission publisher")
            for item in admitted.values():
                if not item.get("validated") or digest(ROOT / item["pilot_results"]) != item["pilot_sha256"]:
                    raise ValueError("Phase 6 pilot admission is unverified or stale")
        for row in rows:
            original = phase6_original[row["row"]]
            official = row["publisher"]
            if official.get("upgrade_notes", {}).get("phase") == phase6.TAG:
                if not phase6.upgrade_reason(original["toc"], official.get("toc"), official):
                    official["rejected_upgrade_notes"] = official.pop("upgrade_notes")
                    official["toc"] = original["publisher"].get("toc")
                    append_event(journal, {"event": "source", "key": list(key(row)),
                                          "input_sha256": fingerprint, "source": "publisher", "result": official})
            assets = m.selected_assets(row)
            new_gap = any(m.publisher_key(row).startswith(p) for p in admitted) and not (assets["cover"] and assets["toc"])
            candidate = phase6.eligible(original, m) or new_gap
            if candidate and phase6.TAG not in row.get("adapter_repairs", []):
                row["processing_complete"] = False
                row["completed_sources"] = [s for s in row["completed_sources"] if s != "publisher"]
                row.setdefault("adapter_repairs", []).append(phase6.TAG)
                append_event(journal, {"event": "adapter_reset", "key": list(key(row)),
                                      "input_sha256": fingerprint, "source": "publisher", "repair": phase6.TAG})
            if candidate and not row.get("processing_complete"):
                phase6_records.add(row["row"])
            for source in m.SOURCES:
                result, _ = phase6.repair_source(row[source], m)
                if result != row[source]:
                    row[source] = result
                    append_event(journal, {"event": "source", "key": list(key(row)),
                                          "input_sha256": fingerprint, "source": source, "result": result})
    imported = {origin for r in rows for origin in r.get("reuse_origins", [])}
    for origin in args.reuse_from:
        origin = origin.resolve()
        if str(origin) in imported:
            continue
        if origin == output.resolve():
            raise ValueError("Reuse directory must differ from output")
        source_summary = json.loads((origin / "summary.json").read_text(encoding="utf-8"))
        previous_manifest = json.loads((origin / "sample.json").read_text(encoding="utf-8"))
        old_rows = read_jsonl(origin / "metadata.jsonl")
        if {key(b) for b in previous_manifest} != {key(r) for r in old_rows}:
            raise ValueError("Reuse sample and metadata disagree")
        for old in old_rows:
            if key(old) not in by_key:
                raise ValueError(f"Reuse book not in mandated Excel: {key(old)}")
            row = by_key[key(old)]
            import_assets(row, old, origin, output, m)
            append_event(journal, {"event": "import", "key": list(key(row)), "input_sha256": fingerprint, "record": row})
        target_cache = output / "cache"
        target_cache.mkdir(exist_ok=True)
        for file in (origin / "cache").glob("*"):
            if file.is_file() and file.suffix in (".bin", ".json") and not (target_cache / file.name).exists():
                shutil.copyfile(file, target_cache / file.name)
        for host, reason in source_summary.get("stopped_hosts", {}).items():
            if reason[0] == "access_restricted":
                state.setdefault("stopped_hosts", {})[host] = reason
    client = m.CachedClient(output, args.interval)
    if recovery:
        client.last_request["www.tup.com.cn"] = probe_sent_at
    client.counts.update(state.get("network", {}))
    client.stopped_hosts.update(state.get("stopped_hosts", {}))
    original_request = client.request

    state_lock = threading.RLock()
    source_failures = state.get("source_failures", {})
    source_stops = state.get("source_stops", {})
    source_cooldown_until = {}
    source_cooldown_count = {}
    cooldown_seconds = getattr(args, "cooldown_seconds", 60.0)

    def save_state():
        with state_lock:
            m.write_json(state_file, {"network": dict(client.counts), "stopped_hosts": dict(client.stopped_hosts),
                                      "source_failures": source_failures, "source_stops": source_stops})

    def durable_request(method, url, **kwargs):
        try:
            return original_request(method, url, **kwargs)
        finally:
            save_state()

    client.request = durable_request
    save_state()
    urls = json.loads(args.urls.read_text(encoding="utf-8-sig")) if args.urls else {}
    def report(value):
        line = json.dumps(value, ensure_ascii=False)
        with (output / "run.log").open("a", encoding="utf-8") as log:
            log.write(line + "\n")
        if value.get("event") != "progress":
            print(line, flush=True)

    # An older adapter did not recognize English publisher aliases.
    for row in rows:
        assets = m.selected_assets(row)
        if (row["publisher"]["status"] == "source_unconfigured"
                and row["publisher_name"].casefold().startswith("china machine press")
                and not (assets["cover"] and assets["toc"])):
            row["completed_sources"] = [s for s in row["completed_sources"] if s != "publisher"]
            row["processing_complete"] = False
    report({"event": "start", **manifest, "restored_complete": sum(r.get("processing_complete", False) for r in rows)})
    if recovery:
        report({"event": "recovery_start", "records_reopened": len(recovery_records), "time": m.now()})
    if reopen_backfill:
        report({"event": "backfill_start", "records_reopened": len(backfill_records), "time": m.now()})
    if reopen_phase2:
        report({"event": "phase2_start", "records_reopened": len(phase2_records), "time": m.now()})
    if reopen_phase3:
        report({"event": "phase3_start", "records_reopened": len(phase3_records), "time": m.now()})
    if reopen_phase4:
        report({"event": "phase4_start", "records_reopened": len(phase4_records), "time": m.now()})
    if reopen_phase5:
        report({"event": "phase5_start", "records_reopened": len(phase5_records), "time": m.now()})
    if reopen_phase6:
        report({"event": "phase6_start", "records_reopened": len(phase6_records), "time": m.now()})

    def process_book(row, book):
        def source_order():
            yield "publisher"
            decorate(row, m)
            textbook = m.re.search(r"教材|教程|实训|项目|大学|基础|导论|程序设计", book["title"])
            broad = ["aijiaocai", "sanmin"] if textbook or row["cover"] else ["sanmin", "aijiaocai"]
            yield from [*broad, "ituring", "epubit", "tenlong", "dangdang"]

        for source in source_order():
            decorate(row, m)
            needs = {k for k in ("cover", "toc") if not row[k]}
            upgrading = (reopen_phase6 and row["row"] in phase6_records and source == "publisher"
                         and phase6.eligible(phase6_original[row["row"]], m))
            if upgrading:
                needs.add("toc")
            if not needs:
                break
            if source in row["completed_sources"]:
                continue
            route = source + (":" + m.publisher_key(book) if source == "publisher" else "")
            while True:
                with state_lock:
                    stop = source_stops.get(route)
                    wait_until = source_cooldown_until.get(route, 0.0)
                if stop:
                    break
                remaining = wait_until - time.monotonic()
                if remaining <= 0:
                    break
                time.sleep(min(remaining, 5.0))
            try:
                if stop:
                    result = {**m.empty_result("source_suspended"), "errors": [stop], "checked_at": m.now()}
                else:
                    requested = {**book, "title": book["title"] + (" " + book["volume"] if book["volume"] else "")}
                    previous = copy.deepcopy(row[source])
                    if upgrading:
                        previous["toc"] = None
                    result = m.collect(client, requested, source, output, urls, previous=previous, needs=needs)
            except Exception as error:
                result = copy.deepcopy(row[source])
                result.update(status="parse_error", checked_at=m.now())
                result.setdefault("errors", []).append(f"{type(error).__name__}: {error}")
            if upgrading:
                old_toc = phase6_original[row["row"]]["toc"]
                reason = phase6.upgrade_reason(old_toc, result.get("toc"), result)
                if reason:
                    result["previous_toc"] = copy.deepcopy(old_toc)
                    result["upgrade_notes"] = {"phase": phase6.TAG, "reason": reason,
                                               "old_chars": len(old_toc["text"]),
                                               "new_chars": len(result["toc"]["text"])}
                    result["toc"].setdefault("previous_text", old_toc["text"])
                else:
                    result["phase6_upgrade_rejected"] = True
                    result["toc"] = row[source].get("toc")
            for kind in ("cover", "toc"):
                if row[source].get(kind) and not result.get(kind):
                    result[kind] = row[source][kind]
            if result.get("toc"):
                result["toc"]["text"] = m.re.sub(r"<br\s*/?>", "\n", result["toc"]["text"], flags=m.re.I).replace("__eol__", "\n")
                quality = m.toc_record(result["toc"]["text"], result["toc"].get("url"))
                result["toc"].setdefault("level", quality["level"])
                result["toc"].setdefault("completeness", quality["completeness"])
            row[source] = result
            row["completed_sources"].append(source)
            append_event(journal, {"event": "source", "key": list(key(row)), "input_sha256": fingerprint,
                                   "source": source, "result": result})
            with state_lock:
                if result["status"] in {"request_error", "parse_error", "unexpected_response", "server_unavailable"}:
                    source_failures[route] = source_failures.get(route, 0) + 1
                    if source_failures[route] >= 3:
                        c_count = source_cooldown_count.get(route, 0) + 1
                        source_cooldown_count[route] = c_count
                        if c_count >= 4:
                            source_stops[route] = "Repeated source failures after cooldown: " + "; ".join(result.get("errors", []))[:1000]
                        else:
                            source_failures[route] = 0
                            source_cooldown_until[route] = time.monotonic() + cooldown_seconds
                            for h in m.TRANSIENT_RETRY_HOSTS:
                                if h in client.stopped_hosts and client.stopped_hosts[h][0] != "access_restricted":
                                    del client.stopped_hosts[h]
                elif result["status"] != "source_suspended":
                    source_failures[route] = 0
                    source_cooldown_count[route] = 0
                save_state()
        return row

    try:
        if not args.validate_only:
            completed = sum(r.get("processing_complete", False) for r in rows)
            pass_processed = 0
            pass_pending = len(rows) - completed
            workers = max(1, min(8, getattr(args, "workers", 8)))
            with ThreadPoolExecutor(max_workers=workers) as pool:
                futures = {pool.submit(process_book, row, book): row for row, book in zip(rows, books, strict=True) if not row.get("processing_complete")}
                for future in as_completed(futures):
                    try:
                        row = future.result()
                        row["processing_complete"] = True
                        decorate(row, m)
                        append_event(journal, {"event": "complete", "key": list(key(row)), "input_sha256": fingerprint})
                        completed += 1
                        pass_processed += 1
                        if completed % 10 == 0:
                            value = progress(output, rows, client, m, manifest)
                            if recovery:
                                value.update(pass_processed=pass_processed, pass_pending=pass_pending,
                                             run_mode="connection_refused_recovery")
                            elif reopen_phase2:
                                value.update(pass_processed=pass_processed, pass_pending=pass_pending,
                                             run_mode="phase2_backfill")
                            elif reopen_phase3:
                                value.update(pass_processed=pass_processed, pass_pending=pass_pending,
                                             run_mode="phase3_backfill")
                            if recovery:
                                event = "recovery_milestone" if pass_processed % 500 == 0 else "progress"
                            elif reopen_phase2:
                                event = "phase2_milestone" if pass_processed % 500 == 0 else "progress"
                            elif reopen_phase3:
                                event = "phase3_milestone" if pass_processed % 500 == 0 else "progress"
                            else:
                                event = "milestone" if completed % 500 == 0 else "progress"
                            report({"event": event, **value})
                        elif (recovery or reopen_phase2 or reopen_phase3) and pass_processed % 500 == 0:
                            value = progress(output, rows, client, m, manifest)
                            mode = (
                                "connection_refused_recovery"
                                if recovery
                                else "phase2_backfill"
                                if reopen_phase2
                                else "phase3_backfill"
                            )
                            milestone_event = (
                                "recovery_milestone"
                                if recovery
                                else "phase2_milestone"
                                if reopen_phase2
                                else "phase3_milestone"
                            )
                            value.update(
                                pass_processed=pass_processed,
                                pass_pending=pass_pending,
                                run_mode=mode,
                            )
                            report({"event": milestone_event, **value})
                    except Exception as error:
                        report({"event": "fatal", "row": futures[future]["row"], "error": str(error), "traceback": traceback.format_exc()})
                        for pending in futures:
                            pending.cancel()
                        raise
            progress(output, rows, client, m, manifest)
        summary = finish(output, rows, books, client, manifest, args, m)
        report({"event": "finished", "processed": summary["processed_count"], "counts": summary["sources"]["combined"], "validation": summary["validation"]})
    finally:
        client.close()
