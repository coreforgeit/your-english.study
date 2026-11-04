import json
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from openai import OpenAIError
from pydantic import ValidationError

from ai.errors import WordTranslationError
from ai.word_translation import translate_dictionary_word
from enums import AIRequestScenario, AnswerLanguage, TextModel
from services.word_translation import WordTranslationEntry, WordTranslationResult


def make_word_result() -> WordTranslationResult:
    return WordTranslationResult(is_appropriate=True, entries=[WordTranslationEntry(
        word='battery', part_of_speech='noun', translations=['батарея', 'аккумулятор'],
    )])


class AIWordTranslationTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.response = SimpleNamespace(output_parsed=make_word_result(), usage=None)
        self.client = Mock()
        self.client.with_options.return_value = self.client
        self.client.responses.parse = AsyncMock(return_value=self.response)

    async def translate(self, word='battery', language=AnswerLanguage.EN):
        with patch('ai.word_translation.get_openai_client', return_value=self.client):
            return await translate_dictionary_word(word=word, language=language)

    async def test_structured_translations_support_both_languages(self) -> None:
        for word, language in (('battery', AnswerLanguage.EN), ('батарея', AnswerLanguage.RU)):
            with self.subTest(language=language):
                result = await self.translate(word, language)
                request = self.client.responses.parse.await_args.kwargs
                self.assertEqual(request['model'], TextModel.GPT_6_LUNA.value)
                self.assertIs(request['text_format'], WordTranslationResult)
                self.assertFalse(request['store'])
                self.assertEqual(json.loads(request['input'][1]['content']), {
                    'word': word, 'language': language.value,
                })
                self.assertEqual(result.entries[0].translations, ['батарея', 'аккумулятор'])

    async def test_rejects_ai_replacing_the_requested_english_fragment(self) -> None:
        with self.assertRaises(WordTranslationError):
            await self.translate('batteries')

    async def test_handles_refusal_upstream_and_invalid_output(self) -> None:
        for error in (None, OpenAIError('upstream'), ValidationError.from_exception_data('Result', [])):
            with self.subTest(error=type(error)):
                self.response.output_parsed = None
                self.client.responses.parse.side_effect = error
                with self.assertRaises(WordTranslationError):
                    await self.translate()

    async def test_tracks_word_translation_usage(self) -> None:
        self.response.usage = SimpleNamespace(
            input_tokens=10, output_tokens=20, total_tokens=30,
            input_tokens_details=None, output_tokens_details=None,
        )
        with patch('ai.word_translation.save_text_model_usage.kiq', new_callable=AsyncMock) as usage:
            await self.translate()
        self.assertEqual(usage.await_args.kwargs['scenario'], AIRequestScenario.WORD_TRANSLATION.value)

    def test_validates_dictionary_languages_and_storage_lengths(self) -> None:
        entry = make_word_result().entries[0].model_dump()
        for replacement in (
            {'word': 'батарея'}, {'word': 'a' * 256}, {'translations': []},
            {'translations': ['battery']}, {'translations': ['б' * 256]}, {'part_of_speech': ''},
        ):
            with self.subTest(replacement=replacement), self.assertRaises(ValidationError):
                WordTranslationEntry.model_validate(entry | replacement)
        normalized = WordTranslationEntry.model_validate(entry | {
            'word': '  Battery ', 'translations': [' батарея ', 'Батарея', 'аккумулятор'],
        })
        self.assertEqual(normalized.word, 'battery')
        self.assertEqual(normalized.translations, ['батарея', 'аккумулятор'])
