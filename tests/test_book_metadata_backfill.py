import hashlib
import json
from pathlib import Path
from uuid import UUID

from PIL import Image
from test_conversation_memory import memory_session as memory_session

from app.cli import build_parser
from app.db.models import Book, DataVersion, DataVersionStatus, Holding
from app.pipelines.book_metadata import backfill_book_metadata
from app.pipelines.clean import normalize_for_match


def _make_image(path: Path, size: tuple[int, int], *, fmt: str, mode: str = "RGB") -> str:
    path.parent.mkdir(parents=True, exist_ok=True)
    color = (30, 90, 160, 200) if mode == "RGBA" else (30, 90, 160)
    img = Image.new(mode, size, color)
    img.save(path, format=fmt)
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _seed_version_books(session) -> tuple[DataVersion, dict[str, Book]]:
    version = DataVersion(name="backfill-test", status=DataVersionStatus.PUBLISHED)
    session.add(version)
    session.flush()

    b_isbn = Book(
        data_version_id=version.id,
        isbn13="9787111670407",
        title="深度强化学习",
        normalized_title=normalize_for_match("深度强化学习"),
        source_fingerprint="fp-isbn",
    )
    b_isbn.holdings = [
        Holding(source_row_no=101, book_status="available", circulation_status="lendable")
    ]

    b_row = Book(
        data_version_id=version.id,
        title="图神经网络导论",
        normalized_title=normalize_for_match("图神经网络导论"),
        source_fingerprint="fp-row",
    )
    b_row.holdings = [
        Holding(source_row_no=202, book_status="available", circulation_status="lendable")
    ]

    b_title = Book(
        data_version_id=version.id,
        title="唯一标题测试书",
        normalized_title=normalize_for_match("唯一标题测试书"),
        source_fingerprint="fp-title",
    )
    b_title.holdings = [
        Holding(source_row_no=303, book_status="available", circulation_status="lendable")
    ]

    b_dup1 = Book(
        data_version_id=version.id,
        title="同名图书",
        normalized_title=normalize_for_match("同名图书"),
        source_fingerprint="fp-dup1",
    )
    b_dup1.holdings = [
        Holding(source_row_no=401, book_status="available", circulation_status="lendable")
    ]
    b_dup2 = Book(
        data_version_id=version.id,
        title="同名图书",
        normalized_title=normalize_for_match("同名图书"),
        source_fingerprint="fp-dup2",
    )
    b_dup2.holdings = [
        Holding(source_row_no=402, book_status="available", circulation_status="lendable")
    ]

    b_corrupt = Book(
        data_version_id=version.id,
        isbn13="9787302500001",
        title="损坏图片测试书",
        normalized_title=normalize_for_match("损坏图片测试书"),
        source_fingerprint="fp-corrupt",
    )
    b_corrupt.holdings = [
        Holding(source_row_no=505, book_status="available", circulation_status="lendable")
    ]

    books = {
        "isbn": b_isbn,
        "row": b_row,
        "title": b_title,
        "dup1": b_dup1,
        "dup2": b_dup2,
        "corrupt": b_corrupt,
    }
    session.add_all(books.values())
    session.commit()
    return version, books


