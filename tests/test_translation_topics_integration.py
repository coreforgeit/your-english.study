import asyncio
import os
import unittest
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import sqlalchemy as sa
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from api.services.translation import TranslationService
from db.models import LanguageLevel, TranslationAnswerError, TranslationErrorCategory, TranslationText, TranslationTopic, User
from api.schemas.translation import TranslationTextRead
from db.models.base import Base
from enums import AnswerLanguage
from services.translation_text import TranslationTextContent
from services.translation_error_catalog import seed_translation_error_catalog


@unittest.skipUnless(
    os.environ.get('TEST_DATABASE_URL') and os.environ.get('TEST_REDIS_URL'),
    'Не заданы адреса тестовых PostgreSQL и Redis',
)
class TranslationTopicsIntegrationTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        suffix = uuid4().hex
        self.schema = f'test_translation_topics_{suffix}'
        self.user_id = int(suffix[:14], 16)
        self.engine = create_async_engine(
            os.environ['TEST_DATABASE_URL'],
            execution_options={'schema_translate_map': {None: self.schema}},
        )
        self.addAsyncCleanup(self.engine.dispose)
        async with self.engine.begin() as connection:
            await connection.execute(sa.schema.CreateSchema(self.schema))
            self.addAsyncCleanup(self._drop_schema)
            await connection.run_sync(Base.metadata.create_all)
        self.sessions = async_sessionmaker(self.engine, expire_on_commit=False)
        self.redis = Redis.from_url(os.environ['TEST_REDIS_URL'], decode_responses=True)
        self.addAsyncCleanup(self.redis.aclose)
        self.addAsyncCleanup(self._delete_history)
        async with self.sessions() as session:
            session.add(User(id=self.user_id, full_name='Проверка выбора тем'))
            session.add(LanguageLevel(id=1, name='A1', grade=1))
            await session.commit()

    async def _drop_schema(self) -> None:
        async with self.engine.begin() as connection:
            await connection.execute(sa.schema.DropSchema(self.schema, cascade=True))

    async def _delete_history(self) -> None:
        keys = [key async for key in self.redis.scan_iter(
            match=f'translation-text-claim:{self.user_id}:*',
        )]
        keys.append(TranslationService._recent_topics_key(self.user_id))
        keys.append(f'translation-practice-errors:{self.user_id}:{self.schema}')
        await self.redis.delete(*keys)

    async def _get_text(self) -> None:
        async with self.sessions() as session:
            await TranslationService(session, self.redis).get_text_for_user(
                user_id=self.user_id, language_level_grade=1, language=AnswerLanguage.RU,
                session_id=self.schema,
            )
            await session.commit()

    async def test_no_repeat_with_delayed_views_and_concurrent_requests(self) -> None:
        content = TranslationTextContent(
            text='В телефоне новая батарея.',
            hints=[{'word': 'battery', 'pronunciation': '/ˈbætəri/', 'translation': 'батарея'}],
        )
        with patch(
            'api.services.translation.generate_translation_text',
            new_callable=AsyncMock, return_value=content,
        ):
            for _ in range(8):
                await self._get_text()
            await asyncio.gather(self._get_text(), self._get_text())
        async with self.sessions() as session:
            topic_ids = list((await session.scalars(
                sa.select(TranslationText.topic_id).order_by(TranslationText.id),
            )).all())
            self.assertEqual(len(topic_ids), 10)
            self.assertNotIn(None, topic_ids)
            for index, topic_id in enumerate(topic_ids):
                self.assertNotIn(topic_id, topic_ids[max(0, index - 3):index])
            self.assertEqual(await session.scalar(sa.select(sa.func.count(TranslationTopic.id))), 10)

    async def test_target_rule_and_cards_reach_response_and_disabled_rule_leaves_session_cache(self):
        async with self.sessions() as session:
            connection = await session.connection()
            await connection.run_sync(seed_translation_error_catalog)
            source = TranslationText(text='Текст.', hints=[], level_id=1, language=AnswerLanguage.RU)
            session.add(source)
            await session.flush()
            session.add(TranslationAnswerError(
                user_id=self.user_id, text_id=source.id, answer_id=uuid4(), error_index=0,
                original='a apple', corrected='an apple', comment='Нужен an.', error_type='G01',
            ))
            await session.commit()
        content = TranslationTextContent(
            text='Мне нужна ручка.', hints=[{'word': 'pen', 'pronunciation': '/pen/', 'translation': 'ручка'}],
        )
        with patch('api.services.translation.generate_translation_text', new_callable=AsyncMock, return_value=content) as ai:
            async with self.sessions() as session:
                text = await TranslationService(session, self.redis).get_text_for_user(
                    user_id=self.user_id, language_level_grade=1, language=AnswerLanguage.RU, session_id=self.schema,
                )
                response = TranslationTextRead.model_validate(text)
                self.assertEqual(response.practice_error.code, 'G01')
                self.assertEqual(len(response.practice_error.hints), 5)
                self.assertEqual(text.practice_error_code, 'G01')
                self.assertEqual(ai.await_args.kwargs['target_error_type'].name, 'Артикли')
                await session.execute(sa.update(TranslationErrorCategory).where(
                    TranslationErrorCategory.code == 'G01',
                ).values(is_active=False))
                await session.commit()
            async with self.sessions() as session:
                text = await TranslationService(session, self.redis).get_text_for_user(
                    user_id=self.user_id, language_level_grade=1, language=AnswerLanguage.RU, session_id=self.schema,
                )
                self.assertIsNone(TranslationTextRead.model_validate(text).practice_error)
                self.assertIsNone(ai.await_args.kwargs['target_error_type'])
                await session.commit()


if __name__ == '__main__':
    unittest.main()
