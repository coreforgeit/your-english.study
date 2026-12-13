import unittest
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
from fastapi import FastAPI, HTTPException
from pydantic import ValidationError
from redis.exceptions import RedisError
from sqlalchemy.dialects import postgresql
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.exc import SQLAlchemyError
from taskiq.exceptions import SendTaskError

from ai.errors import TranslationTextGenerationError
from api.dependencies import CurrentTelegramUser, get_current_telegram_user, get_session
from api.routers.translation import get_translation_text, router
from api.schemas.translation import TranslationTextRequest
from api.services.session import get_session_service
from api.services.translation import TranslationLevelNotFoundError, TranslationService, TranslationTopicUnavailableError
from db.models import LanguageLevel, TranslationText, TranslationTextView, TranslationTopic
from enums import AnswerLanguage, TranslationErrorType
from tests.test_ai_translation_text import make_content
from tests.test_translation_error_types import make_category, make_definition


def make_text(
    text_id: int = 7,
    language: AnswerLanguage = AnswerLanguage.RU,
) -> TranslationText:
    return TranslationText(
        id=text_id, text=make_content(language).text,
        hints=make_content().model_dump()['hints'],
        language=language, level_id=3,
        topic_id=2,
        language_level=LanguageLevel(id=3, name='B1', grade=3),
    )


class TranslationServiceTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.session = MagicMock(spec=AsyncSession)
        self.session.scalar = AsyncMock()
        self.session.flush = AsyncMock()
        self.redis = AsyncMock()
        self.redis.set.return_value = True
        self.service = TranslationService(self.session, self.redis)
        selector = patch(
            'api.services.translation.TranslationPracticeErrorService.choose_for_user',
            new_callable=AsyncMock, return_value=None,
        )
        self.choose_error = selector.start()
        self.addCleanup(selector.stop)
        catalog = patch(
            'api.services.translation.get_active_translation_error_types',
            new_callable=AsyncMock,
            return_value=[make_definition(code) for code in TranslationErrorType],
        )
        catalog.start()
        self.addCleanup(catalog.stop)
        self.topic = TranslationTopic(id=2, name='Travel', is_active=True)
        self.service._select_topic = AsyncMock(return_value=self.topic)
        async def assign_text_id():
            text = self.session.add.call_args.args[0]
            text.id = 9
            text.topic_id = text.topic.id
        self.session.flush.side_effect = assign_text_id
        self.level = LanguageLevel(id=3, name='B1', grade=3)

    async def get_text(
        self,
        grade: int | None = 3,
        language: AnswerLanguage = AnswerLanguage.RU,
    ) -> TranslationText:
        return await self.service.get_text_for_user(
            user_id=42, language_level_grade=grade, language=language, session_id='session',
        )

    async def test_selects_english_text_using_request_language(self) -> None:
        text = make_text(language=AnswerLanguage.EN)
        self.session.scalar.side_effect = [self.level, text]
        self.assertIs(await self.get_text(language=AnswerLanguage.EN), text)
        sql = str(self.session.scalar.await_args.args[0].compile(
            compile_kwargs={'literal_binds': True},
        ))
        self.assertIn("translation_texts.language = 'en'", sql)

    async def test_reuses_unseen_text_without_ai(self) -> None:
        text = make_text()
        self.session.scalar.side_effect = [self.level, text]
        with patch('api.services.translation.generate_translation_text', new_callable=AsyncMock) as ai:
            result = await self.get_text()
        self.assertIs(result, text)
        ai.assert_not_awaited()
        self.session.add.assert_not_called()
        statement = self.session.scalar.await_args.args[0]
        sql = str(statement.compile(compile_kwargs={'literal_binds': True}))
        self.assertIn('translation_texts.level_id = 3', sql)
        self.assertIn("translation_texts.language = 'ru'", sql)
        self.assertIn('translation_texts.topic_id = 2', sql)
        self.assertIn('translation_text_views.user_id = 42', sql)
        self.assertIn('NOT IN', sql)
        self.redis.set.assert_awaited_once_with(
            'translation-text-claim:42:7', '1', nx=True, ex=604800,
        )

    async def test_skips_text_claimed_by_another_request(self) -> None:
        first, second = make_text(), make_text(8)
        self.session.scalar.side_effect = [self.level, first, second]
        self.redis.set.side_effect = [False, True]
        self.assertIs(await self.get_text(), second)
        sql = str(self.session.scalar.await_args.args[0].compile(
            compile_kwargs={'literal_binds': True},
        ))
        self.assertIn('translation_texts.id != 7', sql)

    async def test_generates_and_flushes_new_text(self) -> None:
        self.session.scalar.side_effect = [self.level, None]
        with patch(
            'api.services.translation.generate_translation_text',
            new_callable=AsyncMock, return_value=make_content(),
        ) as ai:
            text = await self.get_text()
        ai.assert_awaited_once_with(level='B1', language=AnswerLanguage.RU, topic='Travel', target_error_type=None)
        self.assertEqual(text.text, make_content().text)
        self.assertEqual(text.hints, make_content().model_dump()['hints'])
        self.assertIs(text.language_level, self.level)
        self.assertEqual(text.topic_id, 2)
        self.session.add.assert_called_once_with(text)
        self.session.flush.assert_awaited_once_with()

    async def test_generates_and_saves_english_text_with_same_hints(self) -> None:
        self.session.scalar.side_effect = [self.level, None]
        with patch(
            'api.services.translation.generate_translation_text',
            new_callable=AsyncMock, return_value=make_content(AnswerLanguage.EN),
        ) as ai:
            text = await self.get_text(language=AnswerLanguage.EN)
        ai.assert_awaited_once_with(level='B1', language=AnswerLanguage.EN, topic='Travel', target_error_type=None)
        self.assertEqual(text.text, make_content(AnswerLanguage.EN).text)
        self.assertEqual(text.language, AnswerLanguage.EN)
        self.assertEqual(text.hints, make_content().model_dump()['hints'])
        self.session.add.assert_called_once_with(text)
        self.session.flush.assert_awaited_once_with()

    async def test_practice_error_is_selected_for_each_text_and_passed_to_generation(self) -> None:
        self.choose_error.side_effect = [TranslationErrorType.ARTICLES, TranslationErrorType.PREPOSITIONS]
        # A targeted request must not reuse an unrelated text from the DB.
        self.session.scalar.side_effect = [
            self.level, make_category(TranslationErrorType.ARTICLES),
            self.level, make_category(TranslationErrorType.PREPOSITIONS),
        ]
        with patch('api.services.translation.generate_translation_text', new_callable=AsyncMock,
                   return_value=make_content()) as ai:
            await self.get_text()
            await self.get_text()
        self.assertEqual(self.session.scalar.await_count, 4)
        self.assertEqual([call.kwargs['target_error_type'] for call in ai.await_args_list], [
            make_definition(TranslationErrorType.ARTICLES), make_definition(TranslationErrorType.PREPOSITIONS),
        ])
        self.choose_error.assert_awaited_with(user_id=42, session_id='session', active_codes=set(TranslationErrorType))

    async def test_falls_back_to_settings_then_a1(self) -> None:
        for grade, expected in ((4, 4), (None, 1)):
            with self.subTest(settings_grade=grade):
                self.session.scalar.side_effect = [self.level, make_text()]
                with patch(
                    'api.services.translation.UserSettingsService.get_effective_language_level',
                    new_callable=AsyncMock, return_value=grade,
                ) as settings_level:
                    await self.get_text(None)
                settings_level.assert_awaited_once_with(42)
                query = self.session.scalar.await_args_list[-2].args[0]
                self.assertEqual(query.compile().params['grade_1'], expected)

    async def test_missing_level_does_not_call_ai(self) -> None:
        self.session.scalar.return_value = None
        with self.assertRaises(TranslationLevelNotFoundError):
            await self.get_text()
        self.redis.set.assert_not_awaited()

    def test_models_inherit_base_and_view_is_unique(self) -> None:
        from db.models.base import Base
        self.assertTrue(issubclass(TranslationText, Base))
        self.assertTrue(issubclass(TranslationTextView, Base))
        self.assertIsInstance(TranslationText.__table__.c.hints.type, postgresql.JSONB)
        constraints = TranslationTextView.__table__.constraints
        self.assertTrue(any(
            constraint.name == 'uq_translation_text_views_user_text'
            for constraint in constraints
        ))


class TranslationRouterTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.session = MagicMock(spec=AsyncSession)
        self.session.commit = AsyncMock()
        self.sessions = SimpleNamespace(redis=AsyncMock())
        self.user = CurrentTelegramUser(id=42, session_id='session', language_level=3)
        self.service = MagicMock()
        self.service.get_text_for_user = AsyncMock(return_value=make_text())
        self.service.release_text = AsyncMock()

    async def request(self):
        return await get_translation_text(
            TranslationTextRequest(language='ru'), self.user, self.session, self.sessions,
        )

    async def test_returns_contract_and_commits_before_dispatch(self) -> None:
        calls = []
        self.session.commit.side_effect = lambda: calls.append('commit')
        enqueue = AsyncMock(side_effect=lambda **kwargs: calls.append('enqueue'))
        with (
            patch('api.routers.translation.TranslationService', return_value=self.service),
            patch('api.routers.translation.record_translation_text_view.kiq', enqueue),
        ):
            response = await self.request()
        self.assertEqual(calls, ['commit', 'enqueue'])
        self.assertEqual(response.model_dump(mode='json'), {'data': {
            'id': 7, 'text': make_content().text, 'level': 'B1', 'language': 'ru',
            'hints': make_content().model_dump()['hints'],
            'practice_error': None,
        }})
        self.service.get_text_for_user.assert_awaited_once_with(
            user_id=42, language_level_grade=3, language=AnswerLanguage.RU, session_id='session',
        )
        queued = enqueue.await_args.kwargs
        self.assertEqual({key: value for key, value in queued.items() if key != 'shown_at'}, {
            'user_id': 42, 'text_id': 7, 'session_id': 'session',
        })
        self.assertIsNotNone(datetime.fromisoformat(queued['shown_at']).tzinfo)

    async def test_failed_dispatch_releases_text_and_returns_503(self) -> None:
        with (
            patch('api.routers.translation.TranslationService', return_value=self.service),
            patch('api.routers.translation.record_translation_text_view.kiq',
                  new_callable=AsyncMock, side_effect=SendTaskError()),
            self.assertRaises(HTTPException) as error,
        ):
            await self.request()
        self.assertEqual(error.exception.status_code, 503)
        self.service.release_text.assert_awaited_once_with(42, 7, 2)

    async def test_failed_commit_releases_topic_history_and_text_claim(self) -> None:
        self.session.commit.side_effect = SQLAlchemyError('commit failed')
        with (
            patch('api.routers.translation.TranslationService', return_value=self.service),
            patch('api.routers.translation.record_translation_text_view.kiq', new_callable=AsyncMock) as enqueue,
            self.assertRaises(SQLAlchemyError),
        ):
            await self.request()
        self.service.release_text.assert_awaited_once_with(42, 7, 2)
        enqueue.assert_not_awaited()

    async def test_maps_ai_redis_and_level_errors(self) -> None:
        for exception, expected in (
            (TranslationTextGenerationError(), 502),
            (RedisError(), 503),
            (TranslationLevelNotFoundError(), 409),
            (TranslationTopicUnavailableError(), 503),
        ):
            with self.subTest(exception=type(exception)):
                self.service.get_text_for_user.side_effect = exception
                with (
                    patch('api.routers.translation.TranslationService', return_value=self.service),
                    self.assertRaises(HTTPException) as error,
                ):
                    await self.request()
                self.assertEqual(error.exception.status_code, expected)
        self.session.commit.assert_not_awaited()

    def test_request_accepts_both_languages_but_no_unknown_language_or_client_level(self) -> None:
        for language in ('ru', 'en'):
            self.assertEqual(TranslationTextRequest(language=language).language, language)
        for payload in ({'language': 'xx'}, {'level': 'C2'}):
            with self.subTest(payload=payload), self.assertRaises(ValidationError):
                TranslationTextRequest.model_validate(payload)

    async def test_http_route_requires_authentication(self) -> None:
        app = FastAPI()
        app.include_router(router, prefix='/api')
        app.dependency_overrides[get_session] = lambda: self.session
        app.dependency_overrides[get_session_service] = lambda: self.sessions
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url='http://test',
        ) as client:
            response = await client.post('/api/telegram-app/translation/text', json={'language': 'ru'})
        self.assertEqual(response.status_code, 401)

    async def test_http_request_validation_and_response(self) -> None:
        app = FastAPI()
        app.include_router(router, prefix='/api')
        app.dependency_overrides[get_session] = lambda: self.session
        app.dependency_overrides[get_session_service] = lambda: self.sessions
        app.dependency_overrides[get_current_telegram_user] = lambda: self.user
        with (
            patch('api.routers.translation.TranslationService', return_value=self.service),
            patch('api.routers.translation.record_translation_text_view.kiq', new_callable=AsyncMock),
        ):
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url='http://test',
            ) as client:
                invalid = await client.post('/api/telegram-app/translation/text', json={'language': 'xx'})
                for language in (AnswerLanguage.RU, AnswerLanguage.EN):
                    self.service.get_text_for_user.return_value = make_text(language=language)
                    valid = await client.post('/api/telegram-app/translation/text', json={'language': language.value})
                    self.assertEqual(valid.status_code, 200)
                    self.assertEqual(valid.json()['data']['language'], language.value)
                    self.assertEqual(valid.json()['data']['hints'], make_content().model_dump()['hints'])
                    self.service.get_text_for_user.assert_awaited_with(
                        user_id=42, language_level_grade=3, language=language, session_id='session',
                    )
        self.assertEqual(invalid.status_code, 422)
        self.assertEqual(valid.status_code, 200)
        self.assertEqual(valid.json()['data']['level'], 'B1')
