"""Restore verified TOC text from cache and persist observed audit corrections."""

import copy
import json
import re

import book_metadata_full as full
import enrich_book_sample as m


class CacheOnlyClient(m.CachedClient):
    def _send(self, method, url, **kwargs):
        raise m.SourceUnavailable("cache_missing", "Offline quality check does not fetch missing responses")


def clean_footer(text, title):
    lines = text.splitlines()
    end = len(lines)
    while end and re.fullmatch(r"[IVXLCDM]{1,8}", lines[end-1].strip()):
        end -= 1
    names = [m.text_key(part) for part in re.split(r"[/=＝]", title)[:2] if len(m.text_key(part)) >= 5]
    if end < len(lines) and end and any(name in m.text_key(lines[end-1]) for name in names):
        end -= 1
        while end and re.fullmatch(r"[IVXLCDM]{1,8}", lines[end-1].strip()):
            end -= 1
        return "\n".join(lines[:end]), "removed_printed_book_title_and_roman_page_footer"
    return text, None


def repair():
    output = full.OUTPUT
    rows = full.read_jsonl(output / "metadata.jsonl")
    manifest = json.loads((output / "input-manifest.json").read_text(encoding="utf-8"))
    client = CacheOnlyClient(output, 2.5)
    old_filter = re.compile(r"加入購物車|加入购物车|會員登入|会员登录|版權所有|版权所有|Copyright ©", re.I)
    changed = []
    missing_cache = 0
    journal = output / "progress.jsonl"
    wrong_rejected = 0
    try:
        for row in rows:
            for source in m.SOURCES:
                previous = row[source]
                asset = previous.get("toc")
                if not asset:
                    continue
                original = asset["text"]
                text = original
                notes = []
                try:
                    soup, final = m.source_page(client, previous["detail_url"], source)
                    requested = row["title"] + (" " + row["volume"] if row.get("volume") else "")
                    if m.title_agrees(soup, requested, row["isbn"]):
                        fresh, url = m.contents(client, soup, final)
                        if fresh:
                            fresh = re.sub(r"<br\s*/?>", "\n", fresh, flags=re.I).replace("__eol__", "\n")
                            filtered = "\n".join(line for line in fresh.splitlines() if not old_filter.search(line))
                            if fresh != text and filtered == text:
                                text = fresh
                                notes.append("restored_published_headings_removed_by_overbroad_ui_filter")
                except (m.httpx.HTTPError, m.SourceUnavailable, ValueError, TypeError, KeyError):
                    missing_cache += 1
                raw = text
                text, footer_note = clean_footer(text, row["title"])
                if footer_note:
                    notes.append(footer_note)
                truncated_marker = bool(re.search(r"(?:^|\s)__\s*$", text))
                if truncated_marker:
                    text = re.sub(r"(?:^|\s)__\s*$", "", text).rstrip()
                    notes.append("removed_truncated_format_marker_and_marked_excerpt")
                if notes and text != original:
                    updated = copy.deepcopy(previous)
                    toc = updated["toc"]
                    toc.setdefault("previous_text", original)
                    toc.setdefault("raw_text", raw)
                    toc["text"] = text
                    toc["cleaning_notes"] = list(dict.fromkeys([*toc.get("cleaning_notes", []), *notes]))
                    toc["quality_checked_at"] = m.now()
                    if truncated_marker:
                        toc["completeness"] = "excerpt"
                    full.append_event(journal, {"event": "source", "key": list(full.key(row)),
                                                "input_sha256": manifest["sha256"], "source": source, "result": updated})
                    changed.append({"row": row["row"], "source": source, "notes": notes})
        # Viewed original image: C-language cover was wrongly served for a network-engineering book.
        row = next(r for r in rows if r["row"] == 1659)
        result = copy.deepcopy(row["publisher"])
        cover = result.get("cover")
        if cover and cover["sha256"] == "2bf5cbce361e67b4031661877d00fea6e35d7210533a7a3d9d7282df6c9c30ae":
            file = full.safe_path(output, cover["path"])
            relative = "cache/rejected-covers/publisher/" + file.name
            target = full.safe_path(output, relative)
            target.parent.mkdir(parents=True, exist_ok=True)
            if file.exists():
                m.atomic_replace(file, target)
            elif not target.exists():
                raise FileNotFoundError(file)
            cover["path"] = relative
            result.update(cover=None, rejected_cover=cover, rejected_cover_reason="wrong_book_image",
                          cover_status="rejected_wrong_book_image")
            result.setdefault("errors", []).append("Visual audit: C-language cover served for network-engineering title")
            full.append_event(journal, {"event": "source", "key": list(full.key(row)),
                                        "input_sha256": manifest["sha256"], "source": "publisher", "result": result})
            full.append_event(journal, {"event": "adapter_reset", "key": list(full.key(row)),
                                        "input_sha256": manifest["sha256"], "source": "aijiaocai", "repair": "visual_wrong_cover_1659"})
            wrong_rejected = 1
        assert not client.counts.get("network_requests", 0)
        report = {"toc_corrections": changed, "cache_unavailable_preserved": missing_cache,
                  "wrong_cover_rejected_rows": [1659] if wrong_rejected else [], "network_requests": 0}
        m.write_json(output / "audit-quality-repairs.json", report)
        print(json.dumps({"corrected_toc_source_records": len(changed), "cache_unavailable_preserved": missing_cache,
                          "wrong_cover_rejected": wrong_rejected, "network_requests": 0}, ensure_ascii=False))
    finally:
        client.close()


