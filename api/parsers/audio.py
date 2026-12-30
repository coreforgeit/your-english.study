from fastapi import HTTPException, UploadFile, status

from api.services.vocabulary_answer import AudioAnswerFile


MAX_AUDIO_BYTES = 25 * 1024 * 1024


async def read_audio_file(audio_file: UploadFile) -> AudioAnswerFile:
    content_type = audio_file.content_type or 'application/octet-stream'
    try:
        if not (
            content_type.startswith('audio/')
            or content_type in ('video/webm', 'video/mp4', 'application/octet-stream')
        ):
            raise HTTPException(
                status_code=status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
                detail='Audio file is required',
            )
        content = await audio_file.read(MAX_AUDIO_BYTES + 1)
    finally:
        await audio_file.close()

    if len(content) > MAX_AUDIO_BYTES:
        raise HTTPException(status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE, detail='Audio file exceeds 25 MiB')
    if not content:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail='Audio file is empty')
    return AudioAnswerFile(
        content=content,
        filename=audio_file.filename or 'answer.webm',
        content_type=content_type,
    )
