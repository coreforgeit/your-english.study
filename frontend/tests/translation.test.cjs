const assert = require('node:assert/strict');
const { test } = require('node:test');
const vue = require('vue');
const { load } = require('./helpers/loadFrontend.cjs');

const source = {
  id: 17, text: 'Я сравниваю цены.', level: 'B1', language: 'ru',
  hints: [{ word: 'compare prices', pronunciation: '/kəmˈper ˈpraɪsɪz/', translation: 'сравнивать цены' }],
};
const result = {
  transcription: 'I comparing price.', corrected_text: 'I am comparing prices.',
  errors: [{ original: 'I comparing', corrected: 'I am comparing', comment: 'Нужен am.', error_type: 'T04' }],
};

test('translation API sends source language, original text and audio according to OpenAPI', async () => {
  const calls = [];
  const api = load('src/features/translation/api/translationApi.ts', {
    '@/shared/config': { BACKEND_URL: 'https://example.test' },
  }, {
    fetch: async (url, init) => {
      calls.push({ url, init });
      return new Response(JSON.stringify({ data: url.endsWith('/text') ? source : result }), {
        headers: { 'Content-Type': 'application/json' },
      });
    },
  });
  const text = await api.fetchTranslationText('ru');
  const answer = await api.checkTranslationAnswer(text, new Blob(['voice'], { type: 'audio/webm' }));
  assert.equal(calls[0].url, 'https://example.test/api/telegram-app/translation/text');
  assert.deepEqual(JSON.parse(calls[0].init.body), { language: 'ru' });
  assert.equal(calls[1].url, 'https://example.test/api/telegram-app/translation/answer');
  assert.equal(calls[1].init.method, 'POST');
  assert.equal(calls[1].init.credentials, 'include');
  assert.equal(calls[1].init.headers.has('Content-Type'), false);
  const body = calls[1].init.body;
  assert.deepEqual([...body.keys()], ['text_id', 'source_text', 'language', 'audio_file']);
  assert.equal(body.get('text_id'), '17');
  assert.equal(body.get('source_text'), source.text);
  assert.equal(body.get('language'), 'ru');
  assert.equal(await body.get('audio_file').text(), 'voice');
  assert.equal(answer.transcription, result.transcription);
  assert.equal(answer.errors[0].comment, 'Нужен am.');
  assert.equal(api.translationAnswerSchema.safeParse({ ...result, errors: [{}] }).success, false);
});

test('translation schema preserves practice rule cards and excludes pronunciation', () => {
  const api = load('src/features/translation/api/translationApi.ts', {
    '@/shared/config': { BACKEND_URL: 'https://example.test' },
  });
  const practice = {
    code: 'G01', name: 'Артикли', description: 'употребление артиклей a, an и the',
    hints: [{ id: 1, hint: '<strong>A / an</strong>', order: 1 }],
  };
  const text = api.translationTextSchema.parse({ ...source, practice_error: practice });
  assert.deepEqual(text.practice_error, practice);
  assert.equal(text.hints[0].word, source.hints[0].word);
  assert.equal(api.translationTextSchema.safeParse({ ...source, practice_error: { ...practice, code: 'P01' } }).success, false);
});

function mountSession(t, api, engine = {}) {
  let completeRecording;
  const completions = [];
  const isRecording = vue.ref(false);
  const recorder = {
    isRecording, isStartingRecording: vue.ref(false), recordingAnalyser: vue.ref(null),
    startRecording: async (callback, capture) => {
      if (capture) await capture({});
      completeRecording = callback;
      completions.push(callback);
      isRecording.value = true;
    },
    stopRecording: (_reason = 'manual', discard = false) => {
      if (!isRecording.value) return;
      isRecording.value = false;
      if (!discard) completeRecording({ blob: new Blob(['voice']), reason: 'manual' });
    },
  };
  const { useTranslationSession } = load('src/features/translation/composables/useTranslationSession.ts', {
    '@/shared/config': { BACKEND_URL: 'https://example.test' },
    '@/features/translation/api/translationApi': api,
    '@/features/translation/asr/tinyAsr': engine,
    '@/shared/audio/useAudioRecorder': { useAudioRecorder: (limits) => {
      assert.equal(limits.silenceDurationMs, 20_000);
      return recorder;
    } },
  }, { AbortController });
  let state;
  const renderer = vue.createRenderer({
    createComment: () => ({}), insert() {}, remove() {}, parentNode: () => null, nextSibling: () => null,
  });
  const app = renderer.createApp({ setup() { state = useTranslationSession(); return () => null; } });
  app.mount({});
  t.after(() => app.unmount());
  return {
    state, completions, unmount: () => app.unmount(),
    stopAutomatically() {
      isRecording.value = false;
      completeRecording({ blob: new Blob(['voice']), reason: 'silence' });
    },
  };
}