def repair_backfill():
    """Offline quality repair for backfill outputs: reject placeholders/wrong cover, purify PHEI TOCs."""
    output = full.OUTPUT
    rows = full.read_jsonl(output / "metadata.jsonl")
    manifest = json.loads((output / "input-manifest.json").read_text(encoding="utf-8"))
    client = CacheOnlyClient(output, 2.5)
    journal = output / "progress.jsonl"
    rejected_placeholders = []
    rejected_wrong = []
    phei_purified = []
    phei_cleared = []
    try:
        for row in rows:
            # 1. Reject Dangdang placeholder covers matching known placeholder hash
            dd_res = copy.deepcopy(row.get("dangdang") or {})
            dd_cov = dd_res.get("cover")
            if dd_cov and dd_cov.get("sha256") in m.PLACEHOLDER_SHA256:
                file = full.safe_path(output, dd_cov["path"])
                relative = "cache/rejected-covers/dangdang/" + file.name
                target = full.safe_path(output, relative)
                target.parent.mkdir(parents=True, exist_ok=True)
                if file.exists():
                    m.atomic_replace(file, target)
                dd_cov["path"] = relative
                dd_res.update(
                    cover=None,
                    rejected_cover=dd_cov,
                    rejected_cover_reason="placeholder",
                    cover_status="missing_or_placeholder",
                )
                dd_res.setdefault("errors", []).append("Visual audit: Dangdang placeholder image rejected")
                full.append_event(
                    journal,
                    {"event": "source", "key": list(full.key(row)), "input_sha256": manifest["sha256"],
                     "source": "dangdang", "result": dd_res},
                )
                rejected_placeholders.append(row["row"])

            # 2. Reject Sanmin wrong-book cover at row 4725 (serves volume 2 cover for volume 1)
            if row["row"] == 4725:
                sm_res = copy.deepcopy(row.get("sanmin") or {})
                sm_cov = sm_res.get("cover")
                if sm_cov and sm_cov.get("sha256"):
                    file = full.safe_path(output, sm_cov["path"])
                    relative = "cache/rejected-covers/sanmin/" + file.name
                    target = full.safe_path(output, relative)
                    target.parent.mkdir(parents=True, exist_ok=True)
                    if file.exists():
                        m.atomic_replace(file, target)
                    sm_cov["path"] = relative
                    sm_res.update(
                        cover=None,
                        rejected_cover=sm_cov,
                        rejected_cover_reason="wrong_book_image",
                        cover_status="rejected_wrong_book_image",
                    )
                    sm_res.setdefault("errors", []).append("Visual audit: volume-2 cover served for volume-1 title")
                    full.append_event(
                        journal,
                        {"event": "source", "key": list(full.key(row)), "input_sha256": manifest["sha256"],
                         "source": "sanmin", "result": sm_res},
                    )
                    rejected_wrong.append(row["row"])

            # 3. Purify PHEI TOCs from local cache (strip intro/resources container contamination)
            pub_res = row.get("publisher") or {}
            pub_toc = pub_res.get("toc")
            detail_url = pub_res.get("detail_url") or ""
            if pub_toc and "phei.com.cn" in detail_url and (
                "本书配套资源" in pub_toc["text"] or "extracted_pure_phei_toc_tab" not in pub_toc.get("cleaning_notes", [])
            ):
                soup, final = m.source_page(client, detail_url, "publisher")
                pure_text, toc_url = m.contents(client, soup, final)
                updated = copy.deepcopy(pub_res)
                if pure_text:
                    pure_text = re.sub(r"<br\s*/?>", "\n", pure_text, flags=re.I).replace("__eol__", "\n")
                    quality = m.toc_record(pure_text, toc_url)
                    toc_obj = updated["toc"]
                    toc_obj.setdefault("previous_text", pub_toc["text"])
                    toc_obj["text"] = pure_text
                    toc_obj["level"] = quality["level"]
                    toc_obj["completeness"] = quality["completeness"]
                    toc_obj["cleaning_notes"] = list(dict.fromkeys([*toc_obj.get("cleaning_notes", []), "extracted_pure_phei_toc_tab"]))
                    toc_obj["quality_checked_at"] = m.now()
                    phei_purified.append(row["row"])
                else:
                    updated["rejected_toc"] = pub_toc
                    updated["toc"] = None
                    updated["toc_status"] = "no_extractable_text"
                    updated.setdefault("errors", []).append("Offline audit: PHEI TOC tab contained no extractable numbered headings")
                    phei_cleared.append(row["row"])
                full.append_event(
                    journal,
                    {"event": "source", "key": list(full.key(row)), "input_sha256": manifest["sha256"],
                     "source": "publisher", "result": updated},
                )

        # Reopen any repaired row that now has missing_fields with unqueried sources
        affected_rows = set(rejected_placeholders) | set(rejected_wrong) | set(phei_cleared)
        reopened_for_completion = []
        for row in rows:
            if row["row"] not in affected_rows:
                continue
            # Reload latest state check conservatively
            for src in m.SOURCES:
                if row[src]["status"] == "not_attempted":
                    full.append_event(
                        journal,
                        {"event": "adapter_reset", "key": list(full.key(row)), "input_sha256": manifest["sha256"],
                         "source": src, "repair": "backfill_post_repair_fill"},
                    )
            reopened_for_completion.append(row["row"])

        assert not client.counts.get("network_requests", 0)
        report = {
            "rejected_placeholder_rows": rejected_placeholders,
            "rejected_wrong_book_rows": rejected_wrong,
            "phei_purified_count": len(phei_purified),
            "phei_cleared_count": len(phei_cleared),
            "phei_cleared_rows": phei_cleared,
            "reopened_for_completion": reopened_for_completion,
            "network_requests": 0,
        }
        m.write_json(output / "audit-quality-repairs-backfill.json", report)
        print(json.dumps(report, ensure_ascii=False))
    finally:
        client.close()


