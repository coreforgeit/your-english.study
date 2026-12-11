import { computed, onUnmounted, ref, shallowRef } from 'vue';

import {
  checkTranslationAnswer,
  fetchTranslationText,
  type TranslationAnswer,
  type TranslationText,
} from '@/features/translation/api/translationApi';
import { getApiErrorMessage } from '@/shared/api/client';
import { useAudioRecorder } from '@/shared/audio/useAudioRecorder';
import { APP_LIMITS } from '@/shared/limits';
import type { TranslationLanguage } from '@/shared/translation';
import { useScreenWakeLock } from '@/shared/useScreenWakeLock';

export function useTranslationSession() {
  const showStartDialog = ref(true);
  const sourceLanguage = ref<TranslationLanguage>('ru');
  const text = ref<TranslationText | null>(null);
  useScreenWakeLock(() => text.value !== null);
  const answer = ref<TranslationAnswer | null>(null);
  const recordedAudio = shallowRef<Blob | null>(null);
  const isLoading = ref(false);
  const isChecking = ref(false);
  const errorMessage = ref<string | null>(null);
  const recorder = useAudioRecorder(APP_LIMITS.translation.recording);
  const isBusy = computed(() =>
    isLoading.value || isChecking.value || recorder.isStartingRecording.value || recorder.isRecording.value,
  );
  let requestController: AbortController | null = null;
  let recordingVersion = 0;
  let submitOnComplete = true;
  let disposed = false;

  async function generateText(language = sourceLanguage.value) {
    if (disposed || isBusy.value) return;
    showStartDialog.value = false;
    isLoading.value = true;
    errorMessage.value = null;
    requestController = new AbortController();
    try {
      const nextText = await fetchTranslationText(language, requestController.signal);
      if (disposed) return;
      text.value = nextText;
      sourceLanguage.value = nextText.language;
      answer.value = null;
      recordingVersion++;
      recordedAudio.value = null;
    } catch (error) {
      if (!disposed) errorMessage.value = getApiErrorMessage(error, 'Не удалось получить текст для перевода.');
    } finally {
      isLoading.value = false;
    }
  }

  async function submitRecording() {
    if (!text.value || !recordedAudio.value || isBusy.value) return;
    isChecking.value = true;
    errorMessage.value = null;
    requestController = new AbortController();
    try {
      const result = await checkTranslationAnswer(text.value, recordedAudio.value, requestController.signal);
      if (!disposed) {
        answer.value = result;
        recordedAudio.value = null;
      }
    } catch (error) {
      // Сохраняем аудио при ошибке, чтобы пользователь мог повторить отправку.
      if (!disposed) errorMessage.value = getApiErrorMessage(error, 'Не удалось проверить перевод. Попробуйте отправить запись снова.');
    } finally {
      isChecking.value = false;
    }
  }

  async function startRecording() {
    if (!text.value || answer.value || isBusy.value) return;
    errorMessage.value = null;
    recordedAudio.value = null;
    const version = ++recordingVersion;
    submitOnComplete = true;
    try {
      await recorder.startRecording(({ blob }) => {
        if (disposed || version !== recordingVersion) return;
        if (!blob.size || blob.size > APP_LIMITS.translation.maxAudioBytes) {
          errorMessage.value = blob.size ? 'Запись слишком большая. Запишите более короткий ответ.' : 'Запись пустая. Попробуйте ещё раз.';
          return;
        }
        recordedAudio.value = blob;
        if (submitOnComplete) void submitRecording();
      });
    } catch {
      if (!disposed) errorMessage.value = 'Не удалось включить микрофон. Проверьте разрешение на запись в браузере или Telegram.';
    }
  }

  function finishRecording() {
    if (!recorder.isRecording.value) return;
    // Ручное завершение и пауза в 20 секунд одинаково отправляют голосовой ответ.
    recorder.stopRecording();
  }

  function stopRecording() {
    if (!recorder.isRecording.value) return;
    submitOnComplete = false;
    recorder.stopRecording();
  }

  function deleteRecording() {
    if (isLoading.value || isChecking.value || recorder.isStartingRecording.value) return;
    recordingVersion++;
    recorder.stopRecording('manual', true);
    recordedAudio.value = null;
    errorMessage.value = null;
  }

  onUnmounted(() => {
    disposed = true;
    requestController?.abort();
  });

  return {
    showStartDialog, sourceLanguage, text, answer, recordedAudio, isLoading, isChecking, isBusy, errorMessage,
    isRecording: recorder.isRecording, isStartingRecording: recorder.isStartingRecording,
    recordingAnalyser: recorder.recordingAnalyser,
    generateText, startRecording, finishRecording, stopRecording, deleteRecording, submitRecording,
  };
}