async function flush() {
  for (let i = 0; i < 10; i++) await Promise.resolve();
}

test('Russian exercise with browser transcription shows partial English and sends only the final transcript', async (t) => {
  const payloads = [];
  let release;
  class TinyAsr {
    constructor(onDraft) { this.onDraft = onDraft; }
    async start(language) { assert.equal(language, 'en'); }
    async capture() { this.onDraft('I compare'); }
    finish() { return new Promise((resolve) => { release = resolve; }); }
    dispose() {}
  }
  const h = mountSession(t, {
    fetchTranslationText: async (language) => { assert.equal(language, 'ru'); return source; },
    checkTranslationAnswer: async () => assert.fail('audio must stay on the device'),
    checkTranslationTranscript: async (exercise, transcription) => {
      payloads.push({ exercise, transcription });
      return { ...result, transcription };
    },
  }, { TinyAsr });
  await h.state.generateText();
  h.state.localTranscription.value = true;
  await h.state.startRecording();
  assert.equal(h.state.liveTranscript.value, 'I compare');
  h.state.finishRecording();
  assert.equal(h.state.isFinishingLocal.value, true);
  assert.deepEqual(payloads, []);
  release('I compare prices.');
  await flush();
  assert.deepEqual(payloads, [{ exercise: source, transcription: 'I compare prices.' }]);
});

test('a failed local transcript keeps the audio until the user explicitly chooses API', async (t) => {
  class TinyAsr {
    async start() {}
    async capture() {}
    async finish() { throw new Error('worker failed'); }
    dispose() {}
  }
  const uploaded = [];
  const h = mountSession(t, {
    fetchTranslationText: async () => source,
    checkTranslationTranscript: async () => assert.fail('no local transcript'),
    checkTranslationAnswer: async (_text, blob) => { uploaded.push(await blob.text()); return result; },
  }, { TinyAsr });
  await h.state.generateText();
  h.state.localTranscription.value = true;
  await h.state.startRecording();
  h.state.finishRecording();
  await flush();
  assert.deepEqual(uploaded, []);
  assert.equal(h.state.canSubmitRecording.value, false);
  assert.ok(h.state.recordedAudio.value);
  h.state.localTranscription.value = false;
  await h.state.submitRecording();
  assert.deepEqual(uploaded, ['voice']);
});

test('opening or reopening translation shows the start dialog without requesting text', async (t) => {
  let requests = 0;
  const api = {
    fetchTranslationText: async () => { requests++; return source; },
    checkTranslationAnswer: async () => result,
  };
  const first = mountSession(t, api);
  await flush();
  assert.equal(requests, 0);
  assert.equal(first.state.showStartDialog.value, true);
  assert.equal(first.state.isLoading.value, false);
  assert.equal(first.state.text.value, null);
  await first.state.generateText();
  assert.equal(requests, 1);
  assert.equal(first.state.showStartDialog.value, false);
  first.unmount();
  const second = mountSession(t, api);
  await flush();
  assert.equal(requests, 1);
  assert.equal(second.state.showStartDialog.value, true);
  assert.equal(second.state.text.value, null);
});

test('starting translation hides the dialog, shows loading and prevents duplicate requests', async (t) => {
  let requests = 0;
  let resolveText;
  const h = mountSession(t, {
    fetchTranslationText: () => {
      requests++;
      return new Promise((resolve) => { resolveText = resolve; });
    },
    checkTranslationAnswer: async () => result,
  });
  const pending = h.state.generateText();
  assert.equal(h.state.showStartDialog.value, false);
  assert.equal(h.state.isLoading.value, true);
  await h.state.generateText();
  assert.equal(requests, 1);
  resolveText(source);
  await pending;
  assert.equal(h.state.isLoading.value, false);
  assert.equal(h.state.text.value.id, source.id);
});

test('failed first text request leaves a visible error and allows an explicit retry', async (t) => {
  let attempts = 0;
  const h = mountSession(t, {
    fetchTranslationText: async () => {
      if (++attempts === 1) throw new Error('network');
      return source;
    },
    checkTranslationAnswer: async () => result,
  });
  await h.state.generateText();
  assert.equal(h.state.showStartDialog.value, false);
  assert.equal(h.state.isLoading.value, false);
  assert.equal(h.state.text.value, null);
  assert.ok(h.state.errorMessage.value);
  await h.state.generateText();
  assert.equal(attempts, 2);
  assert.equal(h.state.errorMessage.value, null);
  assert.equal(h.state.text.value.id, source.id);
});

