import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
from fastapi import FastAPI, HTTPException
from redis.exceptions import RedisError
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession
from taskiq.exceptions import SendTaskError

from ai.errors import WordTranslationError
from api.dependencies import CurrentTelegramUser, get_current_telegram_user, get_session
from api.routers.translation import router, translate_word
from api.schemas.translation import WordTranslationRequest
from api.services.session import SESSION_TTL_SECONDS, get_session_service
from api.services.word_translation import WordTranslationService, WordTranslationUnavailableError
from db.models import WordEn, WordRu
from enums import AnswerLanguage, WordSource, WordStatus
from services.word_translation import CachedWordTranslation, WordTranslationEntry, WordTranslationResult
from tests.test_ai_word_translation import make_word_result


def make_word(word_id=7, word='battery', translations=('батарея', 'аккумулятор'), part='noun'):
    return WordEn(
        id=word_id, word=word, part_of_speech=part, status=WordStatus.ALLOWED,
        translations=[WordRu(word=value) for value in translations], is_reviewed=True,
    )


class WordTranslationServiceTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.session = MagicMock(spec=AsyncSession)
        self.session.execute = AsyncMock()
        self.session.scalars = AsyncMock()
        self.session.flush = AsyncMock()
        self.redis = AsyncMock()
        self.redis.getex.return_value = None
        self.service = WordTranslationService(self.session, self.redis)
        self.words = []

        async def lookup(word, language):
            if language == AnswerLanguage.EN:
                return [item for item in self.words if item.word.casefold() == word]
            return [item for item in self.words if any(value.word.casefold() == word for value in item.translations)]

        async def flush():
            for index, item in enumerate(self.words, start=101):
                if item.id is None:
                    item.id = index

        self.lookup = AsyncMock(side_effect=lookup)
        self.service._find_words = self.lookup
        self.session.add.side_effect = lambda item: self.words.append(item)
        self.session.flush.side_effect = flush

    async def translate(self, word='battery', language=AnswerLanguage.EN):
        return await self.service.translate(WordTranslationRequest(word=word, language=language), session_id='session')

    async def test_returns_all_english_matches_and_deduplicates_translations(self) -> None:
        self.words = [make_word(), make_word(8, translations=('Батарея', 'батарейка'), part='phrase')]
        with patch('api.services.word_translation.translate_dictionary_word', new_callable=AsyncMock) as ai:
            result = await self.translate(' BATTERY ')
        self.assertEqual(result.translations, ['батарея', 'аккумулятор', 'батарейка'])
        self.assertEqual(result.word_ids, [7, 8])
        ai.assert_not_awaited()
        self.session.add.assert_not_called()

    async def test_russian_returns_all_linked_english_words(self) -> None:
        self.words = [make_word(), make_word(8, word='cell'), make_word(9, word='battery', part='phrase')]
        result = await self.translate('батарея', AnswerLanguage.RU)
        self.assertEqual(result.translations, ['battery', 'cell'])
        self.assertEqual(result.word_ids, [7, 8, 9])

    async def test_cache_hit_skips_dictionary_lookup_and_ai(self) -> None:
        cached = CachedWordTranslation(translations=['батарея'], word_ids=[7])
        self.redis.getex.return_value = cached.model_dump_json()
        with patch('api.services.word_translation.translate_dictionary_word', new_callable=AsyncMock) as ai:
            result = await self.translate()
        self.assertEqual(result, cached)
        self.lookup.assert_not_awaited()
        ai.assert_not_awaited()
        self.assertEqual(self.redis.getex.await_args.kwargs['ex'], SESSION_TTL_SECONDS)

    async def test_corrupt_cache_is_discarded_and_redis_failure_falls_back_to_db(self) -> None:
        self.words = [make_word()]
        self.redis.getex.return_value = '{"word_ids": [true], "translations": ["батарея"]}'
        result = await self.translate()
        self.assertEqual(result.word_ids, [7])
        self.redis.delete.assert_awaited_once()
        self.redis.getex.side_effect = RedisError('unavailable')
        self.assertEqual((await self.translate()).translations, ['батарея', 'аккумулятор'])

    async def test_generates_and_persists_missing_english_word(self) -> None:
        with patch('api.services.word_translation.translate_dictionary_word',
                   new_callable=AsyncMock, return_value=make_word_result()) as ai:
            result = await self.translate()
        ai.assert_awaited_once_with(word='battery', language=AnswerLanguage.EN)
        self.assertEqual(result.translations, ['батарея', 'аккумулятор'])
        self.assertEqual(len(self.words), 1)
        self.assertEqual(self.words[0].source, WordSource.GPT)
        self.assertFalse(self.words[0].is_reviewed)
        self.assertIsNotNone(self.words[0].id)
        self.redis.set.assert_not_awaited()

    async def test_russian_ai_reuses_existing_english_entry_and_saves_russian_form(self) -> None:
        self.words = [make_word(word='walk', translations=('ходить',), part='verb')]
        generated = WordTranslationResult(is_appropriate=True, entries=[
            WordTranslationEntry(word='walk', part_of_speech='verb', translations=['ходить']),
            WordTranslationEntry(word='stroll', part_of_speech='verb', translations=['прогуливаться']),
        ])
        with patch('api.services.word_translation.translate_dictionary_word', new_callable=AsyncMock, return_value=generated):
            result = await self.translate('гулять', AnswerLanguage.RU)
        self.assertEqual(result.translations, ['walk', 'stroll'])
        self.assertEqual(len(self.words), 2)
        self.assertEqual(self.session.add.call_count, 1)
        for word in self.words:
            self.assertIn('гулять', word.translation_words)
        locks = [list(call.args[0].compile().params.values())[0] for call in self.session.execute.await_args_list]
        self.assertEqual(locks, ['stroll', 'walk'])

    async def test_concurrent_creation_reuses_existing_row_and_reads_all_variants(self) -> None:
        first, second = make_word(), make_word(8, translations=('батарейка',), part='phrase')
        self.lookup.side_effect = [[], [first, second], [first, second]]
        with patch('api.services.word_translation.translate_dictionary_word', new_callable=AsyncMock, return_value=make_word_result()):
            result = await self.translate()
        self.session.add.assert_not_called()
        self.assertEqual(result.word_ids, [7, 8])
        self.assertEqual(result.translations, ['батарея', 'аккумулятор', 'батарейка'])

    async def test_untranslatable_and_blocked_words_are_not_created(self) -> None:
        with (
            patch('api.services.word_translation.translate_dictionary_word', new_callable=AsyncMock,
                  return_value=WordTranslationResult(is_appropriate=False, entries=[])),
            self.assertRaises(WordTranslationUnavailableError),
        ):
            await self.translate()
        self.session.add.assert_not_called()
        self.words = [make_word()]
        self.words[0].status = WordStatus.FORBIDDEN
        with (
            patch('api.services.word_translation.translate_dictionary_word', new_callable=AsyncMock) as ai,
            self.assertRaises(WordTranslationUnavailableError),
        ):
            await self.translate()
        ai.assert_not_awaited()

    async def test_cache_is_scoped_by_session_and_language_and_uses_session_ttl(self) -> None:
        payload = WordTranslationRequest(word='BATTERY', language='en')
        normalized = WordTranslationRequest(word=' battery ', language='en')
        key = self.service._cache_key(payload, 'session')
        self.assertEqual(key, self.service._cache_key(normalized, 'session'))
        self.assertNotEqual(key, self.service._cache_key(payload, 'other-session'))
        self.assertNotEqual(key, self.service._cache_key(payload.model_copy(update={'language': AnswerLanguage.RU}), 'session'))
        cached = CachedWordTranslation(translations=['батарея'], word_ids=[7])
        await self.service.cache_translation(payload, 'session', cached)
        self.redis.set.assert_awaited_once_with(key, cached.model_dump_json(), ex=SESSION_TTL_SECONDS)
        self.redis.set.side_effect = RedisError('unavailable')
        await self.service.cache_translation(payload, 'session', cached)

    async def test_real_lookup_uses_word_en_for_english_and_word_ru_for_russian(self) -> None:
        result = MagicMock()
        result.unique.return_value.all.return_value = []
        self.session.scalars.return_value = result
        for language, table in ((AnswerLanguage.EN, 'words_en'), (AnswerLanguage.RU, 'words_ru')):
            await WordTranslationService._find_words(self.service, 'battery', language)
            sql = str(self.session.scalars.await_args.args[0].compile(compile_kwargs={'literal_binds': True}))
            self.assertIn(f"lower({table}.word) = 'battery'", sql)


class WordTranslationRouterTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.user = CurrentTelegramUser(id=42, session_id='session', language_level=3)
        self.session = MagicMock(spec=AsyncSession)
        self.session.commit = AsyncMock()
        self.sessions = SimpleNamespace(redis=AsyncMock())
        self.service = MagicMock()
        self.result = CachedWordTranslation(translations=['батарея', 'аккумулятор'], word_ids=[7, 8])
        self.service.translate = AsyncMock(return_value=self.result)
        self.service.cache_translation = AsyncMock()
        self.payload = WordTranslationRequest(word='Battery', language='en')

    async def request(self):
        return await translate_word(self.payload, self.user, self.session, self.sessions)

    async def test_commits_before_dispatch_and_caches_only_after_success(self) -> None:
        calls = []
        self.session.commit.side_effect = lambda: calls.append('commit')
        self.service.cache_translation.side_effect = lambda *args: calls.append('cache')
        enqueue = AsyncMock(side_effect=lambda **kwargs: calls.append('queue'))
        with (
            patch('api.routers.translation.WordTranslationService', return_value=self.service),
            patch('api.routers.translation.record_translated_word.kiq', enqueue),
        ):
            response = await self.request()
        self.assertEqual(calls, ['commit', 'queue', 'queue', 'cache'])
        self.assertEqual(response.model_dump(mode='json'), {'data': {
            'word': 'Battery', 'translations': ['батарея', 'аккумулятор'],
        }})
        self.assertEqual([call.kwargs['word_id'] for call in enqueue.await_args_list], [7, 8])
        for call in enqueue.await_args_list:
            self.assertEqual(call.kwargs['user_id'], 42)
            self.assertEqual(call.kwargs['session_id'], 'session')

    async def test_cache_hit_still_adds_words_to_current_user_dictionary(self) -> None:
        service = WordTranslationService(self.session, self.sessions.redis)
        self.sessions.redis.getex.return_value = self.result.model_dump_json()
        with (
            patch('api.routers.translation.WordTranslationService', return_value=service),
            patch('api.routers.translation.record_translated_word.kiq', new_callable=AsyncMock) as enqueue,
        ):
            response = await self.request()
        self.assertEqual(response.data.word, 'Battery')
        self.assertEqual(enqueue.await_count, 2)
        self.session.scalars.assert_not_called()

    async def test_queue_failure_returns_503_and_does_not_cache(self) -> None:
        with (
            patch('api.routers.translation.WordTranslationService', return_value=self.service),
            patch('api.routers.translation.record_translated_word.kiq', new_callable=AsyncMock, side_effect=SendTaskError()),
            self.assertRaises(HTTPException) as error,
        ):
            await self.request()
        self.assertEqual(error.exception.status_code, 503)
        self.session.commit.assert_awaited_once()
        self.service.cache_translation.assert_not_awaited()

    async def test_failed_commit_neither_dispatches_nor_caches_unpersisted_words(self) -> None:
        self.session.commit.side_effect = SQLAlchemyError('commit failed')
        with (
            patch('api.routers.translation.WordTranslationService', return_value=self.service),
            patch('api.routers.translation.record_translated_word.kiq', new_callable=AsyncMock) as enqueue,
            self.assertRaises(SQLAlchemyError),
        ):
            await self.request()
        enqueue.assert_not_awaited()
        self.service.cache_translation.assert_not_awaited()

    async def test_maps_translation_errors(self) -> None:
        for exception, expected in (
            (WordTranslationUnavailableError(), 404), (WordTranslationError(), 502), (SendTaskError(), 503),
        ):
            with self.subTest(exception=type(exception)):
                self.service.translate.side_effect = exception
                with (
                    patch('api.routers.translation.WordTranslationService', return_value=self.service),
                    self.assertRaises(HTTPException) as error,
                ):
                    await self.request()
                self.assertEqual(error.exception.status_code, expected)
        self.session.commit.assert_not_awaited()

    async def test_http_request_response_and_validation(self) -> None:
        app = FastAPI()
        app.include_router(router, prefix='/api')
        app.dependency_overrides[get_session] = lambda: self.session
        app.dependency_overrides[get_current_telegram_user] = lambda: self.user
        app.dependency_overrides[get_session_service] = lambda: self.sessions
        with (
            patch('api.routers.translation.WordTranslationService', return_value=self.service),
            patch('api.routers.translation.record_translated_word.kiq', new_callable=AsyncMock),
        ):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test') as client:
                response = await client.post('/api/telegram-app/translation/word', json=self.payload.model_dump(mode='json'))
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.json()['data']['word'], 'Battery')
                for payload in ({'word': '', 'language': 'en'}, {'word': '   ', 'language': 'ru'},
                                {'word': 'x' * 256, 'language': 'en'}, {'word': 'battery', 'language': 'xx'},
                                {'word': 'battery', 'language': 'ru'}, {'word': 'батарея', 'language': 'en'}):
                    response = await client.post('/api/telegram-app/translation/word', json=payload)
                    self.assertEqual(response.status_code, 422)

    async def test_http_authentication_is_required(self) -> None:
        app = FastAPI()
        app.include_router(router, prefix='/api')
        app.dependency_overrides[get_session] = lambda: self.session
        app.dependency_overrides[get_session_service] = lambda: self.sessions
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test') as client:
            response = await client.post('/api/telegram-app/translation/word', json={'word': 'battery', 'language': 'en'})
        self.assertEqual(response.status_code, 401)
