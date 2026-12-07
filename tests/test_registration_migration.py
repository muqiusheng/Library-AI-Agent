from importlib import import_module

from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import create_engine, text


def test_retired_invite_migration_preserves_other_settings(monkeypatch) -> None:
    migration = import_module("app.db.migrations.versions.f629b23a810e_remove_registration_invite")
    engine = create_engine("sqlite://")
    with engine.begin() as connection:
        connection.execute(text("CREATE TABLE system_settings (key TEXT PRIMARY KEY)"))
        connection.execute(
            text("INSERT INTO system_settings (key) VALUES (:key)"),
            [{"key": "registration_invite"}, {"key": "ai_provider"}],
        )
        monkeypatch.setattr(migration, "op", Operations(MigrationContext.configure(connection)))
        migration.upgrade()
        assert connection.execute(text("SELECT key FROM system_settings")).scalars().all() == [
            "ai_provider"
        ]
        migration.upgrade()
        migration.downgrade()
        assert connection.execute(text("SELECT key FROM system_settings")).scalars().all() == [
            "ai_provider"
        ]
    engine.dispose()
