import asyncio
import logging
from base64 import b64encode
from typing import Annotated

from fastapi import APIRouter, Depends, File, HTTPException, Request, Response, UploadFile, status
from pydantic import ValidationError
from redis.exceptions import RedisError
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from ai.errors import AIModuleError
from api.dependencies import CurrentTelegramUser, get_current_telegram_user, get_session
from api.parsers.audio import read_audio_file
from api.schemas.conversation import ConversationTurnData
from api.services.conversation import (
    ConversationChangedError,
    ConversationService,
    ConversationTranscriptError,
    ConversationUnavailableError,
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
) -> ConversationTurnData | Response:
    audio = await read_audio_file(audio_file) if audio_file is not None else None
    try:
        async with asyncio.timeout(55):
            reply = await ConversationService(session, sessions.redis).turn(current_user, audio)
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
