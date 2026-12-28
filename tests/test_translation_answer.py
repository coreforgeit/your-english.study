import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, Mock, patch

import httpx
from fastapi import FastAPI, HTTPException
from sqlalchemy.ext.asyncio import AsyncSession
from taskiq.exceptions import SendTaskError

from ai.errors import AudioTranscriptionError, TranslationAnswerCheckError
from api.dependencies import CurrentTelegramUser, get_current_telegram_user, get_session
from api.parsers.translation_answer import ParsedTranslationAnswerRequest
from api.routers.translation import answer_translation, router
from api.schemas.translation import TranslationAnswerData, TranslationAnswerRequest
from api.services.translation import TranslationLevelNotFoundError
from api.services.translation_answer import (
    TranslationAnswerService,
    TranslationTextMismatchError,
    TranslationTextNotFoundError,
    TranslationTranscriptInvalidError,
)
from api.services.vocabulary_answer import AudioAnswerFile
from db.models import LanguageLevel, TranslationText
from enums import AnswerLanguage, TranslationErrorType
from task_queue.contracts import RecordTranslationErrorsTask
from tests.test_ai_translation_answers import make_check_result


def make_request(language=AnswerLanguage.RU) -> ParsedTranslationAnswerRequest:
    return ParsedTranslationAnswerRequest(
        payload=TranslationAnswerRequest(
            text_id=7, source_text='Сейчас я сравниваю цены.' if language == AnswerLanguage.RU else 'Now I am comparing prices.',
            language=language,
        ),
        audio_file=AudioAnswerFile(content=b'audio', filename='answer.webm', content_type='audio/webm'),
    )


def make_response() -> TranslationAnswerData:
    return TranslationAnswerData(transcription='Now I comparing prices.', **make_check_result().model_dump())


class TranslationAnswerServiceTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.session = MagicMock(spec=AsyncSession)
        self.session.get = AsyncMock()
        self.session.scalar = AsyncMock(return_value=LanguageLevel(id=3, name='B1', grade=3))
        catalog_result = MagicMock()
        catalog_result.all.return_value = []
        self.session.scalars.return_value = catalog_result
        self.service = TranslationAnswerService(self.session)

    async def process(self, request=None, grade=3):
        request = request or make_request()
        return await self.service.process(
            payload=request.payload, audio_file=request.audio_file,
            user_id=42, language_level_grade=grade,
        )

    async def test_transcribes_opposite_language_then_checks_complete_text(self) -> None:
        for source, target, transcript in (
            (AnswerLanguage.RU, 'en', 'Now I comparing prices.'),
            (AnswerLanguage.EN, 'ru', 'Сейчас я сравнивать цены.'),
        ):
            with self.subTest(source=source):
                request = make_request(source)
                self.session.get.return_value = TranslationText(
                    id=7, text=request.payload.source_text, language=source,
                )
                with (
                    patch('api.services.translation_answer.get_openai_client', return_value=Mock()),
                    patch('api.services.translation_answer.AudioTranscriptionService.transcribe_audio',
                          new_callable=AsyncMock, return_value=SimpleNamespace(text=transcript)) as transcribe,
                    patch('api.services.translation_answer.check_translation_answer',
                          new_callable=AsyncMock, return_value=make_check_result(AnswerLanguage(target))) as check,
                ):
                    result = await self.process(request)
                self.assertEqual(result.transcription, transcript)
                self.assertEqual(result.corrected_text, make_check_result(AnswerLanguage(target)).corrected_text)
                self.assertIn(result.errors[0].original, transcript)
                self.assertEqual(transcribe.await_args.kwargs['language'], target)
                self.assertFalse(transcribe.await_args.kwargs['trim_silence'])
                self.assertNotIn('vocabulary exercise', transcribe.await_args.kwargs['prompt'])
                check.assert_awaited_once_with(
                    source_text=request.payload.source_text, translation=transcript, source_language=source, level='B1',
                    error_types=[],
                )

    async def test_validates_stored_id_text_and_language_before_transcription(self) -> None:
        for text, error in (
            (None, TranslationTextNotFoundError),
            (TranslationText(id=7, text='Другой текст.', language=AnswerLanguage.RU), TranslationTextMismatchError),
            (TranslationText(id=7, text=make_request().payload.source_text, language=AnswerLanguage.EN), TranslationTextMismatchError),
        ):
            with self.subTest(error=error):
                self.session.get.return_value = text
                with (
                    patch('api.services.translation_answer.AudioTranscriptionService.transcribe_audio', new_callable=AsyncMock) as transcribe,
                    self.assertRaises(error),
                ):
                    await self.process()
                transcribe.assert_not_awaited()

    async def test_empty_or_oversized_transcript_is_not_sent_to_ai(self) -> None:
        self.session.get.return_value = TranslationText(id=7, text=make_request().payload.source_text, language=AnswerLanguage.RU)
        for text in ('   ', 'a' * 10001):
            with (
                patch('api.services.translation_answer.get_openai_client', return_value=Mock()),
                patch('api.services.translation_answer.AudioTranscriptionService.transcribe_audio',
                      new_callable=AsyncMock, return_value=SimpleNamespace(text=text)),
                patch('api.services.translation_answer.check_translation_answer', new_callable=AsyncMock) as check,
                self.assertRaises(TranslationTranscriptInvalidError),
            ):
                await self.process()
            check.assert_not_awaited()

    async def test_missing_session_level_uses_user_settings(self) -> None:
        request = make_request()
        self.session.get.return_value = TranslationText(id=7, text=request.payload.source_text, language=AnswerLanguage.RU)
        with (
            patch('api.services.translation.UserSettingsService.get_effective_language_level',
                  new_callable=AsyncMock, return_value=3) as settings,
            patch('api.services.translation_answer.get_openai_client', return_value=Mock()),
            patch('api.services.translation_answer.AudioTranscriptionService.transcribe_audio',
                  new_callable=AsyncMock, return_value=SimpleNamespace(text='Now I comparing prices.')),
            patch('api.services.translation_answer.check_translation_answer', new_callable=AsyncMock, return_value=make_check_result()),
        ):
            await self.process(grade=None)
        settings.assert_awaited_once_with(42)


class TranslationAnswerRouterTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.user = CurrentTelegramUser(id=42, session_id='session', language_level=3)
        self.session = MagicMock(spec=AsyncSession)
        self.service = Mock()
        self.service.process = AsyncMock(return_value=make_response())

    async def answer(self):
        return await answer_translation(make_request(), self.user, self.session)

    async def test_returns_transcript_correction_errors_and_queues_typed_payload(self) -> None:
        with (
            patch('api.routers.translation.TranslationAnswerService', return_value=self.service),
            patch('api.routers.translation.record_translation_errors.kiq', new_callable=AsyncMock) as enqueue,
        ):
            response = await self.answer()
        self.assertEqual(response.model_dump(mode='json')['data'], make_response().model_dump(mode='json'))
        payload = RecordTranslationErrorsTask.model_validate(enqueue.await_args.kwargs['payload'])
        self.assertEqual((payload.user_id, payload.text_id), (42, 7))
        self.assertEqual(payload.errors[0].error_type, TranslationErrorType.CONTINUOUS)
        self.service.process.assert_awaited_once_with(
            payload=make_request().payload, audio_file=make_request().audio_file,
            user_id=42, language_level_grade=3,
        )

    async def test_error_free_translation_does_not_queue_empty_work(self) -> None:
        self.service.process.return_value = make_response().model_copy(update={'errors': []})
        with (
            patch('api.routers.translation.TranslationAnswerService', return_value=self.service),
            patch('api.routers.translation.record_translation_errors.kiq', new_callable=AsyncMock) as enqueue,
        ):
            response = await self.answer()
        self.assertEqual(response.data.errors, [])
        enqueue.assert_not_awaited()

    async def test_queue_failure_returns_503(self) -> None:
        with (
            patch('api.routers.translation.TranslationAnswerService', return_value=self.service),
            patch('api.routers.translation.record_translation_errors.kiq', new_callable=AsyncMock, side_effect=SendTaskError()),
            self.assertRaises(HTTPException) as error,
        ):
            await self.answer()
        self.assertEqual(error.exception.status_code, 503)

    async def test_maps_service_failures_and_does_not_save_errors(self) -> None:
        for exception, status in (
            (TranslationTextNotFoundError(), 404), (TranslationTextMismatchError(), 422),
            (TranslationTranscriptInvalidError(), 422), (TranslationLevelNotFoundError(), 409),
            (AudioTranscriptionError(), 502), (TranslationAnswerCheckError(), 502), (SendTaskError(), 503),
        ):
            with self.subTest(exception=type(exception)):
                self.service.process.side_effect = exception
                with (
                    patch('api.routers.translation.TranslationAnswerService', return_value=self.service),
                    patch('api.routers.translation.record_translation_errors.kiq', new_callable=AsyncMock) as enqueue,
                    self.assertRaises(HTTPException) as error,
                ):
                    await self.answer()
                self.assertEqual(error.exception.status_code, status)
                enqueue.assert_not_awaited()

    async def test_multipart_contract_and_invalid_uploads(self) -> None:
        app = FastAPI()
        app.include_router(router, prefix='/api')
        app.dependency_overrides[get_session] = lambda: self.session
        app.dependency_overrides[get_current_telegram_user] = lambda: self.user
        form = {'text_id': '7', 'source_text': make_request().payload.source_text, 'language': 'ru'}
        with (
            patch('api.routers.translation.TranslationAnswerService', return_value=self.service),
            patch('api.routers.translation.record_translation_errors.kiq', new_callable=AsyncMock),
        ):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test') as client:
                response = await client.post('/api/telegram-app/translation/answer', data=form,
                                             files={'audio_file': ('answer.webm', b'audio', 'audio/webm')})
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.json()['data']['transcription'], 'Now I comparing prices.')
                audio_file = self.service.process.await_args.kwargs['audio_file']
                self.assertEqual(audio_file.content, b'audio')
                for fields, content, mime, expected in (
                    (form | {'language': 'xx'}, b'audio', 'audio/webm', 422),
                    (form | {'text_id': '0'}, b'audio', 'audio/webm', 422),
                    (form | {'source_text': ' '}, b'audio', 'audio/webm', 422),
                    (form, b'', 'audio/webm', 422), (form, b'audio', 'text/plain', 415),
                ):
                    with self.subTest(expected=expected, fields=fields):
                        invalid = await client.post('/api/telegram-app/translation/answer', data=fields,
                                                    files={'audio_file': ('answer.webm', content, mime)})
                        self.assertEqual(invalid.status_code, expected)
                missing = await client.post('/api/telegram-app/translation/answer', data=form)
                self.assertEqual(missing.status_code, 422)
                with patch('api.parsers.translation_answer.MAX_TRANSLATION_AUDIO_BYTES', 3):
                    large = await client.post('/api/telegram-app/translation/answer', data=form,
                                              files={'audio_file': ('answer.webm', b'four', 'audio/webm')})
                self.assertEqual(large.status_code, 413)

    async def test_authentication_is_required(self) -> None:
        app = FastAPI()
        app.include_router(router, prefix='/api')
        app.dependency_overrides[get_session] = lambda: self.session
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test') as client:
            response = await client.post(
                '/api/telegram-app/translation/answer',
                data={'text_id': '7', 'source_text': 'Текст.', 'language': 'ru'},
                files={'audio_file': ('answer.webm', b'audio', 'audio/webm')},
            )
        self.assertEqual(response.status_code, 401)

    async def test_json_transcript_uses_existing_checker_and_records_errors(self) -> None:
        app = FastAPI()
        app.include_router(router, prefix='/api')
        app.dependency_overrides[get_session] = lambda: self.session
        self.session.get.return_value = TranslationText(id=7, language=AnswerLanguage.EN, text='I compare prices.')
        self.session.scalar.return_value = LanguageLevel(id=3, name='B1', grade=3)
        self.session.scalars.return_value = MagicMock()
        self.session.scalars.return_value.all.return_value = []
        payload = {'text_id': 7, 'source_text': 'I compare prices.', 'language': 'en',
                   'transcription': ' Я сравнивать цены. '}
        endpoint = '/api/telegram-app/translation/answer/transcript'
        with (
            patch('api.services.translation_answer.get_openai_client') as transcription_client,
            patch('api.services.translation_answer.check_translation_answer', new_callable=AsyncMock,
                  return_value=make_check_result(AnswerLanguage.RU)) as check,
            patch('api.routers.translation.record_translation_errors.kiq', new_callable=AsyncMock) as enqueue,
        ):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test') as client:
                self.assertEqual((await client.post(endpoint, json=payload)).status_code, 401)
                app.dependency_overrides[get_current_telegram_user] = lambda: self.user
                self.assertEqual((await client.post(endpoint, json=payload | {'transcription': ' '})).status_code, 422)
                self.assertEqual((await client.post(endpoint, json=payload | {'source_text': 'Other text'})).status_code, 422)
                response = await client.post(endpoint, json=payload)
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.json()['data']['transcription'], 'Я сравнивать цены.')
            transcription_client.assert_not_called()
            check.assert_awaited_once_with(source_text='I compare prices.', translation='Я сравнивать цены.',
                                           source_language=AnswerLanguage.EN, level='B1', error_types=[])
            task = RecordTranslationErrorsTask.model_validate(enqueue.await_args.kwargs['payload'])
            self.assertEqual((task.user_id, task.text_id), (42, 7))
