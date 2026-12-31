const assert = require('node:assert/strict');
const { webcrypto } = require('node:crypto');
const { test } = require('node:test');
const vue = require('vue');
const { load } = require('./helpers/loadFrontend.cjs');

// Mount the real component's setup using Vue's renderer, without a browser or API.
// Only browser media/timing APIs and external feature services are replaced.
function mountPractice(t, {
  deferPermission = false, failStart = false, standaloneLimits = null, conversation = false, conversationGrade = null,
} = {}) {
  t.mock.timers.enable({ apis: ['setTimeout'] });
  let now = 0;
  let volume = 128;
  let frameSequence = 0;
  let resolvePermission;
  const frames = new Map();
  const requests = [];
  const metricsRequests = [];
  const browserWindow = new EventTarget();
  const recorders = [];
  const contexts = [];
  const replies = [];
  const track = { enabled: true, stopped: false, stop() { this.stopped = true; }, getSettings: () => ({}) };
  const stream = { active: true, getAudioTracks: () => [track], getTracks: () => [track] };
  const permission = deferPermission ? new Promise((resolve) => { resolvePermission = resolve; }) : Promise.resolve(stream);

  class FakeMediaRecorder {
    static isTypeSupported() { return true; }
    state = 'inactive';
    mimeType = 'audio/webm';
    stopCalls = 0;
    constructor() { recorders.push(this); }
    start() {
      if (failStart) throw new Error('Не удалось запустить запись');
      this.state = 'recording';
    }
    pause() { this.state = 'paused'; }
    resume() { this.state = 'recording'; }
    stop() {
      this.stopCalls++;
      this.state = 'inactive';
      queueMicrotask(() => {
        this.ondataavailable?.({ data: new Blob(['voice'], { type: this.mimeType }) });
        this.onstop?.();
      });
    }
  }

  class FakeAudioContext {
    closed = false;
    constructor() { contexts.push(this); }
    createMediaStreamSource() { return { connect() {}, disconnect() {} }; }
    createAnalyser() {
      return { fftSize: 1024, connect() {}, disconnect() {}, getByteTimeDomainData: (samples) => samples.fill(volume) };
    }
    async resume() {}
    async decodeAudioData(buffer) { return buffer; }
    createBufferSource() {
      const source = { playbackRate: { value: 1 }, connect() {}, disconnect() {}, start() { replies.push(source); } };
      return source;
    }
    async close() { this.closed = true; }
  }

  const imports = {
    vue,
    zod: require('zod'),
    '@lucide/vue': {},
    'vue-router': { useRoute: () => ({ query: {} }), useRouter: () => ({ replace: async () => {} }) },
    '@/shared/navigation/appLaunch': { AppLaunchQuery: { AUTO_START: 'autoStart' }, APP_LAUNCH_AUTO_START_VALUE: 'true' },
    '@/shared/config': { BACKEND_URL: 'https://example.test' },
    '@/features/practice/components/AudioWaveform.vue': {},
    '@/features/practice/components/WordCard.vue': {},
    '@/features/practice/composables/useRepeatSession': {
      useRepeatSession: () => ({ preloadIntervalRepetitions: async () => {} }),
    },
  };
  const globals = {
    fetch: (...args) => {
      if (conversation && args[0].endsWith('/conversation/metrics')) {
        metricsRequests.push(args[1]);
        return Promise.resolve(new Response(null, { status: 204 }));
      }
      requests.push(args);
      if (conversation) return Promise.resolve(Response.json({
        audio_base64: 'dm9pY2U=',
        text: `Reply ${requests.length}`,
        answer_starters: ['I went to…', 'I spent time…', 'I stayed at…'],
      }));
      return new Promise(() => {});
    },
    console: { log() {}, warn() {}, error() {} },
    sessionStorage: { getItem: () => null, setItem() {}, removeItem() {} },
    localStorage: {
      getItem: () => JSON.stringify({
        selected_language_level_id: 42, system_language_level_id: null, language_level_grade: conversationGrade,
        reminders_enabled: true, timezone: null, reminder_time: '20:00',
      }),
    },
    navigator: { mediaDevices: { getUserMedia: () => permission } },
    MediaRecorder: FakeMediaRecorder,
    AudioContext: FakeAudioContext,
    AbortController,
    crypto: webcrypto,
    window: browserWindow,
    atob,
    Blob,
    FormData,
    DOMException,
    performance: { now: () => now },
    setTimeout,
    clearTimeout,
    requestAnimationFrame: (callback) => { frames.set(++frameSequence, callback); return frameSequence; },
    cancelAnimationFrame: (id) => frames.delete(id),
  };
  let component;
  if (conversation) {
    const { useConversation } = load('src/features/conversation/composables/useConversation.ts', imports, globals);
    component = { setup: useConversation };
  } else if (standaloneLimits) {
    const { useAudioRecorder } = load('src/shared/audio/useAudioRecorder.ts', imports, globals);
    component = { setup: () => useAudioRecorder(standaloneLimits) };
  } else {
    component = load('src/views/PracticeView.vue', imports, globals).default;
  }

  const renderer = vue.createRenderer({
    createComment: () => ({}), insert() {}, remove() {}, parentNode: () => null, nextSibling: () => null,
  });
  let state;
  const app = renderer.createApp({
    setup() {
      const setup = component.setup({ mode: 'repeat' }, { expose() {} });
      state = conversation || standaloneLimits ? setup : setup.session;
      return () => null;
    },
  });
  app.mount({});
  if (!conversation && !standaloneLimits) state.currentState.value.word = { id: 42, word: 'word', translations: ['слово'] };
  t.after(() => app.unmount());

  return {
    state, requests, recorders, contexts, track, replies, metricsRequests, browserWindow,
    unmount: () => app.unmount(),
    grantPermission: () => resolvePermission(stream),
    async tick(ms) {
      now += ms;
      t.mock.timers.tick(ms);
      await Promise.resolve();
    },
    frame(sample) {
      volume = sample;
      const pendingFrames = [...frames.values()];
      frames.clear();
      pendingFrames.forEach((callback) => callback(now));
    },
  };
}

