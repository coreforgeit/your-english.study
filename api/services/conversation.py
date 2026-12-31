from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Annotated, NotRequired
from uuid import UUID

import sqlalchemy as sa
from pydantic import Field, TypeAdapter
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession
from typing_extensions import TypedDict

from ai.client import get_openai_client
from ai.conversation import AnswerStarter, ConversationMessage, generate_conversation_reply
from ai.errors import SpeechGenerationError
from ai.speech import TextToSpeechService
from ai.transcriptions import AudioTranscriptionService
from api.dependencies import CurrentTelegramUser
from api.schemas.conversation import ConversationVisitUpdate
from api.services.conversation_metrics import ConversationMetrics
from api.services.session import SESSION_TTL_SECONDS
from api.services.translation import get_translation_language_level
from api.services.vocabulary_answer import AudioAnswerFile
from db.models import TranslationTopic
from enums import AnswerLanguage, RedisKey, SpeechModel, SpeechVoice
from services.translation_topics import ensure_default_translation_topics


_SAVE_CONVERSATION = """
if (redis.call('GET', KEYS[1]) or '') ~= ARGV[1] then
    return 0
end
if ARGV[3] == '0' then
    redis.call('SET', KEYS[1], ARGV[2], 'KEEPTTL')
else
    redis.call('SET', KEYS[1], ARGV[2], 'EX', ARGV[3])
end
return 1
""".strip()
_SAVE_ATTEMPTS = 5


class ConversationState(TypedDict):
    topic: Annotated[str, Field(min_length=1)]
    messages: Annotated[list[ConversationMessage], Field(min_length=1)]
    answer_starters: NotRequired[Annotated[list[AnswerStarter], Field(max_length=3)]]
    metrics: NotRequired[ConversationMetrics]


_conversation_state = TypeAdapter(ConversationState)


@dataclass(frozen=True, slots=True)
class ConversationTurn:
    audio: bytes
    text: str
    answer_starters: list[str]


@dataclass(frozen=True, slots=True)
class ConversationTurnMetrics:
    visit_id: UUID | None = None
    active_speech_ms: int | None = None
    response_delay_ms: int | None = None


class ConversationUnavailableError(Exception):
    pass


class ConversationChangedError(Exception):
    pass


class ConversationTranscriptError(Exception):
    pass


def _conversation_key(user: CurrentTelegramUser) -> str:
    return f'{RedisKey.CONVERSATION}:{user.id}:{user.session_id}'


async def _save_state(redis: Redis, key: str, previous: str | None, state: ConversationState, ttl: int) -> bool:
    return bool(await redis.eval(
        _SAVE_CONVERSATION, 1, key, previous or '', _conversation_state.dump_json(state), ttl,
    ))


async def update_conversation_visit(redis: Redis, user: CurrentTelegramUser, update: ConversationVisitUpdate) -> None:
    key = _conversation_key(user)
    now = datetime.now(UTC)
    for _ in range(_SAVE_ATTEMPTS):
        saved = await redis.get(key)
        if saved is None:
            break
        state = _conversation_state.validate_json(saved)
        metrics = state.get('metrics')
        if metrics is None or update.visit_id not in metrics.visits:
            break
        if not metrics.update_visit(update, now) or await _save_state(redis, key, saved, state, ttl=0):
            return
    raise ConversationChangedError


