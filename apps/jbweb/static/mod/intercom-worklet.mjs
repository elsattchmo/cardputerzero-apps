// AudioWorklet for the intercom page. Mic in: posted as 20 ms Int16 frames at the call rate (only while `send` is on).
// Speaker out: Int16 frames at the call rate, played via a jitter buffer. The page runs the context at the call rate,
// so neither direction resamples here unless the browser ignored that rate.
import { resampler, JitterBuffer, toFloat, toInt16 } from "./intercom-dsp.mjs";

class Intercom extends AudioWorkletProcessor {
  constructor() {
    super();
    this.rate = 8000;
    this.send = false;
    this.setup();
    this.port.onmessage = (e) => {
      const m = e.data;
      if (m.type === "config") {
        if (m.rate !== this.rate) { this.rate = m.rate; this.setup(); }
        this.send = !!m.send;
      } else if (m.type === "play") {
        const f = toFloat(m.pcm);
        this.jitter.push(this.up ? this.up.process(f) : f);
      } else if (m.type === "stats") {
        const t = currentTime, played = this.played;   // how fast the speaker really takes samples
        const playHz = this.statT !== undefined && t > this.statT ? Math.round((played - this.statPlayed) / (t - this.statT)) : 0;
        this.statT = t;
        this.statPlayed = played;
        this.port.postMessage({ type: "stats", bufferMs: Math.round((this.jitter.size / sampleRate) * 1000),
                                underruns: this.jitter.underruns, dropped: this.jitter.dropped,
                                target: this.jitter.target, playHz });
      }
    };
  }

  setup() {
    this.down = resampler(sampleRate, this.rate);
    this.up = resampler(this.rate, sampleRate);
    this.jitter = new JitterBuffer(sampleRate, 150, 1500);
    this.frame = new Float32Array(this.rate / 50);
    this.fill = 0;
  }

  process(inputs, outputs) {
    const mic = inputs[0] && inputs[0][0];
    if (mic && this.send) {
      const y = this.down ? this.down.process(mic) : mic;
      for (let i = 0; i < y.length; i++) {
        this.frame[this.fill++] = y[i];
        if (this.fill === this.frame.length) {
          const pcm = toInt16(this.frame);
          this.port.postMessage({ type: "mic", pcm }, [pcm.buffer]);
          this.fill = 0;
        }
      }
    }
    const out = outputs[0];
    if (out && out[0]) {
      const y = this.jitter.pull(out[0].length);
      this.played = (this.played || 0) + y.length;
      for (const ch of out) ch.set(y);
    }
    return true;
  }
}

registerProcessor("jbw-intercom", Intercom);
