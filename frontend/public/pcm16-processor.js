// Samples are written straight into a preallocated Int16Array: boxing every
// sample into a JS array and splicing it ran on the audio thread, where an
// overrun is a dropped render quantum.
//
// Do not fold the emit back into a single check after the loop. The chunk has
// to be flushed inline, every time it fills, or a render quantum larger than
// SAMPLES_NEEDED leaves a backlog that grows for the whole call: the previous
// one-emit-per-process() version emitted 30 chunks where this one emits 76
// over 30 blocks of 4096 samples. 128-sample quanta hide it; larger ones do
// not, and the two versions are byte-identical whenever it is hidden.
const SAMPLES_NEEDED = 1600; // ~100ms at 16kHz
class PCM16Processor extends AudioWorkletProcessor {
  constructor() {
    super();
    this._chunk = new Int16Array(SAMPLES_NEEDED);
    this._filled = 0;
  }
  process(inputs) {
    const input = inputs[0];
    if (!input || !input[0]) return true;
    const float32 = input[0];
    for (let i = 0; i < float32.length; i++) {
      const s = Math.max(-1, Math.min(1, float32[i]));
      this._chunk[this._filled++] = s < 0 ? s * 0x8000 : s * 0x7fff;
      if (this._filled === SAMPLES_NEEDED) {
        const full = this._chunk;
        this._chunk = new Int16Array(SAMPLES_NEEDED);
        this._filled = 0;
        this.port.postMessage(full.buffer, [full.buffer]);
      }
    }
    return true;
  }
}
registerProcessor('pcm16-processor', PCM16Processor);
