import argparse
import json
import os
from pathlib import Path
from uuid import UUID, uuid4

from sqlalchemy import desc, select

from app.db.models import DataVersion, DataVersionStatus
from app.db.session import SessionLocal
from app.pipelines.book_metadata import (
    DEFAULT_MAX_WIDTH,
    DEFAULT_QUALITY,
    backfill_book_metadata,
)
from app.pipelines.book_purposes import backfill_book_purposes, restore_book_purposes
from app.pipelines.content_orientation import backfill_content_orientation
from app.pipelines.import_excel import ExcelLibraryImporter, report_as_dict
from app.pipelines.index import BookIndexService, IndexBatchError
from app.pipelines.tag import RuleTaggingService
from app.services.admin_seed import seed_admin
from app.services.demo_seed import reset_demo_activity, seed_demo_accounts


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="bookpath")
    subparsers = parser.add_subparsers(dest="command", required=True)

    seed_parser = subparsers.add_parser("seed-admin", help="create the initial admin account")
    seed_parser.add_argument("--student-no", required=True)
    seed_parser.add_argument("--display-name", default="系统管理员")
    seed_parser.add_argument(
        "--password-env",
        default="BOOKPATH_ADMIN_PASSWORD",
        help="environment variable containing the password",
    )
    import_parser = subparsers.add_parser(
        "import-library", help="import and aggregate library Excel"
    )
    import_parser.add_argument("file", type=Path)
    import_parser.add_argument(
        "--draft", action="store_true", help="do not publish the data version"
    )
    tag_parser = subparsers.add_parser("tag-books", help="generate rule tags for books")
    tag_parser.add_argument(
        "--version", type=UUID, help="data version UUID; defaults to latest published"
    )
    tag_parser.add_argument("--limit", type=int)
    index_parser = subparsers.add_parser(
        "build-index", help="build the versioned Chroma book index"
    )
    index_parser.add_argument(
        "--version", type=UUID, help="data version UUID; defaults to latest published"
    )
    index_parser.add_argument("--limit", type=int)
    index_parser.add_argument("--legacy-template", action="store_true")
    orientation_parser = subparsers.add_parser(
        "backfill-content-orientation", help="restore dataset orientation from stored holdings"
    )
    orientation_parser.add_argument("--version", type=UUID)
    orientation_parser.add_argument("--reindex", action="store_true")
    purpose_parser = subparsers.add_parser(
        "backfill-book-purposes", help="update purpose labels from the matching library Excel"
    )
    purpose_parser.add_argument("file", type=Path)
    purpose_parser.add_argument(
        "--version", type=UUID, help="data version UUID; defaults to latest published"
    )
    options = purpose_parser.add_mutually_exclusive_group()
    options.add_argument("--dry-run", action="store_true")
    options.add_argument("--reindex", action="store_true")
    purpose_parser.add_argument("--report", type=Path, help="new JSON file with old/new values")
    purpose_parser.add_argument("--snapshot", type=Path, help="new rollback file (auto by default)")
    purpose_parser.add_argument("--expect-plan", help="verify the digest from --dry-run")
    restore = subparsers.add_parser("restore-book-purposes", help="restore a backfill snapshot")
    restore.add_argument("file", type=Path)
    restore.add_argument("--version", type=UUID, required=True)
    restore.add_argument("--reindex", action="store_true")
    metadata_parser = subparsers.add_parser(
        "backfill-book-metadata",
        help="backfill book covers and tables of contents from collected metadata directory",
    )
    metadata_parser.add_argument("source_dir", type=Path)
    metadata_parser.add_argument(
        "--version", type=UUID, help="data version UUID; defaults to latest published"
    )
    metadata_parser.add_argument("--cover-dir", type=Path)
    metadata_parser.add_argument("--max-width", type=int, default=DEFAULT_MAX_WIDTH)
    metadata_parser.add_argument("--quality", type=int, default=DEFAULT_QUALITY)
    metadata_parser.add_argument("--dry-run", action="store_true")
    metadata_parser.add_argument("--reindex", action="store_true")
    demo_parser = subparsers.add_parser("seed-demo", help="create two idempotent demo students")
    demo_parser.add_argument("--password-env", default="BOOKPATH_DEMO_PASSWORD")
    subparsers.add_parser(
        "reset-demo", help="clear demo activity but preserve accounts and library"
    )
    return parser


