const WORKLET_CODE = `
class Pcm16CaptureProcessor extends AudioWorkletProcessor {
  constructor() {
    super();
    this._buffer = new Int16Array(1600); // 100ms at 16kHz
    this._offset = 0;
    this._idleGateThreshold = 0.008;     // Suppresses room/shop hum while listening
    this._playbackGateThreshold = 0.055; // Higher gate while agent speaks (+ cooldown) to block speaker echo
    this._agentSpeaking = false;
    this._cooldownChunks = 0;
    this._hangoverChunks = 0;
    this._bargeInStreak = 0;
    this.port.onmessage = (ev) => {
      if (ev.data && typeof ev.data.agentSpeaking === "boolean") {
        if (this._agentSpeaking && !ev.data.agentSpeaking) {
          this._cooldownChunks = 3; // 300ms post-playback room-echo cooldown
        }
        this._agentSpeaking = ev.data.agentSpeaking;
        if (!this._agentSpeaking) {
          this._bargeInStreak = 0;
        }
      }
    };
  }

  process(inputs) {
    const input = inputs[0];
    if (!input || !input[0]) return true;
    const channel = input[0];
    let sumSq = 0;

    for (let i = 0; i < channel.length; i++) {
      const s = Math.max(-1, Math.min(1, channel[i]));
      sumSq += s * s;
      this._buffer[this._offset++] = s < 0 ? s * 0x8000 : s * 0x7fff;

      if (this._offset >= this._buffer.length) {
        const rms = Math.sqrt(sumSq / this._buffer.length);
        const echoGuardActive = this._agentSpeaking || this._cooldownChunks > 0;
        if (!this._agentSpeaking && this._cooldownChunks > 0) {
          this._cooldownChunks--;
        }

        let speechActive = true;
        if (echoGuardActive) {
          // Require 2 consecutive loud chunks (~200ms) during playback/tail so echo spikes don't false-barge-in
          if (rms >= this._playbackGateThreshold) {
            this._bargeInStreak++;
          } else {
            this._bargeInStreak = 0;
          }
          if (this._bargeInStreak >= 2) {
            this._hangoverChunks = 4;
          } else if (this._hangoverChunks > 0) {
            this._hangoverChunks--;
          } else {
            speechActive = false;
          }
        } else {
          if (rms >= this._idleGateThreshold) {
            this._hangoverChunks = 4; // ~400ms holdover so trailing syllables are never clipped
          } else if (this._hangoverChunks > 0) {
            this._hangoverChunks--;
          } else {
            speechActive = false;
          }
        }

        const chunk = speechActive ? this._buffer.slice(0) : new Int16Array(this._buffer.length);
        this.port.postMessage({ pcmBuffer: chunk.buffer, rms, speechActive }, [chunk.buffer]);
        this._offset = 0;
        sumSq = 0;
      }
    }
    return true;
  }
}
registerProcessor("pcm16-capture-processor", Pcm16CaptureProcessor);
`;

function arrayBufferToBase64(buffer: ArrayBuffer): string {
  const bytes = new Uint8Array(buffer);
  let binary = "";
  for (let i = 0; i < bytes.byteLength; i++) {
    binary += String.fromCharCode(bytes[i]);
  }
  return btoa(binary);
}

function base64ToInt16Array(b64: string): Int16Array {
  const binary = atob(b64);
  const bytes = new Uint8Array(binary.length);
  for (let i = 0; i < binary.length; i++) {
    bytes[i] = binary.charCodeAt(i);
  }
  return new Int16Array(bytes.buffer);
}

export class MicPcmStreamer {
  private audioCtx: AudioContext | null = null;
  private stream: MediaStream | null = null;
  private workletNode: AudioWorkletNode | null = null;
  private muted = false;

