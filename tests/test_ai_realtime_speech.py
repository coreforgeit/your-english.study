import asyncio
import base64
import json
import shutil
import unittest
from unittest.mock import AsyncMock, MagicMock, Mock, patch

import httpx
from aiohttp import ClientConnectionError, WSMsgType, web
from openai import AsyncOpenAI

from ai.errors import SpeechGenerationError
from ai.realtime_speech import _pcm_to_mp3, _read_speech, synthesize_realtime_speech
from ai.speech import TextToSpeechService
from enums import SpeechModel, SpeechVoice


def audio_events(*, transcript: str = 'Take care.', status: str = 'completed') -> list[dict]:
    return [
        {'type': 'session.created'},
        {'type': 'session.updated'},
        {'type': 'response.output_audio.delta', 'delta': base64.b64encode(b'\x01\x00').decode()},
        {'type': 'response.output_audio.delta', 'delta': base64.b64encode(b'\x02\x00').decode()},
        {'type': 'response.output_audio.done'},
        {'type': 'response.output_audio_transcript.done', 'transcript': transcript},
        {'type': 'response.done', 'response': {'status': status}},
    ]


def fake_socket(events: list[dict]) -> MagicMock:
    messages = [Mock(type=WSMsgType.TEXT, json=Mock(return_value=event)) for event in events]
    socket = MagicMock()
    socket.__aiter__.return_value = messages
    socket.send_json = AsyncMock()
    return socket


class RealtimeSpeechTest(unittest.IsolatedAsyncioTestCase):
    async def test_collects_audio_and_requests_exactly_one_response(self) -> None:
        events = audio_events()
        events.insert(2, {'type': 'session.updated'})
        socket = fake_socket(events)
        self.assertEqual(await _read_speech(socket, 'take care'), b'\x01\x00\x02\x00')
        socket.send_json.assert_awaited_once_with({
            'type': 'response.create',
            'response': {
                'conversation': 'none',
                'input': [{
                    'type': 'message', 'role': 'user',
                    'content': [{'type': 'input_text', 'text': 'take care'}],
                }],
            },
        })

    async def test_rejects_additions_repetitions_translations_and_missing_transcripts(self) -> None:
        for transcript in ('Hello! Take care.', 'take care take care', 'береги себя', ''):
            with self.subTest(transcript=transcript), self.assertRaisesRegex(
                SpeechGenerationError, 'transcript differs',
            ):
                await _read_speech(fake_socket(audio_events(transcript=transcript)), 'take care')

    async def test_allows_case_and_punctuation_variations(self) -> None:
        self.assertEqual(
            await _read_speech(fake_socket(audio_events(transcript='Don’t worry!')), "don't worry"),
            b'\x01\x00\x02\x00',
        )

    async def test_rejects_incomplete_responses_even_after_audio_done(self) -> None:
        for status in ('failed', 'cancelled', 'incomplete'):
            with self.subTest(status=status), self.assertRaisesRegex(
                SpeechGenerationError, 'did not complete',
            ):
                await _read_speech(fake_socket(audio_events(status=status)), 'take care')

    async def test_rejects_early_close_empty_audio_invalid_chunks_and_error_events(self) -> None:
        cases = (
            [],
            [{'type': 'session.updated'}, {'type': 'response.output_audio.done'}],
            [event for event in audio_events() if event['type'] != 'response.output_audio.delta'],
            [{'type': 'session.updated'}, {'type': 'response.output_audio.delta', 'delta': None}],
            [{'type': 'session.updated'}, {'type': 'response.output_audio.delta', 'delta': '%%%'}],
            [{'type': 'error', 'error': {'code': 'invalid_request_error', 'message': 'private input'}}],
        )
        for index, events in enumerate(cases):
            with self.subTest(index=index), self.assertRaises((SpeechGenerationError, ValueError)):
                await _read_speech(fake_socket(events), 'take care')

    async def test_rejects_invalid_event_shapes(self) -> None:
        for event in ([], None, 'invalid event'):
            with self.subTest(event=event), self.assertRaises(SpeechGenerationError):
                await _read_speech(fake_socket([event]), 'take care')

    async def test_audio_size_is_bounded(self) -> None:
        with patch('ai.realtime_speech.MAX_PCM_BYTES', 2), self.assertRaisesRegex(
            SpeechGenerationError, 'size limit',
        ):
            await _read_speech(fake_socket(audio_events()), 'take care')

    async def test_connection_failure_is_wrapped_without_logging_credentials(self) -> None:
        client = Mock(base_url=httpx.URL('https://api.openai.com/v1/'), auth_headers={'Authorization': 'Bearer private'})
        with (
            patch('ai.realtime_speech.ClientSession', side_effect=ClientConnectionError('private')),
            self.assertLogs('ai.realtime_speech', level='ERROR') as logs,
            self.assertRaises(SpeechGenerationError),
        ):
            await synthesize_realtime_speech(
                client=client, text='private', model=SpeechModel.GPT_REALTIME_2_1_MINI,
                voice=SpeechVoice.MARIN, prompt=None,
            )
        self.assertNotIn('private', ' '.join(logs.output))

    async def test_ffmpeg_failure_is_not_returned_as_an_audio_file(self) -> None:
        process = Mock(returncode=1, communicate=AsyncMock(return_value=(b'', b'encoding error')))
        with (
            patch('ai.realtime_speech.asyncio.create_subprocess_exec', new_callable=AsyncMock,
                  return_value=process),
            self.assertRaises(SpeechGenerationError),
        ):
            await _pcm_to_mp3(b'\x00\x00')

    async def test_cancellation_terminates_ffmpeg(self) -> None:
        process = Mock(returncode=None)
        process.communicate = AsyncMock(side_effect=[asyncio.CancelledError(), (b'', b'')])
        process.kill.side_effect = lambda: setattr(process, 'returncode', -9)
        with (
            patch('ai.realtime_speech.asyncio.create_subprocess_exec', new_callable=AsyncMock,
                  return_value=process),
            self.assertRaises(asyncio.CancelledError),
        ):
            await _pcm_to_mp3(b'\x00\x00')
        process.kill.assert_called_once_with()
        self.assertEqual(process.communicate.await_count, 2)


