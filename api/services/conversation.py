from dataclasses import dataclass
from typing import Annotated, NotRequired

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
redis.call('SET', KEYS[1], ARGV[2], 'EX', ARGV[3])
return 1
""".strip()


class ConversationState(TypedDict):
    topic: Annotated[str, Field(min_length=1)]
    messages: Annotated[list[ConversationMessage], Field(min_length=1)]
    answer_starters: NotRequired[Annotated[list[AnswerStarter], Field(max_length=3)]]


_conversation_state = TypeAdapter(ConversationState)


@dataclass(frozen=True, slots=True)
class ConversationTurn:
    audio: bytes
    text: str
    answer_starters: list[str]


class ConversationUnavailableError(Exception):
    pass


class ConversationChangedError(Exception):
    pass


class ConversationTranscriptError(Exception):
    pass


class ConversationService:
    def __init__(self, session: AsyncSession, redis: Redis) -> None:
        self.session = session
        self.redis = redis

    async def turn(self, user: CurrentTelegramUser, audio: AudioAnswerFile | None) -> ConversationTurn:
        key = f'{RedisKey.CONVERSATION}:{user.id}:{user.session_id}'
        saved = await self.redis.get(key)
        if saved is None and audio is not None:
            raise ConversationChangedError

        if saved is not None:
            state = _conversation_state.validate_json(saved)
            topic, messages = state['topic'], state['messages']
            if audio is None:
                text = messages[-1]['content']
                return ConversationTurn(await self._speak(text), text, state.get('answer_starters', []))
        else:
            topic, messages = await self._choose_topic(), []

        level = await get_translation_language_level(
            self.session, user_id=user.id, language_level_grade=user.language_level,
        )
        await self.session.commit()

        if audio is not None:
            messages.append({'role': 'user', 'content': await self._transcribe(audio)})

        # TODO: Проверить размер контекста и задержку на длинных диалогах перед частичной отправкой аудио.
        reply = await generate_conversation_reply(topic=topic, level=level.name, messages=messages)
        reply_audio = await self._speak(reply.text)
        updated = _conversation_state.dump_json({
            'topic': topic,
            'messages': [*messages, {'role': 'assistant', 'content': reply.text}],
            'answer_starters': reply.answer_starters,
        })
        # Две вкладки не должны перезаписать ход друг друга.
        if not await self.redis.eval(_SAVE_CONVERSATION, 1, key, saved or '', updated, SESSION_TTL_SECONDS):
            raise ConversationChangedError
        return ConversationTurn(reply_audio, reply.text, reply.answer_starters)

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