def test_backfill_book_metadata_matching_compression_dry_run_and_idempotency(
    memory_session, tmp_path: Path
) -> None:
    session, _, _ = memory_session
    version, books = _seed_version_books(session)

    source_dir = tmp_path / "source"
    cover_out = tmp_path / "out_covers"

    large_jpg = source_dir / "covers" / "large.jpg"
    sha_large = _make_image(large_jpg, (800, 1200), fmt="JPEG")

    small_png = source_dir / "covers" / "small.png"
    sha_small = _make_image(small_png, (200, 300), fmt="PNG", mode="RGBA")

    corrupt_img = source_dir / "covers" / "broken.jpg"
    corrupt_img.parent.mkdir(parents=True, exist_ok=True)
    corrupt_img.write_bytes(b"not-a-valid-image")

    records = [
        # 1a. Match by ISBN13, has cover, no TOC
        {
            "catalog_id": "9999",
            "isbn": "978-7-111-67040-7",
            "title": "深度强化学习",
            "cover": {"path": "covers/large.jpg", "sha256": sha_large},
            "toc": None,
        },
        # 1b. Duplicate ISBN13 row: missing cover file, has longer TOC -> should merge both
        {
            "catalog_id": "101",
            "isbn": "9787111670407",
            "title": "深度强化学习",
            "cover": {"path": "covers/does_not_exist.jpg", "sha256": "0" * 64},
            "toc": {"text": "第1章\u3000强化学习简介\t1\n第2章\u3000策略梯度\t25"},
        },
        # 1c. Duplicate ISBN13 row with shorter TOC -> longer TOC must win
        {
            "catalog_id": "101",
            "isbn": "9787111670407",
            "title": "深度强化学习",
            "cover": None,
            "toc": {"text": "第1章"},
        },
        # 2. Match by catalog_id -> Holding.source_row_no, small RGBA PNG
        {
            "catalog_id": "202",
            "isbn": None,
            "title": "不重要",
            "cover": {"path": "covers/small.png", "sha256": sha_small},
            "toc": {"text": "Chapter 1 Graphs\nChapter 2 GNN"},
        },
        # 3. Match by unique normalized_title, reuses sha_large cover
        {
            "catalog_id": "not-an-int",
            "isbn": None,
            "title": "唯一标题测试书",
            "cover": {"path": "covers/large.jpg", "sha256": sha_large},
            "toc": None,
        },
        # 4. Ambiguous title (2 books share same normalized_title) -> must NOT match
        {
            "catalog_id": "8888",
            "isbn": None,
            "title": "同名图书",
            "cover": {"path": "covers/small.png", "sha256": sha_small},
            "toc": {"text": "第1章 测试"},
        },
        # 5. Unmatched completely
        {
            "catalog_id": "7777",
            "isbn": "9787111000000",
            "title": "不存在的书",
            "cover": None,
            "toc": {"text": "第1章 空"},
        },
        # 6. Corrupt image -> error recorded, TOC still updated
        {
            "catalog_id": "505",
            "isbn": "9787302500001",
            "title": "损坏图片测试书",
            "cover": {"path": "covers/broken.jpg"},
            "toc": {"text": "第1章 容错验证"},
        },
    ]

    source_dir.mkdir(parents=True, exist_ok=True)
    with (source_dir / "metadata.jsonl").open("w", encoding="utf-8") as handle:
        for item in records:
            handle.write(json.dumps(item, ensure_ascii=False) + "\n")

    # Dry run: must not write files or mutate DB.
    dry_report = backfill_book_metadata(
        session,
        version.id,
        source_dir,
        cover_dir=cover_out,
        dry_run=True,
    )
    assert dry_report["dry_run"] is True
    assert dry_report["records_read"] == len(records)
    assert dry_report["matched_books"] == 4
    assert dry_report["matched_by"] == {"isbn": 4, "catalog_id": 1, "title": 1}
    assert dry_report["unmatched_records"] == 2
    assert dry_report["missing_cover_files"] == 1
    assert not cover_out.exists()
    for b in books.values():
        session.refresh(b)
        assert b.cover_url is None
        assert b.toc is None

    # Real run
    report = backfill_book_metadata(
        session,
        version.id,
        source_dir,
        cover_dir=cover_out,
        max_width=400,
        quality=82,
        dry_run=False,
    )
    assert report["dry_run"] is False
    assert report["matched_books"] == 4
    assert report["covers_written"] == 2
    assert report["covers_reused"] == 1
    assert report["covers_updated"] == 3
    assert report["tocs_updated"] == 3
    assert report["cover_error_count"] == 1
    assert len(report["cover_errors"]) == 1
    assert report["total_cover_bytes"] > 0

    for b in books.values():
        session.refresh(b)

    assert books["isbn"].cover_url == f"/api/v1/media/covers/{sha_large[:24]}.webp"
    assert books["isbn"].toc == "第1章 强化学习简介  1\n第2章 策略梯度  25"
    assert books["row"].cover_url == f"/api/v1/media/covers/{sha_small[:24]}.webp"
    assert books["row"].toc == "Chapter 1 Graphs\nChapter 2 GNN"
    assert books["title"].cover_url == books["isbn"].cover_url
    assert books["title"].toc is None
    assert books["dup1"].cover_url is None and books["dup2"].cover_url is None
    assert books["corrupt"].cover_url is None
    assert books["corrupt"].toc == "第1章 容错验证"

    with Image.open(cover_out / f"{sha_large[:24]}.webp") as out_large:
        assert out_large.format == "WEBP"
        assert out_large.size == (400, 600)
    with Image.open(cover_out / f"{sha_small[:24]}.webp") as out_small:
        assert out_small.format == "WEBP"
        assert out_small.size == (200, 300)

    # Idempotent re-run
    rerun = backfill_book_metadata(
        session,
        version.id,
        source_dir,
        cover_dir=cover_out,
        dry_run=False,
    )
    assert rerun["covers_written"] == 0
    assert rerun["covers_reused"] == 3
    assert rerun["covers_updated"] == 0
    assert rerun["tocs_updated"] == 0


def test_cli_backfill_book_metadata_parser() -> None:
    vid = "11111111-1111-1111-1111-111111111111"
    args = build_parser().parse_args(
        [
            "backfill-book-metadata",
            "outputs/book-metadata-full-6621-20261130",
            "--version",
            vid,
            "--cover-dir",
            "data/uploads/covers",
            "--max-width",
            "360",
            "--quality",
            "80",
            "--dry-run",
            "--reindex",
        ]
    )
    assert args.command == "backfill-book-metadata"
    assert args.source_dir == Path("outputs/book-metadata-full-6621-20261130")
    assert args.version == UUID(vid)
    assert args.cover_dir == Path("data/uploads/covers")
    assert args.max_width == 360
    assert args.quality == 80
    assert args.dry_run is True
    assert args.reindex is True
