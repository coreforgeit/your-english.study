import json
import logging

from openai import OpenAIError
from pydantic import ValidationError

from ai.client import get_openai_client
from ai.errors import TranslationTextGenerationError
from ai.prompts import TRANSLATION_TEXT_PROMPT
from enums import AIRequestInitiator, AIRequestScenario, AnswerLanguage, TextModel
from services.translation_error_types import TranslationErrorDefinition
from services.translation_text import TranslationTextContent
from task_queue.tasks import save_text_model_usage


logger = logging.getLogger(__name__)


async def generate_translation_text(
    *,
    level: str,
    language: AnswerLanguage,
    topic: str,
    target_error_type: TranslationErrorDefinition | None = None,
) -> TranslationTextContent:
    model = TextModel.GPT_6_LUNA
    target_language = (
        AnswerLanguage.EN if language == AnswerLanguage.RU else AnswerLanguage.RU
    )
    for attempt in range(2):
        try:
            response = await get_openai_client().with_options(
                timeout=45.0,
            ).responses.parse(
                model=model.value,
                input=[
                    {'role': 'system', 'content': TRANSLATION_TEXT_PROMPT + (
                        '\nA previous generation failed validation. Return a complete JSON object, '
                        'unique hints with English words, non-empty IPA, and Russian translations. '
                        'Use only Latin letters, spaces, ASCII apostrophes and hyphens in hint words.'
                        if attempt else ''
                    )},
                    {
                        'role': 'user',
                        'content': json.dumps({
                            'level': level,
                            'topic': topic,
                            'source_language': language.value,
                            'target_language': target_language.value,
                            'target_error_type': target_error_type.prompt_data() if target_error_type is not None else None,
                            'practice_hints': [hint.hint for hint in target_error_type.hints] if target_error_type is not None else [],
                        }, ensure_ascii=False),
                    },
                ],
                text_format=TranslationTextContent,
                max_output_tokens=1800 if attempt == 0 else 3600,
                reasoning={'effort': 'none'},
                store=False,
            )
        except ValidationError as exc:
            # Never log Pydantic's input/msg/context: they may contain the text.
            allowed_fields = {'text', 'hints', 'word', 'pronunciation', 'translation'}
            problems = [
                {
                    'field': '.'.join(str(part) if isinstance(part, int) or part in allowed_fields else '?'
                                      for part in error['loc']) or 'response',
                    'type': error['type'],
                }
                for error in exc.errors(include_input=False, include_context=False, include_url=False)
            ]
            logger.warning(
                f'Ответ генерации текста не прошёл проверку: model={model.value} '
                f'language={language.value} попытка={attempt + 1} ошибки={problems}',
            )
            if attempt == 0:
                continue
            raise TranslationTextGenerationError('ИИ вернул невалидный текст для перевода') from exc
        except OpenAIError as exc:
            logger.warning(
                f'Ошибка OpenAI при генерации текста: model={model.value} '
                f'language={language.value} тип_ошибки={type(exc).__name__}',
            )
            raise TranslationTextGenerationError('Не удалось сгенерировать текст для перевода') from exc
        else:
            if (
                getattr(response, 'status', None) == 'incomplete'
                and getattr(getattr(response, 'incomplete_details', None), 'reason', None) == 'max_output_tokens'
            ):
                logger.warning(
                    f'Генерация текста остановлена по лимиту токенов: '
                    f'model={model.value} language={language.value} попытка={attempt + 1}',
                )
                if attempt == 0:
                    continue
                raise TranslationTextGenerationError('Генерация текста не завершилась в пределах лимита токенов')
            break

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
        status = getattr(response, 'status', None)
        reason = getattr(getattr(response, 'incomplete_details', None), 'reason', None)
        # Only enumerated provider metadata; no generated text or refusal message.
        safe_status = status if status in {'completed', 'incomplete', 'failed', 'cancelled', 'in_progress', 'queued'} else 'unknown'
        safe_reason = reason if reason in {'max_output_tokens', 'content_filter'} else 'unknown'
        logger.warning(
            f'OpenAI не вернул структурированный текст: model={model.value} '
            f'language={language.value} status={safe_status} reason={safe_reason}',
        )
        raise TranslationTextGenerationError(
            'ИИ не вернул структурированный текст для перевода',
        )
    return response.output_parsed