@unittest.skipUnless(shutil.which('ffmpeg') and shutil.which('ffprobe'), 'Не установлены FFmpeg/FFprobe')
class RealtimeSpeechFileTest(unittest.IsolatedAsyncioTestCase):
    async def test_local_realtime_server_produces_a_valid_english_mp3(self) -> None:
        commands: list[dict] = []
        pcm = b'\x00\x00' * 2400
        teacher_prompt = 'Speak only in English, like a calm English teacher.'

        async def handle(request):
            self.assertEqual(request.query['model'], 'gpt-realtime-2.1-mini')
            socket = web.WebSocketResponse()
            await socket.prepare(request)
            await socket.send_json({'type': 'session.created'})
            commands.append(await socket.receive_json())
            await socket.send_json({'type': 'session.updated'})
            commands.append(await socket.receive_json())
            await socket.send_json({
                'type': 'response.output_audio.delta', 'delta': base64.b64encode(pcm).decode(),
            })
            await socket.send_json({'type': 'response.output_audio.done'})
            await socket.send_json({
                'type': 'response.output_audio_transcript.done', 'transcript': 'Take care.',
            })
            await socket.send_json({'type': 'response.done', 'response': {'status': 'completed'}})
            await socket.close()
            return socket

        app = web.Application()
        app.router.add_get('/v1/realtime', handle)
        runner = web.AppRunner(app)
        await runner.setup()
        self.addAsyncCleanup(runner.cleanup)
        await web.TCPSite(runner, '127.0.0.1', 0).start()
        port = runner.addresses[0][1]
        client = AsyncOpenAI(api_key='test-key', base_url=f'http://127.0.0.1:{port}/v1/')
        self.addAsyncCleanup(client.close)

        audio = await asyncio.wait_for(TextToSpeechService(client).synthesize(
            'take care', model=SpeechModel.GPT_REALTIME_2_1_MINI,
            voice=SpeechVoice.MARIN, prompt=teacher_prompt,
        ), timeout=10)

        self.assertEqual(len(commands), 2)
        configuration = commands[0]['session']
        self.assertEqual(configuration['audio']['output']['voice'], 'marin')
        self.assertEqual(configuration['audio']['output']['format'], {'type': 'audio/pcm', 'rate': 24000})
        self.assertIn(teacher_prompt, configuration['instructions'])
        self.assertIn('verbatim', configuration['instructions'])
        self.assertEqual(commands[1]['response']['input'][0]['content'][0]['text'], 'take care')

        probe = await asyncio.create_subprocess_exec(
            'ffprobe', '-v', 'error', '-show_entries', 'stream=codec_name,sample_rate,channels',
            '-of', 'json', '-i', 'pipe:0', stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
        )
        stdout, _ = await probe.communicate(audio)
        self.assertEqual(probe.returncode, 0)
        stream = json.loads(stdout)['streams'][0]
        self.assertEqual(stream['codec_name'], 'mp3')
        self.assertEqual(stream['sample_rate'], '24000')
        self.assertEqual(stream['channels'], 1)