for (const sample of [128, 160]) {
  test(`recording stops and submits at 20 seconds (audio sample ${sample})`, async (t) => {
    const h = mountPractice(t);
    await h.state.startRecording();
    h.frame(sample);
    await h.tick(19_999);
    assert.equal(h.recorders[0].state, 'recording');
    assert.equal(h.requests.length, 0);
    await h.tick(1);
    assert.equal(h.recorders[0].stopCalls, 1);
    assert.equal(h.state.isRecording.value, false);
    assert.equal(h.track.enabled, false);
    assert.equal(h.contexts[0].closed, true);
    assert.equal(h.requests.length, 1);
    assert.equal(h.requests[0][1].body.get('word_id'), '42');
    await h.tick(20_000);
    assert.equal(h.requests.length, 1);
  });
}

test('manual stop cancels the timer; the next recording gets a fresh 20 seconds', async (t) => {
  const h = mountPractice(t);
  await h.state.startRecording();
  await h.tick(5_000);
  h.state.stopRecording();
  await Promise.resolve();
  assert.equal(h.requests.length, 0);
  await h.state.startRecording();
  await h.tick(15_000);
  assert.equal(h.recorders[1].state, 'recording');
  await h.tick(5_000);
  assert.equal(h.recorders[0].stopCalls, 1);
  assert.equal(h.recorders[1].stopCalls, 1);
  assert.equal(h.requests.length, 1);
});

