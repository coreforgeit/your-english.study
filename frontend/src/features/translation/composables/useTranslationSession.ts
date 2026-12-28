import { computed, onUnmounted, ref, shallowRef } from 'vue';

import {
  checkTranslationAnswer,
  checkTranslationTranscript,
  fetchTranslationText,
  type TranslationAnswer,
  type TranslationText,
} from '@/features/translation/api/translationApi';
import type { TinyAsr } from '@/features/translation/asr/tinyAsr';
import { getApiErrorMessage } from '@/shared/api/client';
import { useAudioRecorder } from '@/shared/audio/useAudioRecorder';
import { APP_LIMITS } from '@/shared/limits';
import { useScreenWakeLock } from '@/shared/useScreenWakeLock';

export function useTranslationSession() {
  const showStartDialog = ref(true);
  const text = ref<TranslationText | null>(null);
  useScreenWakeLock(() => text.value !== null);
  const answer = ref<TranslationAnswer | null>(null);
  const recordedAudio = shallowRef<Blob | null>(null);
  const isLoading = ref(false);
  const isChecking = ref(false);
  const errorMessage = ref<string | null>(null);
  const localTranscription = ref(false);
  const isPreparingLocal = ref(false);
  const isFinishingLocal = ref(false);
  const liveTranscript = ref('');
  const finalTranscript = ref('');
  const recordingPending = ref(false);
  let recognizer: TinyAsr | undefined;
  const recorder = useAudioRecorder(APP_LIMITS.translation.recording);
  const isBusy = computed(() =>
    isLoading.value || isChecking.value || recordingPending.value,
  );
  const canSubmitRecording = computed(() => !!recordedAudio.value && (!localTranscription.value || !!finalTranscript.value));
  let requestController: AbortController | null = null;
  let recordingVersion = 0;
  let submitOnComplete = true;
  let disposed = false;

  async function generateText() {
    if (disposed || isBusy.value) return;
    showStartDialog.value = false;
    isLoading.value = true;
    errorMessage.value = null;
    requestController = new AbortController();
    try {
      const nextText = await fetchTranslationText('ru', requestController.signal);
      if (disposed) return;
      if (nextText.language !== 'ru') {
        errorMessage.value = 'Сервер вернул текст не на русском. Попробуйте получить другой текст.';
        return;
      }
      text.value = nextText;
      answer.value = null;
      recordingVersion++;
      recordedAudio.value = null;
      liveTranscript.value = '';
      finalTranscript.value = '';
    } catch (error) {
      if (!disposed) errorMessage.value = getApiErrorMessage(error, 'Не удалось получить текст для перевода.');
    } finally {
      isLoading.value = false;
    }
  }

  async function submitRecording() {
    if (!text.value || !recordedAudio.value || !canSubmitRecording.value || isBusy.value) return;
    isChecking.value = true;
    errorMessage.value = null;
    requestController = new AbortController();
    try {
      const result = localTranscription.value
        ? await checkTranslationTranscript(text.value, finalTranscript.value, requestController.signal)
        : await checkTranslationAnswer(text.value, recordedAudio.value, requestController.signal);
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
    liveTranscript.value = '';
    finalTranscript.value = '';
    const version = ++recordingVersion;
    const useLocal = localTranscription.value;
    recordingPending.value = true;
    submitOnComplete = true;
    try {
      if (useLocal) {
        isPreparingLocal.value = true;
        const { TinyAsr: Engine } = await import('@/features/translation/asr/tinyAsr');
        if (disposed) return;
        if (!recognizer || recognizer.failed) {
          recognizer = new Engine((draft) => { if (!disposed) liveTranscript.value = draft; });
        }
        await recognizer.start('en');
        if (disposed) return;
        isPreparingLocal.value = false;
      }
      const activeRecognizer = useLocal ? recognizer : undefined;
      await recorder.startRecording(async ({ blob }) => {
        if (disposed || version !== recordingVersion) return;
        try {
          if (!blob.size || blob.size > APP_LIMITS.translation.maxAudioBytes) {
            activeRecognizer?.discard();
            errorMessage.value = blob.size ? 'Запись слишком большая. Запишите более короткий ответ.' : 'Запись пустая. Попробуйте ещё раз.';
            return;
          }
          recordedAudio.value = blob;
          if (activeRecognizer) {
            isFinishingLocal.value = true;
            const transcript = (await activeRecognizer.finish()).trim();
            if (disposed || version !== recordingVersion) return;
            if (!transcript || transcript.length > 10_000) {
              liveTranscript.value = '';
              errorMessage.value = 'Не удалось получить расшифровку. Запишите ответ снова или переключитесь на API и отправьте запись.';
              return;
            }
            finalTranscript.value = transcript;
            liveTranscript.value = transcript;
          }
        } catch {
          if (disposed || version !== recordingVersion) return;
          activeRecognizer?.dispose();
          liveTranscript.value = '';
          errorMessage.value = 'Локальная расшифровка прервалась. Можно переключиться на API и отправить запись.';
          return;
        } finally {
          if (version === recordingVersion) {
            recordingPending.value = false;
            isFinishingLocal.value = false;
          }
        }
        if (submitOnComplete) void submitRecording();
      }, activeRecognizer ? (source) => activeRecognizer.capture(source) : undefined);
    } catch {
      if (!disposed) {
        if (useLocal) recognizer?.dispose();
        errorMessage.value = useLocal
          ? 'Не удалось начать локальное распознавание. Проверьте доступ к микрофону или выберите API.'
          : 'Не удалось включить микрофон. Проверьте разрешение на запись в браузере или Telegram.';
        recordingPending.value = false;
        isPreparingLocal.value = false;
      }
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
    if (isBusy.value && !recorder.isRecording.value) return;
    recordingVersion++;
    recorder.stopRecording('manual', true);
    recognizer?.discard();
    recordingPending.value = false;
    recordedAudio.value = null;
    liveTranscript.value = '';
    finalTranscript.value = '';
    errorMessage.value = null;
  }

  onUnmounted(() => {
    disposed = true;
    requestController?.abort();
    recognizer?.dispose();
  });

  return {
    showStartDialog, text, answer, recordedAudio, isLoading, isChecking, isBusy, errorMessage,
    isRecording: recorder.isRecording, isStartingRecording: recorder.isStartingRecording,
    recordingAnalyser: recorder.recordingAnalyser,
    localTranscription, isPreparingLocal, isFinishingLocal, liveTranscript, canSubmitRecording,
    generateText, startRecording, finishRecording, stopRecording, deleteRecording, submitRecording,
  };
}
