"""Run the same index inventory against fresh and upgraded schemas."""

import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

from sqlalchemy import create_engine, inspect
from sqlalchemy.exc import DBAPIError

from app import indexes_029 as indexes
from app.models import Base
from app.services.meeting_search import _use_icu


class MeetingIndexTests(unittest.TestCase):
    def test_every_foreign_key_is_a_leading_index_column(self):
        for table in Base.metadata.sorted_tables:
            keys = {list(index.columns)[0].name for index in table.indexes}
            for constraint in table.constraints:
                if type(constraint).__name__ in ("UniqueConstraint", "PrimaryKeyConstraint"):
                    keys.add(list(constraint.columns)[0].name)
            for fk in table.foreign_keys:
                self.assertIn(fk.parent.name, keys, table.name)
        self.assertNotIn(("transcript_entries", "raw_text"), indexes.SEARCH)

    def test_repair_is_idempotent_and_downgrade_keeps_unrelated_indexes(self):
        engine = create_engine("sqlite://")
        self.addCleanup(engine.dispose)
        with engine.begin() as conn:
            Base.metadata.create_all(conn)
            def names():
                return {i["name"] for table in Base.metadata.tables
                        for i in inspect(conn).get_indexes(table)}
            original = names()
            indexes.remove(conn)
            self.assertEqual(len(original - names()), len(indexes.LOOKUPS))
            self.assertIn("ix_token_usage_session_id", names())
            indexes.install(conn)
            indexes.install(conn)
            self.assertEqual(names(), original)

    def test_missing_or_restricted_extension_uses_savepoint(self):
        from unittest.mock import MagicMock
        for code in ("0A000", "42501", "58P01"):
            conn = MagicMock()
            conn.scalar.return_value = None
            conn.exec_driver_sql.side_effect = DBAPIError("", {}, SimpleNamespace(sqlstate=code))
            self.assertIsNone(indexes._trgm_schema(conn))
            conn.begin_nested.assert_called_once()
        conn.exec_driver_sql.side_effect = DBAPIError("", {}, SimpleNamespace(sqlstate="08006"))
        with self.assertRaises(DBAPIError):
            indexes._trgm_schema(conn)


class CollationTests(unittest.IsolatedAsyncioTestCase):
    async def test_collation_capability_is_cached_separately_per_database(self):
        for supported in (True, False):
            db = Mock()
            db.get_bind.return_value.engine.dialect.name = "postgresql"
            db.scalar = AsyncMock(return_value=supported)
            self.assertEqual(await _use_icu(db), supported)
            self.assertEqual(await _use_icu(db), supported)
            db.scalar.assert_awaited_once()
