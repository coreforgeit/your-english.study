import json

from openai import OpenAIError
from pydantic import ValidationError

from ai.client import get_openai_client
from ai.errors import TranslationTextGenerationError
from ai.prompts import TRANSLATION_TEXT_PROMPT
from enums import AIRequestInitiator, AIRequestScenario, AnswerLanguage, TextModel, TranslationErrorType
from services.translation_text import TranslationTextContent
from task_queue.tasks import save_text_model_usage


async def generate_translation_text(
    *,
    level: str,
    language: AnswerLanguage,
    topic: str,
    target_error_type: TranslationErrorType | None = None,
) -> TranslationTextContent:
    model = TextModel.GPT_6_LUNA
    target_language = (
        AnswerLanguage.EN if language == AnswerLanguage.RU else AnswerLanguage.RU
    )
    try:
        response = await get_openai_client().with_options(
            timeout=45.0,
        ).responses.parse(
            model=model.value,
            input=[
                {'role': 'system', 'content': TRANSLATION_TEXT_PROMPT},
                {
                    'role': 'user',
                    'content': json.dumps({
                        'level': level,
                        'topic': topic,
                        'source_language': language.value,
                        'target_language': target_language.value,
                        'target_error_type': target_error_type.value if target_error_type is not None else None,
                    }),
                },
            ],
            text_format=TranslationTextContent,
            max_output_tokens=1800,
            reasoning={'effort': 'none'},
            store=False,
        )
    except (OpenAIError, ValidationError) as exc:
        raise TranslationTextGenerationError(
            'Не удалось сгенерировать текст для перевода',
        ) from exc

    usage = response.usage
    if usage is not None:
        await save_text_model_usage.kiq(
            model=model.value,
            initiator=AIRequestInitiator.USER.value,
            scenario=AIRequestScenario.TRANSLATION_TEXT_GENERATION.value,
            input_tokens=usage.input_tokens,
            cached_input_tokens=usage.input_tokens_details.cached_tokens,
            output_tokens=usage.output_tokens,
            reasoning_tokens=usage.output_tokens_details.reasoning_tokens,
            total_tokens=usage.total_tokens,
        )

    if response.output_parsed is None:
        raise TranslationTextGenerationError(
            'ИИ не вернул структурированный текст для перевода',
        )
    return response.output_parsed