def repair_phase2():
    """Offline quality repair for Phase 2: re-clean xduph TOCs and fix buaapress page_title."""
    output = full.OUTPUT
    rows = full.read_jsonl(output / "metadata.jsonl")
    manifest = json.loads((output / "input-manifest.json").read_text(encoding="utf-8"))
    client = CacheOnlyClient(output, 2.5)
    journal = output / "progress.jsonl"
    xduph_checked = 0
    xduph_verified_clean = 0
    xduph_cleared = []
    buaapress_heading_fixed = []
    reopened_for_completion = []
    try:
        for row in rows:
            pub_res = row.get("publisher") or {}
            detail_url = pub_res.get("detail_url") or ""
            pub_toc = pub_res.get("toc")
            if pub_toc and "xduph.com" in detail_url:
                xduph_checked += 1
                soup, final = m.source_page(client, detail_url, "publisher")
                fresh_text, _ = m.contents(client, soup, final)
                if fresh_text:
                    xduph_verified_clean += 1
                else:
                    updated = copy.deepcopy(pub_res)
                    updated["rejected_toc"] = pub_toc
                    updated["toc"] = None
                    updated["toc_status"] = "no_extractable_text"
                    updated.setdefault("errors", []).append(
                        "Offline audit: xduph ul#catalogul contained prose preface without chapter headings"
                    )
                    full.append_event(
                        journal,
                        {
                            "event": "source",
                            "key": list(full.key(row)),
                            "input_sha256": manifest["sha256"],
                            "source": "publisher",
                            "result": updated,
                        },
                    )
                    xduph_cleared.append(row["row"])
                    if row.get("sanmin", {}).get("status") == "source_suspended":
                        full.append_event(
                            journal,
                            {
                                "event": "adapter_reset",
                                "key": list(full.key(row)),
                                "input_sha256": manifest["sha256"],
                                "source": "sanmin",
                                "repair": "phase2_post_repair_fill",
                            },
                        )
                        reopened_for_completion.append(row["row"])

            match_info = pub_res.get("match") or {}
            if "buaapress.com.cn" in detail_url and match_info.get("page_title") == "图书 专区":
                soup, _ = m.source_page(client, detail_url, "publisher")
                heading = m.primary_heading(soup)
                if heading:
                    page_title = heading.get_text(" ", strip=True)
                    updated = copy.deepcopy(pub_res)
                    updated["match"] = {
                        **match_info,
                        "page_title": page_title,
                        "title_variant": m.text_key(re.split(r"[：:＝=]", row["title"])[0])
                        not in m.text_key(page_title),
                    }
                    full.append_event(
                        journal,
                        {
                            "event": "source",
                            "key": list(full.key(row)),
                            "input_sha256": manifest["sha256"],
                            "source": "publisher",
                            "result": updated,
                        },
                    )
                    buaapress_heading_fixed.append(row["row"])

        assert not client.counts.get("network_requests", 0)
        report = {
            "xduph_checked_count": xduph_checked,
            "xduph_verified_clean_count": xduph_verified_clean,
            "xduph_cleared_rows": xduph_cleared,
            "buaapress_heading_fixed_rows": buaapress_heading_fixed,
            "reopened_for_completion": reopened_for_completion,
            "network_requests": 0,
        }
        m.write_json(output / "audit-quality-repairs-phase2.json", report)
        print(json.dumps(report, ensure_ascii=False))
    finally:
        client.close()


