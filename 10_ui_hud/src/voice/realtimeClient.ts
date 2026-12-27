export interface RealtimeCallbacks {
  onStatus: (status: "connecting" | "live" | "stopped" | "error", detail?: string) => void;
  onSpeaking: (active: boolean) => void;
  onTranscript: (role: "user" | "sprite", text: string) => void;
  onTheme?: (theme: "spiderman" | "stark" | "obsidian") => void;
  onVoiceChange?: (preset: string) => void;
}

function resampleLinear(input: Float32Array, fromRate: number, toRate: number): Float32Array {
  if (fromRate === toRate || input.length === 0) return input;
  const ratio = fromRate / toRate;
  const outLen = Math.max(1, Math.round(input.length / ratio));
  const out = new Float32Array(outLen);
  for (let i = 0; i < outLen; i += 1) {
    const pos = i * ratio;
    const idx = Math.floor(pos);
    const frac = pos - idx;
    const a = input[idx] ?? 0;
    const b = input[Math.min(idx + 1, input.length - 1)] ?? a;
    out[i] = a + (b - a) * frac;
  }
  return out;
}

function pcm16ToBase64(float32: Float32Array): string {
  const buf = new ArrayBuffer(float32.length * 2);
  const view = new DataView(buf);
  for (let i = 0; i < float32.length; i += 1) {
    const s = Math.max(-1, Math.min(1, float32[i]));
    view.setInt16(i * 2, s < 0 ? s * 0x8000 : s * 0x7fff, true);
  }
  const bytes = new Uint8Array(buf);
  let bin = "";
  for (let i = 0; i < bytes.length; i += 1) bin += String.fromCharCode(bytes[i]);
  return btoa(bin);
}

function base64ToFloat32(b64: string): Float32Array<ArrayBuffer> {
  const bin = atob(b64);
  const bytes = new Uint8Array(bin.length);
  for (let i = 0; i < bin.length; i += 1) bytes[i] = bin.charCodeAt(i);
  const view = new DataView(bytes.buffer);
  const count = Math.floor(bytes.byteLength / 2);
  const out = new Float32Array(new ArrayBuffer(count * 4));
  for (let i = 0; i < count; i += 1) out[i] = view.getInt16(i * 2, true) / 0x8000;
  return out;
}

export class RealtimeVoiceClient {
  private ws: WebSocket | null = null;
  private stream: MediaStream | null = null;
  private inCtx: AudioContext | null = null;
  private outCtx: AudioContext | null = null;
  private processor: ScriptProcessorNode | null = null;
  private silentGain: GainNode | null = null;
  private sources: AudioBufferSourceNode[] = [];
  private nextStart = 0;
  private active = false;
  private framesSent = 0;

  async start(provider: "gemini" | "openai", voice: string, cb: RealtimeCallbacks): Promise<void> {
    this.stop();
    this.active = true;
    this.framesSent = 0;
    cb.onStatus("connecting", `Connecting to ${provider === "gemini" ? "Gemini Live" : "OpenAI Realtime"}...`);

    // Unlock AudioContexts inside the user click gesture so Edge --app never leaves them suspended
    const expectedInRate = provider === "gemini" ? 16000 : 24000;
    try {
      this.inCtx = new AudioContext({ sampleRate: expectedInRate });
      void this.inCtx.resume();
    } catch {
      this.inCtx = new AudioContext();
      void this.inCtx.resume();
    }
    this.outCtx = new AudioContext({ sampleRate: 24000 });
    void this.outCtx.resume();

    const proto = window.location.protocol === "https:" ? "wss:" : "ws:";
    const ws = new WebSocket(
      `${proto}//${window.location.host}/ws/realtime?provider=${encodeURIComponent(provider)}&voice=${encodeURIComponent(voice)}`,
    );
    this.ws = ws;

    ws.onmessage = (ev) => {
      try {
        const msg = JSON.parse(String(ev.data));
        if (msg.type === "ready") {
          cb.onStatus("live", `${provider === "gemini" ? "Gemini Live" : "OpenAI Realtime"} active`);
          void this.beginMic(Number(msg.input_sample_rate || 16000), cb);
        } else if (msg.type === "audio" && msg.pcm16) {
          this.playChunk(String(msg.pcm16), Number(msg.sample_rate || 24000), cb);
        } else if (msg.type === "interrupted") {
          this.flushAudio(cb);
        } else if (msg.type === "transcript" && msg.text) {
          cb.onTranscript(msg.role === "user" ? "user" : "sprite", String(msg.text));
        } else if (msg.type === "theme" && msg.theme) {
          cb.onTheme?.(String(msg.theme) as "spiderman" | "stark" | "obsidian");
        } else if (msg.type === "voice_change" && msg.voice_change?.preset) {
          cb.onVoiceChange?.(String(msg.voice_change.preset));
        } else if (msg.type === "error") {
          cb.onStatus("error", String(msg.message || "Realtime error"));
          this.stop();
        }
      } catch {
        // Ignore malformed frames
      }
    };
    ws.onerror = () => {
      if (this.active) cb.onStatus("error", "WebSocket connection failed");
    };
    ws.onclose = () => {
      if (this.active) {
        this.active = false;
        cb.onSpeaking(false);
        cb.onStatus("stopped");
      }
    };
  }

