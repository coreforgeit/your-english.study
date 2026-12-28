import type { TranslationLanguage } from '@/shared/translation';

// Unmodified upstream binaries and models. See the source and GPL notice in the mode selector.
const revision = '39021c5372df3d311c9968583c60331e03ab097b';
const assets = `https://raw.githubusercontent.com/dkaraush/tinyasr/${revision}/`;
type Wasm = { memory: WebAssembly.Memory } & Record<`tinyasr_${string}`, (...args: number[]) => number>;
type Word = { text: string; join?: boolean };
type RecognitionEvent = { type: 'commit' | 'replace'; words: Word[] } | { type: 'partial'; open: Word[]; tail: Word[] };
type Command = { type: 'load' | 'finish' | 'discard' } | { type: 'start'; language: TranslationLanguage }
  | { type: 'audio'; samples: Float32Array };

let wasm: Wasm;
let model = 0;
let session = 0;
let committed: Word[] = [];
let draft: Word[] = [];
const decoder = new TextDecoder();
const encoder = new TextEncoder();

async function loadAsset(path: string): Promise<ArrayBuffer> {
  const url = assets + path;
  const cache = await globalThis.caches?.open('translation-tinyasr-' + revision).catch(() => undefined);
  let response = await cache?.match(url).catch(() => undefined);
  if (!response) {
    response = await fetch(url);
    if (!response.ok) throw new Error('TinyASR asset unavailable');
    if (cache) await cache.put(url, response.clone()).catch(() => undefined);
  }
  if (!path.endsWith('.gz')) return response.arrayBuffer();
  const bytes = await response.arrayBuffer();
  const magic = new Uint8Array(bytes, 0, Math.min(2, bytes.byteLength));
  // Some hosts already decode gzip when serving the model.
  if (magic[0] !== 0x1f || magic[1] !== 0x8b) return bytes;
  return new Response(new Blob([bytes]).stream().pipeThrough(new DecompressionStream('gzip'))).arrayBuffer();
}

function withBytes<T>(bytes: Uint8Array, use: (pointer: number, length: number) => T): T {
  const pointer = wasm.tinyasr_alloc(bytes.byteLength);
  if (!pointer) throw new Error('TinyASR allocation failed');
  try {
    new Uint8Array(wasm.memory.buffer, pointer, bytes.byteLength).set(bytes);
    return use(pointer, bytes.byteLength);
  } finally {
    wasm.tinyasr_dealloc(pointer, bytes.byteLength);
  }
}

function readString(pointer: number): string {
  if (!pointer) throw new Error('TinyASR returned no result');
  const memory = new Uint8Array(wasm.memory.buffer);
  const end = memory.indexOf(0, pointer);
  if (end === -1) throw new Error('Invalid TinyASR result');
  return decoder.decode(memory.subarray(pointer, end));
}

async function load() {
  const [module, weights, vad] = await Promise.all([
    loadAsset('web/tinyasr.wasm'),
    loadAsset('models/en-ru-uk.tzf.gz'),
    loadAsset('models/silero_vad.onnx.gz'),
  ]);
  const { instance } = await WebAssembly.instantiate(module, { env: { now: () => performance.now() / 1000 } });
  wasm = instance.exports as unknown as Wasm;
  model = withBytes(new Uint8Array(weights), (data, size) =>
    withBytes(new Uint8Array(vad), (voice, voiceSize) =>
      withBytes(new Uint8Array(512), (error, capacity) =>
        wasm.tinyasr_load(data, size, voice, voiceSize, error, capacity))));
  if (!model) throw new Error('TinyASR model could not load');
}

function closeSession() {
  if (session) wasm.tinyasr_session_free(session);
  session = 0;
  committed = [];
  draft = [];
}

function applyEvents(pointer: number) {
  const events: RecognitionEvent[] = JSON.parse(readString(pointer));
  for (const event of events) {
    if (event.type === 'commit') {
      committed = committed.concat(event.words);
      draft = [];
    } else if (event.type === 'replace') {
      committed = event.words;
      draft = [];
    } else if (event.type === 'partial') {
      draft = event.open.concat(event.tail);
    }
  }
  return events.length > 0;
}

function asText(words: Word[]) {
  return words.map((word, index) => `${index && !word.join ? ' ' : ''}${word.text}`).join('').trim();
}

self.onmessage = async ({ data }: MessageEvent<Command>) => {
  try {
    if (data.type === 'load') {
      await load();
      self.postMessage({ type: 'ready' });
    } else if (data.type === 'start') {
      closeSession();
      session = withBytes(encoder.encode(data.language + '\0'), (language) =>
        withBytes(new Uint8Array(512), (error, capacity) =>
          wasm.tinyasr_session_new(model, language, wasm.tinyasr_clock(), 4, 0, error, capacity)));
      if (!session) throw new Error('TinyASR session could not start');
      self.postMessage({ type: 'started' });
    } else if (data.type === 'audio' && session) {
      if (withBytes(new Uint8Array(data.samples.buffer), (audio) =>
        applyEvents(wasm.tinyasr_session_push(session, audio, data.samples.length)))) {
        self.postMessage({ type: 'draft', text: asText(committed.concat(draft)) });
      }
    } else if (data.type === 'finish' && session) {
      applyEvents(wasm.tinyasr_session_finish(session));
      const text = asText(committed);
      closeSession();
      self.postMessage({ type: 'finished', text });
    } else if (data.type === 'discard') {
      closeSession();
    }
  } catch {
    closeSession();
    self.postMessage({ type: 'error' });
  }
};
