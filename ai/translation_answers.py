import json

from openai import OpenAIError
from pydantic import ValidationError

from ai.client import get_openai_client
from ai.errors import TranslationAnswerCheckError
from ai.prompts import TRANSLATION_ANSWER_CHECK_PROMPT
from enums import AIRequestInitiator, AIRequestScenario, AnswerLanguage, TextModel
from services.translation_answer import TranslationAnswerCheckResult
from services.translation_error_types import TranslationErrorDefinition
from task_queue.tasks import save_text_model_usage


async def check_translation_answer(
    *,
    source_text: str,
    translation: str,
    source_language: AnswerLanguage,
    level: str,
    error_types: list[TranslationErrorDefinition],
) -> TranslationAnswerCheckResult:
    target_language = (
        AnswerLanguage.EN if source_language == AnswerLanguage.RU else AnswerLanguage.RU
    )
    model = TextModel.GPT_6_LUNA
    try:
        response = await get_openai_client().with_options(timeout=60.0).responses.parse(
            model=model.value,
            input=[
                {'role': 'system', 'content': TRANSLATION_ANSWER_CHECK_PROMPT},
                {
                    'role': 'user',
                    'content': json.dumps({
                        'source_text': source_text,
                        'learner_translation': translation,
                        'source_language': source_language.value,
                        'target_language': target_language.value,
                        'level': level,
                        'error_types': [error.prompt_data() for error in error_types],
                    }, ensure_ascii=False),
                },
            ],
            text_format=TranslationAnswerCheckResult,
            max_output_tokens=6000,
            reasoning={'effort': 'none'},
            store=False,
        )
    except (OpenAIError, ValidationError) as exc:
        raise TranslationAnswerCheckError('Не удалось проверить перевод') from exc

    usage = response.usage
    if usage is not None:
        await save_text_model_usage.kiq(
            model=model.value,
            initiator=AIRequestInitiator.USER.value,
            scenario=AIRequestScenario.TRANSLATION_ANSWER_CHECK.value,
            input_tokens=usage.input_tokens,
            cached_input_tokens=getattr(usage.input_tokens_details, 'cached_tokens', 0) or 0,
            output_tokens=usage.output_tokens,
            reasoning_tokens=getattr(usage.output_tokens_details, 'reasoning_tokens', 0) or 0,
            total_tokens=usage.total_tokens,
        )
    result = response.output_parsed
    if result is None:
        raise TranslationAnswerCheckError('ИИ не вернул структурированную проверку перевода')
    active_codes = {error.code for error in error_types}
    if any(error.error_type not in active_codes for error in result.errors):
        raise TranslationAnswerCheckError('ИИ вернул отключённый тип ошибки перевода')
    if any(error.original and error.original not in translation for error in result.errors):
        raise TranslationAnswerCheckError('ИИ вернул исправление отсутствующего фрагмента')
    return result
