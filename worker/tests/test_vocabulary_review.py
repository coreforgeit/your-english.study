import unittest
from unittest.mock import AsyncMock, MagicMock, patch

from pydantic import ValidationError
from sqlalchemy.ext.asyncio import AsyncSession

from ai.schemas import VocabularyCreationResult, VocabularyReviewResult
from db.models import LanguageLevel, WordEn, WordRu
from enums import TextModel, WordStatus
from worker.vocabulary.service import VocabularyReviewService


class VocabularyReviewTest(unittest.IsolatedAsyncioTestCase):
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
        ):
            result = await service.review(9, use_dictionary_audio=False)
        self.assertIs(result, word)
        self.assertEqual(word.pronunciation, '/ˈbætəri/')
        self.assertEqual(word.translation_words, ['батарея', 'аккумулятор'])
        self.assertTrue(word.is_reviewed)
        self.assertEqual(word.status, WordStatus.ALLOWED)
        self.assertIsNone(word.audio_url)
        dictionary.assert_not_awaited()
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


if __name__ == '__main__':
    unittest.main()
