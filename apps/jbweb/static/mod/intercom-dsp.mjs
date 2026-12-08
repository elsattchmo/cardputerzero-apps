// Intercom audio helpers, shared by the AudioWorklet and the node tests. No DOM, no globals.

const BIAS = 0x84, CLIP = 32635;

// G.711 mu-law, identical to jbweb/ulaw.py.
export function ulawEncode(pcm) {
  const out = new Uint8Array(pcm.length);
  for (let i = 0; i < pcm.length; i++) {
    let s = pcm[i];
    const sign = s < 0 ? 0x80 : 0;
    s = Math.min(s < 0 ? -s : s, CLIP) + BIAS;
    const exp = Math.max(0, 31 - Math.clz32(s) - 7);
    const mant = (s >> (exp + 3)) & 0x0f;
    out[i] = ~(sign | (exp << 4) | mant) & 0xff;
  }
  return out;
}

export function ulawDecode(ul) {
  const out = new Int16Array(ul.length);
  for (let i = 0; i < ul.length; i++) {
    const u = ~ul[i] & 0xff;
    const exp = (u >> 4) & 7, mant = u & 0x0f;
    const s = (((mant << 3) + BIAS) << exp) - BIAS;
    out[i] = u & 0x80 ? -s : s;
  }
  return out;
}

export const toFloat = (pcm) => Float32Array.from(pcm, (s) => s / 32768);
export const toInt16 = (f) => Int16Array.from(f, (x) => Math.max(-32768, Math.min(32767, Math.round(x * 32767))));

// Linear-interpolation resampler that keeps its phase across chunks (AudioWorklet hands 128 samples at a time).
// Downsampling first averages each output's span, a cheap low-pass that keeps speech intelligible.
export class Resampler {
  constructor(from, to) {
    this.step = from / to;
    this.pos = 0;          // position of the next output sample, in input samples, relative to `prev`
    this.prev = 0;         // last input sample of the previous chunk (index -1)
  }

  process(input) {
    if (this.step === 1) return Float32Array.from(input);
    const out = [];
    const at = (i) => (i < 0 ? this.prev : input[i]);
    while (this.pos < input.length - 1 + 1e-9) {
      const i = Math.floor(this.pos), f = this.pos - i;
      let v;
      if (this.step > 1) {        // decimate: mean over the span ending here
        const lo = Math.max(-1, Math.ceil(this.pos - this.step + 1e-9));
        let sum = 0, n = 0;
        for (let k = lo; k <= i; k++) { sum += at(k); n++; }
        v = sum / n;
      } else {
        const a = at(i), b = i + 1 < input.length ? input[i + 1] : a;
        v = a + (b - a) * f;
      }
      out.push(v);
      this.pos += this.step;
    }
    this.pos -= input.length;
    if (input.length) this.prev = input[input.length - 1];
    return Float32Array.from(out);
  }
}

// The page runs its AudioContext at the call rate, so normally there is nothing to resample (null): the browser's
// own resampler, far better than ours, converts to and from the hardware rate.
export const resampler = (from, to) => (from === to ? null : new Resampler(from, to));

// Playout buffer in samples: waits for `targetMs` before playing (and after any underrun), never holds more
// than `maxMs` (late audio is dropped from the front, so delay can't grow on a bursty link).
export class JitterBuffer {
  // Adaptive: each underrun raises the target by 150 ms (to 2 s: bursty OT wireless stalls for seconds); 10 s of
  // clean playback lowers it by 50 ms (to targetMs). Wi-Fi delivers in bursts, so only audio beyond target + headroomMs is dropped. Time is samples pulled.
  constructor(rate, targetMs, headroomMs) {
    const n = (ms) => Math.round((rate * ms) / 1000);
    this.rate = rate;
    this.min = this.targetN = n(targetMs);
    this.ceil = n(2000);
    this.up = n(150);
    this.down = n(50);
    this.decayAfter = n(10000);
    this.headroom = n(headroomMs);
    this.clean = 0;          // samples played since the last underrun or target decay
    this.q = [];             // Float32Array chunks
    this.head = 0;           // read offset into q[0]
    this.size = 0;
    this.priming = true;
    this.underruns = 0;
    this.dropped = 0;
  }

  get target() { return Math.round((this.targetN / this.rate) * 1000); }

  push(chunk) {
    this.q.push(chunk);
    this.size += chunk.length;
    if (this.size > this.targetN + this.headroom) while (this.size > this.targetN) {
      const first = this.q[0], left = first.length - this.head;
      const cut = Math.min(left, this.size - this.targetN);
      this.head += cut;
      this.size -= cut;
      this.dropped += cut;
      if (this.head >= first.length) { this.q.shift(); this.head = 0; }
    }
    if (this.priming && this.size >= this.targetN) this.priming = false;
  }

  pull(n) {
    const out = new Float32Array(n);
    if (this.priming) return out;
    let o = 0;
    while (o < n && this.q.length) {
      const first = this.q[0], take = Math.min(n - o, first.length - this.head);
      out.set(first.subarray(this.head, this.head + take), o);
      o += take;
      this.head += take;
      this.size -= take;
      if (this.head >= first.length) { this.q.shift(); this.head = 0; }
    }
    if (o < n) {             // ran dry: the rest is silence, then wait for the target again
      this.priming = true;
      this.underruns++;
      this.targetN = Math.min(this.targetN + this.up, this.ceil);
      this.clean = 0;
    } else if ((this.clean += n) >= this.decayAfter) {
      this.targetN = Math.max(this.targetN - this.down, this.min);
      this.clean = 0;
    }
    return out;
  }
}

// Playback without AudioWorklet (browsers offer it only on secure pages): a ScriptProcessorNode with the same jitter
// buffer and resampler, behind the worklet's port interface ({type: "config" | "play" | "stats"}). Shared by the
// intercom and the camera page's Listen.
export function scriptNode(ctx, rate) {
  let callRate = rate, up = resampler(callRate, ctx.sampleRate);
  const jitter = new JitterBuffer(ctx.sampleRate, 150, 1500);
  const sp = ctx.createScriptProcessor(2 ** Math.round(Math.log2(ctx.sampleRate / 24)), 1, 1);   // about 40 ms
  const port = { onmessage: null };
  port.postMessage = (m) => {
    if (m.type === "config" && m.rate !== callRate) { callRate = m.rate; up = resampler(callRate, ctx.sampleRate); }
    else if (m.type === "play") { const f = toFloat(m.pcm); jitter.push(up ? up.process(f) : f); }
    else if (m.type === "stats" && port.onmessage)
      port.onmessage({ data: { type: "stats", bufferMs: Math.round((jitter.size / ctx.sampleRate) * 1000),
                               underruns: jitter.underruns, dropped: jitter.dropped,
                               target: jitter.target } });
  };
  sp.onaudioprocess = (e) => { const out = e.outputBuffer.getChannelData(0); out.set(jitter.pull(out.length)); };
  return { port, connect: (dest) => sp.connect(dest) };
}