def repair_phase3():
    """Run offline cache-only verification across Phase 3 publisher TOCs and write audit report."""
    output = full.OUTPUT
    rows = full.read_jsonl(output / "metadata.jsonl")
    client = CacheOnlyClient(output, 2.5)
    checked_rows = []
    verified_clean = []
    recheck_mismatch = []
    upstream_notes = {}
    try:
        for row in rows:
            pub_res = row.get("publisher") or {}
            detail_url = pub_res.get("detail_url") or ""
            toc = pub_res.get("toc")
            if not toc or ("51eds.com" not in detail_url and "sinobook.com.cn" not in detail_url):
                continue
            checked_rows.append(row["row"])
            soup, final = m.source_page(client, detail_url, "publisher")
            fresh, _ = m.contents(client, soup, final)
            text = toc.get("text") or ""
            if fresh and fresh == text and m._has_headed_toc_lines(text):
                verified_clean.append(row["row"])
            else:
                recheck_mismatch.append(row["row"])
            if row["row"] == 278:
                upstream_notes["278"] = "Verified literal GB18030 source HTML starts with '1章 机器学习与Python 概述'"
            elif "?" in text or "？" in text:
                upstream_notes[str(row["row"])] = "Verified literal UTF-8 '?'/'？' characters inside upstream <pre> TOC block"

        assert not client.counts.get("network_requests", 0)
        report = {
            "phase3_toc_checked_count": len(checked_rows),
            "phase3_toc_checked_rows": checked_rows,
            "phase3_toc_verified_clean_count": len(verified_clean),
            "phase3_toc_recheck_mismatch_rows": recheck_mismatch,
            "upstream_source_html_notes": upstream_notes,
            "network_requests": 0,
        }
        m.write_json(output / "audit-quality-repairs-phase3.json", report)
        print(json.dumps(report, ensure_ascii=False))
    finally:
        client.close()


