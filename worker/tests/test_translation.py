import unittest
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from botocore.exceptions import ClientError
from pydantic import ValidationError
from sqlalchemy.ext.asyncio import AsyncSession

from db.models import WordEn, WordRu
from enums import SpeechModel, SpeechVoice, WordStatus
from services.translation_text import TranslationHint
from task_queue.contracts import TranslationTextViewedTask
from worker.translation.audio import ENGLISH_TEACHER_SPEECH_PROMPT, _audio_exists, ensure_hint_audio
from worker.translation.service import TranslationProcessingService
from worker.translation.tasks import record_translation_text_view


def make_hint() -> TranslationHint:
    return TranslationHint(word='battery', pronunciation='/ˈbætəri/', translation='батарея')


class TranslationProcessingTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.session = MagicMock(spec=AsyncSession)
        self.session.get = AsyncMock()
        self.session.scalar = AsyncMock()
        self.session.execute = AsyncMock()
        self.session.flush = AsyncMock()
        self.service = TranslationProcessingService(self.session)
        self.payload = TranslationTextViewedTask(user_id=42, text_id=7, session_id='session')

    async def test_records_view_idempotently(self) -> None:
        self.session.get.return_value = SimpleNamespace(
            text='Нужна новая батарея.', hints=[make_hint().model_dump()],
        )
        for _ in range(2):
            content = await self.service.record_view(self.payload)
        self.assertEqual(content.hints, [make_hint()])
        query = self.session.execute.await_args.args[0]
        self.assertIn('ON CONFLICT (user_id, text_id) DO NOTHING', str(query.compile()))

    async def test_missing_text_is_not_recorded(self) -> None:
        self.session.get.return_value = None
        with self.assertRaises(LookupError):
            await self.service.record_view(self.payload)
        self.session.execute.assert_not_awaited()

    async def test_history_uses_show_time_instead_of_worker_delivery_time(self) -> None:
        self.session.get.return_value = SimpleNamespace(
            text='Нужна новая батарея.', hints=[make_hint().model_dump()],
        )
        shown_at = datetime(2026, 11, 5, 10, 0, tzinfo=UTC)
        payload = TranslationTextViewedTask(
            user_id=42, text_id=7, session_id='session', shown_at=shown_at.isoformat(),
        )
        await self.service.record_view(payload)
        params = self.session.execute.await_args.args[0].compile().params
        self.assertEqual(params['created_at'], shown_at)

    async def test_creates_unknown_word_for_review_without_learning_it(self) -> None:
        self.session.scalar.return_value = None
        self.session.get.return_value = SimpleNamespace(level_id=3)

        async def assign_id():
            self.session.add.call_args.args[0].id = 9

        self.session.flush.side_effect = assign_id
        with patch(
            'worker.translation.service.VocabularyLearningService.record_learned_word',
            new_callable=AsyncMock,
        ) as learn:
            word_id = await self.service.add_hint(hint=make_hint(), payload=self.payload)
        self.assertEqual(word_id, 9)
        word = self.session.add.call_args.args[0]
        self.assertEqual(word.word, 'battery')
        self.assertEqual(word.status, WordStatus.CHECKING)
        self.assertFalse(word.is_reviewed)
        self.assertEqual(word.level_id, 3)
        self.assertEqual(word.translations[0].word, 'батарея')
        learn.assert_not_awaited()
        lock = self.session.execute.await_args_list[0].args[0]
        self.assertIn('pg_advisory_xact_lock', str(lock))

    async def test_existing_word_is_not_learned_until_completion(self) -> None:
        word = WordEn(
            id=9, word='battery', pronunciation='/ˈbætəri/', part_of_speech='noun',
            translations=[WordRu(word='батарея')], is_reviewed=True, status=WordStatus.ALLOWED,
        )
        self.session.scalar.return_value = word
        with patch(
            'worker.translation.service.VocabularyLearningService.record_learned_word',
            new_callable=AsyncMock,
        ) as learn:
            await self.service.add_hint(hint=make_hint(), payload=self.payload)
        learn.assert_not_awaited()
        self.session.add.assert_not_called()
        self.assertTrue(word.is_reviewed)

    async def test_excludes_forbidden_and_manual_review_words(self) -> None:
        for status in (WordStatus.FORBIDDEN, WordStatus.MANUAL_REVIEW):
            with self.subTest(status=status):
                self.session.scalar.return_value = WordEn(id=9, word='battery', status=status)
                with patch(
                    'worker.translation.service.VocabularyLearningService.record_learned_word',
                    new_callable=AsyncMock,
                ) as learn:
                    self.assertIsNone(await self.service.add_hint(hint=make_hint(), payload=self.payload))
                learn.assert_not_awaited()

    async def test_reviews_unchecked_word(self) -> None:
        pending = WordEn(id=9, word='battery', status=WordStatus.CHECKING, is_reviewed=False)
        reviewed = WordEn(id=9, word='battery', status=WordStatus.ALLOWED, is_reviewed=True)
        self.session.scalar.return_value = pending
        with (
            patch('worker.translation.service.VocabularyReviewService.review',
                  new_callable=AsyncMock, return_value=reviewed) as review,
        ):
            await self.service.review_hint(9, 'session')
        review.assert_awaited_once_with(9, use_dictionary_audio=False)

    async def test_reviewed_word_does_not_call_gpt_again(self) -> None:
        word = WordEn(
            id=9, word='battery', pronunciation='/ˈbætəri/',
            part_of_speech='noun', translations=[WordRu(word='батарея')],
            status=WordStatus.ALLOWED, is_reviewed=True,
        )
        self.session.scalar.return_value = word
        with (
            patch('worker.translation.service.VocabularyReviewService.review', new_callable=AsyncMock) as review,
            patch('worker.translation.service.ensure_hint_audio', new_callable=AsyncMock) as audio,
            patch('worker.translation.service.VocabularyLearningService.record_learned_word', new_callable=AsyncMock) as learn,
        ):
            await self.service.review_hint(9, 'session')
            await self.service.complete_hint(9, self.payload)
        review.assert_not_awaited()
        audio.assert_awaited_once_with(word)
        learn.assert_awaited_once_with(user_id=42, word_id=9, session_id='session')

    async def test_forbidden_review_result_does_not_generate_audio(self) -> None:
        reviewed = WordEn(id=9, status=WordStatus.FORBIDDEN)
        self.session.scalar.return_value = reviewed
        with (
            patch('worker.translation.service.ensure_hint_audio', new_callable=AsyncMock) as audio,
        ):
            await self.service.complete_hint(9, self.payload)
        audio.assert_not_awaited()

    async def test_incomplete_word_is_never_added_to_dictionary(self) -> None:
        for reviewed, pronunciation, status in (
            (False, '/ˈbætəri/', WordStatus.CHECKING),
            (True, None, WordStatus.ALLOWED),
        ):
            with self.subTest(reviewed=reviewed, pronunciation=pronunciation):
                self.session.scalar.return_value = WordEn(
                    id=9, is_reviewed=reviewed, pronunciation=pronunciation, status=status,
                )
                with (
                    patch('worker.translation.service.ensure_hint_audio', new_callable=AsyncMock) as audio,
                    patch('worker.translation.service.VocabularyLearningService.record_learned_word', new_callable=AsyncMock) as learn,
                    self.assertRaisesRegex(ValueError, 'review is incomplete'),
                ):
                    await self.service.complete_hint(9, self.payload)
                audio.assert_not_awaited()
                learn.assert_not_awaited()

    async def test_audio_failure_does_not_add_word_to_dictionary(self) -> None:
        self.session.scalar.return_value = WordEn(
            id=9, is_reviewed=True, pronunciation='/ˈbætəri/', part_of_speech='noun',
            translations=[WordRu(word='батарея')], status=WordStatus.ALLOWED,
        )
        with (
            patch('worker.translation.service.ensure_hint_audio', new_callable=AsyncMock,
                  side_effect=RuntimeError('storage failed')),
            patch('worker.translation.service.VocabularyLearningService.record_learned_word', new_callable=AsyncMock) as learn,
            self.assertRaises(RuntimeError),
        ):
            await self.service.complete_hint(9, self.payload)
        learn.assert_not_awaited()

    async def test_reviewed_word_missing_ipa_is_reviewed_again(self) -> None:
        self.session.scalar.return_value = WordEn(
            id=9, word='battery', is_reviewed=True, status=WordStatus.ALLOWED,
        )
        with patch('worker.translation.service.VocabularyReviewService.review', new_callable=AsyncMock) as review:
            await self.service.review_hint(9, 'session')
        review.assert_awaited_once_with(9, use_dictionary_audio=False)

    async def test_old_reviewed_hint_missing_dictionary_fields_is_rechecked(self) -> None:
        for part_of_speech, translations in (
            (None, [WordRu(word='батарея')]),
            ('   ', [WordRu(word='батарея')]),
            ('noun', []),
        ):
            with self.subTest(part_of_speech=part_of_speech, translations=translations):
                word = WordEn(
                    id=9, word='battery', pronunciation='/ˈbætəri/', is_reviewed=True,
                    status=WordStatus.ALLOWED, part_of_speech=part_of_speech,
                    translations=translations,
                )
                self.session.scalar.return_value = word
                await self.service.add_hint(hint=make_hint(), payload=self.payload)
                self.assertEqual(word.status, WordStatus.CHECKING)
                with patch('worker.translation.service.VocabularyReviewService.review', new_callable=AsyncMock) as review:
                    await self.service.review_hint(9, 'session')
                review.assert_awaited_once_with(9, use_dictionary_audio=False)

    async def test_missing_part_of_speech_or_translation_prevents_learning(self) -> None:
        for part_of_speech, translations in (
            (None, [WordRu(word='батарея')]),
            ('   ', [WordRu(word='батарея')]),
            ('noun', []),
        ):
            with self.subTest(part_of_speech=part_of_speech, translations=translations):
                self.session.scalar.return_value = WordEn(
                    id=9, pronunciation='/ˈbætəri/', is_reviewed=True, status=WordStatus.ALLOWED,
                    part_of_speech=part_of_speech, translations=translations,
                )
                with (
                    patch('worker.translation.service.ensure_hint_audio', new_callable=AsyncMock) as audio,
                    patch('worker.translation.service.VocabularyLearningService.record_learned_word', new_callable=AsyncMock) as learn,
                    self.assertRaisesRegex(ValueError, 'review is incomplete'),
                ):
                    await self.service.complete_hint(9, self.payload)
                audio.assert_not_awaited()
                learn.assert_not_awaited()


