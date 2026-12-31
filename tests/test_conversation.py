import json
import unittest
from base64 import b64decode
from datetime import UTC, datetime, time, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

import httpx
from fastapi import FastAPI
from sqlalchemy.ext.asyncio import AsyncSession

from ai.conversation import ConversationReply, generate_conversation_reply
from ai.errors import SpeechGenerationError
from api.dependencies import CurrentTelegramUser, get_current_telegram_user, get_session
from api.routers import api_router
from api.services.session import get_session_service
from db.models import LanguageLevel, UserSettings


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
        self.generate = self._patch('generate_conversation_reply', AsyncMock(return_value=ConversationReply(
            text='Have you been hiking?', answer_starters=['Yes, I went to…', 'I usually hike near…'],
        )))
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
        self.assertEqual((num_keys, key), (1, self.key))
        self.assertIn(ttl, (0, 3600))
        if expected != (self.redis.get.return_value or ''):
            return 0
        self.redis.get.return_value = updated.decode()
        return 1

    async def post(self, file=None, *, accept='application/json', data=None):
        files = {'audio_file': file} if file is not None else None
        return await self.client.post('/api/telegram-app/conversation', files=files, data=data, headers={'Accept': accept})

    async def report(self, visit_id, counts=None, **flags):
        return await self.client.post('/api/telegram-app/conversation/metrics', json={
            'visit_id': visit_id, 'counts': counts or {}, **flags,
        })

    async def test_voice_turns_persist_full_context_and_resume_with_latest_answer(self) -> None:
        first = await self.post()
        self.assertEqual(first.status_code, 200)
        self.assertEqual(first.headers['content-type'], 'application/json')
        self.assertEqual(first.headers['cache-control'], 'no-store')
        self.assertEqual(first.headers['vary'], 'Accept')
        self.assertEqual(b64decode(first.json()['audio_base64']), b'mp3')
        self.assertEqual(first.json()['text'], 'Have you been hiking?')
        self.assertEqual(first.json()['answer_starters'], ['Yes, I went to…', 'I usually hike near…'])
        self.assertEqual(self.speak.await_args.args, ('Have you been hiking?',))
        self.generate.assert_awaited_once_with(topic='Travel', level='B1', messages=[])

        self.generate.return_value = ConversationReply(
            text='Where did you go?', answer_starters=['I went to…', 'We visited…'],
        )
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
        state = json.loads(self.redis.get.return_value)
        self.assertEqual(state['messages'], [
            *context, {'role': 'assistant', 'content': 'Where did you go?'},
        ])
        self.assertEqual(state['answer_starters'], ['I went to…', 'We visited…'])

        resumed = await self.post()
        self.assertEqual(resumed.status_code, 200)
        self.assertEqual(resumed.json(), second.json())
        self.assertEqual(self.speak.await_args.args, ('Where did you go?',))
        self.assertEqual(self.generate.await_count, 2)
        self.assertEqual(self.redis.eval.await_count, 2)

    async def test_legacy_audio_clients_and_stored_conversations_are_supported(self) -> None:
        self.redis.get.return_value = json.dumps({
            'topic': 'Travel', 'messages': [{'role': 'assistant', 'content': 'Have you been hiking?'}],
        })
        legacy = await self.post(accept='audio/mpeg')
        self.assertEqual(legacy.headers['content-type'], 'audio/mpeg')
        self.assertEqual(legacy.content, b'mp3')

        reply = await self.post()
        self.assertEqual(reply.json()['text'], 'Have you been hiking?')
        self.assertEqual(reply.json()['answer_starters'], [])
        self.generate.assert_not_awaited()
        self.redis.eval.assert_not_awaited()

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

    async def test_settings_return_the_effective_grade_for_automatic_recording(self) -> None:
        settings = UserSettings(
            selected_language_level_id=42, system_language_level_id=86,
            reminders_enabled=True, timezone=None, reminder_time=time(20),
        )
        self.session.scalar.side_effect = [settings, 4]
        response = await self.client.get('/api/telegram-app/settings')

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()['data']['language_level_grade'], 4)

    async def test_metrics_merge_with_turns_and_exclude_time_between_visits(self) -> None:
        clock = self._patch('datetime', MagicMock())
        started = datetime(2027, 1, 3, 12, tzinfo=UTC)
        clock.now.return_value = started
        visit_id = str(uuid4())
        self.assertEqual((await self.post(data={'visit_id': visit_id})).status_code, 200)

        answer = ConversationReply(text='Where did you go?', answer_starters=['I visited…'])
        counts = {
            'replay_count': 2, 'slow_replay_count': 1, 'transcript_open_count': 1,
            'automatic_starter_count': 1, 'requested_starter_count': 1, 'manual_pause_count': 1,
        }

        async def generate_during_metrics_update(**_):
            self.assertEqual((await self.report(visit_id, counts, used_manual=True)).status_code, 204)
            return answer

        self.generate.side_effect = generate_during_metrics_update
        self.transcribe.return_value.text = 'I walked, I WALKED; don’t don\'t.'
        clock.now.return_value = started + timedelta(seconds=10)
        result = await self.post(('voice.webm', b'voice', 'audio/webm'), data={
            'visit_id': visit_id, 'active_speech_ms': '3000', 'response_delay_ms': '2500',
        })
        self.assertEqual(result.status_code, 200)
        self.assertEqual(self.generate.await_count, 2)

        clock.now.return_value = started + timedelta(seconds=15)
        self.assertEqual((await self.report(visit_id, counts, ended=True)).status_code, 204)
        clock.now.return_value = started + timedelta(seconds=25)
        self.assertEqual((await self.report(visit_id, {'replay_count': 1}, ended=True)).status_code, 204)
        self.assertEqual(self.redis.eval.await_args.args[-1], 0)

        second_visit = str(uuid4())
        clock.now.return_value = started + timedelta(seconds=45)
        self.assertEqual((await self.post(data={'visit_id': second_visit})).status_code, 200)
        clock.now.return_value = started + timedelta(seconds=50)
        self.assertEqual((await self.report(second_visit, used_automatic=True, ended=True)).status_code, 204)

        metrics = json.loads(self.redis.get.return_value)['metrics']
        self.assertEqual(datetime.fromisoformat(metrics['started_at']), started)
        self.assertEqual(datetime.fromisoformat(metrics['ended_at']), started + timedelta(seconds=50))
        self.assertEqual(metrics['original_topic'], 'Travel')
        self.assertEqual(metrics['assistant_level'], 'B1')
        self.assertEqual(metrics['mode'], 'mixed')
        self.assertEqual(metrics['duration_ms'], 20_000)
        self.assertEqual(metrics['active_speech_ms'], 3000)
        self.assertEqual((metrics['user_turn_count'], metrics['assistant_turn_count']), (1, 2))
        self.assertEqual((metrics['user_word_count'], metrics['unique_word_form_count']), (6, 3))
        self.assertEqual(metrics['average_words_per_turn'], 6)
        self.assertEqual(metrics['words_per_minute'], 120)
        self.assertEqual(metrics['average_response_delay_ms'], 2500)
        self.assertEqual(metrics['actions'], counts)

    async def test_visit_updates_require_a_registered_visit_and_consistent_counts(self) -> None:
        await self.post(data={'visit_id': str(uuid4())})
        self.assertEqual((await self.report(str(uuid4()))).status_code, 409)
        self.assertEqual((await self.report(str(uuid4()), {'slow_replay_count': 2})).status_code, 422)


class ConversationReplyTest(unittest.IsolatedAsyncioTestCase):
    async def test_reply_and_answer_starters_are_requested_together(self) -> None:
        reply = ConversationReply(text='What did you do?', answer_starters=['I went to…', 'I spent time…'])
        parse = AsyncMock(return_value=SimpleNamespace(output_parsed=reply))
        client = MagicMock()
        client.with_options.return_value.responses.parse = parse
        messages = [
            {'role': 'assistant', 'content': 'How are you?'},
            {'role': 'user', 'content': 'I am doing well.'},
        ]
        with patch('ai.conversation.get_openai_client', return_value=client):
            result = await generate_conversation_reply(topic='Free time', level='A1', messages=messages)

        self.assertEqual(result, reply)
        self.assertEqual(parse.await_args.kwargs['input'], messages)
        self.assertIs(parse.await_args.kwargs['text_format'], ConversationReply)
        self.assertIn('CEFR level A1', parse.await_args.kwargs['instructions'])