def resolve_data_version(session, requested: UUID | None) -> UUID:
    if requested is not None:
        version = session.get(DataVersion, requested)
    else:
        version = session.scalar(
            select(DataVersion)
            .where(DataVersion.status == DataVersionStatus.PUBLISHED)
            .order_by(desc(DataVersion.published_at), desc(DataVersion.created_at))
            .limit(1)
        )
    if version is None:
        raise SystemExit("no matching data version; import and publish library data first")
    return version.id


def main() -> int:
    args = build_parser().parse_args()
    if args.command == "seed-admin":
        password = os.getenv(args.password_env)
        if password is None:
            raise SystemExit(f"missing password environment variable: {args.password_env}")
        with SessionLocal() as session:
            result = seed_admin(
                session,
                student_no=args.student_no,
                password=password,
                display_name=args.display_name,
            )
        action = "created" if result.created else "already exists"
        print(f"admin {result.student_no}: {action}")
        return 0
    if args.command == "import-library":
        with SessionLocal() as session:
            report = ExcelLibraryImporter(session).import_file(args.file, publish=not args.draft)
        print(json.dumps(report_as_dict(report), ensure_ascii=False, indent=2))
        return 0
    if args.command in {"tag-books", "build-index"}:
        with SessionLocal() as session:
            version_id = resolve_data_version(session, args.version)
            if args.command == "tag-books":
                count = RuleTaggingService(session).run(version_id, limit=args.limit)
            else:
                count = BookIndexService(session).build(
                    version_id, limit=args.limit, include_labels=not args.legacy_template
                )
        print(
            json.dumps({"data_version_id": str(version_id), "processed": count}, ensure_ascii=False)
        )
        return 0
    if args.command == "backfill-content-orientation":
        with SessionLocal() as session:
            version_id = resolve_data_version(session, args.version)
            report = backfill_content_orientation(session, version_id)
            if args.reindex:
                report["indexed"] = BookIndexService(session).build(version_id)
        print(json.dumps(report, ensure_ascii=False))
        return 0
    if args.command in {"backfill-book-purposes", "restore-book-purposes"}:
        with SessionLocal() as session:
            version_id = resolve_data_version(session, args.version)
            try:
                if args.command == "restore-book-purposes":
                    report = {"restored": restore_book_purposes(session, version_id, args.file)}
                else:
                    snapshot = args.snapshot or (
                        Path("data/backups") / f"book-labels-{version_id}-{uuid4().hex}.json"
                    )
                    report = backfill_book_purposes(
                        session,
                        version_id,
                        args.file,
                        dry_run=args.dry_run,
                        snapshot=snapshot,
                        expected_plan=args.expect_plan,
                        report_path=args.report,
                        detailed=True,
                    )
            except (ValueError, OSError) as exc:
                raise SystemExit(str(exc)) from exc
            if args.reindex:
                try:
                    report["indexed"] = BookIndexService(session).build(version_id)
                except Exception as exc:
                    if isinstance(exc, IndexBatchError):
                        report["failed_batch"] = {"offset": exc.start, "size": exc.count}
                    print(
                        json.dumps(
                            {"data_version_id": str(version_id), **report, "reindex_pending": True},
                            ensure_ascii=False,
                        )
                    )
                    raise SystemExit(
                        f"数据库已提交，索引待恢复。请重试 build-index --version {version_id}。"
                        f"错误类型 {type(exc).__name__}"
                    ) from exc
        print(json.dumps({"data_version_id": str(version_id), **report}, ensure_ascii=False))
        return 0
    if args.command == "backfill-book-metadata":
        with SessionLocal() as session:
            version_id = resolve_data_version(session, args.version)
            try:
                report = backfill_book_metadata(
                    session,
                    version_id,
                    args.source_dir,
                    cover_dir=args.cover_dir,
                    max_width=args.max_width,
                    quality=args.quality,
                    dry_run=args.dry_run,
                )
            except (ValueError, RuntimeError) as exc:
                raise SystemExit(str(exc)) from exc
            if args.reindex:
                if args.dry_run:
                    report["reindex_skipped"] = True
                else:
                    report["indexed"] = BookIndexService(session).build(version_id)
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0
    if args.command == "seed-demo":
        password = os.getenv(args.password_env)
        if password is None or not 8 <= len(password) <= 16:
            raise SystemExit(f"missing or short password environment variable: {args.password_env}")
        with SessionLocal() as session:
            result = seed_demo_accounts(session, password)
        print(
            json.dumps({"created": result.created, "existing": result.existing}, ensure_ascii=False)
        )
        return 0
    if args.command == "reset-demo":
        with SessionLocal() as session:
            count = reset_demo_activity(session)
        print(json.dumps({"reset_users": count}, ensure_ascii=False))
        return 0
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
