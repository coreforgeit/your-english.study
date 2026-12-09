import unittest
from unittest.mock import AsyncMock, MagicMock, patch

from pydantic import ValidationError
from sqlalchemy.ext.asyncio import AsyncSession

from ai.schemas import VocabularyCreationResult, VocabularyReviewResult
from db.models import LanguageLevel, WordEn, WordRu
from enums import SpeechModel, SpeechVoice, TextModel, WordStatus
from worker.translation.audio import ENGLISH_TEACHER_SPEECH_PROMPT
from worker.vocabulary.dictionary_api import DictionaryWordData
from worker.vocabulary.service import VocabularyReviewService
from worker.vocabulary.tasks import review_word


class VocabularyReviewTest(unittest.IsolatedAsyncioTestCase):
    @staticmethod
    def make_review(*, is_appropriate: bool = True) -> VocabularyReviewResult:
        return VocabularyReviewResult(
            pronunciation='/teɪk keə/', translations=['береги себя'],
            synonyms=[], level='B1', is_appropriate=is_appropriate,
        )

    @staticmethod
    def make_session(word: WordEn) -> MagicMock:
        session = MagicMock(spec=AsyncSession)
        session.scalar = AsyncMock(side_effect=[word, LanguageLevel(id=3, name='B1')])
        session.flush = AsyncMock()
        return session

    async def test_review_generates_missing_audio_for_words_and_phrases(self) -> None:
        for text, initial_audio in (('take care', None), ('take care', '   '), ('battery', None)):
            with self.subTest(text=text, initial_audio=initial_audio):
                word = WordEn(id=9, word=text, part_of_speech='phrase', audio_url=initial_audio)
                service = VocabularyReviewService(self.make_session(word), TextModel.GPT_6_LUNA)
                with (
                    patch('worker.vocabulary.service.get_dictionary_word_data', new_callable=AsyncMock,
                          return_value=DictionaryWordData(audio_url=None, pronunciation=None)),
                    patch('worker.vocabulary.service.review_vocabulary_word', new_callable=AsyncMock,
                          return_value=self.make_review()),
                    patch('worker.translation.audio._audio_exists', return_value=False),
                    patch('worker.translation.audio._upload_audio') as upload,
                    patch('worker.translation.audio.TextToSpeechService.synthesize',
                          new_callable=AsyncMock, return_value=b'mp3') as speech,
                ):
                    result = await service.review(9)

                self.assertIs(result, word)
                speech.assert_awaited_once_with(
                    text, model=SpeechModel.GPT_REALTIME_2_1_MINI, voice=SpeechVoice.MARIN,
                    prompt=ENGLISH_TEACHER_SPEECH_PROMPT,
                )
                upload.assert_called_once_with('words/en/9.mp3', b'mp3')
                self.assertEqual(word.audio_url, 'words/en/9.mp3')
                self.assertEqual(word.audio_file_name, '9.mp3')
                self.assertTrue(word.is_reviewed)
                self.assertEqual(word.status, WordStatus.ALLOWED)

    async def test_review_preserves_existing_or_dictionary_audio(self) -> None:
        audio_url = 'https://dictionary.test/word.mp3'
        for initial_audio in (None, audio_url):
            with self.subTest(initial_audio=initial_audio):
                word = WordEn(id=9, word='battery', part_of_speech='noun', audio_url=initial_audio)
                service = VocabularyReviewService(self.make_session(word), TextModel.GPT_6_LUNA)
                with (
                    patch('worker.vocabulary.service.get_dictionary_word_data', new_callable=AsyncMock,
                          return_value=DictionaryWordData(audio_url=audio_url, pronunciation=None)) as dictionary,
                    patch('worker.vocabulary.service.review_vocabulary_word', new_callable=AsyncMock,
                          return_value=self.make_review()),
                    patch('worker.vocabulary.service.ensure_word_audio', new_callable=AsyncMock) as audio,
                ):
                    await service.review(9)

                self.assertEqual(word.audio_url, audio_url)
                audio.assert_not_awaited()
                self.assertEqual(dictionary.await_count, 1 if initial_audio is None else 0)

    async def test_review_does_not_generate_audio_for_forbidden_words(self) -> None:
        word = WordEn(id=9, word='take care', part_of_speech='phrase')
        service = VocabularyReviewService(self.make_session(word), TextModel.GPT_6_LUNA)
        with (
            patch('worker.vocabulary.service.get_dictionary_word_data', new_callable=AsyncMock,
                  return_value=DictionaryWordData(audio_url=None, pronunciation=None)),
            patch('worker.vocabulary.service.review_vocabulary_word', new_callable=AsyncMock,
                  return_value=self.make_review(is_appropriate=False)),
            patch('worker.vocabulary.service.ensure_word_audio', new_callable=AsyncMock) as audio,
        ):
            await service.review(9)

        audio.assert_not_awaited()
        self.assertEqual(word.status, WordStatus.FORBIDDEN)

    async def test_audio_upload_failure_fails_review_without_saving_audio_url(self) -> None:
        word = WordEn(id=9, word='take care', part_of_speech='phrase')
        service = VocabularyReviewService(self.make_session(word), TextModel.GPT_6_LUNA)
        with (
            patch('worker.vocabulary.service.get_dictionary_word_data', new_callable=AsyncMock,
                  return_value=DictionaryWordData(audio_url=None, pronunciation=None)),
            patch('worker.vocabulary.service.review_vocabulary_word', new_callable=AsyncMock,
                  return_value=self.make_review()),
            patch('worker.translation.audio._audio_exists', return_value=False),
            patch('worker.translation.audio._upload_audio', side_effect=RuntimeError('upload failed')),
            patch('worker.translation.audio.TextToSpeechService.synthesize',
                  new_callable=AsyncMock, return_value=b'mp3'),
            self.assertRaisesRegex(RuntimeError, 'upload failed'),
        ):
            await service.review(9)

        self.assertIsNone(word.audio_url)
        self.assertIsNone(word.audio_file_name)

    async def test_new_words_and_synonyms_get_audio_after_receiving_an_id(self) -> None:
        for parent_id, is_appropriate in ((None, True), (7, True), (None, False)):
            with self.subTest(parent_id=parent_id, is_appropriate=is_appropriate):
                session = MagicMock(spec=AsyncSession)
                parent = WordEn(id=7, word='care', part_of_speech='noun') if parent_id else None
                analysis = VocabularyCreationResult(
                    **self.make_review(is_appropriate=is_appropriate).model_dump(), part_of_speech='phrase',
                )
                service = VocabularyReviewService(session, TextModel.GPT_6_LUNA)

                def assign_id() -> None:
                    session.add.call_args.args[0].id = 9

                session.flush = AsyncMock(side_effect=assign_id)
                with (
                    patch.object(service, '_get_word_by_id', new_callable=AsyncMock, return_value=parent),
                    patch.object(service, '_find_word', new_callable=AsyncMock, return_value=None),
                    patch.object(service, '_get_language_level', new_callable=AsyncMock,
                                 return_value=LanguageLevel(id=3, name='B1')),
                    patch.object(service, '_ensure_synonym_relation', new_callable=AsyncMock) as relation,
                    patch('worker.vocabulary.service.get_dictionary_word_data', new_callable=AsyncMock,
                          return_value=DictionaryWordData(audio_url=None, pronunciation=None)),
                    patch('worker.vocabulary.service.analyze_new_vocabulary_word', new_callable=AsyncMock,
                          return_value=analysis),
                    patch('worker.vocabulary.service.ensure_word_audio', new_callable=AsyncMock) as audio,
                ):
                    word = await service.add_english_word('take care', synonym_of_word_id=parent_id)

                self.assertEqual(word.id, 9)
                if is_appropriate:
                    audio.assert_awaited_once_with(word)
                else:
                    audio.assert_not_awaited()
                if parent_id:
                    relation.assert_awaited_once_with(parent, word)

    async def test_reusing_reviewed_word_repairs_missing_audio(self) -> None:
        word = WordEn(id=9, word='take care', is_reviewed=True, status=WordStatus.ALLOWED)
        service = VocabularyReviewService(MagicMock(spec=AsyncSession), TextModel.GPT_6_LUNA)
        with (
            patch.object(service, '_find_word', new_callable=AsyncMock, return_value=word),
            patch('worker.vocabulary.service.ensure_word_audio', new_callable=AsyncMock) as audio,
        ):
            self.assertIs(await service.add_english_word('take care'), word)
        audio.assert_awaited_once_with(word)

    async def test_hint_review_saves_verified_ipa_and_processes_synonyms(self) -> None:
        session = MagicMock(spec=AsyncSession)
        word = WordEn(
            id=9, word='battery', pronunciation='/wrong/', part_of_speech='noun',
            status=WordStatus.CHECKING, is_reviewed=False,
            translations=[WordRu(word='батарея')],
        )
        level = LanguageLevel(id=3, name='B1')
        session.scalar = AsyncMock(side_effect=[word, level])
        session.flush = AsyncMock()
        review = VocabularyReviewResult(
            pronunciation='/ˈbætəri/', translations=['батарея', 'аккумулятор'],
            synonyms=[{'word': 'cell', 'part_of_speech': 'noun'}],
            level='B1', is_appropriate=True,
        )
        service = VocabularyReviewService(session, TextModel.GPT_6_LUNA)
        with (
            patch('worker.vocabulary.service.review_vocabulary_word', new_callable=AsyncMock,
                  return_value=review),
            patch('worker.vocabulary.service.get_dictionary_word_data', new_callable=AsyncMock) as dictionary,
            patch.object(service, '_add_english_word', new_callable=AsyncMock) as synonym,
            patch('worker.vocabulary.service.ensure_word_audio', new_callable=AsyncMock) as audio,
        ):
            result = await service.review(9, use_dictionary_audio=False)
        self.assertIs(result, word)
        self.assertEqual(word.pronunciation, '/ˈbætəri/')
        self.assertEqual(word.translation_words, ['батарея', 'аккумулятор'])
        self.assertTrue(word.is_reviewed)
        self.assertEqual(word.status, WordStatus.ALLOWED)
        self.assertIsNone(word.audio_url)
        dictionary.assert_not_awaited()
        audio.assert_not_awaited()
        synonym.assert_awaited_once_with(
            word='cell', synonym_of_word_id=9, part_of_speech_hint='noun',
        )

    async def test_unknown_part_of_speech_uses_creation_analysis(self) -> None:
        for part_of_speech in (None, '', '   '):
            with self.subTest(part_of_speech=part_of_speech):
                session = MagicMock(spec=AsyncSession)
                word = WordEn(
                    id=9, word='battery', pronunciation='/wrong/', part_of_speech=part_of_speech,
                    status=WordStatus.CHECKING, is_reviewed=False, translations=[],
                )
                session.scalar = AsyncMock(side_effect=[word, LanguageLevel(id=3, name='B1')])
                session.flush = AsyncMock()
                analysis = VocabularyCreationResult(
                    part_of_speech=' Noun ', pronunciation='/ˈbætəri/', translations=['батарея'],
                    synonyms=[{'word': 'cell', 'part_of_speech': 'noun'}],
                    level='B1', is_appropriate=True,
                )
                service = VocabularyReviewService(session, TextModel.GPT_6_LUNA, session_id='session')
                with (
                    patch('worker.vocabulary.service.analyze_new_vocabulary_word', new_callable=AsyncMock,
                          return_value=analysis) as analyze,
                    patch('worker.vocabulary.service.review_vocabulary_word', new_callable=AsyncMock) as review,
                    patch('worker.vocabulary.service.get_dictionary_word_data', new_callable=AsyncMock) as dictionary,
                    patch.object(service, '_add_english_word', new_callable=AsyncMock) as synonym,
                ):
                    await service.review(9, use_dictionary_audio=False)
                analyze.assert_awaited_once_with(
                    word='battery', part_of_speech_hint=None,
                    model=TextModel.GPT_6_LUNA, session_id='session',
                )
                review.assert_not_awaited()
                dictionary.assert_not_awaited()
                self.assertEqual(word.part_of_speech, 'noun')
                self.assertEqual(word.pronunciation, '/ˈbætəri/')
                self.assertEqual(word.translation_words, ['батарея'])
                self.assertTrue(word.is_reviewed)
                self.assertEqual(word.status, WordStatus.ALLOWED)
                synonym.assert_awaited_once_with(
                    word='cell', synonym_of_word_id=9, part_of_speech_hint='noun',
                )

    def test_creation_rejects_missing_or_empty_part_of_speech(self) -> None:
        fields = dict(
            pronunciation='/ˈbætəri/', translations=['батарея'],
            synonyms=[], level='B1', is_appropriate=True,
        )
        for part_of_speech in (None, '', '   ', 'a' * 101):
            with self.subTest(part_of_speech=part_of_speech):
                with self.assertRaises(ValidationError):
                    VocabularyCreationResult(**fields, part_of_speech=part_of_speech)

    def test_review_and_creation_require_ipa(self) -> None:
        fields = dict(translations=['батарея'], synonyms=[], level='B1', is_appropriate=True)
        for schema in (VocabularyReviewResult, VocabularyCreationResult):
            extra = {'part_of_speech': 'noun'} if schema is VocabularyCreationResult else {}
            for pronunciation in (None, '', 'battery'):
                with self.subTest(schema=schema, pronunciation=pronunciation):
                    with self.assertRaises(ValidationError):
                        schema(**fields, **extra, pronunciation=pronunciation)


class VocabularyReviewTaskTest(unittest.IsolatedAsyncioTestCase):
    async def test_audio_failure_rolls_back_review_instead_of_committing(self) -> None:
        session = MagicMock(spec=AsyncSession)
        session.commit = AsyncMock()
        session.rollback = AsyncMock()
        context = MagicMock()
        context.__aenter__ = AsyncMock(return_value=session)
        context.__aexit__ = AsyncMock(return_value=False)
        with (
            patch('worker.vocabulary.tasks.async_session_factory', return_value=context),
            patch('worker.vocabulary.tasks.VocabularyReviewService.review', new_callable=AsyncMock,
                  side_effect=RuntimeError('audio failed')),
            self.assertRaisesRegex(RuntimeError, 'audio failed'),
        ):
            await review_word.original_func(word_id=9, model=TextModel.GPT_6_LUNA.value)

        session.commit.assert_not_awaited()
        session.rollback.assert_awaited_once_with()


if __name__ == '__main__':
    unittest.main()