test('conversation plays the opener before recording and reveals a starter when automatic recording begins', async (t) => {
  const h = mountPractice(t, { conversation: true, conversationGrade: 3 });
  await h.state.start();
  assert.equal(h.state.phase.value, 'playing');
  assert.equal(h.recorders.length, 0);
  assert.equal(h.requests[0][1].body.get('audio_file'), null);
  assert.equal(h.requests[0][1].headers.get('Accept'), 'application/json');
  assert.equal(h.state.visibleStarters.value.length, 0);
  assert.equal(h.state.transcriptVisible.value, false);
  h.state.automatic.value = true;
  h.replies[0].onended();
  await new Promise(setImmediate);
  assert.equal(h.recorders[0].state, 'recording');
  assert.deepEqual([...h.state.visibleStarters.value], ['I went to…']);

  h.frame(128);
  await h.tick(6_000);
  h.frame(128);
  assert.equal(h.requests.length, 1);
  h.frame(160);
  h.frame(128);
  await h.tick(5_999);
  h.frame(128);
  assert.equal(h.requests.length, 1);
  await h.tick(1);
  h.frame(128);
  await new Promise(setImmediate);

  assert.equal(h.requests.length, 2);
  assert.equal(h.requests[1][1].method, 'POST');
  assert.equal(await h.requests[1][1].body.get('audio_file').text(), 'voice');
  assert.equal(h.replies.length, 2);
  assert.equal(h.track.enabled, false);
  assert.equal(h.contexts.length, 1);
  h.state.stop();
  h.replies[1].onended();
  assert.equal(h.track.stopped, true);
  assert.equal(h.contexts[0].closed, true);
  assert.equal(h.recorders.length, 1);
});

test('conversation waits for manual recording after each reply and sends a paused recording', async (t) => {
  const h = mountPractice(t, { conversation: true });
  await h.state.start();
  assert.equal(h.state.automatic.value, false);
  await h.tick(5_000);
  assert.equal(h.state.visibleStarters.value.length, 0);
  h.replies[0].onended();
  await h.tick(4_999);
  assert.equal(h.state.visibleStarters.value.length, 0);
  await h.tick(1);
  assert.equal(h.state.phase.value, 'ready');
  assert.equal(h.recorders.length, 0);
  assert.equal(h.requests.length, 1);
  assert.deepEqual([...h.state.visibleStarters.value], ['I went to…']);
  h.state.showAnswerStarters();
  assert.equal(h.state.visibleStarters.value.length, 3);
  assert.equal(h.requests.length, 1);
  h.state.toggleTranscript();
  assert.equal(h.state.replyDetails.value.text, 'Reply 1');

  await h.state.startRecording();
  assert.equal(h.recorders[0].state, 'recording');
  h.frame(160);
  h.frame(128);
  await h.tick(5_000);
  h.frame(128);
  h.state.togglePause();
  assert.equal(h.recorders[0].state, 'paused');
  await h.tick(30_000);
  h.frame(128);
  assert.equal(h.requests.length, 1);

  h.state.send();
  await new Promise(setImmediate);
  assert.equal(h.requests.length, 2);
  assert.equal(await h.requests[1][1].body.get('audio_file').text(), 'voice');
  assert.equal(h.state.transcriptVisible.value, false);
  assert.equal(h.state.visibleStarters.value.length, 0);
  assert.equal(h.state.replyDetails.value.text, 'Reply 2');
  h.replies[1].onended();
  assert.equal(h.state.phase.value, 'ready');
  assert.equal(h.recorders.length, 1);
  assert.equal(h.track.enabled, false);

  h.state.replay(0.7);
  assert.equal(h.state.phase.value, 'playing');
  assert.equal(h.replies[2].playbackRate.value, 0.7);
  assert.equal(h.replies[2].buffer, h.replies[1].buffer);
  assert.notEqual(h.replies[2].buffer, h.replies[0].buffer);
  h.replies[2].onended();
  assert.equal(h.state.phase.value, 'ready');
  assert.equal(h.requests.length, 2);
  assert.equal(h.recorders.length, 1);
});

test('conversation manual mode sends after thirty seconds of silence', async (t) => {
  const h = mountPractice(t, { conversation: true });
  await h.state.start();
  h.replies[0].onended();
  await h.state.startRecording();
  h.frame(160);
  h.frame(128);
  await h.tick(29_999);
  h.frame(128);
  assert.equal(h.requests.length, 1);
  assert.equal(h.state.visibleStarters.value.length, 0);
  await h.tick(1);
  h.frame(128);
  await new Promise(setImmediate);
  assert.equal(h.requests.length, 2);
});

