import { computed, onBeforeUnmount, onMounted, ref, shallowRef, watch } from 'vue';

import { requestConversationTurn, type ConversationRecording } from '@/features/conversation/api/conversationApi';
import { createConversationMetrics } from '@/features/conversation/conversationMetrics';
import { getApiErrorMessage } from '@/shared/api/client';
import { useAudioRecorder } from '@/shared/audio/useAudioRecorder';
import type { ConversationPhase } from '@/shared/conversation';
import { APP_LIMITS } from '@/shared/limits';
import { getStoredUserSettings } from '@/shared/settings/userSettings';

type ConversationRun = {
  context: AudioContext;
  controller: AbortController;
  metrics: ReturnType<typeof createConversationMetrics>;
  lastReply: AudioBuffer | null;
  replyEndedAt: number | null;
};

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
      currentRun?.metrics.increment('automatic_starter_count');
    }
  }

  function showAnswerStarters() {
    if (canShowMoreStarters.value && replyDetails.value) {
      clearStarterTimer();
      visibleStarterCount.value = replyDetails.value.answerStarters.length;
      currentRun?.metrics.increment('requested_starter_count');
    }
  }

  function toggleTranscript() {
    if (!replyDetails.value) return;
    transcriptVisible.value = !transcriptVisible.value;
    if (transcriptVisible.value) currentRun?.metrics.increment('transcript_open_count');
  }

  function stop() {
    const run = currentRun;
    currentRun = null;
    run?.metrics.finish();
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
    currentRun?.metrics.recordMode(automatic.value);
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
      await recorder.startRecording(({ blob, reason, hasVoice, activeSpeechMs, firstSpeechAt }) => {
        if (currentRun !== run) return;
        if (!hasVoice || blob.size === 0) {
          prepareForAnswer();
        } else if (reason === 'duration') {
          // TODO: Отправлять длинные реплики частями и проверять задержку на реальных устройствах.
          fail('Запись достигла предела в 10 минут. Откройте разговор и попробуйте более короткую реплику.');
        } else {
          const delay = firstSpeechAt !== null && run.replyEndedAt !== null
            ? Math.round(firstSpeechAt - run.replyEndedAt)
            : null;
          const responseDelayMs = delay !== null && delay >= 0 && delay <= 3_600_000 ? delay : null;
          void playTurn(run, { audio: blob, activeSpeechMs, responseDelayMs });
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

  async function playTurn(run: ConversationRun, recording?: ConversationRecording) {
    phase.value = 'waiting';
    clearReplyDetails();
    try {
      const reply = await requestConversationTurn(run.controller.signal, run.metrics.id, recording);
      if (currentRun !== run) return;
      run.metrics.register();
      const buffer = await run.context.decodeAudioData(reply.audio);
      if (currentRun !== run) return;

      run.lastReply = buffer;
      replyDetails.value = { text: reply.text, answerStarters: reply.answerStarters };
      playReply(run, buffer, () => {
        run.replyEndedAt = performance.now();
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
        run.metrics.increment('replay_count');
        if (rate < 1) run.metrics.increment('slow_replay_count');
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

    const run: ConversationRun = {
      context, controller: new AbortController(), metrics: createConversationMetrics(), lastReply: null, replyEndedAt: null,
    };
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
    if (recorder.isPaused.value) {
      recorder.resumeRecording();
    } else {
      recorder.pauseRecording();
      if (!automatic.value && recorder.isPaused.value) currentRun?.metrics.increment('manual_pause_count');
    }
  }

  function send() {
    recorder.stopRecording();
  }

  watch(automatic, (enabled) => {
    if (currentRun && currentRun.replyEndedAt !== null) currentRun.metrics.recordMode(enabled);
    if (!enabled) return;
    if (phase.value === 'ready') prepareForAnswer();
    if (phase.value === 'listening' && recorder.isPaused.value) recorder.resumeRecording();
  });
  onMounted(() => window.addEventListener('pagehide', stop));
  onBeforeUnmount(() => {
    window.removeEventListener('pagehide', stop);
    stop();
  });

  return {
    phase, automatic, error, playbackAnalyser, canReplay,
    replyDetails, transcriptVisible, visibleStarters, canShowMoreStarters, showAnswerStarters, toggleTranscript,
    isRecording: recorder.isRecording, isStartingRecording: recorder.isStartingRecording,
    isPaused: recorder.isPaused, recordingAnalyser: recorder.recordingAnalyser,
    start, stop, startRecording, togglePause, send, replay,
  };
}
