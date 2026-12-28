import { z } from 'zod';

import { apiRequest } from '@/shared/api/client';
import { TRANSLATION_ERROR_TYPES, TRANSLATION_LANGUAGES, type TranslationLanguage } from '@/shared/translation';

export const translationTextSchema = z.object({
  id: z.number().int().positive(),
  text: z.string().min(1).max(6000),
  level: z.string().min(1),
  language: z.enum(TRANSLATION_LANGUAGES),
  hints: z.array(z.object({
    word: z.string().min(1),
    pronunciation: z.string().min(1),
    translation: z.string().min(1),
  })),
  practice_error: z.object({
    code: z.enum(TRANSLATION_ERROR_TYPES),
    name: z.string().min(1),
    description: z.string().min(1),
    hints: z.array(z.object({
      id: z.number().int().positive(),
      hint: z.string().min(1),
      order: z.number().int(),
    })),
  }).nullable().default(null),
});

export const translationAnswerSchema = z.object({
  transcription: z.string().min(1),
  corrected_text: z.string().min(1),
  errors: z.array(z.object({
    original: z.string(),
    corrected: z.string(),
    comment: z.string().min(1),
    error_type: z.enum(TRANSLATION_ERROR_TYPES),
  })),
});

export type TranslationText = z.infer<typeof translationTextSchema>;
export type TranslationAnswer = z.infer<typeof translationAnswerSchema>;

export async function fetchTranslationText(language: TranslationLanguage, signal?: AbortSignal) {
  const response = await apiRequest('/api/telegram-app/translation/text', z.object({ data: translationTextSchema }), {
    method: 'POST', json: { language }, signal,
  });
  return response.data;
}

export async function checkTranslationAnswer(text: TranslationText, audio: Blob, signal?: AbortSignal) {
  const body = new FormData();
  body.append('text_id', String(text.id));
  body.append('source_text', text.text);
  // language — язык оригинала, язык голосового ответа бэкенд определяет сам.
  body.append('language', text.language);
  body.append('audio_file', audio, audio.type.includes('mp4') ? 'translation.m4a' : 'translation.webm');
  const response = await apiRequest('/api/telegram-app/translation/answer', z.object({ data: translationAnswerSchema }), {
    method: 'POST', body, signal,
  });
  return response.data;
}

export async function checkTranslationTranscript(text: TranslationText, transcription: string, signal?: AbortSignal) {
  const response = await apiRequest('/api/telegram-app/translation/answer/transcript',
    z.object({ data: translationAnswerSchema }), {
      method: 'POST', json: {
        text_id: text.id, source_text: text.text, language: text.language, transcription,
      }, signal,
    });
  return response.data;
}
