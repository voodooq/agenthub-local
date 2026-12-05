/**
 * 浏览器端纯内存 16kHz 单声道 PCM WAV 录音器与重采样工具
 * - 免除宿主机 ffmpeg 依赖，直接生成标准 44 字节 RIFF WAV Blob
 * - 实时计算归一化音量振幅（0..1）供声波 UI 渲染
 */

export interface VoiceRecorderOptions {
  /** 实时音量回调（0 ~ 1） */
  onLevel?: (level: number) => void;
  /** 最长录制时长（秒，默认 60 秒） */
  maxDurationSec?: number;
  /** 达到最长录制时长自动触发回调 */
  onMaxDurationReached?: () => void;
}

export interface VoiceRecorderController {
  stop: () => Promise<Blob>;
  cancel: () => void;
}

const TARGET_SAMPLE_RATE = 16000;

/**
 * 将任意采样率的单声道 Float32Array 线性降采样并编码为 16kHz 16-bit PCM WAV Blob
 */
export function encodeFloat32To16kWavBlob(samples: Float32Array, sourceSampleRate: number): Blob {
  const resampled = downsampleFloat32(samples, sourceSampleRate, TARGET_SAMPLE_RATE);
  const dataLength = resampled.length * 2;
  const buffer = new ArrayBuffer(44 + dataLength);
  const view = new DataView(buffer);

  writeAsciiString(view, 0, 'RIFF');
  view.setUint32(4, 36 + dataLength, true);
  writeAsciiString(view, 8, 'WAVE');
  writeAsciiString(view, 12, 'fmt ');
  view.setUint32(16, 16, true); // PCM fmt chunk size
  view.setUint16(20, 1, true); // AudioFormat = 1 (PCM)
  view.setUint16(22, 1, true); // NumChannels = 1 (Mono)
  view.setUint32(24, TARGET_SAMPLE_RATE, true);
  view.setUint32(28, TARGET_SAMPLE_RATE * 2, true); // ByteRate = SampleRate * BlockAlign
  view.setUint16(32, 2, true); // BlockAlign = NumChannels * BitsPerSample/8
  view.setUint16(34, 16, true); // BitsPerSample = 16
  writeAsciiString(view, 36, 'data');
  view.setUint32(40, dataLength, true);

  let offset = 44;
  for (let i = 0; i < resampled.length; i += 1) {
    const clamped = Math.max(-1, Math.min(1, resampled[i]));
    view.setInt16(offset, clamped < 0 ? clamped * 0x8000 : clamped * 0x7fff, true);
    offset += 2;
  }

  return new Blob([buffer], { type: 'audio/wav' });
}

/**
 * 将 MediaRecorder 产出的通用音频 Blob（如 webm/ogg/mp4）解码并重采样为 16kHz 单声道 WAV
 * 若浏览器无法解码（如部分旧环境），则回退返回原 Blob
 */
export async function convertAudioBlobTo16kMonoWav(blob: Blob): Promise<{ blob: Blob; filename: string }> {
  if (typeof window === 'undefined') {
    return { blob, filename: 'voice_input.webm' };
  }
  const AudioCtx =
    window.AudioContext ||
    (window as unknown as { webkitAudioContext?: typeof AudioContext }).webkitAudioContext;
  if (!AudioCtx) {
    return { blob, filename: 'voice_input.webm' };
  }

  let ctx: AudioContext | null = null;
  try {
    ctx = new AudioCtx();
    const arrayBuffer = await blob.arrayBuffer();
    const decoded = await ctx.decodeAudioData(arrayBuffer);
    const mono = mixDownToMono(decoded);
    const wavBlob = encodeFloat32To16kWavBlob(mono, decoded.sampleRate);
    return { blob: wavBlob, filename: 'voice_input.wav' };
  } catch {
    return { blob, filename: 'voice_input.webm' };
  } finally {
    if (ctx) {
      try {
        await ctx.close();
      } catch {
        // 忽略关闭异常
      }
    }
  }
}

/**
 * 启动浏览器麦克风录音并实时采集 16kHz WAV 数据
 */