test('conversation can enable automatic mode while ready and replay without losing the current recording', async (t) => {
  const h = mountPractice(t, { conversation: true, conversationGrade: 5 });
  await h.state.start();
  h.replies[0].onended();
  h.state.automatic.value = true;
  await new Promise(setImmediate);
  h.frame(160);

  h.state.replay();
  assert.equal(h.replies[1].playbackRate.value, 1);
  assert.equal(h.recorders[0].state, 'paused');
  assert.equal(h.track.enabled, false);
  assert.equal(h.replies[1].buffer, h.replies[0].buffer);
  await h.tick(10_000);
  assert.equal(h.requests.length, 1);
  h.replies[1].onended();
  assert.equal(h.recorders[0].state, 'recording');
  assert.equal(h.track.enabled, true);
  assert.equal(h.recorders.length, 1);

  h.frame(128);
  await h.tick(3_000);
  h.frame(128);
  await new Promise(setImmediate);
  assert.equal(h.requests.length, 2);

  h.state.stop();
  await h.state.start();
  assert.equal(h.state.automatic.value, false);
});

for (const [grade, silence] of [[1, 10_000], [2, 8_000], [3, 6_000], [4, 4_000], [5, 3_000], [6, 3_000], [null, 10_000]]) {
  test(`conversation automatic mode uses ${silence / 1_000} seconds of silence for stored grade ${grade}`, async (t) => {
    const h = mountPractice(t, { conversation: true, conversationGrade: grade });
    await h.state.start();
    h.state.automatic.value = true;
    h.replies[0].onended();
    await new Promise(setImmediate);
    h.frame(160);
    h.frame(128);
    await h.tick(silence - 1);
    h.frame(128);
    assert.equal(h.requests.length, 1);
    await h.tick(1);
    h.frame(128);
    await new Promise(setImmediate);
    assert.equal(h.requests.length, 2);
  });
}

test('conversation reports speech with the turn and flushes action counts when leaving the page', async (t) => {
  const h = mountPractice(t, { conversation: true });
  await h.state.start();
  const visitId = h.requests[0][1].body.get('visit_id');
  h.replies[0].onended();
  await h.tick(5_000);
  h.state.showAnswerStarters();
  h.state.toggleTranscript();
  h.state.toggleTranscript();
  h.state.toggleTranscript();

  h.state.replay();
  h.replies[1].onended();
  h.state.replay(0.7);
  h.replies[2].onended();
  await h.state.startRecording();
  h.frame(160);
  await h.tick(40);
  h.frame(160);
  await h.tick(20);
  h.frame(128);
  h.state.togglePause();
  await h.tick(1_000);
  h.frame(128);
  h.state.send();
  await new Promise(setImmediate);

  const uploaded = h.requests[1][1].body;
  assert.equal(uploaded.get('visit_id'), visitId);
  assert.equal(uploaded.get('active_speech_ms'), '60');
  assert.equal(uploaded.get('response_delay_ms'), '5000');
  assert.equal(JSON.parse(h.metricsRequests[0].body).ended, false);

  h.browserWindow.dispatchEvent(new Event('pagehide'));
  const finalMetrics = h.metricsRequests.at(-1);
  assert.equal(finalMetrics.keepalive, true);
  assert.deepEqual(JSON.parse(finalMetrics.body), {
    visit_id: visitId, used_manual: true, used_automatic: false, ended: true,
    counts: {
      replay_count: 2, slow_replay_count: 1, transcript_open_count: 2,
      automatic_starter_count: 1, requested_starter_count: 1, manual_pause_count: 1,
    },
  });
  await h.state.start();
  assert.notEqual(h.requests.at(-1)[1].body.get('visit_id'), visitId);
});

test('silence still stops early and cancels the duration timer', async (t) => {
  const h = mountPractice(t);
  await h.state.startRecording();
  h.frame(160);
  await h.tick(500);
  h.frame(128);
  await h.tick(1_200);
  h.frame(128);
  await Promise.resolve();
  assert.equal(h.requests.length, 1);
  await h.tick(20_000);
  assert.equal(h.recorders[0].stopCalls, 1);
  assert.equal(h.requests.length, 1);
});

test('unmount stops the recording and prevents timed submission', async (t) => {
  const h = mountPractice(t);
  await h.state.startRecording();
  h.unmount();
  await h.tick(20_000);
  assert.equal(h.recorders[0].stopCalls, 1);
  assert.equal(h.track.stopped, true);
  assert.equal(h.requests.length, 0);
});

