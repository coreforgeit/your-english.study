// Web Audio supplies mono samples at the context rate. Accumulate time-weighted
// averages at 16 kHz and transfer batches to the recognizer.
class PcmCapture extends AudioWorkletProcessor {
  constructor() {
    super();
    this.buffer = new Float32Array(1600);
    this.length = 0;
    this.remaining = sampleRate;
    this.sum = 0;
    this.finished = false;
    this.port.onmessage = () => {
      this.finished = true;
      this.flush();
      this.port.postMessage(null);
    };
  }

  flush() {
    if (!this.length) return;
    const samples = this.buffer.slice(0, this.length);
    this.length = 0;
    this.port.postMessage(samples, [samples.buffer]);
  }

  process(inputs) {
    if (this.finished) return false;
    const channel = inputs[0]?.[0];
    if (!channel) return true;
    for (const value of channel) {
      let available = 16000;
      while (available >= this.remaining) {
        this.sum += value * this.remaining;
        available -= this.remaining;
        this.buffer[this.length++] = this.sum / sampleRate;
        this.sum = 0;
        this.remaining = sampleRate;
        if (this.length === this.buffer.length) this.flush();
      }
      this.sum += value * available;
      this.remaining -= available;
    }
    return true;
  }
}

registerProcessor('translation-pcm', PcmCapture);