class ConversationService:
    def __init__(self, session: AsyncSession, redis: Redis) -> None:
        self.session = session
        self.redis = redis

    async def turn(
        self, user: CurrentTelegramUser, audio: AudioAnswerFile | None,
        timings: ConversationTurnMetrics = ConversationTurnMetrics(),
    ) -> ConversationTurn:
        key = _conversation_key(user)
        received_at = datetime.now(UTC)
        saved = await self.redis.get(key)
        if saved is None and audio is not None:
            raise ConversationChangedError

        previous = _conversation_state.validate_json(saved) if saved is not None else None
        visit_id = timings.visit_id
        if previous is not None:
            topic, messages = previous['topic'], previous['messages']
            if audio is None:
                text = messages[-1]['content']
                reply_audio = await self._speak(text)
                if visit_id is not None:
                    await self._commit(
                        key, saved, previous, previous.copy(), received_at,
                        lambda metrics: metrics.register_visit(visit_id, received_at), ttl=0,
                    )
                return ConversationTurn(reply_audio, text, previous.get('answer_starters', []))
            metrics = previous.get('metrics')
            if visit_id is not None and (metrics is None or visit_id not in metrics.visits):
                raise ConversationChangedError
        else:
            topic, messages = await self._choose_topic(), []

        level = await get_translation_language_level(
            self.session, user_id=user.id, language_level_grade=user.language_level,
        )
        await self.session.commit()

        transcript = await self._transcribe(audio) if audio is not None else None
        if transcript is not None:
            messages = [*messages, {'role': 'user', 'content': transcript}]

        # TODO: Проверить размер контекста и задержку на длинных диалогах перед частичной отправкой аудио.
        reply = await generate_conversation_reply(topic=topic, level=level.name, messages=messages)
        reply_audio = await self._speak(reply.text)
        updated: ConversationState = {
            'topic': topic,
            'messages': [*messages, {'role': 'assistant', 'content': reply.text}],
            'answer_starters': reply.answer_starters,
        }

        def update_metrics(metrics: ConversationMetrics) -> None:
            metrics.assistant_level = level.name
            if visit_id is not None:
                if audio is None:
                    metrics.register_visit(visit_id, received_at)
                metrics.touch_visit(visit_id, received_at)
            if transcript is not None:
                metrics.record_speech(transcript, timings.active_speech_ms, timings.response_delay_ms)

        await self._commit(key, saved, previous, updated, received_at, update_metrics, ttl=SESSION_TTL_SECONDS)
        return ConversationTurn(reply_audio, reply.text, reply.answer_starters)

    async def _commit(
        self, key: str, saved: str | None, previous: ConversationState | None, updated: ConversationState,
        now: datetime, update_metrics: Callable[[ConversationMetrics], None], *, ttl: int,
    ) -> None:
        snapshot = previous
        for _ in range(_SAVE_ATTEMPTS):
            metrics = snapshot.get('metrics') if snapshot is not None else None
            metrics = (metrics.model_copy(deep=True) if metrics is not None
                       else ConversationMetrics(started_at=now, original_topic=updated['topic']))
            metrics.count_messages(updated['messages'])
            update_metrics(metrics)
            updated['metrics'] = metrics
            if await _save_state(self.redis, key, saved, updated, ttl):
                return
            saved = await self.redis.get(key)
            if saved is None or previous is None:
                break
            snapshot = _conversation_state.validate_json(saved)
            # Метрики могут прибыть во время генерации. Новый ход другой вкладки требует повтора запроса.
            if snapshot['messages'] != previous['messages']:
                break
        raise ConversationChangedError

    async def _choose_topic(self) -> str:
        await ensure_default_translation_topics(self.session)
        topic = await self.session.scalar(
            sa.select(TranslationTopic.name)
            .where(TranslationTopic.is_active.is_(True))
            .order_by(sa.func.random())
            .limit(1),
        )
        if not topic:
            raise ConversationUnavailableError
        return topic

    @staticmethod
    async def _transcribe(audio: AudioAnswerFile) -> str:
        client = get_openai_client().with_options(timeout=25.0, max_retries=0)
        transcription = await AudioTranscriptionService(client=client).transcribe_audio(
            audio.content,
            filename=audio.filename,
            content_type=audio.content_type,
            language=AnswerLanguage.EN.value,
            trim_silence=False,
            prompt='Transcribe the spoken English verbatim. Preserve the learner’s words and grammar.',
        )
        text = transcription.text.strip()
        if not text:
            raise ConversationTranscriptError
        return text

    @staticmethod
    async def _speak(text: str) -> bytes:
        client = get_openai_client().with_options(timeout=25.0, max_retries=0)
        audio = await TextToSpeechService(client=client).synthesize(
            text, model=SpeechModel.GPT_4O_MINI_TTS, voice=SpeechVoice.CORAL,
        )
        if not audio:
            raise SpeechGenerationError('ИИ вернул пустую озвучку')
        return audio