test('voice answer shows checking state, retains source and displays backend result', async (t) => {
  let resolveAnswer;
  const h = mountSession(t, {
    fetchTranslationText: async () => source,
    checkTranslationAnswer: () => new Promise((resolve) => { resolveAnswer = resolve; }),
  });
  await h.state.generateText();
  await h.state.startRecording();
  h.state.finishRecording();
  assert.equal(h.state.isChecking.value, true);
  await h.state.generateText();
  assert.equal(h.state.text.value.language, 'ru');
  resolveAnswer(result);
  await flush();
  assert.equal(h.state.text.value.id, 17);
  assert.equal(h.state.answer.value.corrected_text, result.corrected_text);
  assert.equal(h.state.recordedAudio.value, null);
});

test('failed check keeps audio for retry; a new Russian exercise clears the previous answer', async (t) => {
  let attempts = 0;
  let nextId = source.id;
  const h = mountSession(t, {
    fetchTranslationText: async (language) => {
      assert.equal(language, 'ru');
      return { ...source, id: nextId++ };
    },
    checkTranslationAnswer: async () => {
      if (++attempts === 1) throw new Error('network');
      return result;
    },
  });
  await h.state.generateText();
  await h.state.startRecording();
  h.state.finishRecording();
  await flush();
  assert.ok(h.state.recordedAudio.value);
  assert.ok(h.state.errorMessage.value);
  await h.state.submitRecording();
  assert.equal(attempts, 2);
  assert.ok(h.state.answer.value);
  await h.state.generateText();
  assert.equal(h.state.text.value.id, source.id + 1);
  assert.equal(h.state.answer.value, null);
});

test('leaving the page aborts the request and ignores a late check result', async (t) => {
  let resolveAnswer;
  let signal;
  const h = mountSession(t, {
    fetchTranslationText: async () => source,
    checkTranslationAnswer: (_text, _audio, requestSignal) => {
      signal = requestSignal;
      return new Promise((resolve) => { resolveAnswer = resolve; });
    },
  });
  await h.state.generateText();
  await h.state.startRecording();
  h.state.finishRecording();
  h.unmount();
  assert.equal(signal.aborted, true);
  resolveAnswer(result);
  await flush();
  assert.equal(h.state.answer.value, null);
});

test('stop retains audio without submitting; the saved recording can be sent explicitly', async (t) => {
  let checks = 0;
  const h = mountSession(t, {
    fetchTranslationText: async () => source,
    checkTranslationAnswer: async () => { checks++; return result; },
  });
  await h.state.generateText();
  await h.state.startRecording();
  h.state.stopRecording();
  await flush();
  assert.equal(h.state.isRecording.value, false);
  assert.ok(h.state.recordedAudio.value);
  assert.equal(h.state.isChecking.value, false);
  assert.equal(checks, 0);
  await h.state.submitRecording();
  assert.equal(checks, 1);
  assert.ok(h.state.answer.value);
});

test('delete discards active or stopped audio and allows a fresh recording', async (t) => {
  for (const stopFirst of [false, true]) {
    let checks = 0;
    const h = mountSession(t, {
      fetchTranslationText: async () => source,
      checkTranslationAnswer: async () => { checks++; return result; },
    });
    await h.state.generateText();
    await h.state.startRecording();
    if (stopFirst) h.state.stopRecording();
    h.state.deleteRecording();
    assert.equal(h.state.isRecording.value, false);
    assert.equal(h.state.recordedAudio.value, null);
    assert.equal(h.state.errorMessage.value, null);
    assert.equal(h.state.text.value.id, source.id);
    await h.state.startRecording();
    // A late completion of the deleted recording must not restore or submit it.
    h.completions[0]({ blob: new Blob(['deleted']), reason: 'manual' });
    assert.equal(h.state.recordedAudio.value, null);
    assert.equal(checks, 0);
    h.state.finishRecording();
    await flush();
    assert.equal(checks, 1);
    assert.ok(h.state.answer.value);
  }
});

test('automatic stop still submits the recording', async (t) => {
  let checks = 0;
  const h = mountSession(t, {
    fetchTranslationText: async () => source,
    checkTranslationAnswer: async () => { checks++; return result; },
  });
  await h.state.generateText();
  await h.state.startRecording();
  h.stopAutomatically();
  await flush();
  assert.equal(checks, 1);
  assert.ok(h.state.answer.value);
});

test('deleting audio is disabled while its check is in progress', async (t) => {
  let resolveAnswer;
  const h = mountSession(t, {
    fetchTranslationText: async () => source,
    checkTranslationAnswer: () => new Promise((resolve) => { resolveAnswer = resolve; }),
  });
  await h.state.generateText();
  await h.state.startRecording();
  h.state.finishRecording();
  const pendingAudio = h.state.recordedAudio.value;
  h.state.deleteRecording();
  assert.equal(h.state.recordedAudio.value, pendingAudio);
  assert.equal(h.state.isChecking.value, true);
  resolveAnswer(result);
  await flush();
  assert.ok(h.state.answer.value);
});