class TranslationTaskTest(unittest.IsolatedAsyncioTestCase):
    async def test_validation_happens_before_database_access(self) -> None:
        with (
            patch('worker.translation.tasks.async_session_factory') as factory,
            self.assertRaises(ValidationError),
        ):
            await record_translation_text_view.original_func(user_id=-1, text_id=7, session_id='session')
        factory.assert_not_called()

    async def test_commits_each_stage_and_propagates_review_failure(self) -> None:
        for should_fail in (False, True):
            with self.subTest(should_fail=should_fail):
                session = MagicMock(spec=AsyncSession)
                transaction = MagicMock()
                transaction.__aenter__ = AsyncMock()
                transaction.__aexit__ = AsyncMock(return_value=False)
                session.begin.return_value = transaction
                context = MagicMock()
                context.__aenter__ = AsyncMock(return_value=session)
                context.__aexit__ = AsyncMock(return_value=False)
                service = MagicMock()
                service.record_view = AsyncMock(return_value=SimpleNamespace(hints=[make_hint()]))
                service.add_hint = AsyncMock(return_value=9)
                service.review_hint = AsyncMock(side_effect=RuntimeError('review failed') if should_fail else None)
                service.complete_hint = AsyncMock()
                with (
                    patch('worker.translation.tasks.async_session_factory', return_value=context),
                    patch('worker.translation.tasks.TranslationProcessingService', return_value=service),
                ):
                    if should_fail:
                        with self.assertRaises(RuntimeError):
                            await record_translation_text_view.original_func(user_id=42, text_id=7, session_id='session')
                    else:
                        await record_translation_text_view.original_func(user_id=42, text_id=7, session_id='session')
                if should_fail:
                    service.complete_hint.assert_not_awaited()
                else:
                    service.complete_hint.assert_awaited_once()
                    self.assertEqual(service.method_calls[-2][0], 'review_hint')
                    self.assertEqual(service.method_calls[-1][0], 'complete_hint')
                stages = 3 if should_fail else 4
                self.assertEqual(session.begin.call_count, stages)
                self.assertEqual(transaction.__aexit__.await_count, stages)
                exit_error = transaction.__aexit__.await_args.args[0]
                self.assertIs(exit_error, RuntimeError if should_fail else None)


