from dataclasses import dataclass

from fastapi import File, Form, HTTPException, UploadFile, status

from api.parsers.audio import read_audio_file
from api.schemas.translation import TranslationAnswerRequest
from api.services.vocabulary_answer import AudioAnswerFile
from enums import AnswerLanguage


@dataclass(frozen=True, slots=True)
class ParsedTranslationAnswerRequest:
    payload: TranslationAnswerRequest
    audio_file: AudioAnswerFile


async def parse_translation_answer_request(
    text_id: int = Form(gt=0),
    source_text: str = Form(min_length=1, max_length=6000),
    language: AnswerLanguage = Form(),
    audio_file: UploadFile = File(),
) -> ParsedTranslationAnswerRequest:
    if not source_text.strip():
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail='Source text is empty',
        )
    return ParsedTranslationAnswerRequest(
        payload=TranslationAnswerRequest(text_id=text_id, source_text=source_text, language=language),
        audio_file=await read_audio_file(audio_file),
    )
