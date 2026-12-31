import { computed, onBeforeUnmount, ref, shallowRef, watch } from 'vue';

import { requestConversationTurn } from '@/features/conversation/api/conversationApi';
import { getApiErrorMessage } from '@/shared/api/client';
import { useAudioRecorder } from '@/shared/audio/useAudioRecorder';
import type { ConversationPhase } from '@/shared/conversation';
import { APP_LIMITS } from '@/shared/limits';
import { getStoredUserSettings } from '@/shared/settings/userSettings';

type ConversationRun = { context: AudioContext; controller: AbortController; lastReply: AudioBuffer | null };

export function useConversation() {
  const phase = ref<ConversationPhase>('idle');
  const automatic = ref(false);
  const error = ref<string | null>(null);
  const playbackAnalyser = shallowRef<AnalyserNode | null>(null);
  const replyDetails = shallowRef<{ text: string; answerStarters: string[] } | null>(null);
  const transcriptVisible = ref(false);
  const visibleStarterCount = ref(0);
  let currentRun: ConversationRun | null = null;
  let starterTimer: ReturnType<typeof setTimeout> | null = null;

  const { recording, automaticSilenceMsByGrade, manualSilenceMs, answerStarterDelayMs } = APP_LIMITS.conversation;
  let automaticSilenceMs: number = automaticSilenceMsByGrade[0];
  const recorder = useAudioRecorder({
    ...recording,
    get silenceDurationMs() { return automatic.value ? automaticSilenceMs : manualSilenceMs; },
  });
  const canReplay = computed(() => phase.value === 'ready' ||
    (phase.value === 'listening' && recorder.isRecording.value));
  const visibleStarters = computed(() => replyDetails.value?.answerStarters.slice(0, visibleStarterCount.value) ?? []);
  const canShowMoreStarters = computed(() => canReplay.value &&
    visibleStarterCount.value < (replyDetails.value?.answerStarters.length ?? 0));

  function clearStarterTimer() {
    if (starterTimer === null) return;
    clearTimeout(starterTimer);
    starterTimer = null;
  }

  function clearReplyDetails() {
    clearStarterTimer();
    replyDetails.value = null;
    transcriptVisible.value = false;
    visibleStarterCount.value = 0;
  }

  function showFirstStarter() {
    if (visibleStarterCount.value === 0 && replyDetails.value?.answerStarters.length) {
      visibleStarterCount.value = 1;
    }
  }

  function showAnswerStarters() {
    if (canShowMoreStarters.value && replyDetails.value) {
      clearStarterTimer();
      visibleStarterCount.value = replyDetails.value.answerStarters.length;
    }
  }

  function stop() {
    const run = currentRun;
    currentRun = null;
    run?.controller.abort();
    recorder.releaseRecording();
    playbackAnalyser.value = null;
    clearReplyDetails();
    void run?.context.close().catch(() => {});
    phase.value = 'idle';
  }

  function fail(message: string) {
    stop();
    error.value = message;
  }

  function prepareForAnswer() {
    phase.value = 'ready';
    if (automatic.value) {
      showFirstStarter();
      void startRecording();
    }
  }

  async function startRecording() {
    const run = currentRun;
    if (!run || phase.value !== 'ready') return;
    clearStarterTimer();
    const grade = getStoredUserSettings()?.language_level_grade ?? 1;
    automaticSilenceMs = automaticSilenceMsByGrade[grade - 1] ?? automaticSilenceMsByGrade[0];
    phase.value = 'listening';
    try {
      await recorder.startRecording(({ blob, reason, hasVoice }) => {
        if (currentRun !== run) return;
        if (!hasVoice || blob.size === 0) {
          prepareForAnswer();
        } else if (reason === 'duration') {
          // TODO: Отправлять длинные реплики частями и проверять задержку на реальных устройствах.
          fail('Запись достигла предела в 10 минут. Откройте разговор и попробуйте более короткую реплику.');
        } else {
          void playTurn(run, blob);
        }
      }, undefined, run.context);
    } catch {
      if (currentRun === run) fail('Не удалось начать запись. Проверьте доступ к микрофону.');
    }
  }

  function playReply(run: ConversationRun, buffer: AudioBuffer, onEnded: () => void, rate = 1) {
    const source = run.context.createBufferSource();
    const analyser = run.context.createAnalyser();
    source.buffer = buffer;
    source.playbackRate.value = rate;
    source.connect(analyser);
    analyser.connect(run.context.destination);
    source.onended = () => {
      source.disconnect();
      analyser.disconnect();
      if (currentRun !== run) return;
      playbackAnalyser.value = null;
      onEnded();
    };
    playbackAnalyser.value = analyser;
    phase.value = 'playing';
    source.start();
  }

  async function playTurn(run: ConversationRun, audio?: Blob) {
    phase.value = 'waiting';
    clearReplyDetails();
    try {
      const reply = await requestConversationTurn(run.controller.signal, audio);
      if (currentRun !== run) return;
      const buffer = await run.context.decodeAudioData(reply.audio);
      if (currentRun !== run) return;

      run.lastReply = buffer;
      replyDetails.value = { text: reply.text, answerStarters: reply.answerStarters };
      playReply(run, buffer, () => {
        if (!automatic.value && reply.answerStarters.length > 0) {
          starterTimer = setTimeout(() => {
            starterTimer = null;
            showFirstStarter();
          }, answerStarterDelayMs);
        }
        prepareForAnswer();
      });
    } catch (cause) {
      if (currentRun === run) fail(getApiErrorMessage(cause, 'Не удалось воспроизвести ответ.'));
    }
  }

  function replay(rate = 1) {
    const run = currentRun;
    if (!run?.lastReply || !canReplay.value) return;
    const resumeAfterPlayback = recorder.isRecording.value && !recorder.isPaused.value;
    try {
      if (resumeAfterPlayback) recorder.pauseRecording();
      playReply(run, run.lastReply, () => {
        if (recorder.isRecording.value) {
          phase.value = 'listening';
          if (resumeAfterPlayback || automatic.value) recorder.resumeRecording();
        } else {
          prepareForAnswer();
        }
      }, rate);
    } catch {
      fail('Не удалось повторить реплику.');
    }
  }

  async function start() {
    if (currentRun || recorder.isStartingRecording.value) return;
    automatic.value = false;
    error.value = null;
    let context: AudioContext;
    try {
      context = new AudioContext();
    } catch {
      fail('В этом браузере недоступна работа со звуком.');
      return;
    }

    const run: ConversationRun = { context, controller: new AbortController(), lastReply: null };
    currentRun = run;
    phase.value = 'waiting';
    try {
      // TODO: Проверить разблокировку звука, форматы записи и разрешение микрофона в Telegram на iOS и Android.
      await context.resume();
    } catch {
      if (currentRun === run) fail('Не удалось включить звук.');
      return;
    }
    if (currentRun === run) await playTurn(run);
  }

  function togglePause() {
    if (recorder.isPaused.value) recorder.resumeRecording();
    else recorder.pauseRecording();
  }

  function send() {
    recorder.stopRecording();
  }

  watch(automatic, (enabled) => {
    if (!enabled) return;
    if (phase.value === 'ready') prepareForAnswer();
    if (phase.value === 'listening' && recorder.isPaused.value) recorder.resumeRecording();
  });
  onBeforeUnmount(stop);

  return {
    phase, automatic, error, playbackAnalyser, canReplay,
    replyDetails, transcriptVisible, visibleStarters, canShowMoreStarters, showAnswerStarters,
    isRecording: recorder.isRecording, isStartingRecording: recorder.isStartingRecording,
    isPaused: recorder.isPaused, recordingAnalyser: recorder.recordingAnalyser,
    start, stop, startRecording, togglePause, send, replay,
  };
}
