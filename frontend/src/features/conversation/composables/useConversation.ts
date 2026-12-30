import { onBeforeUnmount, ref, shallowRef, watch } from 'vue';

import { requestConversationTurn } from '@/features/conversation/api/conversationApi';
import { getApiErrorMessage } from '@/shared/api/client';
import { useAudioRecorder } from '@/shared/audio/useAudioRecorder';
import type { ConversationPhase } from '@/shared/conversation';
import { APP_LIMITS } from '@/shared/limits';

type ConversationRun = { context: AudioContext; controller: AbortController };

export function useConversation() {
  const phase = ref<ConversationPhase>('idle');
  const automatic = ref(true);
  const error = ref<string | null>(null);
  const playbackAnalyser = shallowRef<AnalyserNode | null>(null);
  let currentRun: ConversationRun | null = null;

  const { recording, automaticSilenceMs, manualSilenceMs } = APP_LIMITS.conversation;
  const recorder = useAudioRecorder({
    ...recording,
    get silenceDurationMs() { return automatic.value ? automaticSilenceMs : manualSilenceMs; },
  });

  function stop() {
    const run = currentRun;
    currentRun = null;
    run?.controller.abort();
    recorder.releaseRecording();
    playbackAnalyser.value = null;
    void run?.context.close().catch(() => {});
    phase.value = 'idle';
  }

  function fail(message: string) {
    stop();
    error.value = message;
  }

  async function listen(run: ConversationRun) {
    phase.value = 'listening';
    try {
      await recorder.startRecording(({ blob, reason, hasVoice }) => {
        if (currentRun !== run) return;
        if (!hasVoice || blob.size === 0) {
          void listen(run);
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

  async function playTurn(run: ConversationRun, audio?: Blob) {
    phase.value = 'waiting';
    try {
      const reply = await requestConversationTurn(run.controller.signal, audio);
      if (currentRun !== run) return;
      const buffer = await run.context.decodeAudioData(await reply.arrayBuffer());
      if (currentRun !== run) return;

      const source = run.context.createBufferSource();
      const analyser = run.context.createAnalyser();
      source.buffer = buffer;
      source.connect(analyser);
      analyser.connect(run.context.destination);
      source.onended = () => {
        source.disconnect();
        analyser.disconnect();
        if (currentRun !== run) return;
        playbackAnalyser.value = null;
        void listen(run);
      };
      playbackAnalyser.value = analyser;
      phase.value = 'playing';
      source.start();
    } catch (cause) {
      if (currentRun === run) fail(getApiErrorMessage(cause, 'Не удалось воспроизвести ответ.'));
    }
  }

  async function start() {
    if (currentRun || recorder.isStartingRecording.value) return;
    error.value = null;
    let context: AudioContext;
    try {
      context = new AudioContext();
    } catch {
      fail('В этом браузере недоступна работа со звуком.');
      return;
    }

    const run = { context, controller: new AbortController() };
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
    if (enabled && recorder.isPaused.value) recorder.resumeRecording();
  });
  onBeforeUnmount(stop);

  return {
    phase, automatic, error, playbackAnalyser,
    isRecording: recorder.isRecording, isStartingRecording: recorder.isStartingRecording,
    isPaused: recorder.isPaused, recordingAnalyser: recorder.recordingAnalyser,
    start, stop, togglePause, send,
  };
}