  private async beginMic(targetRate: number, cb: RealtimeCallbacks): Promise<void> {
    try {
      const stream = await navigator.mediaDevices.getUserMedia({
        audio: { echoCancellation: true, noiseSuppression: true, autoGainControl: true, channelCount: 1 },
      });
      this.stream = stream;
      const inCtx = this.inCtx ?? new AudioContext({ sampleRate: targetRate });
      this.inCtx = inCtx;
      if (inCtx.state === "suspended") await inCtx.resume();
      const src = inCtx.createMediaStreamSource(stream);
      const proc = inCtx.createScriptProcessor(2048, 1, 1);
      // Zero-gain sink keeps ScriptProcessor ticking without looping raw mic audio back into speakers/AEC
      const silent = inCtx.createGain();
      silent.gain.value = 0;
      this.processor = proc;
      this.silentGain = silent;
      proc.onaudioprocess = (e) => {
        if (!this.active || !this.ws || this.ws.readyState !== WebSocket.OPEN) return;
        const raw = e.inputBuffer.getChannelData(0);
        const resampled = resampleLinear(raw, inCtx.sampleRate, targetRate);
        const pcm16 = pcm16ToBase64(resampled);
        this.ws.send(JSON.stringify({ type: "audio", pcm16, sample_rate: targetRate }));
        this.framesSent += 1;
      };
      src.connect(proc);
      proc.connect(silent);
      silent.connect(inCtx.destination);
    } catch (err) {
      cb.onStatus("error", `Mic denied or unavailable: ${String(err)}`);
      this.stop();
    }
  }

  private playChunk(b64: string, sampleRate: number, cb: RealtimeCallbacks): void {
    if (!this.outCtx) this.outCtx = new AudioContext({ sampleRate });
    const ctx = this.outCtx;
    if (ctx.state === "suspended") void ctx.resume();
    const samples = base64ToFloat32(b64);
    const buffer = ctx.createBuffer(1, samples.length, sampleRate);
    buffer.copyToChannel(samples, 0);
    const node = ctx.createBufferSource();
    node.buffer = buffer;
    node.connect(ctx.destination);
    const startAt = Math.max(ctx.currentTime, this.nextStart);
    this.nextStart = startAt + buffer.duration;
    this.sources.push(node);
    cb.onSpeaking(true);
    node.onended = () => {
      this.sources = this.sources.filter((s) => s !== node);
      if (this.sources.length === 0) cb.onSpeaking(false);
    };
    node.start(startAt);
  }

  flushAudio(cb: RealtimeCallbacks): void {
    for (const src of this.sources) {
      try {
        src.stop();
      } catch {
        // Ignore already-ended nodes
      }
    }
    this.sources = [];
    if (this.outCtx) this.nextStart = this.outCtx.currentTime;
    cb.onSpeaking(false);
  }

  stop(): void {
    this.active = false;
    for (const src of this.sources) {
      try {
        src.stop();
      } catch {
        // Ignore
      }
    }
    this.sources = [];
    this.processor?.disconnect();
    this.processor = null;
    this.silentGain?.disconnect();
    this.silentGain = null;
    this.stream?.getTracks().forEach((t) => t.stop());
    this.stream = null;
    void this.inCtx?.close();
    this.inCtx = null;
    void this.outCtx?.close();
    this.outCtx = null;
    this.nextStart = 0;
    if (this.ws && this.ws.readyState === WebSocket.OPEN) {
      try {
        this.ws.send(JSON.stringify({ type: "stop" }));
      } catch {
        // Ignore
      }
      this.ws.close();
    }
    this.ws = null;
  }
}
