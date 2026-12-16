import hashlib
import json
import os
import re
import shutil
from collections import Counter, defaultdict
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from app.core.book_toc import clean_toc
from app.core.config import get_settings
from app.db.models import Book
from app.integrations import storage
from app.pipelines.clean import normalize_for_match, normalize_isbn

COVER_URL_PREFIX = "/api/v1/media/covers"
DEFAULT_MAX_WIDTH = 400
DEFAULT_QUALITY = 82
_SHA256_RE = re.compile(r"^[0-9a-fA-F]{64}$")
_MAX_RECORDED_ERRORS = 20


@dataclass
class _MergedBookMeta:
    book: Book
    cover_source: Path | None = None
    cover_sha256: str | None = None
    toc: str | None = None


def _file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _write_webp_cover(source: Path, dest: Path, *, max_width: int, quality: int) -> None:
    try:
        from PIL import Image, ImageOps
    except ImportError:
        Image = None  # type: ignore[assignment]
        ImageOps = None  # type: ignore[assignment]

    tmp_path = dest.with_name(f".{dest.name}.{os.getpid()}.tmp")
    try:
        if Image is None:
            if source.suffix.lower() != ".webp":
                raise RuntimeError("缺少 Pillow 依赖，无法将非 WebP 图片转换为 WebP")
            shutil.copyfile(source, tmp_path)
            os.replace(tmp_path, dest)
            return

        with Image.open(source) as raw_img:
            img = ImageOps.exif_transpose(raw_img)
            has_alpha = img.mode in {"RGBA", "LA", "PA"} or (
                img.mode == "P" and "transparency" in img.info
            )
            converted = img.convert("RGBA" if has_alpha else "RGB")
            if max_width > 0 and converted.width > max_width:
                new_height = max(1, round(converted.height * max_width / converted.width))
                converted = converted.resize((max_width, new_height), Image.Resampling.LANCZOS)
            converted.save(tmp_path, format="WEBP", quality=quality, method=4)
        os.replace(tmp_path, dest)
    finally:
        if tmp_path.exists():
            tmp_path.unlink(missing_ok=True)


def _extract_toc_text(record: dict[str, Any]) -> str | None:
    toc_value = record.get("toc")
    if isinstance(toc_value, dict):
        raw = toc_value.get("text")
        return clean_toc(raw if isinstance(raw, str) else None)
    if isinstance(toc_value, str):
        return clean_toc(toc_value)
    return None


