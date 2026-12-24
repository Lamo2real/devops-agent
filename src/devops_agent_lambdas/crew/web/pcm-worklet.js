// The microphone's sound as Amazon Transcribe wants it: 16-bit numbers, 16,000 a second, one
// channel, in pieces of a tenth of a second. Runs on the browser's audio thread, imports nothing.

const RATE = 16000;
const PIECE = RATE / 10;

const divisor = (a, b) => (b ? divisor(b, a % b) : a);

// Changes the rate of a stream of samples. It filters out what the lower rate can't hold;
// without that, high tones come back as noise in the middle of the speech.
export class Resampler {
  constructor(from, to = RATE, reach = 16) {
    const common = divisor(Math.round(from), to);
    this.up = to / common;                  // `up` samples come out for every `down` that go in
    this.down = Math.round(from) / common;
    this.cut = Math.min(1, this.up / this.down) * 0.94;
    this.side = this.up === this.down ? 0 : Math.ceil(reach / this.cut);
    this.filters = new Map();
    this.kept = new Float32Array(this.side); // silence before the first sample
    this.at = 0;                             // the next output sample, in 1/up of an input sample
  }

  filter(phase) {
    let weights = this.filters.get(phase);
    if (weights) return weights;
    weights = new Float32Array(this.side * 2);
    let sum = 0;
    for (let i = 0; i < weights.length; i++) {
      const x = i - this.side + 1 - phase / this.up;
      const angle = Math.PI * x * this.cut;
      const edge = Math.cos((Math.PI * x) / (2 * this.side));
      weights[i] = (x === 0 ? 1 : Math.sin(angle) / angle) * edge * edge;
      sum += weights[i];
    }
    for (let i = 0; i < weights.length; i++) weights[i] /= sum;
    this.filters.set(phase, weights);
    return weights;
  }

  push(input) {
    if (!this.side) return input.slice();
    const all = new Float32Array(this.kept.length + input.length);
    all.set(this.kept);
    all.set(input, this.kept.length);
    const out = [];
    let first = Math.floor(this.at / this.up);
    while (first + this.side * 2 <= all.length) {
      const weights = this.filter(this.at % this.up);
      let sum = 0;
      for (let i = 0; i < weights.length; i++) sum += all[first + i] * weights[i];
      out.push(sum);
      this.at += this.down;
      first = Math.floor(this.at / this.up);
    }
    const used = Math.min(first, all.length);
    this.kept = all.slice(used);
    this.at -= used * this.up;
    return Float32Array.from(out);
  }
}

// Little-endian 16-bit numbers, whatever the computer uses itself.
export function pcm16(samples) {
  const view = new DataView(new ArrayBuffer(samples.length * 2));
  samples.forEach((x, i) => {
    const s = Math.max(-1, Math.min(1, x));
    view.setInt16(i * 2, Math.round(s < 0 ? s * 0x8000 : s * 0x7fff), true);
  });
  return view.buffer;
}

if (globalThis.registerProcessor) {
  registerProcessor("pcm", class extends AudioWorkletProcessor {
    constructor() {
      super();
      this.resampler = new Resampler(sampleRate);
      this.piece = new Float32Array(PIECE);
      this.filled = 0;
    }

    process([channels]) {
      if (!channels.length) return true; // the microphone gives nothing just now
      for (const sample of this.resampler.push(channels[0])) {
        this.piece[this.filled++] = sample;
        if (this.filled < PIECE) continue;
        this.filled = 0;
        const level = Math.sqrt(this.piece.reduce((sum, x) => sum + x * x, 0) / PIECE);
        const pcm = pcm16(this.piece);
        this.port.postMessage({ pcm, level }, [pcm]);
      }
      return true;
    }
  });
}