  async start(
    onPcmChunk: (pcmBase64: string) => void,
    onLevel?: (rms: number) => void
  ): Promise<void> {
    this.stream = await navigator.mediaDevices.getUserMedia({
      audio: {
        sampleRate: 16000,
        channelCount: 1,
        echoCancellation: true,
        noiseSuppression: true,
        autoGainControl: false,
      },
    });

    this.audioCtx = new AudioContext({ sampleRate: 16000 });
    const blob = new Blob([WORKLET_CODE], { type: "application/javascript" });
    const url = URL.createObjectURL(blob);
    await this.audioCtx.audioWorklet.addModule(url);
    URL.revokeObjectURL(url);

    const source = this.audioCtx.createMediaStreamSource(this.stream);
    this.workletNode = new AudioWorkletNode(this.audioCtx, "pcm16-capture-processor");

    this.workletNode.port.onmessage = (ev: MessageEvent<{ pcmBuffer: ArrayBuffer; rms: number }>) => {
      if (this.muted) {
        onLevel?.(0);
        return;
      }
      onLevel?.(Math.min(1, ev.data.rms * 4));
      onPcmChunk(arrayBufferToBase64(ev.data.pcmBuffer));
    };

    source.connect(this.workletNode);
  }

  setMuted(muted: boolean): void {
    this.muted = muted;
  }

  setAgentSpeaking(speaking: boolean): void {
    this.workletNode?.port.postMessage({ agentSpeaking: speaking });
  }

  async stop(): Promise<void> {
    this.workletNode?.disconnect();
    this.workletNode = null;
    this.stream?.getTracks().forEach((t) => t.stop());
    this.stream = null;
    if (this.audioCtx) {
      await this.audioCtx.close().catch(() => {});
      this.audioCtx = null;
    }
  }
}

export class PcmAudioPlayer {
  private audioCtx: AudioContext | null = null;
  private nextStartTime = 0;
  private activeSources = new Set<AudioBufferSourceNode>();
  private onSpeakingChange?: (speaking: boolean) => void;

  constructor(onSpeakingChange?: (speaking: boolean) => void) {
    this.onSpeakingChange = onSpeakingChange;
  }

  private ensureContext(sampleRate = 24000): AudioContext {
    if (!this.audioCtx || this.audioCtx.state === "closed") {
      this.audioCtx = new AudioContext({ sampleRate });
      this.nextStartTime = 0;
    }
    if (this.audioCtx.state === "suspended") {
      this.audioCtx.resume().catch(() => {});
    }
    return this.audioCtx;
  }

  enqueuePcmBase64(pcmBase64: string, sampleRate = 24000): void {
    const ctx = this.ensureContext(sampleRate);
    const int16 = base64ToInt16Array(pcmBase64);
    if (int16.length === 0) return;

    const float32 = new Float32Array(int16.length);
    for (let i = 0; i < int16.length; i++) {
      float32[i] = int16[i] / 32768;
    }

    const audioBuffer = ctx.createBuffer(1, float32.length, sampleRate);
    audioBuffer.copyToChannel(float32, 0);

    const source = ctx.createBufferSource();
    source.buffer = audioBuffer;
    source.connect(ctx.destination);

    const now = ctx.currentTime;
    if (this.nextStartTime < now) {
      this.nextStartTime = now + 0.015;
    }

    this.activeSources.add(source);
    this.onSpeakingChange?.(true);

    source.onended = () => {
      this.activeSources.delete(source);
      if (this.activeSources.size === 0) {
        this.onSpeakingChange?.(false);
      }
    };

    source.start(this.nextStartTime);
    this.nextStartTime += audioBuffer.duration;
  }

  /** Instant flush when retailer barges in mid-sentence. Returns remaining queued audio in ms. */
  flush(): number {
    const hadActive = this.activeSources.size > 0;
    const remainingMs =
      hadActive && this.audioCtx
        ? Math.max(0, Math.round((this.nextStartTime - this.audioCtx.currentTime) * 1000))
        : 0;
    for (const src of this.activeSources) {
      try {
        src.stop();
        src.disconnect();
      } catch {
        // Ignore already stopped sources
      }
    }
    this.activeSources.clear();
    if (this.audioCtx) {
      this.nextStartTime = this.audioCtx.currentTime;
    }
    this.onSpeakingChange?.(false);
    return remainingMs;
  }

  async close(): Promise<void> {
    this.flush();
    if (this.audioCtx) {
      await this.audioCtx.close().catch(() => {});
      this.audioCtx = null;
    }
  }
}
