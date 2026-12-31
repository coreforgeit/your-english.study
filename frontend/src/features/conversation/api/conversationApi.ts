import { z } from 'zod';

import { ApiError, apiRequest } from '@/shared/api/client';
import type { ConversationVisitUpdate } from '@/shared/conversation';

const conversationTurnSchema = z.object({
  audio_base64: z.string().min(1),
  text: z.string().trim().min(1),
  answer_starters: z.array(z.string().trim().min(1)).max(3),
});

export type ConversationRecording = { audio: Blob; activeSpeechMs: number; responseDelayMs: number | null };

export async function requestConversationTurn(
  signal: AbortSignal, visitId: string, recording?: ConversationRecording,
) {
  const body = new FormData();
  body.append('visit_id', visitId);
  if (recording) {
    const extension = recording.audio.type.includes('mp4') ? 'm4a' : 'webm';
    body.append('audio_file', recording.audio, `conversation.${extension}`);
    body.append('active_speech_ms', String(recording.activeSpeechMs));
    if (recording.responseDelayMs !== null) body.append('response_delay_ms', String(recording.responseDelayMs));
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

export function reportConversationVisit(update: ConversationVisitUpdate, keepalive: boolean) {
  return apiRequest('/api/telegram-app/conversation/metrics', z.undefined(), {
    method: 'POST', json: update, keepalive,
  });
}
