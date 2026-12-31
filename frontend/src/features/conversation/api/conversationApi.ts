import { z } from 'zod';

import { ApiError, apiRequest } from '@/shared/api/client';

const conversationTurnSchema = z.object({
  audio_base64: z.string().min(1),
  text: z.string().trim().min(1),
  answer_starters: z.array(z.string().trim().min(1)).max(3),
});

export async function requestConversationTurn(signal: AbortSignal, audio?: Blob) {
  let body: FormData | undefined;
  if (audio) {
    body = new FormData();
    const extension = audio.type.includes('mp4') ? 'm4a' : 'webm';
    body.append('audio_file', audio, `conversation.${extension}`);
  }

  const reply = await apiRequest('/api/telegram-app/conversation', conversationTurnSchema, {
    method: 'POST', body, signal,
  });

  try {
    const bytes = Uint8Array.from(atob(reply.audio_base64), (character) => character.charCodeAt(0));
    if (bytes.length > 0) return { audio: bytes.buffer, text: reply.text, answerStarters: reply.answer_starters };
  } catch (cause) {
    throw new ApiError('invalid-response', 'Сервер вернул некорректную аудиозапись.', { cause });
  }
  throw new ApiError('invalid-response', 'Сервер не вернул голосовую реплику.');
}
