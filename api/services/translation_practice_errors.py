import logging
from random import choice

import sqlalchemy as sa
from pydantic import ValidationError
from redis.asyncio import Redis
from redis.exceptions import RedisError
from sqlalchemy.ext.asyncio import AsyncSession

from api.services.session import SESSION_TTL_SECONDS
from db.models import TranslationAnswerError, TranslationErrorCategory
from enums import RedisKey, TranslationErrorType
from services.translation_text import TranslationPracticeErrors


logger = logging.getLogger(__name__)


class TranslationPracticeErrorService:
    def __init__(self, session: AsyncSession, redis: Redis) -> None:
        self.session = session
        self.redis = redis

    async def choose_for_user(
        self, *, user_id: int, session_id: str,
        active_codes: set[TranslationErrorType],
    ) -> TranslationErrorType | None:
        if not active_codes:
            return None
        key = self._cache_key(user_id, session_id)
        try:
            cached = await self.redis.getex(key, ex=SESSION_TTL_SECONDS)
            if cached is not None:
                try:
                    errors = TranslationPracticeErrors.model_validate_json(cached)
                except ValidationError:
                    await self.redis.delete(key)
                else:
                    # is_active can change while a session's top-five list is cached.
                    available = [code for code in errors.error_types if code in active_codes]
                    if len(available) == len(errors.error_types):
                        return choice(available)
                    await self.redis.delete(key)
        except RedisError:
            logger.warning(f'Кеш ошибок перевода недоступен, используется БД')

        frequency = sa.func.count(TranslationAnswerError.id)
        result = await self.session.scalars(
            sa.select(TranslationAnswerError.error_type)
            .join(TranslationErrorCategory, TranslationErrorCategory.code == TranslationAnswerError.error_type)
            .where(
                TranslationAnswerError.user_id == user_id,
                TranslationErrorCategory.is_active.is_(True),
                TranslationAnswerError.error_type.in_(active_codes),
            )
            .group_by(TranslationAnswerError.error_type)
            .order_by(frequency.desc(), TranslationAnswerError.error_type)
            .limit(5),
        )
        error_types = list(result.all())
        if not error_types:
            # Recheck on the next request so a new learner's first mistakes can
            # be used within the same session once the worker has saved them.
            return None
        errors = TranslationPracticeErrors(error_types=error_types)
        try:
            await self.redis.set(key, errors.model_dump_json(), ex=SESSION_TTL_SECONDS)
        except RedisError:
            logger.warning(f'Не удалось закешировать частые ошибки перевода')
        return choice(errors.error_types)

    @staticmethod
    def _cache_key(user_id: int, session_id: str) -> str:
        return f'{RedisKey.TRANSLATION_PRACTICE_ERRORS}:{user_id}:{session_id}'
