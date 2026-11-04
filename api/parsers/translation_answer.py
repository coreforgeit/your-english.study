from dataclasses import dataclass

from fastapi import File, Form, HTTPException, UploadFile, status

from api.schemas.translation import TranslationAnswerRequest
from api.services.vocabulary_answer import AudioAnswerFile
from enums import AnswerLanguage


MAX_TRANSLATION_AUDIO_BYTES = 25 * 1024 * 1024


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
    content_type = audio_file.content_type or 'application/octet-stream'
    if not (
        content_type.startswith('audio/')
        or content_type in ('video/webm', 'video/mp4', 'application/octet-stream')
    ):
        raise HTTPException(
            status_code=status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
            detail='Audio file is required',
        )
    try:
        content = await audio_file.read(MAX_TRANSLATION_AUDIO_BYTES + 1)
    finally:
        await audio_file.close()
    if len(content) > MAX_TRANSLATION_AUDIO_BYTES:
        raise HTTPException(
            status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
            detail='Audio file exceeds 25 MiB',
        )
    if not content:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail='Audio file is empty',
        )
    return ParsedTranslationAnswerRequest(
        payload=TranslationAnswerRequest(text_id=text_id, source_text=source_text, language=language),
        audio_file=AudioAnswerFile(
            content=content,
            filename=audio_file.filename or 'answer.webm',
            content_type=content_type,
        ),
    )
