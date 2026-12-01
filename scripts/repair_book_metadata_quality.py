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


if __name__ == "__main__":
    repair()
