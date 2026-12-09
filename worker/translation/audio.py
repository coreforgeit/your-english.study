import asyncio

import boto3
from botocore.client import BaseClient
from botocore.config import Config
from botocore.exceptions import ClientError

from ai.speech import TextToSpeechService
from core.config import settings
from db.models import WordEn
from enums import SpeechModel, SpeechVoice


ENGLISH_TEACHER_SPEECH_PROMPT = (
    'Speak only in English, like a calm, patient English teacher demonstrating '
    'pronunciation to learners of English as a foreign language. '
    'Use clear, natural English pronunciation, accurate word stress and gentle intonation. '
    'Speak slightly slower than normal conversation, with natural pauses between words, '
    'without exaggerated syllable-by-syllable speech or a theatrical delivery.'
)


def _audio_client() -> BaseClient:
    access_key = settings.s3_access_key_id.get_secret_value()
    secret_key = settings.s3_secret_access_key.get_secret_value()
    if not all((settings.s3_endpoint_url, settings.s3_bucket, access_key, secret_key)):
        raise RuntimeError('S3 audio storage is not configured')
    return boto3.client(
        's3',
        endpoint_url=settings.s3_endpoint_url,
        region_name=settings.s3_region,
        aws_access_key_id=access_key,
        aws_secret_access_key=secret_key,
        config=Config(
            signature_version='s3v4',
            connect_timeout=10,
            read_timeout=30,
            retries={'mode': 'standard', 'max_attempts': 3},
        ),
    )


def _audio_exists(key: str) -> bool:
    with _audio_client() as client:
        try:
            client.head_object(Bucket=settings.s3_bucket, Key=key)
        except ClientError as exc:
            if exc.response['Error']['Code'] in ('404', 'NoSuchKey', 'NotFound'):
                return False
            raise
    return True


def _upload_audio(key: str, content: bytes) -> None:
    with _audio_client() as client:
        client.put_object(
            Bucket=settings.s3_bucket,
            Key=key,
            Body=content,
            ContentType='audio/mpeg',
        )


async def ensure_hint_audio(word: WordEn) -> None:
    # A stable key recovers an upload completed before a DB rollback or shutdown.
    key = f'words/en/{word.id}.mp3'
    if word.audio_url == key:
        return
    if not await asyncio.to_thread(_audio_exists, key):
        content = await TextToSpeechService().synthesize(
            word.word,
            model=SpeechModel.GPT_REALTIME_2_1_MINI,
            voice=SpeechVoice.MARIN,
            prompt=ENGLISH_TEACHER_SPEECH_PROMPT,
        )
        if not content:
            raise ValueError('Speech generation returned an empty MP3')
        await asyncio.to_thread(_upload_audio, key, content)
    word.audio_url = key
    word.audio_file_name = f'{word.id}.mp3'