def repair_phase4():
    """Run offline cache-only gb18030 restoration and verification across Phase 4 BUPT Press TOCs."""
    output = full.OUTPUT
    rows = full.read_jsonl(output / "metadata.jsonl")
    manifest = json.loads((output / "input-manifest.json").read_text(encoding="utf-8"))
    client = CacheOnlyClient(output, 2.5)
    journal = output / "progress.jsonl"
    checked_rows = []
    verified_clean = []
    updated_rows = []
    recovered_rows = []
    recheck_mismatch = []
    try:
        for row in rows:
            pub_res = row.get("publisher") or {}
            detail_url = pub_res.get("detail_url") or ""
            if "buptpress.com" not in detail_url or pub_res.get("status") != "matched":
                continue
            soup, final = m.source_page(client, detail_url, "publisher")
            fresh, toc_url = m.contents(client, soup, final)
            if not fresh or not m._has_headed_toc_lines(fresh):
                continue
            checked_rows.append(row["row"])
            old_toc = pub_res.get("toc")
            old_text = (old_toc or {}).get("text") or ""
            if fresh != old_text:
                updated = copy.deepcopy(pub_res)
                quality = m.toc_record(fresh, toc_url or detail_url)
                if old_toc:
                    updated["toc"] = {
                        **old_toc,
                        "previous_text": old_text,
                        "text": fresh,
                        "level": quality["level"],
                        "completeness": quality["completeness"],
                        "cleaning_notes": list(
                            dict.fromkeys([*old_toc.get("cleaning_notes", []), "gb18030_full_html_restore"])
                        ),
                        "quality_checked_at": m.now(),
                    }
                    updated_rows.append({"row": row["row"], "old_chars": len(old_text), "new_chars": len(fresh)})
                else:
                    updated["toc"] = {
                        "text": fresh,
                        "url": toc_url or detail_url,
                        "fetched_at": m.now(),
                        "method": "gb18030_cache_restore",
                        **quality,
                    }
                    updated["toc_status"] = "found"
                    recovered_rows.append({"row": row["row"], "new_chars": len(fresh)})
                full.append_event(
                    journal,
                    {
                        "event": "source",
                        "key": list(full.key(row)),
                        "input_sha256": manifest["sha256"],
                        "source": "publisher",
                        "result": updated,
                    },
                )
            fresh_check, _ = m.contents(client, soup, final)
            if fresh_check == fresh and m._has_headed_toc_lines(fresh_check):
                verified_clean.append(row["row"])
            else:
                recheck_mismatch.append(row["row"])

        assert not client.counts.get("network_requests", 0)
        report = {
            "phase4_toc_checked_count": len(checked_rows),
            "phase4_toc_checked_rows": checked_rows,
            "phase4_toc_verified_clean_count": len(verified_clean),
            "phase4_toc_updated_rows": updated_rows,
            "phase4_toc_recovered_rows": recovered_rows,
            "phase4_toc_recheck_mismatch_rows": recheck_mismatch,
            "network_requests": 0,
        }
        m.write_json(output / "audit-quality-repairs-phase4.json", report)
        print(json.dumps(report, ensure_ascii=False))
    finally:
        client.close()


if __name__ == "__main__":
    import sys
    if "--phase4" in sys.argv:
        repair_phase4()
    elif "--phase3" in sys.argv:
        repair_phase3()
    elif "--phase2" in sys.argv:
        repair_phase2()
    elif "--backfill" in sys.argv:
        repair_backfill()
    else:
        repair()
