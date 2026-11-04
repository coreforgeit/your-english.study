import hashlib
import logging

import sqlalchemy as sa
from pydantic import ValidationError
from redis.asyncio import Redis
from redis.exceptions import RedisError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from ai.word_translation import translate_dictionary_word
from api.schemas.translation import WordTranslationRequest
from api.services.session import SESSION_TTL_SECONDS
from db.models import WordEn, WordRu
from enums import AnswerLanguage, RedisKey, WordSource, WordStatus
from services.word_translation import CachedWordTranslation, normalize_translation_word


logger = logging.getLogger(__name__)


class WordTranslationUnavailableError(Exception):
    pass


class WordTranslationService:
    def __init__(self, session: AsyncSession, redis: Redis) -> None:
        self.session = session
        self.redis = redis

    async def translate(
        self,
        payload: WordTranslationRequest,
        *,
        session_id: str,
    ) -> CachedWordTranslation:
        key = self._cache_key(payload, session_id)
        try:
            cached = await self.redis.getex(key, ex=SESSION_TTL_SECONDS)
            if cached is not None:
                try:
                    return CachedWordTranslation.model_validate_json(cached)
                except ValidationError:
                    await self.redis.delete(key)
        except RedisError:
            logger.warning(f'Кеш перевода слова недоступен, используется БД')

        word = normalize_translation_word(payload.word)
        words = await self._find_words(word, payload.language)
        if words:
            return self._collect_translations(words, payload.language)

        result = await translate_dictionary_word(word=word, language=payload.language)
        if not result.is_appropriate or not result.entries:
            raise WordTranslationUnavailableError

        # All creators in this path acquire English-word locks in the same order.
        # This also matches the locks used by the trainer's hint creation task.
        for entry in sorted(result.entries, key=lambda item: (item.word, item.part_of_speech)):
            await self.session.execute(sa.select(sa.func.pg_advisory_xact_lock(
                sa.func.hashtextextended(entry.word, 0),
            )))
            existing = await self._find_words(entry.word, AnswerLanguage.EN)
            matching = [
                item for item in existing
                if item.part_of_speech is None
                or normalize_translation_word(item.part_of_speech) == entry.part_of_speech
            ]
            translated = next((item for item in matching if item.status in (
                WordStatus.ALLOWED, WordStatus.CHECKING,
            )), None)
            if translated is None:
                if matching:
                    continue
                translated = WordEn(
                    word=entry.word,
                    part_of_speech=entry.part_of_speech,
                    source=WordSource.GPT,
                    status=WordStatus.ALLOWED,
                    is_reviewed=False,
                    translations=[],
                )
                self.session.add(translated)
            translations = list(entry.translations)
            if payload.language == AnswerLanguage.RU:
                translations.append(word)
            existing_translations = {item.word.casefold() for item in translated.translations}
            for translation in translations:
                if translation.casefold() not in existing_translations:
                    translated.translations.append(WordRu(word=translation))
                    existing_translations.add(translation.casefold())
            await self.session.flush()

        # Read back all persisted variants, including those created concurrently.
        return self._collect_translations(
            await self._find_words(word, payload.language), payload.language,
        )

    async def cache_translation(
        self,
        payload: WordTranslationRequest,
        session_id: str,
        result: CachedWordTranslation,
    ) -> None:
        # Call only after the dictionary transaction has committed.
        try:
            await self.redis.set(
                self._cache_key(payload, session_id), result.model_dump_json(), ex=SESSION_TTL_SECONDS,
            )
        except RedisError:
            logger.warning(f'Не удалось закешировать перевод слова')

    async def _find_words(self, word: str, language: AnswerLanguage) -> list[WordEn]:
        statement = sa.select(WordEn).options(selectinload(WordEn.translations)).order_by(WordEn.id)
        if language == AnswerLanguage.EN:
            statement = statement.where(sa.func.lower(WordEn.word) == word)
        else:
            statement = statement.join(WordEn.translations).where(sa.func.lower(WordRu.word) == word)
        result = await self.session.scalars(statement)
        return list(result.unique().all())

    @staticmethod
    def _collect_translations(words: list[WordEn], language: AnswerLanguage) -> CachedWordTranslation:
        translations: list[str] = []
        seen: set[str] = set()
        word_ids: list[int] = []
        for word in words:
            if word.status not in (WordStatus.ALLOWED, WordStatus.CHECKING):
                continue
            variants = word.translation_words if language == AnswerLanguage.EN else [word.word]
            variants = [variant.strip() for variant in variants if variant.strip()]
            if variants:
                word_ids.append(word.id)
            for variant in variants:
                if variant.casefold() not in seen:
                    translations.append(variant)
                    seen.add(variant.casefold())
        if not translations:
            raise WordTranslationUnavailableError
        return CachedWordTranslation(translations=translations, word_ids=word_ids)

    @staticmethod
    def _cache_key(payload: WordTranslationRequest, session_id: str) -> str:
        digest = hashlib.sha256(normalize_translation_word(payload.word).encode()).hexdigest()
        return f'{RedisKey.WORD_TRANSLATION}:{session_id}:{payload.language}:{digest}'
