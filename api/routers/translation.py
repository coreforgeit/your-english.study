import logging

from fastapi import APIRouter, Depends, HTTPException, status
from redis.exceptions import RedisError
from sqlalchemy.ext.asyncio import AsyncSession
from taskiq.exceptions import SendTaskError

from ai.errors import TranslationTextGenerationError
from api.dependencies import CurrentTelegramUser, get_current_telegram_user, get_session
from api.schemas.common import ApiResponse
from api.schemas.translation import TranslationTextRead, TranslationTextRequest
from api.services.session import SessionService, get_session_service
from api.services.translation import TranslationLevelNotFoundError, TranslationService
from task_queue.contracts import TranslationTextViewedTask
from task_queue.tasks import record_translation_text_view


logger = logging.getLogger(__name__)
router = APIRouter(prefix='/telegram-app/translation', tags=['translation'])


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
    except (RedisError, SendTaskError) as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail='Translation service is temporarily unavailable',
        ) from exc

    data = TranslationTextRead.model_validate(text)
    # The worker must see generated texts before consuming the message.
    await session.commit()
    task = TranslationTextViewedTask(
        user_id=current_user.id,
        text_id=text.id,
        session_id=current_user.session_id,
    )
    try:
        await record_translation_text_view.kiq(**task.model_dump())
    except SendTaskError as exc:
        logger.error(f'Не удалось отправить обработку текста в очередь: text_id={text.id}')
        try:
            await service.release_text(current_user.id, text.id)
        except RedisError:
            logger.error(f'Не удалось снять резервирование текста: text_id={text.id}')
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail='Translation text processing could not be queued',
        ) from exc

    return ApiResponse[TranslationTextRead](data=data)
