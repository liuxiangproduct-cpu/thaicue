// AudioWorkletProcessor: downsamples tab audio to 16kHz Int16 PCM with lightweight VAD chunking.
class ThaiCuePcmProcessor extends AudioWorkletProcessor {
  constructor() {
    super();
    this.targetRate = 16000;
    this.ratio = sampleRate / this.targetRate;
    this.readPos = 0;
    this.buffer = [];
    this.hasSpeech = false;
    this.silenceSamples = 0;
    this.minSpeechSamples = 16000 * 0.9;   // 0.9s minimum chunk before pause cut
    this.maxChunkSamples = 16000 * 2.4;    // 2.4s max chunk for snappy low-latency subtitles
    this.silenceCutSamples = 16000 * 0.28; // 280ms breath pause triggers immediate flush
    this.rmsThreshold = 0.008;
    this.noiseFloor = 0.004;
  }

  _flush() {
    if (!this.buffer.length) return;
    const pcm = new Int16Array(this.buffer.length);
    for (let i = 0; i < this.buffer.length; i++) {
      const s = Math.max(-1, Math.min(1, this.buffer[i]));
      pcm[i] = s < 0 ? s * 0x8000 : s * 0x7fff;
    }
    const trailingSilenceMs = Math.round((this.silenceSamples / this.targetRate) * 1000);
    this.port.postMessage(
      { type: "PCM_CHUNK", pcmBuffer: pcm.buffer, trailingSilenceMs },
      [pcm.buffer]
    );
    this.buffer = [];
    this.hasSpeech = false;
    this.silenceSamples = 0;
  }

  process(inputs) {
    const input = inputs[0];
    if (!input || !input.length) return true;
    const ch0 = input[0];
    const ch1 = input.length > 1 ? input[1] : null;
    if (!ch0 || !ch0.length) return true;

    let sumSq = 0;
    let outCount = 0;
    while (this.readPos < ch0.length) {
      const idx = Math.floor(this.readPos);
      const sample = ch1 ? 0.5 * (ch0[idx] + ch1[idx]) : ch0[idx];
      sumSq += sample * sample;
      outCount++;
      if (this.hasSpeech || Math.abs(sample) >= this.rmsThreshold) {
        this.buffer.push(sample);
      }
      this.readPos += this.ratio;
    }
    this.readPos -= ch0.length;

    const rms = outCount > 0 ? Math.sqrt(sumSq / outCount) : 0;
    // Track adaptive background music floor so brief vocal pauses still flush on TikTok.
    if (rms < this.noiseFloor) {
      this.noiseFloor = this.noiseFloor * 0.92 + rms * 0.08;
    } else {
      this.noiseFloor = Math.min(0.035, this.noiseFloor * 0.995 + rms * 0.005);
    }
    const activeThreshold = Math.max(this.rmsThreshold, this.noiseFloor * 1.65);
    if (rms >= activeThreshold) {
      this.hasSpeech = true;
      this.silenceSamples = 0;
    } else if (this.hasSpeech) {
      this.silenceSamples += outCount;
    }

    if (this.hasSpeech) {
      const reachedMax = this.buffer.length >= this.maxChunkSamples;
      const reachedPause =
        this.buffer.length >= this.minSpeechSamples &&
        this.silenceSamples >= this.silenceCutSamples;
      if (reachedMax || reachedPause) {
        this._flush();
      }
    } else if (this.buffer.length > 16000) {
      this.buffer = [];
    }
    return true;
  }
}

registerProcessor("thaicue-pcm-processor", ThaiCuePcmProcessor);
