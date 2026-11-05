import unittest
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, MagicMock, patch

from redis.exceptions import RedisError
from sqlalchemy.ext.asyncio import AsyncSession

from api.services.translation import TranslationService, TranslationTopicUnavailableError
from db.models import TranslationText, TranslationTopic
from services.translation_topics import DEFAULT_TRANSLATION_TOPICS, ensure_default_translation_topics


class TranslationTopicSelectionTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.session = MagicMock(spec=AsyncSession)
        self.session.scalar = AsyncMock()
        self.session.execute = AsyncMock()
        self.redis = AsyncMock()
        self.redis.zrevrange.return_value = []
        self.service = TranslationService(self.session, self.redis)

    async def test_selects_random_active_topic_excluding_three_recent_topics(self) -> None:
        topic = TranslationTopic(id=4, name='Travel', is_active=True)
        self.session.scalar.return_value = topic
        with (
            patch('api.services.translation.ensure_default_translation_topics', new_callable=AsyncMock),
            patch.object(self.service, '_recent_topic_ids', AsyncMock(return_value=[3, 2, 1])),
        ):
            self.assertIs(await self.service._select_topic(42), topic)
        sql = str(self.session.scalar.await_args.args[0].compile(compile_kwargs={'literal_binds': True}))
        self.assertIn('translation_topics.is_active IS true', sql)
        self.assertIn('translation_topics.id NOT IN (3, 2, 1)', sql)
        self.assertIn('ORDER BY random()', sql)
        self.assertIn('LIMIT 1', sql)

    async def test_does_not_repeat_recent_topic_when_no_eligible_topic_remains(self) -> None:
        self.session.scalar.return_value = None
        with (
            patch('api.services.translation.ensure_default_translation_topics', new_callable=AsyncMock),
            patch.object(self.service, '_recent_topic_ids', AsyncMock(return_value=[3, 2, 1])),
            self.assertRaises(TranslationTopicUnavailableError),
        ):
            await self.service._select_topic(42)
        self.session.scalar.assert_awaited_once()

    async def test_merges_persisted_history_and_not_yet_processed_deliveries(self) -> None:
        now = datetime(2026, 11, 5, 10, 0, tzinfo=UTC)
        result = MagicMock()
        result.all.return_value = [(2, now - timedelta(seconds=2)), (3, now - timedelta(seconds=3)),
                                   (4, now - timedelta(seconds=4))]
        self.session.execute.return_value = result
        self.redis.zrevrange.return_value = [
            ('12:1', now.timestamp()), ('11:2', (now - timedelta(seconds=1)).timestamp()),
            ('invalid', now.timestamp()), ('7:0', now.timestamp()), ('²:3', now.timestamp()),
        ]
        self.assertEqual(await self.service._recent_topic_ids(42), [1, 2, 3])
        sql = str(self.session.execute.await_args.args[0].compile(compile_kwargs={'literal_binds': True}))
        self.assertIn('translation_text_views.user_id = 42', sql)
        self.assertIn('translation_texts.topic_id IS NOT NULL', sql)
        self.assertIn('GROUP BY translation_texts.topic_id', sql)
        self.assertIn('LIMIT 3', sql)

    async def test_database_history_is_used_when_redis_has_expired(self) -> None:
        now = datetime.now(UTC)
        result = MagicMock()
        result.all.return_value = [(8, now), (7, now - timedelta(days=1)), (6, now - timedelta(days=2))]
        self.session.execute.return_value = result
        self.assertEqual(await self.service._recent_topic_ids(42), [8, 7, 6])

    async def test_remembers_topic_immediately_and_releases_failed_delivery(self) -> None:
        self.redis.set.return_value = True
        text = TranslationText(id=7, topic_id=3)
        self.assertTrue(await self.service._claim_and_remember(42, text))
        self.assertEqual(self.redis.eval.await_args.args[2], 'translation-recent-topics:42')
        self.assertEqual(self.redis.eval.await_args.args[4], '7:3')
        await self.service.release_text(42, 7, 3)
        self.redis.zrem.assert_awaited_once_with('translation-recent-topics:42', '7:3')

    async def test_failed_history_write_releases_claim_and_does_not_succeed(self) -> None:
        self.redis.set.return_value = True
        self.redis.eval.side_effect = RedisError('unavailable')
        with self.assertRaises(RedisError):
            await self.service._claim_and_remember(42, TranslationText(id=7, topic_id=3))
        self.redis.delete.assert_awaited_once_with('translation-text-claim:42:7')


class DefaultTranslationTopicsTest(unittest.IsolatedAsyncioTestCase):
    async def test_initializes_ten_topics_in_empty_catalog(self) -> None:
        session = MagicMock(spec=AsyncSession)
        session.scalar = AsyncMock(return_value=None)
        session.execute = AsyncMock()
        await ensure_default_translation_topics(session)
        self.assertEqual(len(DEFAULT_TRANSLATION_TOPICS), 10)
        self.assertEqual(len(set(DEFAULT_TRANSLATION_TOPICS)), 10)
        statement = session.execute.await_args.args[0]
        self.assertIn('ON CONFLICT (name) DO NOTHING', str(statement.compile()))
        params = statement.compile().params
        self.assertEqual(len([key for key in params if key.startswith('name_m')]), 10)

    async def test_existing_catalog_and_disabled_flags_are_preserved(self) -> None:
        session = MagicMock(spec=AsyncSession)
        session.scalar = AsyncMock(return_value=1)
        session.execute = AsyncMock()
        await ensure_default_translation_topics(session)
        session.execute.assert_not_awaited()

    def test_topics_default_active_and_text_foreign_key_preserves_existing_rows(self) -> None:
        self.assertTrue(TranslationTopic.__table__.c.is_active.default.arg)
        topic_id = TranslationText.__table__.c.topic_id
        self.assertTrue(topic_id.nullable)
        self.assertEqual(next(iter(topic_id.foreign_keys)).target_fullname, 'translation_topics.id')
