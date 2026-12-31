import asyncio
import logging
from base64 import b64encode
from typing import Annotated

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, Response, UploadFile, status
from pydantic import UUID4, ValidationError
from redis.exceptions import RedisError
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from ai.errors import AIModuleError
from api.dependencies import CurrentTelegramUser, get_current_telegram_user, get_session
from api.parsers.audio import read_audio_file
from api.schemas.conversation import ConversationTurnData, ConversationVisitUpdate
from api.services.conversation import (
    ConversationChangedError,
    ConversationService,
    ConversationTranscriptError,
    ConversationTurnMetrics,
    ConversationUnavailableError,
    update_conversation_visit,
)
from api.services.session import SessionService, get_session_service
from api.services.translation import TranslationLevelNotFoundError


logger = logging.getLogger(__name__)
router = APIRouter(prefix='/telegram-app/conversation', tags=['conversation'])


@router.post('', response_model=ConversationTurnData, responses={
    200: {'content': {'audio/mpeg': {'schema': {'type': 'string', 'format': 'binary'}}}},
})
async def conversation_turn(
    request: Request,
    response: Response,
    current_user: Annotated[CurrentTelegramUser, Depends(get_current_telegram_user)],
    session: Annotated[AsyncSession, Depends(get_session)],
    sessions: Annotated[SessionService, Depends(get_session_service)],
    audio_file: Annotated[UploadFile | None, File()] = None,
    visit_id: Annotated[UUID4 | None, Form()] = None,
    active_speech_ms: Annotated[int | None, Form(ge=0, le=600_000)] = None,
    response_delay_ms: Annotated[int | None, Form(ge=0, le=3_600_000)] = None,
) -> ConversationTurnData | Response:
    audio = await read_audio_file(audio_file) if audio_file is not None else None
    try:
        async with asyncio.timeout(55):
            reply = await ConversationService(session, sessions.redis).turn(
                current_user, audio, ConversationTurnMetrics(visit_id, active_speech_ms, response_delay_ms),
            )
    except ConversationChangedError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail='Диалог изменился или истёк. Откройте его снова.',
        ) from exc
    except ConversationTranscriptError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail='Не удалось разобрать вашу реплику.',
        ) from exc
    except (ConversationUnavailableError, TranslationLevelNotFoundError) as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail='Нет доступной темы или уровня для разговора.',
        ) from exc
    except (RedisError, SQLAlchemyError, ValidationError, AIModuleError, TimeoutError) as exc:
        logger.warning(f'Ошибка голосового диалога: этап={type(exc).__name__}, с аудио={audio is not None}')
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail='Не удалось получить голосовой ответ.',
        ) from exc

    headers = {'Cache-Control': 'no-store', 'Vary': 'Accept'}
    accepted_types = {
        entry.split(';', 1)[0].strip().lower() for entry in request.headers.get('accept', '').split(',')
    }
    if 'application/json' in accepted_types:
        response.headers.update(headers)
        return ConversationTurnData(
            audio_base64=b64encode(reply.audio).decode('ascii'),
            text=reply.text,
            answer_starters=reply.answer_starters,
        )
    return Response(content=reply.audio, media_type='audio/mpeg', headers=headers)


@router.post('/metrics', status_code=status.HTTP_204_NO_CONTENT, response_class=Response)
async def record_conversation_metrics(
    update: ConversationVisitUpdate,
    current_user: Annotated[CurrentTelegramUser, Depends(get_current_telegram_user)],
    sessions: Annotated[SessionService, Depends(get_session_service)],
) -> Response:
    try:
        async with asyncio.timeout(5):
            await update_conversation_visit(sessions.redis, current_user, update)
    except ConversationChangedError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail='Заход в разговор недоступен.') from exc
    except (RedisError, ValidationError, TimeoutError) as exc:
        logger.warning(f'Не удалось сохранить метрики разговора: тип_ошибки={type(exc).__name__}')
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail='Не удалось сохранить метрики разговора.',
        ) from exc
    return Response(status_code=status.HTTP_204_NO_CONTENT)
