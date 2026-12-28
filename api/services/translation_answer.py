from sqlalchemy.ext.asyncio import AsyncSession

from ai.client import get_openai_client
from ai.prompts import TRANSLATION_TRANSCRIPTION_PROMPTS
from ai.transcriptions import AudioTranscriptionService
from ai.translation_answers import check_translation_answer
from api.schemas.translation import TranslationAnswerData, TranslationAnswerRequest, TranslationTranscriptRequest
from api.services.translation import get_translation_language_level
from api.services.translation_error_types import get_active_translation_error_types
from api.services.vocabulary_answer import AudioAnswerFile
from db.models import TranslationText
from enums import AnswerLanguage


class TranslationTextNotFoundError(Exception):
    pass


class TranslationTextMismatchError(Exception):
    pass


class TranslationTranscriptInvalidError(Exception):
    pass


class TranslationAnswerService:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def process(
        self,
        *,
        payload: TranslationAnswerRequest,
        audio_file: AudioAnswerFile,
        user_id: int,
        language_level_grade: int | None,
    ) -> TranslationAnswerData:
        text, level = await self._get_exercise(payload, user_id, language_level_grade)
        target_language = AnswerLanguage.EN if text.language == AnswerLanguage.RU else AnswerLanguage.RU
        transcription = await AudioTranscriptionService(
            client=get_openai_client().with_options(timeout=60.0),
        ).transcribe_audio(
            audio_file.content,
            filename=audio_file.filename,
            content_type=audio_file.content_type,
            language=target_language.value,
            trim_silence=False,
            prompt=TRANSLATION_TRANSCRIPTION_PROMPTS[target_language.value],
        )
        return await self._check(text, level, transcription.text)

    async def process_transcript(
        self, *, payload: TranslationTranscriptRequest, user_id: int, language_level_grade: int | None,
    ) -> TranslationAnswerData:
        text, level = await self._get_exercise(payload, user_id, language_level_grade)
        return await self._check(text, level, payload.transcription)

    async def _get_exercise(
        self, payload: TranslationAnswerRequest, user_id: int, language_level_grade: int | None,
    ) -> tuple[TranslationText, str]:
        text = await self.session.get(TranslationText, payload.text_id)
        if text is None:
            raise TranslationTextNotFoundError
        if (
            text.language != payload.language
            or ' '.join(text.text.split()) != ' '.join(payload.source_text.split())
        ):
            raise TranslationTextMismatchError
        level = await get_translation_language_level(
            self.session, user_id=user_id, language_level_grade=language_level_grade,
        )
        return text, level.name

    async def _check(self, text: TranslationText, level: str, transcription: str) -> TranslationAnswerData:
        answer = transcription.strip()
        if not answer or len(answer) > 10000:
            raise TranslationTranscriptInvalidError
        result = await check_translation_answer(
            source_text=text.text,
            translation=answer,
            source_language=text.language,
            level=level,
            error_types=await get_active_translation_error_types(self.session),
        )
        return TranslationAnswerData(
            transcription=answer,
            corrected_text=result.corrected_text,
            errors=result.errors,
        )
