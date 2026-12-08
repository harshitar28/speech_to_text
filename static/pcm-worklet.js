// AudioWorklet: converts mic audio (usually 44.1/48 kHz float32) into
// 16 kHz mono 16-bit PCM chunks of ~100 ms, as required by Gemini Live.
class PcmDownsampler extends AudioWorkletProcessor {
  constructor() {
    super();
    this.ratio = sampleRate / 16000;
    this.pos = 0;
    this.buf = new Int16Array(1600); // 100 ms @ 16 kHz
    this.len = 0;
  }

  process(inputs) {
    const ch = inputs[0] && inputs[0][0];
    if (!ch) return true;
    let rms = 0;
    while (this.pos < ch.length) {
      const s = Math.max(-1, Math.min(1, ch[Math.floor(this.pos)]));
      rms += s * s;
      this.buf[this.len++] = s < 0 ? s * 0x8000 : s * 0x7fff;
      if (this.len === this.buf.length) {
        this.port.postMessage(this.buf.buffer.slice(0));
        this.len = 0;
      }
      this.pos += this.ratio;
    }
    this.pos -= ch.length;
    this.port.postMessage({ level: Math.sqrt(rms / ch.length) });
    return true;
  }
}
registerProcessor("pcm-downsampler", PcmDownsampler);
