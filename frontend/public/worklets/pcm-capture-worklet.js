/**
 * Captura de microfone para a voz ao vivo (Parte 3) — AudioWorklet.
 *
 * Converte o áudio Float32 do microfone para PCM16 little-endian mono
 * 16 kHz (formato que o backend espera no WebSocket /ws/voice) e posta
 * chunks de ~32 ms (512 amostras) como ArrayBuffer transferível.
 *
 * Reamostragem: se o AudioContext já roda a 16 kHz, os samples passam
 * direto; senão (o comum: 44,1/48 kHz) faz downsample LINEAR simples
 * com fase contínua entre blocos — qualidade suficiente para voz e sem
 * dependência. Não há gravação nem persistência: os chunks só existem
 * em memória até o postMessage.
 *
 * processorOptions: { targetSampleRate?: number, chunkSamples?: number }
 */
class PcmCaptureProcessor extends AudioWorkletProcessor {
  constructor(options) {
    super();
    const opts = (options && options.processorOptions) || {};
    this._targetRate = opts.targetSampleRate || 16000;
    this._chunkSamples = opts.chunkSamples || 512;
    // Razão entrada/saída (ex.: 48000/16000 = 3). `sampleRate` é o
    // global do AudioWorkletGlobalScope (taxa do AudioContext).
    this._ratio = sampleRate / this._targetRate;
    // Buffer de entrada pendente + posição fracionária do próximo
    // sample de saída dentro dele (fase contínua entre blocos).
    this._pending = new Float32Array(0);
    this._nextPos = 0;
    this._out = new Int16Array(this._chunkSamples);
    this._outIndex = 0;

    this.port.onmessage = (event) => {
      if (event.data && event.data.type === "flush") this._flush();
    };
  }

  _pushSample(value) {
    const clamped = Math.max(-1, Math.min(1, value));
    // Float32 [-1, 1] -> PCM16: -1 vira -32768, +1 vira 32767.
    this._out[this._outIndex] =
      clamped < 0 ? clamped * 32768 : clamped * 32767;
    this._outIndex += 1;
    if (this._outIndex >= this._chunkSamples) this._flush();
  }

  _flush() {
    if (this._outIndex === 0) return;
    const chunk =
      this._outIndex === this._chunkSamples
        ? this._out
        : this._out.slice(0, this._outIndex);
    // Transferível: o buffer muda de dono, sem cópia nem retenção aqui.
    this.port.postMessage(chunk.buffer, [chunk.buffer]);
    this._out = new Int16Array(this._chunkSamples);
    this._outIndex = 0;
  }

  process(inputs) {
    const channel = inputs[0] && inputs[0][0];
    if (!channel || channel.length === 0) return true;

    if (this._ratio === 1) {
      // Contexto já em 16 kHz: conversão direta, sem reamostrar.
      for (let i = 0; i < channel.length; i += 1) {
        this._pushSample(channel[i]);
      }
      return true;
    }

    // Downsample linear: junta o bloco ao pendente e interpola na
    // posição fracionária, avançando `ratio` por sample de saída.
    const merged = new Float32Array(this._pending.length + channel.length);
    merged.set(this._pending, 0);
    merged.set(channel, this._pending.length);

    let pos = this._nextPos;
    // Precisa de floor(pos) e floor(pos)+1 dentro do buffer.
    while (pos + 1 < merged.length) {
      const index = Math.floor(pos);
      const fraction = pos - index;
      const value =
        merged[index] * (1 - fraction) + merged[index + 1] * fraction;
      this._pushSample(value);
      pos += this._ratio;
    }

    // Descarta o já consumido, mantendo a fase para o próximo bloco.
    const consumed = Math.floor(pos);
    this._pending = merged.slice(consumed);
    this._nextPos = pos - consumed;
    return true;
  }
}

registerProcessor("pcm-capture", PcmCaptureProcessor);
