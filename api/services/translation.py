import sqlalchemy as sa
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import joinedload

from ai.translation_text import generate_translation_text
from api.services.user_settings import UserSettingsService
from db.models import LanguageLevel, TranslationText, TranslationTextView
from enums import AnswerLanguage, RedisKey
from services.translation_text import TranslationTextContent


# Covers queue delays; completed views are excluded permanently by the DB query.
TEXT_CLAIM_TTL_SECONDS = 7 * 24 * 60 * 60


class TranslationLevelNotFoundError(Exception):
    pass


async def get_translation_language_level(
    session: AsyncSession,
    *,
    user_id: int,
    language_level_grade: int | None,
) -> LanguageLevel:
    if language_level_grade is None:
        language_level_grade = await UserSettingsService(session).get_effective_language_level(user_id)
    grade = language_level_grade if language_level_grade is not None else 1
    level = await session.scalar(sa.select(LanguageLevel).where(LanguageLevel.grade == grade))
    if level is None:
        raise TranslationLevelNotFoundError
    return level


class TranslationService:
    def __init__(self, session: AsyncSession, redis: Redis) -> None:
        self.session = session
        self.redis = redis

    async def get_text_for_user(
        self,
        *,
        user_id: int,
        language_level_grade: int | None,
        language: AnswerLanguage,
    ) -> TranslationText:
        level = await get_translation_language_level(
            self.session,
            user_id=user_id,
            language_level_grade=language_level_grade,
        )

        viewed = sa.select(TranslationTextView.text_id).where(
            TranslationTextView.user_id == user_id,
        )
        statement = (
            sa.select(TranslationText)
            .options(joinedload(TranslationText.language_level))
            .where(
                TranslationText.level_id == level.id,
                TranslationText.language == language,
                TranslationText.id.not_in(viewed),
            )
            .order_by(sa.func.random())
            .limit(1)
        )
        while (text := await self.session.scalar(statement)) is not None:
            if await self._claim(user_id, text.id):
                return text
            # Another request has already returned it while its view is still queued.
            statement = statement.where(TranslationText.id != text.id)

        content = await generate_translation_text(level=level.name, language=language)
        # Validate the AI result again at the persistence boundary.
        content = TranslationTextContent.model_validate(content)
        text = TranslationText(
            text=content.text,
            hints=[hint.model_dump() for hint in content.hints],
            language_level=level,
            language=language,
        )
        self.session.add(text)
        await self.session.flush()
        await self._claim(user_id, text.id)
        return text

    async def _claim(self, user_id: int, text_id: int) -> bool:
        return bool(await self.redis.set(
            self._claim_key(user_id, text_id),
            '1',
            nx=True,
            ex=TEXT_CLAIM_TTL_SECONDS,
        ))

    async def release_text(self, user_id: int, text_id: int) -> None:
        await self.redis.delete(self._claim_key(user_id, text_id))

    @staticmethod
    def _claim_key(user_id: int, text_id: int) -> str:
        return f'{RedisKey.TRANSLATION_TEXT_CLAIM}:{user_id}:{text_id}'
