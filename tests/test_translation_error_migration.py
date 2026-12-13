import importlib.util
import os
from pathlib import Path
import unittest
from uuid import uuid4

from alembic.migration import MigrationContext
from alembic.operations import Operations
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import create_async_engine


@unittest.skipUnless(os.environ.get('TEST_DATABASE_URL'), 'Не задана тестовая PostgreSQL')
class TranslationErrorMigrationTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        path = Path(__file__).resolve().parents[1] / 'db/migrations/versions/2e64ecfbbbb1_add_translation_error_catalog.py'
        spec = importlib.util.spec_from_file_location('error_catalog_migration', path)
        self.migration = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.migration)
        self.engine = create_async_engine(os.environ['TEST_DATABASE_URL'])
        self.connection = await self.engine.connect()
        self.transaction = await self.connection.begin()
        self.addAsyncCleanup(self.cleanup)
        schema = 'test_error_migration_' + uuid4().hex
        await self.connection.execute(sa.schema.CreateSchema(schema))
        await self.connection.execute(sa.text(f'SET LOCAL search_path TO "{schema}"'))
        await self.connection.execute(sa.text('CREATE TABLE translation_texts (id BIGSERIAL PRIMARY KEY)'))
        await self.connection.execute(sa.text('''CREATE TABLE translation_answer_errors (
            id BIGSERIAL PRIMARY KEY, error_type VARCHAR(50) NOT NULL,
            updated_at TIMESTAMPTZ NOT NULL DEFAULT '2026-01-01T00:00:00Z')'''))
        mapping = self.migration._snapshot()['legacy_mapping']
        old_values = ', '.join("'" + code + "'" for code in mapping)
        await self.connection.execute(sa.text(
            'ALTER TABLE translation_answer_errors ADD CONSTRAINT translation_error_type '
            f'CHECK (error_type IN ({old_values}))',
        ))
        await self.connection.execute(sa.text(
            'INSERT INTO translation_answer_errors (error_type) VALUES (:code)',
        ), [{'code': code} for code in mapping])

    async def cleanup(self):
        # The schema and every change are transaction-local, including on failure.
        await self.transaction.rollback()
        await self.connection.close()
        await self.engine.dispose()

    async def apply(self, action):
        def run(connection):
            with Operations.context(MigrationContext.configure(connection)):
                action()
        await self.connection.run_sync(run)

    async def test_upgrade_seeds_cards_remaps_all_types_and_downgrade_restores_history(self):
        await self.apply(self.migration.upgrade)
        self.assertEqual(await self.connection.scalar(sa.text('SELECT count(*) FROM translation_error_types')), 33)
        self.assertEqual(await self.connection.scalar(sa.text('SELECT count(*) FROM translation_error_hints')), 140)
        rows = (await self.connection.execute(sa.text(
            'SELECT error_type, legacy_error_type, updated_at FROM translation_answer_errors ORDER BY id',
        ))).all()
        mapping = self.migration._snapshot()['legacy_mapping']
        self.assertEqual([(row.error_type, row.legacy_error_type) for row in rows],
                         [(new, old) for old, new in mapping.items()])
        self.assertTrue(all(row.updated_at.year == 2026 and row.updated_at.month == 1 for row in rows))
        async with self.connection.begin_nested():
            with self.assertRaises(sa.exc.IntegrityError):
                async with self.connection.begin_nested():
                    await self.connection.execute(sa.text(
                        "INSERT INTO translation_answer_errors (error_type) VALUES ('P01')",
                    ))
        # Equal order numbers are allowed by the requested schema.
        await self.connection.execute(sa.text('''INSERT INTO translation_error_hints (error_type_id, hint, "order")
            SELECT error_type_id, 'Ещё одна карточка', "order" FROM translation_error_hints LIMIT 1'''))
        await self.connection.execute(sa.text("INSERT INTO translation_answer_errors (error_type) VALUES ('G09')"))
        await self.apply(self.migration.downgrade)
        restored = (await self.connection.execute(sa.text(
            'SELECT error_type FROM translation_answer_errors ORDER BY id',
        ))).scalars().all()
        self.assertEqual(restored, list(mapping) + ['verb_form'])
        self.assertNotIn('translation_error_types', await self.connection.run_sync(
            lambda connection: sa.inspect(connection).get_table_names(),
        ))

    async def test_unknown_old_type_stops_migration_without_partial_changes(self):
        await self.connection.execute(sa.text(
            'ALTER TABLE translation_answer_errors DROP CONSTRAINT translation_error_type',
        ))
        await self.connection.execute(sa.text("INSERT INTO translation_answer_errors (error_type) VALUES ('unknown')"))
        with self.assertRaises(ValueError):
            async with self.connection.begin_nested():
                await self.apply(self.migration.upgrade)
        tables = await self.connection.run_sync(lambda connection: sa.inspect(connection).get_table_names())
        self.assertNotIn('translation_error_types', tables)
        self.assertEqual(await self.connection.scalar(sa.text('SELECT count(*) FROM translation_answer_errors')), 19)