def backfill_book_metadata(
    session: Session,
    version_id: UUID,
    source_dir: Path,
    *,
    cover_dir: Path | None = None,
    max_width: int = DEFAULT_MAX_WIDTH,
    quality: int = DEFAULT_QUALITY,
    dry_run: bool = False,
) -> dict[str, Any]:
    """从离线采集目录回填指定数据版本的图书封面与目录。"""
    source_root = Path(source_dir)
    manifest_path = source_root / "metadata.jsonl"
    if not manifest_path.is_file():
        raise ValueError(f"元数据文件不存在：{manifest_path}")

    books = list(
        session.scalars(
            select(Book)
            .where(Book.data_version_id == version_id)
            .options(selectinload(Book.holdings))
        )
    )
    if not books:
        raise ValueError("目标数据版本下没有图书，请先导入馆藏数据")

    by_isbn13: dict[str, Book] = {}
    by_isbn10: dict[str, Book] = {}
    by_source_row_no: dict[int, Book] = {}
    by_title: dict[str, list[Book]] = defaultdict(list)

    for book in books:
        if book.isbn13:
            by_isbn13.setdefault(book.isbn13, book)
        if book.isbn10:
            by_isbn10.setdefault(book.isbn10, book)
        if book.normalized_title:
            by_title[book.normalized_title].append(book)
        for holding in book.holdings:
            by_source_row_no.setdefault(holding.source_row_no, book)

    def match_book(record: dict[str, Any]) -> tuple[Book | None, str | None]:
        _, isbn13, _ = normalize_isbn(record.get("isbn"))
        isbn10, isbn13_alt, _ = normalize_isbn(record.get("isbn10"))
        isbn13 = isbn13 or isbn13_alt
        if isbn13 and isbn13 in by_isbn13:
            return by_isbn13[isbn13], "isbn"
        if isbn10 and isbn10 in by_isbn10:
            return by_isbn10[isbn10], "isbn"

        catalog_id_raw = str(record.get("catalog_id") or "").strip()
        if catalog_id_raw.isdigit():
            book_by_row = by_source_row_no.get(int(catalog_id_raw))
            if book_by_row is not None:
                return book_by_row, "catalog_id"

        title_key = normalize_for_match(record.get("title"))
        if title_key:
            candidates = by_title.get(title_key, ())
            if len(candidates) == 1:
                return candidates[0], "title"
        return None, None

    records_read = 0
    unmatched_records = 0
    missing_cover_files = 0
    matched_by: Counter[str] = Counter()
    merged_by_book_id: dict[UUID, _MergedBookMeta] = {}

    with manifest_path.open("r", encoding="utf-8") as handle:
        for line_no, line in enumerate(handle, start=1):
            stripped = line.strip()
            if not stripped:
                continue
            records_read += 1
            try:
                record = json.loads(stripped)
            except json.JSONDecodeError as exc:
                raise ValueError(f"metadata.jsonl 第 {line_no} 行 JSON 解析失败：{exc}") from exc
            if not isinstance(record, dict):
                unmatched_records += 1
                continue

            book, match_method = match_book(record)
            if book is None or match_method is None:
                unmatched_records += 1
                continue

            matched_by[match_method] += 1
            merged = merged_by_book_id.get(book.id)
            if merged is None:
                merged = _MergedBookMeta(book=book)
                merged_by_book_id[book.id] = merged

            cover_info = record.get("cover")
            if isinstance(cover_info, dict) and cover_info.get("path"):
                candidate = source_root / str(cover_info["path"])
                if not candidate.is_file() or candidate.stat().st_size <= 0:
                    missing_cover_files += 1
                elif merged.cover_source is None:
                    raw_sha = str(cover_info.get("sha256") or "").strip().lower()
                    sha = raw_sha if _SHA256_RE.fullmatch(raw_sha) else _file_sha256(candidate)
                    merged.cover_source = candidate
                    merged.cover_sha256 = sha

            cleaned_toc = _extract_toc_text(record)
            if cleaned_toc and (merged.toc is None or len(cleaned_toc) > len(merged.toc)):
                merged.toc = cleaned_toc

    target_cover_dir = (
        Path(cover_dir) if cover_dir is not None else Path(get_settings().book_cover_directory)
    )
    if not dry_run:
        target_cover_dir.mkdir(parents=True, exist_ok=True)

    covers_written = 0
    covers_reused = 0
    covers_updated = 0
    tocs_updated = 0
    cover_error_count = 0
    cover_errors: list[dict[str, str]] = []
    processed_files: dict[str, bool] = {}
    uploaded: set[str] = set()

    for merged in merged_by_book_id.values():
        book = merged.book
        new_cover_url: str | None = None

        if merged.cover_source is not None and merged.cover_sha256 is not None:
            filename = f"{merged.cover_sha256[:24]}.webp"
            dest = target_cover_dir / filename
            if filename in processed_files:
                if processed_files[filename]:
                    covers_reused += 1
                    new_cover_url = f"{COVER_URL_PREFIX}/{filename}"
            elif dest.is_file() and dest.stat().st_size > 0:
                processed_files[filename] = True
                covers_reused += 1
                new_cover_url = f"{COVER_URL_PREFIX}/{filename}"
            elif dry_run:
                processed_files[filename] = True
                covers_written += 1
                new_cover_url = f"{COVER_URL_PREFIX}/{filename}"
            else:
                try:
                    _write_webp_cover(
                        merged.cover_source,
                        dest,
                        max_width=max_width,
                        quality=quality,
                    )
                    processed_files[filename] = True
                    covers_written += 1
                    new_cover_url = f"{COVER_URL_PREFIX}/{filename}"
                except RuntimeError:
                    raise
                except Exception as exc:
                    processed_files[filename] = False
                    cover_error_count += 1
                    if len(cover_errors) < _MAX_RECORDED_ERRORS:
                        cover_errors.append(
                            {
                                "book_id": str(book.id),
                                "source": str(merged.cover_source),
                                "error": str(exc),
                            }
                        )

            if not dry_run and new_cover_url and storage.enabled() and filename not in uploaded:
                storage.upload(f"covers/{filename}", dest.read_bytes(), "image/webp")
                uploaded.add(filename)

        if new_cover_url is not None and book.cover_url != new_cover_url:
            covers_updated += 1
            if not dry_run:
                book.cover_url = new_cover_url

        if merged.toc is not None and book.toc != merged.toc:
            tocs_updated += 1
            if not dry_run:
                book.toc = merged.toc

    if not dry_run:
        session.commit()

    total_cover_bytes = 0
    if not dry_run and target_cover_dir.is_dir():
        total_cover_bytes = sum(
            path.stat().st_size for path in target_cover_dir.glob("*.webp") if path.is_file()
        )

    return {
        "data_version_id": str(version_id),
        "dry_run": dry_run,
        "records_read": records_read,
        "matched_books": len(merged_by_book_id),
        "matched_by": dict(matched_by),
        "unmatched_records": unmatched_records,
        "missing_cover_files": missing_cover_files,
        "covers_written": covers_written,
        "covers_reused": covers_reused,
        "covers_updated": covers_updated,
        "tocs_updated": tocs_updated,
        "cover_error_count": cover_error_count,
        "cover_errors": cover_errors,
        "total_cover_bytes": total_cover_bytes,
    }