export async function startVoiceRecorder(
  options: VoiceRecorderOptions = {}
): Promise<VoiceRecorderController> {
  if (typeof navigator === 'undefined' || !navigator.mediaDevices?.getUserMedia) {
    throw new Error('当前运行环境不支持麦克风音频采集');
  }

  const stream = await navigator.mediaDevices.getUserMedia({
    audio: {
      echoCancellation: true,
      noiseSuppression: true,
      autoGainControl: true,
    },
  });

  const AudioCtx =
    window.AudioContext ||
    (window as unknown as { webkitAudioContext?: typeof AudioContext }).webkitAudioContext;
  if (!AudioCtx) {
    stream.getTracks().forEach((t) => t.stop());
    throw new Error('当前浏览器内核缺少 AudioContext 支持');
  }

  const audioCtx = new AudioCtx();
  if (audioCtx.state === 'suspended') {
    await audioCtx.resume();
  }

  const source = audioCtx.createMediaStreamSource(stream);
  const analyser = audioCtx.createAnalyser();
  analyser.fftSize = 256;
  const processor = audioCtx.createScriptProcessor(4096, 1, 1);
  // 连接到静音增益节点以保证 ScriptProcessor 持续回调且不产生回声啸叫
  const silentGain = audioCtx.createGain();
  silentGain.gain.value = 0;

  const chunks: Float32Array[] = [];
  let totalSamples = 0;
  let closed = false;

  processor.onaudioprocess = (ev) => {
    if (closed) return;
    const input = ev.inputBuffer.getChannelData(0);
    const copy = new Float32Array(input.length);
    copy.set(input);
    chunks.push(copy);
    totalSamples += copy.length;
  };

  source.connect(analyser);
  analyser.connect(processor);
  processor.connect(silentGain);
  silentGain.connect(audioCtx.destination);

  const freqData = new Uint8Array(analyser.frequencyBinCount);
  const levelTimer = window.setInterval(() => {
    if (closed || !options.onLevel) return;
    analyser.getByteTimeDomainData(freqData);
    let sumSq = 0;
    for (let i = 0; i < freqData.length; i += 1) {
      const norm = (freqData[i] - 128) / 128;
      sumSq += norm * norm;
    }
    const rms = Math.sqrt(sumSq / freqData.length);
    // 放大低音量区间以便视觉声波更灵敏
    options.onLevel(Math.min(1, rms * 3.8));
  }, 80);

  const maxSec = options.maxDurationSec ?? 60;
  const maxTimer =
    maxSec > 0
      ? window.setTimeout(() => {
          if (!closed && options.onMaxDurationReached) {
            options.onMaxDurationReached();
          }
        }, maxSec * 1000)
      : null;

  const cleanup = () => {
    if (closed) return;
    closed = true;
    window.clearInterval(levelTimer);
    if (maxTimer !== null) {
      window.clearTimeout(maxTimer);
    }
    try {
      processor.disconnect();
      analyser.disconnect();
      source.disconnect();
      silentGain.disconnect();
    } catch {
      // 忽略节点断开异常
    }
    stream.getTracks().forEach((track) => track.stop());
    void audioCtx.close().catch(() => {});
  };

  return {
    stop: async () => {
      const sampleRate = audioCtx.sampleRate || 48000;
      cleanup();
      const merged = new Float32Array(totalSamples);
      let offset = 0;
      for (const chunk of chunks) {
        merged.set(chunk, offset);
        offset += chunk.length;
      }
      return encodeFloat32To16kWavBlob(merged, sampleRate);
    },
    cancel: () => {
      chunks.length = 0;
      totalSamples = 0;
      cleanup();
    },
  };
}

function mixDownToMono(audioBuffer: AudioBuffer): Float32Array {
  const numChannels = audioBuffer.numberOfChannels;
  const length = audioBuffer.length;
  if (numChannels <= 1) {
    return audioBuffer.getChannelData(0);
  }
  const mono = new Float32Array(length);
  for (let ch = 0; ch < numChannels; ch += 1) {
    const channelData = audioBuffer.getChannelData(ch);
    for (let i = 0; i < length; i += 1) {
      mono[i] += channelData[i] / numChannels;
    }
  }
  return mono;
}

function downsampleFloat32(
  samples: Float32Array,
  sourceRate: number,
  targetRate: number
): Float32Array {
  if (!samples.length || sourceRate <= targetRate) {
    return samples;
  }
  const ratio = sourceRate / targetRate;
  const newLength = Math.max(1, Math.round(samples.length / ratio));
  const result = new Float32Array(newLength);
  for (let i = 0; i < newLength; i += 1) {
    const start = Math.floor(i * ratio);
    const end = Math.min(samples.length, Math.floor((i + 1) * ratio));
    let sum = 0;
    let count = 0;
    for (let j = start; j < end; j += 1) {
      sum += samples[j];
      count += 1;
    }
    result[i] = count > 0 ? sum / count : samples[Math.min(start, samples.length - 1)];
  }
  return result;
}

function writeAsciiString(view: DataView, offset: number, str: string): void {
  for (let i = 0; i < str.length; i += 1) {
    view.setUint8(offset + i, str.charCodeAt(i));
  }
}

