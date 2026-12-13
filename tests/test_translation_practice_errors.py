import sqlite3
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

from redis.exceptions import RedisError
from sqlalchemy.ext.asyncio import AsyncSession

from api.services.session import SESSION_TTL_SECONDS
from api.services.translation_practice_errors import TranslationPracticeErrorService
from enums import TranslationErrorType
from services.translation_text import TranslationPracticeErrors


class TranslationPracticeErrorTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.session = MagicMock(spec=AsyncSession)
        self.session.scalars = AsyncMock()
        self.result = MagicMock()
        self.types = [
            TranslationErrorType.ARTICLES, TranslationErrorType.PRESENT_SIMPLE,
            TranslationErrorType.PREPOSITIONS, TranslationErrorType.NOUN_NUMBER,
            TranslationErrorType.WORD_ORDER,
        ]
        self.result.all.return_value = self.types
        self.session.scalars.return_value = self.result
        self.redis = AsyncMock()
        self.redis.getex.return_value = None
        self.service = TranslationPracticeErrorService(self.session, self.redis)

    async def choose(self, user_id: int = 42, session_id: str = 'session'):
        return await self.service.choose_for_user(
            user_id=user_id, session_id=session_id, active_codes=set(TranslationErrorType),
        )

    async def test_groups_user_errors_by_frequency_and_caches_only_top_five_types(self) -> None:
        with patch('api.services.translation_practice_errors.choice', return_value=self.types[3]) as choice:
            self.assertEqual(await self.choose(), self.types[3])
        sql = str(self.session.scalars.await_args.args[0].compile(compile_kwargs={'literal_binds': True}))
        self.assertIn('translation_answer_errors.user_id = 42', sql)
        self.assertIn('GROUP BY translation_answer_errors.error_type', sql)
        self.assertIn('ORDER BY count(translation_answer_errors.id) DESC', sql)
        self.assertIn('LIMIT 5', sql)
        cached = TranslationPracticeErrors(error_types=self.types)
        self.redis.set.assert_awaited_once_with(
            'translation-practice-errors:42:session', cached.model_dump_json(), ex=SESSION_TTL_SECONDS,
        )
        choice.assert_called_once_with(self.types)

    async def test_aggregation_returns_five_most_frequent_types_for_this_user(self) -> None:
        connection = sqlite3.connect(':memory:')
        self.addCleanup(connection.close)
        connection.execute(
            'CREATE TABLE translation_answer_errors (id INTEGER PRIMARY KEY, user_id INTEGER, error_type TEXT)',
        )
        connection.execute('CREATE TABLE translation_error_types (code TEXT PRIMARY KEY, is_active BOOLEAN)')
        connection.executemany(
            'INSERT INTO translation_error_types (code, is_active) VALUES (?, 1)',
            [(code.value,) for code in TranslationErrorType],
        )
        counts = [
            (TranslationErrorType.ARTICLES, 8), (TranslationErrorType.PREPOSITIONS, 7),
            (TranslationErrorType.WORD_FORM, 6), (TranslationErrorType.WORD_CHOICE, 5),
            (TranslationErrorType.PRESENT_SIMPLE, 4), (TranslationErrorType.NOUN_NUMBER, 3),
            (TranslationErrorType.PRONOUNS, 2),
        ]
        rows = [(42, error.value) for error, count in counts for _ in range(count)]
        rows.extend([(43, TranslationErrorType.NOUN_NUMBER.value)] * 100)
        connection.executemany(
            'INSERT INTO translation_answer_errors (user_id, error_type) VALUES (?, ?)', rows,
        )

        async def execute(statement):
            query = str(statement.compile(compile_kwargs={'literal_binds': True}))
            result = MagicMock()
            result.all.return_value = [row[0] for row in connection.execute(query).fetchall()]
            return result

        self.session.scalars.side_effect = execute
        await self.choose()
        cached = TranslationPracticeErrors.model_validate_json(self.redis.set.await_args.args[1])
        self.assertEqual(cached.error_types, [error for error, _ in counts[:5]])

    async def test_random_choice_is_repeated_for_each_text_even_on_cache_hit(self) -> None:
        self.redis.getex.return_value = TranslationPracticeErrors(error_types=self.types).model_dump_json()
        with patch('api.services.translation_practice_errors.choice', side_effect=[self.types[0], self.types[4]]) as choice:
            self.assertEqual(await self.choose(), self.types[0])
            self.assertEqual(await self.choose(), self.types[4])
        self.assertEqual(choice.call_count, 2)
        self.session.scalars.assert_not_awaited()
        self.redis.set.assert_not_awaited()
        self.redis.getex.assert_awaited_with('translation-practice-errors:42:session', ex=SESSION_TTL_SECONDS)

    async def test_sessions_and_users_have_separate_cache_keys(self) -> None:
        await self.choose(42, 'session-a')
        await self.choose(42, 'session-b')
        await self.choose(43, 'session-a')
        self.assertEqual([call.args[0] for call in self.redis.getex.await_args_list], [
            'translation-practice-errors:42:session-a',
            'translation-practice-errors:42:session-b',
            'translation-practice-errors:43:session-a',
        ])

    async def test_invalid_cache_is_discarded_and_reloaded(self) -> None:
        for raw in (
            'invalid-json', '{"error_types": ["unknown"]}', '{"error_types": []}',
            '{"error_types": ["articles", "articles"]}',
            '{"error_types": ["articles", "verb_tense", "prepositions", "noun_number", "word_order", "other"]}',
        ):
            with self.subTest(raw=raw):
                self.redis.getex.return_value = raw
                self.redis.delete.reset_mock()
                self.assertIn(await self.choose(), self.types)
                self.redis.delete.assert_awaited_once_with('translation-practice-errors:42:session')

    async def test_no_history_uses_normal_generation_and_does_not_cache_empty_result(self) -> None:
        self.result.all.return_value = []
        self.assertIsNone(await self.choose())
        self.redis.set.assert_not_awaited()
        # Errors saved by the worker later in this first session can be selected.
        self.result.all.return_value = [TranslationErrorType.ARTICLES]
        self.assertEqual(await self.choose(), TranslationErrorType.ARTICLES)

    async def test_redis_read_and_write_failures_fall_back_to_database(self) -> None:
        self.redis.getex.side_effect = RedisError('unavailable')
        self.redis.set.side_effect = RedisError('unavailable')
        self.assertIn(await self.choose(), self.types)
        self.session.scalars.assert_awaited_once()

    async def test_uses_available_errors_when_fewer_than_five_exist(self) -> None:
        self.result.all.return_value = [TranslationErrorType.ARTICLES]
        self.assertEqual(await self.choose(), TranslationErrorType.ARTICLES)
        stored = TranslationPracticeErrors.model_validate_json(self.redis.set.await_args.args[1])
        self.assertEqual(stored.error_types, [TranslationErrorType.ARTICLES])

    async def test_disabling_cached_type_reloads_top_five_from_database(self):
        self.redis.getex.return_value = TranslationPracticeErrors(error_types=self.types).model_dump_json()
        self.result.all.return_value = [TranslationErrorType.PREPOSITIONS]
        selected = await self.service.choose_for_user(
            user_id=42, session_id='session', active_codes={TranslationErrorType.PREPOSITIONS},
        )
        self.assertEqual(selected, TranslationErrorType.PREPOSITIONS)
        self.redis.delete.assert_awaited_once()
        sql = str(self.session.scalars.await_args.args[0])
        self.assertIn('translation_error_types.is_active IS true', sql)

    async def test_empty_active_catalog_never_selects_cached_errors(self):
        self.assertIsNone(await self.service.choose_for_user(
            user_id=42, session_id='session', active_codes=set(),
        ))
        self.redis.getex.assert_not_awaited()


if __name__ == '__main__':
    unittest.main()
