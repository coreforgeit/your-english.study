import { ApiError, authorizedFetch, BACKEND_URL } from '@/shared/api/client';
import { getHttpErrorMessage } from '@/shared/api/errors';

export async function requestConversationTurn(signal: AbortSignal, audio?: Blob): Promise<Blob> {
  let body: FormData | undefined;
  if (audio) {
    body = new FormData();
    const extension = audio.type.includes('mp4') ? 'm4a' : 'webm';
    body.append('audio_file', audio, `conversation.${extension}`);
  }

  const response = await authorizedFetch(`${BACKEND_URL}/api/telegram-app/conversation`, {
    method: 'POST', headers: { Accept: 'audio/mpeg' }, body, signal,
  });
  if (!response.ok) {
    const data: unknown = await response.json().catch(() => null);
    throw new ApiError('http', getHttpErrorMessage(data, response.status), { status: response.status });
  }

  const reply = await response.blob();
  if (reply.type !== 'audio/mpeg' || reply.size === 0) {
    throw new ApiError('invalid-response', 'Сервер не вернул голосовую реплику.');
  }
  return reply;
}
