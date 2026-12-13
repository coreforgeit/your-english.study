from time import time

import sqlalchemy as sa
from redis.asyncio import Redis
from redis.exceptions import RedisError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import joinedload, selectinload

from ai.translation_text import generate_translation_text
from api.services.translation_practice_errors import TranslationPracticeErrorService
from api.services.translation_error_types import get_active_translation_error_types
from api.services.user_settings import UserSettingsService
from db.models import (
    LanguageLevel,
    TranslationErrorCategory,
    TranslationText,
    TranslationTextView,
    TranslationTopic,
    User,
)
from enums import AnswerLanguage, RedisKey
from services.translation_text import TranslationTextContent
from services.translation_topics import ensure_default_translation_topics


# Covers queue delays; completed views are excluded permanently by the DB query.
TEXT_CLAIM_TTL_SECONDS = 7 * 24 * 60 * 60
RECENT_TOPICS_COUNT = 3
REMEMBER_TOPIC_SCRIPT = """
redis.call('ZADD', KEYS[1], ARGV[1], ARGV[2])
redis.call('ZREMRANGEBYRANK', KEYS[1], 0, -101)
redis.call('EXPIRE', KEYS[1], ARGV[3])
return 1
""".strip()


class TranslationLevelNotFoundError(Exception):
    pass


class TranslationTopicUnavailableError(Exception):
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
        session_id: str,
    ) -> TranslationText:
        # Serialize requests for one user until the router commits the chosen text.
        await self.session.execute(
            sa.select(User.id).where(User.id == user_id).with_for_update(),
        )
        level = await get_translation_language_level(
            self.session,
            user_id=user_id,
            language_level_grade=language_level_grade,
        )
        topic = await self._select_topic(user_id)
        active_types = {error.code: error for error in await get_active_translation_error_types(self.session)}
        target_code = await TranslationPracticeErrorService(self.session, self.redis).choose_for_user(
            user_id=user_id, session_id=session_id, active_codes=set(active_types),
        )
        target_error = active_types.get(target_code)

        viewed = sa.select(TranslationTextView.text_id).where(
            TranslationTextView.user_id == user_id,
        )
        statement = (
            sa.select(TranslationText)
            .options(
                joinedload(TranslationText.language_level),
                joinedload(TranslationText.practice_error).selectinload(TranslationErrorCategory.hints),
            )
            .where(
                TranslationText.level_id == level.id,
                TranslationText.language == language,
                TranslationText.topic_id == topic.id,
                TranslationText.practice_error_code.is_(None),
                TranslationText.id.not_in(viewed),
            )
            .order_by(sa.func.random())
            .limit(1)
        )
        # Targeted requests generate a new exercise; general requests reuse only
        # texts without a target rule.
        while target_error is None and (text := await self.session.scalar(statement)) is not None:
            if await self._claim_and_remember(user_id, text):
                return text
            # Another request has already returned it while its view is still queued.
            statement = statement.where(TranslationText.id != text.id)

        content = await generate_translation_text(
            level=level.name, language=language, topic=topic.name, target_error_type=target_error,
        )
        # Validate the AI result again at the persistence boundary.
        content = TranslationTextContent.model_validate(content)
        text = TranslationText(
            text=content.text,
            hints=[hint.model_dump() for hint in content.hints],
            language_level=level,
            language=language,
            topic=topic,
            practice_error_code=target_error.code.value if target_error is not None else None,
        )
        # Load the relationship explicitly; response serialization must not trigger async lazy loading.
        if target_error is None:
            text.practice_error = None
        else:
            text.practice_error = await self.session.scalar(
                sa.select(TranslationErrorCategory)
                .options(selectinload(TranslationErrorCategory.hints))
                .where(TranslationErrorCategory.code == target_error.code),
            )
        self.session.add(text)
        await self.session.flush()
        await self._claim_and_remember(user_id, text)
        return text

    async def _select_topic(self, user_id: int) -> TranslationTopic:
        await ensure_default_translation_topics(self.session)
        recent_topics = await self._recent_topic_ids(user_id)
        topic = await self.session.scalar(
            sa.select(TranslationTopic)
            .where(
                TranslationTopic.is_active.is_(True),
                TranslationTopic.id.not_in(recent_topics),
            )
            .order_by(sa.func.random())
            .limit(1),
        )
        if topic is None:
            raise TranslationTopicUnavailableError
        return topic

    async def _recent_topic_ids(self, user_id: int) -> list[int]:
        last_shown = sa.func.max(TranslationTextView.created_at)
        history = await self.session.execute(
            sa.select(TranslationText.topic_id, last_shown)
            .join(TranslationTextView, TranslationTextView.text_id == TranslationText.id)
            .where(
                TranslationTextView.user_id == user_id,
                TranslationText.topic_id.is_not(None),
            )
            .group_by(TranslationText.topic_id)
            .order_by(last_shown.desc(), TranslationText.topic_id.desc())
            .limit(RECENT_TOPICS_COUNT),
        )
        events = [(shown_at.timestamp(), topic_id) for topic_id, shown_at in history.all()]
        pending = await self.redis.zrevrange(self._recent_topics_key(user_id), 0, 99, withscores=True)
        for member, timestamp in pending:
            # Redis contains compact text_id:topic_id members, without user content.
            if not isinstance(member, str):
                continue
            try:
                text_id, topic_id = (int(part) for part in member.split(':'))
            except ValueError:
                continue
            if text_id > 0 and topic_id > 0:
                events.append((timestamp, topic_id))
        result: list[int] = []
        for _, topic_id in sorted(events, reverse=True):
            if topic_id not in result:
                result.append(topic_id)
            if len(result) == RECENT_TOPICS_COUNT:
                break
        return result

    async def _claim_and_remember(self, user_id: int, text: TranslationText) -> bool:
        if not await self._claim(user_id, text.id):
            return False
        try:
            await self.redis.eval(
                REMEMBER_TOPIC_SCRIPT,
                1,
                self._recent_topics_key(user_id),
                time(),
                f'{text.id}:{text.topic_id}',
                TEXT_CLAIM_TTL_SECONDS,
            )
        except RedisError:
            await self.redis.delete(self._claim_key(user_id, text.id))
            raise
        return True

    async def _claim(self, user_id: int, text_id: int) -> bool:
        return bool(await self.redis.set(
            self._claim_key(user_id, text_id),
            '1',
            nx=True,
            ex=TEXT_CLAIM_TTL_SECONDS,
        ))

    async def release_text(self, user_id: int, text_id: int, topic_id: int | None = None) -> None:
        await self.redis.delete(self._claim_key(user_id, text_id))
        if topic_id is not None:
            await self.redis.zrem(self._recent_topics_key(user_id), f'{text_id}:{topic_id}')

    @staticmethod
    def _recent_topics_key(user_id: int) -> str:
        return f'{RedisKey.TRANSLATION_RECENT_TOPICS}:{user_id}'

    @staticmethod
    def _claim_key(user_id: int, text_id: int) -> str:
        return f'{RedisKey.TRANSLATION_TEXT_CLAIM}:{user_id}:{text_id}'
