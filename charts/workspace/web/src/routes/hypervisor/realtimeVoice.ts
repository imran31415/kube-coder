import {
  createRealtimeSession,
  runRealtimeTool,
  type RealtimeProvider,
  type RealtimeSessionResponse,
} from '../../api/voiceSettings';

/**
 * Browser Realtime Voice controller for Walkie-Talkie (#1066, slice 2).
 *
 * Opt-in low-latency full-duplex voice mode supporting:
 * - **OpenAI Realtime** over WebRTC (`RTCPeerConnection` + `oai-events`
 *   DataChannel) using a short-lived ephemeral `client_secret` minted by
 *   `POST /api/voice/realtime/session`.
 * - **Gemini Live** over WebSocket using a constrained ephemeral token minted
 *   by the same endpoint.
 *
 * All workspace tool calls emitted by either Realtime model execute through
 * `POST /api/voice/realtime/tool`, keeping API keys and execution authority on
 * the workspace server. Any connection or permission failure surfaces cleanly
 * so Walkie-Talkie falls back to standard STT + Hypervisor turns.
 */

export type RealtimeState = 'idle' | 'connecting' | 'live' | 'tool' | 'error';

export interface RealtimeTranscriptEntry {
  id: string;
  role: 'user' | 'assistant' | 'tool';
  text: string;
}

export interface RealtimeCallbacks {
  onState: (state: RealtimeState, detail?: string) => void;
  onEntry: (entry: RealtimeTranscriptEntry) => void;
  onError: (message: string) => void;
}

function uint8ToBase64(bytes: Uint8Array): string {
  let bin = '';
  for (let i = 0; i < bytes.length; i++) bin += String.fromCharCode(bytes[i]);
  return btoa(bin);
}

function base64ToInt16(b64: string): Int16Array {
  const bin = atob(b64);
  const bytes = new Uint8Array(bin.length);
  for (let i = 0; i < bin.length; i++) bytes[i] = bin.charCodeAt(i);
  return new Int16Array(bytes.buffer, bytes.byteOffset, Math.floor(bytes.byteLength / 2));
}

function float32ToPcm16(input: Float32Array, inRate: number, outRate = 16000): Uint8Array {
  const ratio = inRate / outRate;
  const outLen = Math.max(1, Math.floor(input.length / ratio));
  const pcm = new Int16Array(outLen);
  for (let i = 0; i < outLen; i++) {
    const idx = Math.min(input.length - 1, Math.floor(i * ratio));
    const s = Math.max(-1, Math.min(1, input[idx]));
    pcm[i] = s < 0 ? s * 0x8000 : s * 0x7fff;
  }
  return new Uint8Array(pcm.buffer);
}

export class RealtimeVoiceClient {
  private cb: RealtimeCallbacks;
  private closed = false;
  private stream: MediaStream | null = null;
  private pc: RTCPeerConnection | null = null;
  private dc: RTCDataChannel | null = null;
  private audioEl: HTMLAudioElement | null = null;
  private ws: WebSocket | null = null;
  private audioCtx: AudioContext | null = null;
  private processor: ScriptProcessorNode | null = null;
  private nextPlayTime = 0;
  private seq = 0;
  private assistantBuf = '';

  constructor(callbacks: RealtimeCallbacks) {
    this.cb = callbacks;
  }

  private nextId(prefix: string): string {
    this.seq += 1;
    return `${prefix}-${this.seq}`;
  }

  async connect(provider?: RealtimeProvider): Promise<void> {
    this.closed = false;
    this.cb.onState('connecting', 'Minting ephemeral voice session…');
    try {
      const session = await createRealtimeSession(provider);
      if (this.closed) return;
      if (session.provider === 'gemini') {
        await this.connectGemini(session);
      } else {
        await this.connectOpenAI(session);
      }
    } catch (err) {
      if (this.closed) return;
      const msg = err instanceof Error ? err.message : 'Realtime voice failed to connect.';
      this.cb.onState('error', msg);
      this.cb.onError(msg);
      this.disconnect();
    }
  }

