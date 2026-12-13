import json
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import httpx
from openai import AsyncOpenAI, OpenAIError
from pydantic import ValidationError

from ai.errors import TranslationTextGenerationError
from ai.translation_text import generate_translation_text
from enums import AIRequestScenario, AnswerLanguage, TextModel, TranslationErrorType
from services.translation_text import TranslationTextContent
from tests.test_translation_error_types import make_definition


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
                    'practice_hints': [],
                })
                self.assertEqual(result.text, make_content(source).text)
                self.assertEqual(result.hints, make_content().hints)

    async def test_passes_selected_practice_error_for_both_translation_directions(self) -> None:
        for language in (AnswerLanguage.RU, AnswerLanguage.EN):
            with self.subTest(language=language):
                with patch('ai.translation_text.get_openai_client', return_value=self.client):
                    await generate_translation_text(
                        level='B1', language=language, topic='Travel',
                        target_error_type=make_definition(),
                    )
                request = self.client.responses.parse.await_args.kwargs
                data = json.loads(request['input'][1]['content'])
                self.assertEqual(data['target_error_type'], make_definition().prompt_data())
                self.assertEqual(data['practice_hints'], [hint.hint for hint in make_definition().hints])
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

    async def test_validation_failure_is_retried_once_without_logging_generated_content(self) -> None:
        invalid = make_content().model_dump()
        invalid['hints'][0]['word'] = 'секретный-фрагмент'
        with self.assertRaises(ValidationError) as caught:
            TranslationTextContent.model_validate(invalid)
        self.client.responses.parse.side_effect = [caught.exception, self.response]
        with (
            patch('ai.translation_text.get_openai_client', return_value=self.client),
            self.assertLogs('ai.translation_text', level='WARNING') as logs,
        ):
            result = await generate_translation_text(level='B1', language=AnswerLanguage.RU, topic='Work')
        self.assertEqual(result, make_content())
        calls = self.client.responses.parse.await_args_list
        self.assertEqual(len(calls), 2)
        self.assertEqual([call.kwargs['max_output_tokens'] for call in calls], [1800, 3600])
        self.assertIn('previous generation failed validation', calls[1].kwargs['input'][0]['content'])
        self.assertEqual(calls[0].kwargs['input'][1], calls[1].kwargs['input'][1])
        self.assertIn('hints.0.word', ' '.join(logs.output))
        self.assertNotIn('секретный-фрагмент', ' '.join(logs.output))
        self.assertNotIn(invalid['text'], ' '.join(logs.output))

    async def test_real_sdk_recovers_from_http_200_with_invalid_hint(self) -> None:
        requests = []

        def respond(request):
            requests.append(request)
            content = make_content().model_dump()
            if len(requests) == 1:
                content['hints'][0]['word'] = 'батарея'
            return httpx.Response(200, json={
                'id': 'resp_test', 'object': 'response', 'created_at': 0,
                'model': TextModel.GPT_6_LUNA.value, 'status': 'completed',
                'error': None, 'incomplete_details': None, 'usage': None,
                'parallel_tool_calls': False, 'tool_choice': 'auto', 'tools': [],
                'output': [{
                    'id': 'msg_test', 'type': 'message', 'role': 'assistant', 'status': 'completed',
                    'content': [{'type': 'output_text', 'text': json.dumps(content), 'annotations': []}],
                }],
            })

        async with AsyncOpenAI(
            api_key='test-key', http_client=httpx.AsyncClient(transport=httpx.MockTransport(respond)),
        ) as client:
            with (
                patch('ai.translation_text.get_openai_client', return_value=client),
                self.assertLogs('ai.translation_text', level='WARNING') as logs,
            ):
                result = await generate_translation_text(level='B1', language=AnswerLanguage.RU, topic='Work')
        self.assertEqual(len(requests), 2)
        self.assertEqual(result, make_content())
        self.assertIn('hints.0.word', logs.output[0])

    async def test_repeated_invalid_response_fails_after_two_attempts(self) -> None:
        with self.assertRaises(ValidationError) as caught:
            TranslationTextContent.model_validate_json('{"text":')
        self.client.responses.parse.side_effect = caught.exception
        with (
            patch('ai.translation_text.get_openai_client', return_value=self.client),
            self.assertLogs('ai.translation_text', level='WARNING'),
            self.assertRaises(TranslationTextGenerationError),
        ):
            await generate_translation_text(level='B1', language=AnswerLanguage.RU, topic='Work')
        self.assertEqual(self.client.responses.parse.await_count, 2)

    async def test_token_limit_incomplete_response_retries_with_larger_budget(self) -> None:
        incomplete = SimpleNamespace(
            status='incomplete', incomplete_details=SimpleNamespace(reason='max_output_tokens'),
            output_parsed=None, usage=None,
        )
        self.client.responses.parse.side_effect = [incomplete, self.response]
        with (
            patch('ai.translation_text.get_openai_client', return_value=self.client),
            self.assertLogs('ai.translation_text', level='WARNING') as logs,
        ):
            result = await generate_translation_text(level='B1', language=AnswerLanguage.RU, topic='Work')
        self.assertEqual(result, make_content())
        self.assertEqual(self.client.responses.parse.await_count, 2)
        self.assertIn('лимиту токенов', logs.output[0])

    async def test_refusal_is_logged_without_retry_or_refusal_text(self) -> None:
        self.response.output_parsed = None
        self.response.status = 'completed'
        with (
            patch('ai.translation_text.get_openai_client', return_value=self.client),
            self.assertLogs('ai.translation_text', level='WARNING') as logs,
            self.assertRaises(TranslationTextGenerationError),
        ):
            await generate_translation_text(level='B1', language=AnswerLanguage.RU, topic='Work')
        self.client.responses.parse.assert_awaited_once()
        self.assertIn('status=completed', logs.output[0])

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
