import json
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from openai import OpenAIError
from pydantic import ValidationError

from ai.errors import TranslationAnswerCheckError
from ai.transcriptions import AudioTranscriptionService
from ai.translation_answers import check_translation_answer
from enums import AIRequestScenario, AnswerLanguage, TextModel, TranslationErrorType
from services.translation_answer import TranslationAnswerCheckResult, TranslationCorrection
from tests.test_translation_error_types import make_definition


def make_check_result(language: AnswerLanguage = AnswerLanguage.EN) -> TranslationAnswerCheckResult:
    if language == AnswerLanguage.RU:
        return TranslationAnswerCheckResult(
            corrected_text='Сейчас я сравниваю цены.',
            errors=[TranslationCorrection(
                original='я сравнивать', corrected='я сравниваю',
                comment='После «я» нужна личная форма глагола «сравниваю».',
                error_type=TranslationErrorType.WORD_FORM,
            )],
        )
    return TranslationAnswerCheckResult(
        corrected_text='Now I am comparing prices.',
        errors=[TranslationCorrection(
            original='I comparing', corrected='I am comparing',
            comment='В Present Continuous нужен вспомогательный глагол am.',
            error_type=TranslationErrorType.CONTINUOUS,
        )],
    )


class AITranslationAnswerTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.response = SimpleNamespace(output_parsed=make_check_result(), usage=None)
        self.client = Mock()
        self.client.with_options.return_value = self.client
        self.client.responses.parse = AsyncMock(return_value=self.response)

    async def check(self, language=AnswerLanguage.RU):
        with patch('ai.translation_answers.get_openai_client', return_value=self.client):
            return await check_translation_answer(
                source_text='Сейчас я сравниваю цены.' if language == AnswerLanguage.RU else 'Now I am comparing prices.',
                translation='Now I comparing prices.' if language == AnswerLanguage.RU else 'Сейчас я сравнивать цены.',
                source_language=language, level='B1', error_types=[make_definition(code) for code in TranslationErrorType],
            )

    async def test_structured_check_receives_both_directions_and_user_level(self) -> None:
        for source, target in ((AnswerLanguage.RU, 'en'), (AnswerLanguage.EN, 'ru')):
            with self.subTest(source=source):
                self.response.output_parsed = make_check_result(AnswerLanguage(target))
                result = await self.check(source)
                request = self.client.responses.parse.await_args.kwargs
                self.assertEqual(request['model'], TextModel.GPT_6_LUNA.value)
                self.assertIs(request['text_format'], TranslationAnswerCheckResult)
                self.assertFalse(request['store'])
                self.assertEqual(json.loads(request['input'][1]['content']), {
                    'source_text': 'Сейчас я сравниваю цены.' if source == AnswerLanguage.RU else 'Now I am comparing prices.',
                    'learner_translation': 'Now I comparing prices.' if source == AnswerLanguage.RU else 'Сейчас я сравнивать цены.',
                    'source_language': source.value, 'target_language': target, 'level': 'B1',
                    'error_types': [make_definition(code).prompt_data() for code in TranslationErrorType],
                })
                self.assertEqual(result, make_check_result(AnswerLanguage(target)))

    async def test_correct_translation_can_have_no_errors(self) -> None:
        self.response.output_parsed = TranslationAnswerCheckResult(
            corrected_text='Now I comparing prices.', errors=[],
        )
        self.assertEqual((await self.check()).errors, [])

    async def test_rejects_hallucinated_original_fragment(self) -> None:
        self.response.output_parsed = make_check_result()
        self.response.output_parsed.errors[0].original = 'I bought a membership'
        with self.assertRaises(TranslationAnswerCheckError):
            await self.check()

    async def test_handles_refusal_api_error_and_invalid_schema(self) -> None:
        for failure in (None, OpenAIError('failure'), ValidationError.from_exception_data('Result', [])):
            with self.subTest(failure=type(failure)):
                self.response.output_parsed = None
                self.client.responses.parse.side_effect = failure
                with self.assertRaises(TranslationAnswerCheckError):
                    await self.check()

    async def test_usage_is_recorded_for_translation_check(self) -> None:
        self.response.usage = SimpleNamespace(
            input_tokens=100, output_tokens=200, total_tokens=300,
            input_tokens_details=None, output_tokens_details=None,
        )
        with patch('ai.translation_answers.save_text_model_usage.kiq', new_callable=AsyncMock) as usage:
            await self.check()
        self.assertEqual(usage.await_args.kwargs['scenario'], AIRequestScenario.TRANSLATION_ANSWER_CHECK.value)
        self.assertEqual(usage.await_args.kwargs['reasoning_tokens'], 0)

    def test_correction_validates_rule_and_nontrivial_changes(self) -> None:
        valid = make_check_result().errors[0].model_dump()
        for replacement in (
            {'error_type': 'invented_rule'}, {'comment': ''},
            {'original': '', 'corrected': ''}, {'corrected': valid['original']},
        ):
            with self.subTest(replacement=replacement), self.assertRaises(ValidationError):
                TranslationCorrection.model_validate(valid | replacement)
        omission = TranslationCorrection.model_validate(valid | {
            'error_type': 'M02', 'original': '',
        })
        addition = TranslationCorrection.model_validate(valid | {
            'error_type': 'M03', 'corrected': '',
        })
        self.assertEqual(omission.original, '')
        self.assertEqual(addition.corrected, '')

    async def test_rejects_disabled_category_even_if_ai_uses_a_valid_enum_code(self):
        with (
            patch('ai.translation_answers.get_openai_client', return_value=self.client),
            self.assertRaises(TranslationAnswerCheckError),
        ):
            await check_translation_answer(
                source_text='Я сравниваю цены.', translation='Now I comparing prices.',
                source_language=AnswerLanguage.RU, level='B1',
                error_types=[make_definition(TranslationErrorType.ARTICLES)],
            )

    def test_extra_article_keeps_grammar_category_with_empty_replacement(self):
        error = TranslationCorrection(
            original='the', corrected='', comment='Перед my артикль не нужен.',
            error_type=TranslationErrorType.ARTICLES,
        )
        self.assertEqual(error.error_type.value, 'G01')


class TranslationTranscriptionPromptTest(unittest.IsolatedAsyncioTestCase):
    async def test_custom_prompt_preserves_full_answer_and_default_remains_available(self) -> None:
        client = Mock()
        client.audio.transcriptions.create = AsyncMock(return_value=SimpleNamespace(text='Now I comparing prices.'))
        service = AudioTranscriptionService(client=client)
        for prompt in ('Transcribe the entire answer verbatim.', None):
            with self.subTest(prompt=prompt):
                result = await service.transcribe_audio(
                    b'audio', language='en', trim_silence=False, prompt=prompt,
                )
                params = client.audio.transcriptions.create.await_args.kwargs
                self.assertEqual(result.text, 'Now I comparing prices.')
                if prompt:
                    self.assertEqual(params['prompt'], prompt)
                else:
                    self.assertIn('vocabulary exercise', params['prompt'])
