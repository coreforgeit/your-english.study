import logging
from collections.abc import Awaitable
from datetime import UTC, datetime
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException, status
from redis.exceptions import RedisError
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession
from taskiq.exceptions import SendTaskError

from ai.errors import (
    AudioTranscriptionError,
    TranslationAnswerCheckError,
    TranslationTextGenerationError,
    WordTranslationError,
)
from api.dependencies import CurrentTelegramUser, get_current_telegram_user, get_session
from api.parsers.translation_answer import (
    ParsedTranslationAnswerRequest,
    parse_translation_answer_request,
)
from api.schemas.common import ApiResponse
from api.schemas.translation import (
    TranslationAnswerData,
    TranslationTextRead,
    TranslationTextRequest,
    TranslationTranscriptRequest,
    WordTranslationData,
    WordTranslationRequest,
)
from api.services.session import SessionService, get_session_service
from api.services.translation import (
    TranslationLevelNotFoundError,
    TranslationService,
    TranslationTopicUnavailableError,
)
from api.services.translation_answer import (
    TranslationAnswerService,
    TranslationTextMismatchError,
    TranslationTextNotFoundError,
    TranslationTranscriptInvalidError,
)
from api.services.word_translation import WordTranslationService, WordTranslationUnavailableError
from task_queue.contracts import RecordTranslationErrorsTask, TranslationTextViewedTask
from task_queue.tasks import (
    record_translated_word,
    record_translation_errors,
    record_translation_text_view,
)


logger = logging.getLogger(__name__)
router = APIRouter(prefix='/telegram-app/translation', tags=['translation'])


@router.post('/word', response_model=ApiResponse[WordTranslationData])
async def translate_word(
    payload: WordTranslationRequest,
    current_user: CurrentTelegramUser = Depends(get_current_telegram_user),
    session: AsyncSession = Depends(get_session),
    sessions: SessionService = Depends(get_session_service),
) -> ApiResponse[WordTranslationData]:
    service = WordTranslationService(session, sessions.redis)
    try:
        result = await service.translate(payload, session_id=current_user.session_id)
    except WordTranslationUnavailableError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail='Word translation is unavailable',
        ) from exc
    except WordTranslationError as exc:
        logger.warning(f'Не удалось перевести слово через ИИ')
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail='Word translation failed',
        ) from exc
    except SendTaskError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail='Translation service is unavailable',
        ) from exc

    await session.commit()
    try:
        for word_id in result.word_ids:
            await record_translated_word.kiq(
                user_id=current_user.id, word_id=word_id, session_id=current_user.session_id,
            )
    except SendTaskError as exc:
        logger.error(f'Не удалось отправить добавление переведённых слов в словарь')
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail='Translated words could not be queued for saving',
        ) from exc
    await service.cache_translation(payload, current_user.session_id, result)
    return ApiResponse[WordTranslationData](data=WordTranslationData(
        word=payload.word, translations=result.translations,
    ))


@router.post('/answer', response_model=ApiResponse[TranslationAnswerData])
async def answer_translation(
    request: ParsedTranslationAnswerRequest = Depends(parse_translation_answer_request),
    current_user: CurrentTelegramUser = Depends(get_current_telegram_user),
    session: AsyncSession = Depends(get_session),
) -> ApiResponse[TranslationAnswerData]:
    return await _check_and_record_answer(
        request.payload.text_id, current_user.id,
        TranslationAnswerService(session).process(
            payload=request.payload, audio_file=request.audio_file,
            user_id=current_user.id, language_level_grade=current_user.language_level,
        ),
    )


@router.post('/answer/transcript', response_model=ApiResponse[TranslationAnswerData])
async def answer_translation_transcript(
    payload: TranslationTranscriptRequest,
    current_user: CurrentTelegramUser = Depends(get_current_telegram_user),
    session: AsyncSession = Depends(get_session),
) -> ApiResponse[TranslationAnswerData]:
    return await _check_and_record_answer(
        payload.text_id, current_user.id,
        TranslationAnswerService(session).process_transcript(
            payload=payload, user_id=current_user.id, language_level_grade=current_user.language_level,
        ),
    )


async def _check_and_record_answer(
    text_id: int, user_id: int, check: Awaitable[TranslationAnswerData],
) -> ApiResponse[TranslationAnswerData]:
    try:
        result = await check
    except TranslationTextNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail='Translation text not found',
        ) from exc
    except TranslationTextMismatchError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail='Source text or language does not match the stored text',
        ) from exc
    except TranslationLevelNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail='Language level is unavailable',
        ) from exc
    except TranslationTranscriptInvalidError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail='Audio transcript is empty or too long',
        ) from exc
    except AudioTranscriptionError as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail='Audio transcription failed',
        ) from exc
    except TranslationAnswerCheckError as exc:
        logger.warning(f'Не удалось проверить перевод: text_id={text_id}')
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail='Translation check failed',
        ) from exc
    except SendTaskError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail='Translation service is unavailable',
        ) from exc

    if result.errors:
        task = RecordTranslationErrorsTask(
            answer_id=uuid4(),
            user_id=user_id,
            text_id=text_id,
            errors=result.errors,
        )
        try:
            await record_translation_errors.kiq(payload=task.model_dump(mode='json'))
        except SendTaskError as exc:
            logger.error(
                f'Не удалось отправить ошибки перевода в очередь: '
                f'text_id={text_id}',
            )
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail='Translation errors could not be queued for saving',
            ) from exc
    return ApiResponse[TranslationAnswerData](data=result)


@router.post('/text', response_model=ApiResponse[TranslationTextRead])
async def get_translation_text(
    payload: TranslationTextRequest,
    current_user: CurrentTelegramUser = Depends(get_current_telegram_user),
    session: AsyncSession = Depends(get_session),
    sessions: SessionService = Depends(get_session_service),
) -> ApiResponse[TranslationTextRead]:
    service = TranslationService(session, sessions.redis)
    try:
        text = await service.get_text_for_user(
            user_id=current_user.id,
            language_level_grade=current_user.language_level,
            language=payload.language,
            session_id=current_user.session_id,
        )
    except TranslationLevelNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail='Language level is unavailable',
        ) from exc
    except TranslationTextGenerationError as exc:
        logger.warning(f'Не удалось сгенерировать текст для перевода')
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail='Translation text generation failed',
        ) from exc
    except TranslationTopicUnavailableError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail='No active translation topic is available outside the recent history',
        ) from exc
    except (RedisError, SendTaskError) as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail='Translation service is temporarily unavailable',
        ) from exc

    data = TranslationTextRead.model_validate(text)
    topic_id = text.topic_id
    # The worker must see generated texts before consuming the message.
    try:
        await session.commit()
    except SQLAlchemyError:
        try:
            await service.release_text(current_user.id, data.id, topic_id)
        except RedisError:
            logger.error(f'Не удалось снять резервирование текста: text_id={data.id}')
        raise
    task = TranslationTextViewedTask(
        user_id=current_user.id,
        text_id=text.id,
        session_id=current_user.session_id,
        shown_at=datetime.now(UTC),
    )
    try:
        await record_translation_text_view.kiq(**task.model_dump(mode='json'))
    except SendTaskError as exc:
        logger.error(f'Не удалось отправить обработку текста в очередь: text_id={text.id}')
        try:
            await service.release_text(current_user.id, text.id, text.topic_id)
        except RedisError:
            logger.error(f'Не удалось снять резервирование текста: text_id={text.id}')
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail='Translation text processing could not be queued',
        ) from exc

    return ApiResponse[TranslationTextRead](data=data)