  private async connectOpenAI(session: RealtimeSessionResponse): Promise<void> {
    if (!session.client_secret || !session.sdp_url) {
      throw new Error('Server did not return OpenAI Realtime WebRTC credentials.');
    }
    if (typeof RTCPeerConnection === 'undefined' || !navigator.mediaDevices?.getUserMedia) {
      throw new Error('This browser does not support WebRTC microphone streaming.');
    }

    const stream = await navigator.mediaDevices.getUserMedia({
      audio: { echoCancellation: true, noiseSuppression: true, autoGainControl: true },
    });
    if (this.closed) {
      stream.getTracks().forEach((t) => t.stop());
      return;
    }
    this.stream = stream;

    const pc = new RTCPeerConnection();
    this.pc = pc;
    stream.getTracks().forEach((track) => pc.addTrack(track, stream));

    const audioEl = document.createElement('audio');
    audioEl.autoplay = true;
    this.audioEl = audioEl;
    pc.ontrack = (ev) => {
      audioEl.srcObject = ev.streams[0] ?? null;
    };

    const dc = pc.createDataChannel('oai-events');
    this.dc = dc;
    dc.onmessage = (ev) => {
      void this.handleOpenAIEvent(String(ev.data ?? ''));
    };
    dc.onopen = () => {
      if (!this.closed) this.cb.onState('live', `OpenAI Realtime · ${session.voice}`);
    };
    dc.onclose = () => {
      if (!this.closed) this.disconnect();
    };

    const offer = await pc.createOffer();
    await pc.setLocalDescription(offer);

    const sdpResp = await fetch(session.sdp_url, {
      method: 'POST',
      headers: {
        Authorization: `Bearer ${session.client_secret}`,
        'Content-Type': 'application/sdp',
      },
      body: offer.sdp ?? '',
    });
    if (!sdpResp.ok) {
      throw new Error(`OpenAI Realtime handshake failed (HTTP ${sdpResp.status}).`);
    }
    const answerSdp = await sdpResp.text();
    if (this.closed) return;
    await pc.setRemoteDescription({ type: 'answer', sdp: answerSdp });
    this.cb.onState('live', `OpenAI Realtime · ${session.voice}`);
  }

  private async handleOpenAIEvent(raw: string): Promise<void> {
    let ev: Record<string, unknown>;
    try {
      ev = JSON.parse(raw) as Record<string, unknown>;
    } catch {
      return;
    }
    const type = String(ev.type ?? '');
    if (type === 'conversation.item.input_audio_transcription.completed') {
      const text = String(ev.transcript ?? '').trim();
      if (text) this.cb.onEntry({ id: this.nextId('u'), role: 'user', text });
    } else if (type === 'response.audio_transcript.delta') {
      this.assistantBuf += String(ev.delta ?? '');
    } else if (type === 'response.audio_transcript.done') {
      const text = String(ev.transcript ?? this.assistantBuf).trim();
      this.assistantBuf = '';
      if (text) this.cb.onEntry({ id: this.nextId('a'), role: 'assistant', text });
    } else if (type === 'response.function_call_arguments.done') {
      const name = String(ev.name ?? '');
      const callId = String(ev.call_id ?? '');
      const rawArgs = ev.arguments;
      if (!name || !callId) return;
      this.cb.onState('tool', `Running ${name}…`);
      this.cb.onEntry({ id: this.nextId('t'), role: 'tool', text: `Tool: ${name}` });
      let output: Record<string, unknown>;
      try {
        output = await runRealtimeTool(name, rawArgs);
      } catch (err) {
        output = { ok: false, error: err instanceof Error ? err.message : 'Tool failed' };
      }
      if (this.closed) return;
      this.sendOpenAI({
        type: 'conversation.item.create',
        item: {
          type: 'function_call_output',
          call_id: callId,
          output: JSON.stringify(output),
        },
      });
      this.sendOpenAI({ type: 'response.create' });
      this.cb.onState('live');
    } else if (type === 'error') {
      const errObj = ev.error as Record<string, unknown> | undefined;
      const msg = typeof errObj?.message === 'string' ? errObj.message : 'Realtime voice error.';
      this.cb.onError(msg);
    }
  }

  private sendOpenAI(payload: Record<string, unknown>): void {
    if (this.dc && this.dc.readyState === 'open') {
      this.dc.send(JSON.stringify(payload));
    }
  }

  private async connectGemini(session: RealtimeSessionResponse): Promise<void> {
    if (!session.ephemeral_token || !session.ws_url) {
      throw new Error('Server did not return Gemini Live ephemeral credentials.');
    }
    if (typeof WebSocket === 'undefined' || !navigator.mediaDevices?.getUserMedia) {
      throw new Error('This browser does not support WebSocket microphone streaming.');
    }

    const stream = await navigator.mediaDevices.getUserMedia({
      audio: { echoCancellation: true, noiseSuppression: true, autoGainControl: true },
    });
    if (this.closed) {
      stream.getTracks().forEach((t) => t.stop());
      return;
    }
    this.stream = stream;

    const wsUrl = `${session.ws_url}?access_token=${encodeURIComponent(session.ephemeral_token)}`;
    const ws = new WebSocket(wsUrl);
    this.ws = ws;

    const AudioCtxCtor =
      window.AudioContext ||
      (window as unknown as { webkitAudioContext?: typeof AudioContext }).webkitAudioContext;
    const ctx = AudioCtxCtor ? new AudioCtxCtor() : null;
    this.audioCtx = ctx;

    ws.onopen = () => {
      if (this.closed) return;
      if (session.setup) {
        ws.send(JSON.stringify({ setup: session.setup }));
      }
      if (ctx) {
        const src = ctx.createMediaStreamSource(stream);
        const proc = ctx.createScriptProcessor(4096, 1, 1);
        this.processor = proc;
        proc.onaudioprocess = (ev) => {
          if (this.closed || ws.readyState !== WebSocket.OPEN) return;
          const samples = ev.inputBuffer.getChannelData(0);
          const pcm = float32ToPcm16(samples, ctx.sampleRate, 16000);
          ws.send(
            JSON.stringify({
              realtimeInput: {
                mediaChunks: [
                  { mimeType: 'audio/pcm;rate=16000', data: uint8ToBase64(pcm) },
                ],
              },
            }),
          );
        };
        src.connect(proc);
        proc.connect(ctx.destination);
      }
      this.cb.onState('live', `Gemini Live · ${session.voice}`);
    };

    ws.onmessage = (ev) => {
      void this.handleGeminiMessage(ev.data);
    };

    ws.onerror = () => {
      if (!this.closed) {
        this.cb.onError('Gemini Live connection failed.');
        this.disconnect();
      }
    };

    ws.onclose = () => {
      if (!this.closed) this.disconnect();
    };
  }

