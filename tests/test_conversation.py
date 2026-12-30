import json
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
from fastapi import FastAPI
from sqlalchemy.ext.asyncio import AsyncSession

from ai.errors import SpeechGenerationError
from api.dependencies import CurrentTelegramUser, get_current_telegram_user, get_session
from api.routers import api_router
from api.services.session import get_session_service
from db.models import LanguageLevel


class ConversationTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.key = 'conversation:42:session'
        self.user = CurrentTelegramUser(id=42, session_id='session', language_level=3)
        self.session = MagicMock(spec=AsyncSession)
        self.session.scalar.side_effect = ['Travel', LanguageLevel(name='B1'), LanguageLevel(name='B1')]
        self.redis = AsyncMock()
        self.redis.get.return_value = None
        self.redis.eval.side_effect = self._save

        app = FastAPI()
        app.include_router(api_router, prefix='/api')
        app.dependency_overrides[get_current_telegram_user] = lambda: self.user
        app.dependency_overrides[get_session] = lambda: self.session
        app.dependency_overrides[get_session_service] = lambda: SimpleNamespace(redis=self.redis)
        self.client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test')
        self.addAsyncCleanup(self.client.aclose)

        self._patch('ensure_default_translation_topics', AsyncMock())
        self.generate = self._patch('generate_conversation_reply', AsyncMock(return_value='Have you been hiking?'))
        self._patch('get_openai_client', MagicMock())
        self.transcribe = self._patch('AudioTranscriptionService.transcribe_audio', AsyncMock(
            return_value=SimpleNamespace(text=' Yes, last summer. '),
        ))
        self.speak = self._patch('TextToSpeechService.synthesize', AsyncMock(return_value=b'mp3'))

    def _patch(self, name, replacement):
        patcher = patch(f'api.services.conversation.{name}', replacement)
        self.addCleanup(patcher.stop)
        return patcher.start()

    async def _save(self, _script, num_keys, key, expected, updated, ttl):
        self.assertEqual((num_keys, key, ttl), (1, self.key, 3600))
        self.assertEqual(expected, self.redis.get.return_value or '')
        self.redis.get.return_value = updated.decode()
        return 1

    async def post(self, file=None):
        files = {'audio_file': file} if file is not None else None
        return await self.client.post('/api/telegram-app/conversation', files=files)

    async def test_voice_turns_persist_full_context_and_resume_with_latest_answer(self) -> None:
        first = await self.post()
        self.assertEqual(first.status_code, 200)
        self.assertEqual(first.headers['content-type'], 'audio/mpeg')
        self.assertEqual(first.headers['cache-control'], 'no-store')
        self.assertEqual(first.content, b'mp3')
        self.generate.assert_awaited_once_with(topic='Travel', level='B1', messages=[])

        self.generate.return_value = 'Where did you go?'
        second = await self.post(('voice.m4a', b'voice', 'audio/mp4'))
        self.assertEqual(second.status_code, 200)
        self.transcribe.assert_awaited_once()
        self.assertEqual(self.transcribe.await_args.args, (b'voice',))
        self.assertEqual(self.transcribe.await_args.kwargs['language'], 'en')
        self.assertEqual(self.transcribe.await_args.kwargs['filename'], 'voice.m4a')
        context = [
            {'role': 'assistant', 'content': 'Have you been hiking?'},
            {'role': 'user', 'content': 'Yes, last summer.'},
        ]
        self.assertEqual(self.generate.await_args.kwargs['messages'], context)
        self.assertEqual(json.loads(self.redis.get.return_value)['messages'], [
            *context, {'role': 'assistant', 'content': 'Where did you go?'},
        ])

        resumed = await self.post()
        self.assertEqual(resumed.status_code, 200)
        self.assertEqual(self.speak.await_args.args, ('Where did you go?',))
        self.assertEqual(self.generate.await_count, 2)
        self.assertEqual(self.redis.eval.await_count, 2)

    async def test_missing_dialog_and_bad_upload_do_not_start_a_turn(self) -> None:
        for upload, expected in (
            (('voice.webm', b'voice', 'audio/webm'), 409),
            (('voice.txt', b'text', 'text/plain'), 415),
            (('voice.webm', b'', 'audio/webm'), 422),
        ):
            with self.subTest(expected=expected):
                self.assertEqual((await self.post(upload)).status_code, expected)
        self.transcribe.assert_not_awaited()
        self.generate.assert_not_awaited()
        self.redis.eval.assert_not_awaited()

    async def test_failed_speech_does_not_save_partial_turn(self) -> None:
        await self.post()
        previous = self.redis.get.return_value
        self.speak.side_effect = SpeechGenerationError('unavailable')

        response = await self.post(('voice.webm', b'voice', 'audio/webm'))

        self.assertEqual(response.status_code, 503)
        self.assertEqual(self.redis.get.return_value, previous)
        self.redis.eval.assert_awaited_once()

    async def test_concurrent_update_returns_conflict(self) -> None:
        self.redis.eval.side_effect = None
        self.redis.eval.return_value = 0
        self.assertEqual((await self.post()).status_code, 409)
