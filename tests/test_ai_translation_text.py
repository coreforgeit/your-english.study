import json
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from openai import OpenAIError
from pydantic import ValidationError

from ai.errors import TranslationTextGenerationError
from ai.translation_text import generate_translation_text
from enums import AIRequestScenario, AnswerLanguage, TextModel, TranslationErrorType
from services.translation_text import TranslationTextContent


def make_content(language: AnswerLanguage = AnswerLanguage.RU) -> TranslationTextContent:
    return TranslationTextContent(
        text=(
            'В моём телефоне новая батарея.'
            if language == AnswerLanguage.RU
            else 'My phone has a new battery.'
        ),
        hints=[{
            'word': 'battery',
            'pronunciation': '/ˈbætəri/',
            'translation': 'батарея',
        }],
    )


class AITranslationTextTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.response = SimpleNamespace(output_parsed=make_content(), usage=None)
        self.client = Mock()
        self.client.with_options.return_value = self.client
        self.client.responses.parse = AsyncMock(return_value=self.response)

    async def test_requests_both_directions_with_identical_hint_format(self) -> None:
        for source, target in ((AnswerLanguage.RU, 'en'), (AnswerLanguage.EN, 'ru')):
            with self.subTest(language=source):
                self.response.output_parsed = make_content(source)
                with patch('ai.translation_text.get_openai_client', return_value=self.client):
                    result = await generate_translation_text(level='B1', language=source, topic='Travel')
                request = self.client.responses.parse.await_args.kwargs
                self.assertIs(request['text_format'], TranslationTextContent)
                self.assertEqual(request['model'], TextModel.GPT_6_LUNA.value)
                self.assertEqual(request['reasoning'], {'effort': 'none'})
                self.assertFalse(request['store'])
                self.assertEqual(json.loads(request['input'][1]['content']), {
                    'level': 'B1', 'source_language': source.value, 'target_language': target,
                    'topic': 'Travel',
                    'target_error_type': None,
                })
                self.assertEqual(result.text, make_content(source).text)
                self.assertEqual(result.hints, make_content().hints)

    async def test_passes_selected_practice_error_for_both_translation_directions(self) -> None:
        for language in (AnswerLanguage.RU, AnswerLanguage.EN):
            with self.subTest(language=language):
                with patch('ai.translation_text.get_openai_client', return_value=self.client):
                    await generate_translation_text(
                        level='B1', language=language, topic='Travel',
                        target_error_type=TranslationErrorType.ARTICLES,
                    )
                request = self.client.responses.parse.await_args.kwargs
                self.assertEqual(json.loads(request['input'][1]['content'])['target_error_type'], 'articles')
                self.assertIn('never insert deliberate mistakes', request['input'][0]['content'])

    async def test_tracks_generation_scenario(self) -> None:
        self.response.usage = SimpleNamespace(
            input_tokens=100, output_tokens=200, total_tokens=300,
            input_tokens_details=SimpleNamespace(cached_tokens=0),
            output_tokens_details=SimpleNamespace(reasoning_tokens=0),
        )
        with (
            patch('ai.translation_text.get_openai_client', return_value=self.client),
            patch('ai.translation_text.save_text_model_usage.kiq', new_callable=AsyncMock) as usage,
        ):
            await generate_translation_text(level='A1', language=AnswerLanguage.RU, topic='Work')
        self.assertEqual(
            usage.await_args.kwargs['scenario'],
            AIRequestScenario.TRANSLATION_TEXT_GENERATION.value,
        )

    async def test_handles_refusal_and_upstream_failure(self) -> None:
        for error in (None, OpenAIError('upstream failed')):
            with self.subTest(error=error):
                self.response.output_parsed = None
                self.client.responses.parse.side_effect = error
                with (
                    patch('ai.translation_text.get_openai_client', return_value=self.client),
                    self.assertRaises(TranslationTextGenerationError),
                ):
                    await generate_translation_text(level='A1', language=AnswerLanguage.RU, topic='Work')

    def test_rejects_invalid_generated_content(self) -> None:
        content = make_content().model_dump()
        for replacement in (
            {'text': '   '},
            {'hints': []},
            {'hints': content['hints'] * 2},
            {'hints': [{'word': 'батарея', 'pronunciation': '/a/', 'translation': 'батарея'}]},
            {'hints': [{'word': 'battery', 'pronunciation': ' ', 'translation': 'battery'}]},
        ):
            with self.subTest(replacement=replacement), self.assertRaises(ValidationError):
                TranslationTextContent.model_validate(content | replacement)