  private async handleGeminiMessage(raw: unknown): Promise<void> {
    let text = '';
    if (typeof raw === 'string') {
      text = raw;
    } else if (raw instanceof Blob) {
      text = await raw.text();
    } else {
      return;
    }
    let msg: Record<string, unknown>;
    try {
      msg = JSON.parse(text) as Record<string, unknown>;
    } catch {
      return;
    }

    const sc = msg.serverContent as Record<string, unknown> | undefined;
    if (sc) {
      const modelTurn = sc.modelTurn as { parts?: Array<Record<string, unknown>> } | undefined;
      for (const part of modelTurn?.parts ?? []) {
        if (typeof part.text === 'string' && part.text.trim()) {
          this.cb.onEntry({ id: this.nextId('a'), role: 'assistant', text: part.text.trim() });
        }
        const inline = part.inlineData as { mimeType?: string; data?: string } | undefined;
        if (inline?.data && inline.mimeType?.startsWith('audio/pcm')) {
          this.playPcm24k(inline.data);
        }
      }
    }

    const tc = msg.toolCall as {
      functionCalls?: Array<{ id?: string; name?: string; args?: unknown }>;
    } | undefined;
    if (tc?.functionCalls?.length) {
      const responses = [];
      for (const call of tc.functionCalls) {
        if (!call.name) continue;
        this.cb.onState('tool', `Running ${call.name}…`);
        this.cb.onEntry({ id: this.nextId('t'), role: 'tool', text: `Tool: ${call.name}` });
        let out: Record<string, unknown>;
        try {
          out = await runRealtimeTool(call.name, call.args ?? {});
        } catch (err) {
          out = { ok: false, error: err instanceof Error ? err.message : 'Tool failed' };
        }
        responses.push({
          id: call.id,
          name: call.name,
          response: out,
        });
      }
      if (!this.closed && this.ws && this.ws.readyState === WebSocket.OPEN) {
        this.ws.send(JSON.stringify({ toolResponse: { functionResponses: responses } }));
        this.cb.onState('live');
      }
    }
  }

  private playPcm24k(b64: string): void {
    const ctx = this.audioCtx;
    if (!ctx) return;
    try {
      const pcm = base64ToInt16(b64);
      const buf = ctx.createBuffer(1, pcm.length, 24000);
      const ch = buf.getChannelData(0);
      for (let i = 0; i < pcm.length; i++) ch[i] = pcm[i] / 0x8000;
      const src = ctx.createBufferSource();
      src.buffer = buf;
      src.connect(ctx.destination);
      const now = ctx.currentTime;
      const start = Math.max(now, this.nextPlayTime);
      src.start(start);
      this.nextPlayTime = start + buf.duration;
    } catch {
      /* ignore audio playback decode hiccup */
    }
  }

  disconnect(): void {
    this.closed = true;
    try {
      this.dc?.close();
    } catch {
      /* noop */
    }
    this.dc = null;
    try {
      this.pc?.close();
    } catch {
      /* noop */
    }
    this.pc = null;
    try {
      this.ws?.close();
    } catch {
      /* noop */
    }
    this.ws = null;
    if (this.processor) {
      try {
        this.processor.disconnect();
      } catch {
        /* noop */
      }
      this.processor = null;
    }
    if (this.audioCtx) {
      void this.audioCtx.close().catch(() => undefined);
      this.audioCtx = null;
    }
    if (this.audioEl) {
      this.audioEl.srcObject = null;
      this.audioEl = null;
    }
    if (this.stream) {
      this.stream.getTracks().forEach((t) => t.stop());
      this.stream = null;
    }
    this.nextPlayTime = 0;
    this.assistantBuf = '';
    this.cb.onState('idle');
  }
}