class TranslationAudioTest(unittest.IsolatedAsyncioTestCase):
    async def test_reuses_generated_openai_audio(self) -> None:
        word = WordEn(id=9, audio_url='words/en/9.mp3')
        with patch('worker.translation.audio._audio_exists') as exists:
            await ensure_hint_audio(word)
        exists.assert_not_called()

    async def test_replaces_external_dictionary_audio_with_openai(self) -> None:
        word = WordEn(id=9, word='battery', audio_url='https://dictionary.test/battery.mp3')
        with (
            patch('worker.translation.audio._audio_exists', return_value=False),
            patch('worker.translation.audio._upload_audio') as upload,
            patch('worker.translation.audio.TextToSpeechService.synthesize',
                  new_callable=AsyncMock, return_value=b'mp3') as speech,
        ):
            await ensure_hint_audio(word)
        speech.assert_awaited_once_with(
            'battery', model=SpeechModel.GPT_REALTIME_2_1_MINI, voice=SpeechVoice.MARIN,
            prompt=ENGLISH_TEACHER_SPEECH_PROMPT,
        )
        upload.assert_called_once_with('words/en/9.mp3', b'mp3')
        self.assertEqual(word.audio_url, 'words/en/9.mp3')

    async def test_generates_and_uploads_missing_audio(self) -> None:
        word = WordEn(id=9, word='battery')
        with (
            patch('worker.translation.audio._audio_exists', return_value=False),
            patch('worker.translation.audio._upload_audio') as upload,
            patch('worker.translation.audio.TextToSpeechService.synthesize',
                  new_callable=AsyncMock, return_value=b'mp3') as speech,
        ):
            await ensure_hint_audio(word)
        speech.assert_awaited_once_with(
            'battery', model=SpeechModel.GPT_REALTIME_2_1_MINI, voice=SpeechVoice.MARIN,
            prompt=ENGLISH_TEACHER_SPEECH_PROMPT,
        )
        upload.assert_called_once_with('words/en/9.mp3', b'mp3')
        self.assertEqual(word.audio_url, 'words/en/9.mp3')

    async def test_recovers_existing_upload_without_resynthesizing(self) -> None:
        word = WordEn(id=9, word='battery')
        with (
            patch('worker.translation.audio._audio_exists', return_value=True),
            patch('worker.translation.audio._upload_audio') as upload,
            patch('worker.translation.audio.TextToSpeechService.synthesize', new_callable=AsyncMock) as speech,
        ):
            await ensure_hint_audio(word)
        speech.assert_not_awaited()
        upload.assert_not_called()
        self.assertEqual(word.audio_url, 'words/en/9.mp3')

    async def test_failed_upload_does_not_mark_audio_as_saved(self) -> None:
        word = WordEn(id=9, word='battery')
        with (
            patch('worker.translation.audio._audio_exists', return_value=False),
            patch('worker.translation.audio._upload_audio', side_effect=RuntimeError('upload failed')),
            patch('worker.translation.audio.TextToSpeechService.synthesize',
                  new_callable=AsyncMock, return_value=b'mp3'),
            self.assertRaises(RuntimeError),
        ):
            await ensure_hint_audio(word)
        self.assertIsNone(word.audio_url)

    def test_storage_not_found_is_distinct_from_access_denied(self) -> None:
        client = MagicMock()
        context = MagicMock()
        context.__enter__.return_value = client
        for code in ('404', 'AccessDenied'):
            with self.subTest(code=code):
                client.head_object.side_effect = ClientError({'Error': {'Code': code}}, 'HeadObject')
                with patch('worker.translation.audio._audio_client', return_value=context):
                    if code == '404':
                        self.assertFalse(_audio_exists('words/en/9.mp3'))
                    else:
                        with self.assertRaises(ClientError):
                            _audio_exists('words/en/9.mp3')
