import json

from openai import OpenAIError
from pydantic import ValidationError

from ai.client import get_openai_client
from ai.errors import WordTranslationError
from ai.prompts import WORD_TRANSLATION_PROMPT
from enums import AIRequestInitiator, AIRequestScenario, AnswerLanguage, TextModel
from services.word_translation import WordTranslationResult, normalize_translation_word
from task_queue.tasks import save_text_model_usage


async def translate_dictionary_word(
    *,
    word: str,
    language: AnswerLanguage,
) -> WordTranslationResult:
    model = TextModel.GPT_6_LUNA
    try:
        response = await get_openai_client().with_options(timeout=45.0).responses.parse(
            model=model.value,
            input=[
                {'role': 'system', 'content': WORD_TRANSLATION_PROMPT},
                {'role': 'user', 'content': json.dumps({
                    'word': word, 'language': language.value,
                }, ensure_ascii=False)},
            ],
            text_format=WordTranslationResult,
            max_output_tokens=2000,
            reasoning={'effort': 'none'},
            store=False,
        )
    except (OpenAIError, ValidationError) as exc:
        raise WordTranslationError('Не удалось перевести слово через ИИ') from exc
    usage = response.usage
    if usage is not None:
        await save_text_model_usage.kiq(
            model=model.value,
            initiator=AIRequestInitiator.USER.value,
            scenario=AIRequestScenario.WORD_TRANSLATION.value,
            input_tokens=usage.input_tokens,
            cached_input_tokens=getattr(usage.input_tokens_details, 'cached_tokens', 0) or 0,
            output_tokens=usage.output_tokens,
            reasoning_tokens=getattr(usage.output_tokens_details, 'reasoning_tokens', 0) or 0,
            total_tokens=usage.total_tokens,
        )
    result = response.output_parsed
    if result is None:
        raise WordTranslationError('ИИ не вернул структурированный перевод слова')
    if language == AnswerLanguage.EN and any(
        entry.word != normalize_translation_word(word) for entry in result.entries
    ):
        raise WordTranslationError('ИИ изменил исходное английское слово')
    return result