test('permission delay is not counted; repeated start does not create extra timers', async (t) => {
  const h = mountPractice(t, { deferPermission: true });
  const starting = h.state.startRecording();
  await h.state.startRecording();
  await h.tick(30_000);
  assert.equal(h.recorders.length, 0);
  h.grantPermission();
  await starting;
  assert.equal(h.recorders.length, 1);
  await h.tick(19_999);
  assert.equal(h.recorders[0].state, 'recording');
  await h.tick(1);
  assert.equal(h.requests.length, 1);
});

test('permission granted after unmount cannot start recording or its timer', async (t) => {
  const h = mountPractice(t, { deferPermission: true });
  const starting = h.state.startRecording();
  h.unmount();
  h.grantPermission();
  await starting;
  await h.tick(20_000);
  assert.equal(h.recorders.length, 0);
  assert.equal(h.track.stopped, true);
  assert.equal(h.requests.length, 0);
});

test('failed start releases resources without leaving a submission timer', async (t) => {
  const h = mountPractice(t, { failStart: true });
  await h.state.startRecording();
  await h.tick(20_000);
  assert.equal(h.state.isStartingRecording.value, false);
  assert.equal(h.state.isRecording.value, false);
  assert.equal(h.track.stopped, true);
  assert.equal(h.contexts[0].closed, true);
  assert.equal(h.requests.length, 0);
});

test('standalone recorder uses its supplied limit and returns audio without an API request', async (t) => {
  const h = mountPractice(t, { standaloneLimits: {
    maxDurationMs: 60_000, minDurationMs: 500, silenceDurationMs: 1_200, silenceThreshold: 0.025,
  } });
  const completed = [];
  await h.state.startRecording((result) => completed.push(result));
  await h.tick(20_000);
  assert.equal(h.state.isRecording.value, true);
  await h.tick(40_000);
  assert.equal(h.state.isRecording.value, false);
  assert.equal(completed.length, 1);
  assert.equal(completed[0].reason, 'duration');
  assert.equal(await completed[0].blob.text(), 'voice');
  assert.equal(h.requests.length, 0);
});

test('standalone manual stop reports its reason and keeps recordings separate', async (t) => {
  const h = mountPractice(t, { standaloneLimits: {
    maxDurationMs: 20_000, minDurationMs: 500, silenceDurationMs: 1_200, silenceThreshold: 0.025,
  } });
  const completed = [];
  await h.state.startRecording((result) => completed.push(result));
  h.state.stopRecording();
  const nextRecording = h.state.startRecording((result) => completed.push(result));
  await nextRecording;
  await h.tick(20_000);
  assert.equal(completed.length, 2);
  assert.equal(completed[0].reason, 'manual');
  assert.equal(completed[1].reason, 'duration');
  assert.equal(await completed[0].blob.text(), 'voice');
  assert.equal(await completed[1].blob.text(), 'voice');
});

test('translation recording tolerates short pauses and stops after 20 seconds of silence', async (t) => {
  const { APP_LIMITS } = load('src/shared/limits.ts');
  const h = mountPractice(t, { standaloneLimits: APP_LIMITS.translation.recording });
  const completed = [];
  await h.state.startRecording((audio) => completed.push(audio));
  h.frame(160);
  await h.tick(500);
  h.frame(128);
  await h.tick(1_200);
  h.frame(128);
  assert.equal(h.state.isRecording.value, true);
  await h.tick(18_799);
  h.frame(128);
  assert.equal(h.state.isRecording.value, true);
  await h.tick(1);
  h.frame(128);
  await Promise.resolve();
  assert.equal(completed.length, 1);
  assert.equal(completed[0].reason, 'silence');
});

test('translation recorder also stops after 20 seconds without any speech', async (t) => {
  const { APP_LIMITS } = load('src/shared/limits.ts');
  const h = mountPractice(t, { standaloneLimits: APP_LIMITS.translation.recording });
  const completed = [];
  await h.state.startRecording((audio) => completed.push(audio));
  h.frame(128);
  await h.tick(20_000);
  h.frame(128);
  await Promise.resolve();
  assert.equal(completed.length, 1);
  assert.equal(completed[0].reason, 'silence');
});
