import workletUrl from './pcmCapture.worklet.js?url&no-inline';
import type { TranslationLanguage } from '@/shared/translation';

type Reply = { type: 'ready' | 'started' | 'error' } | { type: 'draft' | 'finished'; text: string };

export class TinyAsr {
  private readonly worker = new Worker(new URL('./tinyAsr.worker.ts', import.meta.url), { type: 'module' });
  private pending?: { resolve: (message: Reply) => void; reject: (error: Error) => void };
  private ready = false;
  private closed = false;

  constructor(private readonly onDraft: (text: string) => void) {
    this.worker.onmessage = ({ data }: MessageEvent<Reply>) => {
      if (data.type === 'draft') this.onDraft(data.text);
      else if (data.type === 'error') this.dispose();
      else this.pending?.resolve(data);
    };
    this.worker.onerror = () => this.dispose();
    this.worker.onmessageerror = () => this.dispose();
  }

  get failed() { return this.closed; }

  private request(message: { type: string; language?: TranslationLanguage }, timeout: number): Promise<Reply> {
    if (this.closed || this.pending) return Promise.reject(new Error('TinyASR unavailable'));
    return new Promise<Reply>((resolve, reject) => {
      const timer = setTimeout(() => this.dispose(), timeout);
      const clear = () => { clearTimeout(timer); this.pending = undefined; };
      this.pending = {
        resolve: (reply) => { clear(); resolve(reply); },
        reject: (error) => { clear(); reject(error); },
      };
      try { this.worker.postMessage(message); } catch { this.dispose(); }
    });
  }

  async start(language: TranslationLanguage) {
    if (!this.ready) {
      await this.request({ type: 'load' }, 120_000);
      this.ready = true;
    }
    await this.request({ type: 'start', language }, 15_000);
  }

  async capture(source: MediaStreamAudioSourceNode) {
    const context = source.context as AudioContext;
    if (!context.audioWorklet) throw new Error('AudioWorklet unavailable');
    await context.audioWorklet.addModule(workletUrl);
    if (context.state === 'suspended') await context.resume();
    const node = new AudioWorkletNode(context, 'translation-pcm', { channelCount: 1, channelCountMode: 'explicit' });
    let acknowledge: (() => void) | undefined;
    node.port.onmessage = ({ data }: MessageEvent<Float32Array | null>) => {
      if (data === null) acknowledge?.();
      else if (!this.closed) this.worker.postMessage({ type: 'audio', samples: data }, [data.buffer]);
    };
    node.onprocessorerror = () => { this.dispose(); acknowledge?.(); };
    source.connect(node);
    node.connect(context.destination);
    return async (discard: boolean) => {
      if (!discard && !this.closed) {
        await new Promise<void>((resolve) => {
          const timeout = setTimeout(() => { this.dispose(); resolve(); }, 1000);
          acknowledge = () => { clearTimeout(timeout); resolve(); };
          node.port.postMessage('finish');
        });
      }
      node.disconnect();
      node.port.close();
    };
  }

  async finish(): Promise<string> {
    const result = await this.request({ type: 'finish' }, 60_000);
    if (result.type !== 'finished') throw new Error('TinyASR did not finish');
    return result.text;
  }

  discard() {
    if (!this.closed) this.worker.postMessage({ type: 'discard' });
  }

  dispose() {
    if (this.closed) return;
    this.closed = true;
    this.worker.terminate();
    this.pending?.reject(new Error('TinyASR stopped'));
  }
}
