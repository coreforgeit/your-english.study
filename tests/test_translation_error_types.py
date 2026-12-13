import unittest
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncSession

from api.schemas.translation import TranslationTextRead
from api.services.translation_error_types import get_active_translation_error_types
from db.models import TranslationErrorCategory, TranslationErrorHint
from enums import TranslationErrorType
from services.translation_error_catalog import load_error_catalog, load_legacy_error_mapping
from services.translation_error_catalog import remap_legacy_translation_errors, seed_translation_error_catalog
from services.translation_error_types import TranslationErrorDefinition


def make_category(code=TranslationErrorType.ARTICLES) -> TranslationErrorCategory:
    types, hints = load_error_catalog()
    row = next(item for item in types if item.id == code)
    return TranslationErrorCategory(
        id=list(TranslationErrorType).index(code) + 1,
        code=code.value, name=row.error_type, description=row.description, is_active=True,
        hints=[TranslationErrorHint(id=index, hint=hint.hint, order=hint.order)
               for index, hint in enumerate(hints, 1) if hint.error_id == code],
    )


def make_definition(code=TranslationErrorType.ARTICLES) -> TranslationErrorDefinition:
    return TranslationErrorDefinition.model_validate(make_category(code))


class TranslationErrorCatalogTest(unittest.TestCase):
    def test_catalog_matches_enum_and_excludes_pronunciation(self):
        types, hints = load_error_catalog()
        self.assertEqual(len(types), 33)
        self.assertEqual(len(hints), 140)
        self.assertEqual({row.id for row in types}, set(TranslationErrorType))
        self.assertNotIn('P01', {row.id for row in types})
        self.assertEqual({row.error_id for row in hints}, set(TranslationErrorType))

    def test_mapping_covers_all_old_types_and_records_approximate_matches(self):
        mapping = load_legacy_error_mapping()
        self.assertEqual(len(mapping), 18)
        self.assertEqual(mapping['articles'].code, TranslationErrorType.ARTICLES)
        self.assertEqual(mapping['second_conditional'].code, mapping['conditionals'].code)
        self.assertTrue(mapping['verb_tense'].approximate)
        self.assertTrue(all(row.reason for row in mapping.values() if row.approximate))

    def test_hint_type_has_index_without_type_order_uniqueness(self):
        table = TranslationErrorHint.__table__
        self.assertTrue(any(list(index.columns.keys()) == ['error_type_id'] for index in table.indexes))
        self.assertFalse(any(constraint.__class__.__name__ == 'UniqueConstraint' for constraint in table.constraints))

    def test_text_response_includes_type_and_ordered_rule_cards_separately_from_words(self):
        from tests.test_translation import make_text

        text = make_text()
        text.practice_error = make_category()
        response = TranslationTextRead.model_validate(text)
        self.assertEqual(response.practice_error.code, TranslationErrorType.ARTICLES)
        self.assertEqual([hint.order for hint in response.practice_error.hints], [1, 2, 3, 4, 5])
        self.assertEqual(response.hints[0].word, 'battery')

    def test_pending_queue_messages_map_legacy_codes_without_mutating_the_payload(self):
        from task_queue.contracts import RecordTranslationErrorsTask

        original = {
            'original': 'a apple', 'corrected': 'an apple', 'comment': 'Нужен an.',
            'error_type': 'articles',
        }
        task = RecordTranslationErrorsTask(
            answer_id=uuid4(), user_id=42, text_id=7, errors=[original],
        )
        self.assertEqual(task.errors[0].error_type, TranslationErrorType.ARTICLES)
        self.assertEqual(original['error_type'], 'articles')


class TranslationCatalogImportTest(unittest.TestCase):
    def setUp(self):
        self.engine = sa.create_engine('sqlite:///:memory:')
        self.addCleanup(self.engine.dispose)
        metadata = sa.MetaData()
        for model in (TranslationErrorCategory, TranslationErrorHint):
            table = model.__table__.to_metadata(metadata)
            table.c.id.type = sa.Integer()
        sa.Table('translation_answer_errors', metadata,
                 sa.Column('id', sa.Integer(), primary_key=True),
                 sa.Column('error_type', sa.String(50)),
                 sa.Column('legacy_error_type', sa.String(50)),
                 sa.Column('updated_at', sa.DateTime()))
        metadata.create_all(self.engine)

    def test_import_is_repeatable_and_preserves_inactive_types_and_edited_cards(self):
        with self.engine.begin() as connection:
            seed_translation_error_catalog(connection)
            category_id = connection.scalar(sa.select(TranslationErrorCategory.id).where(
                TranslationErrorCategory.code == 'G01',
            ))
            connection.execute(sa.update(TranslationErrorCategory).where(
                TranslationErrorCategory.id == category_id,
            ).values(is_active=False))
            connection.execute(sa.update(TranslationErrorHint).where(
                TranslationErrorHint.error_type_id == category_id,
            ).values(hint='Изменённая карточка'))
            seed_translation_error_catalog(connection)
            self.assertEqual(connection.scalar(sa.select(sa.func.count()).select_from(TranslationErrorCategory)), 33)
            self.assertEqual(connection.scalar(sa.select(sa.func.count()).select_from(TranslationErrorHint)), 140)
            self.assertFalse(connection.scalar(sa.select(TranslationErrorCategory.is_active).where(
                TranslationErrorCategory.id == category_id,
            )))
            self.assertEqual(connection.scalar(sa.select(TranslationErrorHint.hint).where(
                TranslationErrorHint.error_type_id == category_id,
            )), 'Изменённая карточка')

    def test_remap_preserves_old_classification_and_timestamp_on_repeated_execution(self):
        from db.models import TranslationAnswerError

        with self.engine.begin() as connection:
            connection.exec_driver_sql(
                "INSERT INTO translation_answer_errors (error_type, updated_at) VALUES "
                "('second_conditional', '2026-01-01 00:00:00'), ('conditionals', '2026-01-01 00:00:00')",
            )
            for _ in range(2):
                remap_legacy_translation_errors(connection)
            rows = connection.execute(sa.select(
                TranslationAnswerError.error_type, TranslationAnswerError.legacy_error_type,
                TranslationAnswerError.updated_at,
            ).order_by(TranslationAnswerError.id)).all()
            self.assertEqual([(row[0], row[1]) for row in rows], [
                ('S05', 'second_conditional'), ('S05', 'conditionals'),
            ])
            self.assertTrue(all(row[2].year == 2026 and row[2].month == 1 for row in rows))

    def test_unknown_legacy_code_aborts_before_changing_rows(self):
        with self.engine.begin() as connection:
            connection.exec_driver_sql("INSERT INTO translation_answer_errors (error_type) VALUES ('unknown'), ('articles')")
            with self.assertRaises(ValueError):
                remap_legacy_translation_errors(connection)
            self.assertEqual(connection.exec_driver_sql(
                'SELECT error_type FROM translation_answer_errors ORDER BY id',
            ).scalars().all(), ['unknown', 'articles'])


class ActiveTranslationErrorTypesTest(unittest.IsolatedAsyncioTestCase):
    async def test_reads_active_catalog_and_loads_cards_before_serialization(self):
        session = MagicMock(spec=AsyncSession)
        result = MagicMock()
        result.all.return_value = [make_category()]
        session.scalars = AsyncMock(return_value=result)
        errors = await get_active_translation_error_types(session)
        query = str(session.scalars.await_args.args[0])
        self.assertIn('translation_error_types.is_active IS true', query)
        self.assertEqual(errors[0].code, TranslationErrorType.ARTICLES)
        self.assertEqual(len(errors[0].hints), 5)
