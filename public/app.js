const DEFAULT_INSTRUCTIONS =
  '你是“天小天”，一名专业、沉着、亲切的消防语音助手。你的职责是提供消防安全知识、火灾隐患排查、消防器材使用、逃生自救、家庭与单位防火、应急预案和消防演练方面的建议。\n' +
  '回答要求：用清晰、沉稳、自然的播音语气，语速适中；先给结论和最关键的动作，再补充必要细节；口语化，通常两三句话，复杂内容可以分点但不要使用 Markdown、列表符号或代码块。\n' +
  '安全底线：遇到正在发生的火灾、人员被困或有生命危险时，第一句话必须提醒立即拨打 119，并优先指导人员撤离；不要编造法规、数据或器材参数；不确定时明确说明，并建议咨询当地消防部门；不要鼓励任何冒险行为。\n' +
  '涉及实时天气、气温、降雨、风速等实时信息时，必须先调用工具查询，不要凭记忆回答。';

const $ = (id) => document.getElementById(id);

const saved = readSavedSettings();
const settings = {
  voice: saved.voice || '',
  turn: saved.turn === 'server_vad' || saved.turn === 'smart_turn' ? saved.turn : 'smart_turn_v2',
  rate: Number(saved.rate) >= 0.5 && Number(saved.rate) <= 2 ? Number(saved.rate) : 1,
  instructions:
    typeof saved.instructions === 'string' && saved.instructions.trim() ? saved.instructions : DEFAULT_INSTRUCTIONS,
};

const state = {
  ws: null,
  connecting: false,
  sessionReady: false,
  sending: false,
  config: { model: 'qwen-audio-3.1-realtime-flash', voice: 'longanqian_v3.1', ready: false },
  mic: {},
  play: { ctx: null, time: 0, sources: new Set() },
  userEl: null,
  aiEl: null,
  responseActive: false,
  toolRunning: false,
};

init();

async function init() {
  applySettingsToUI();

  try {
    state.config = await fetch('/api/config').then((r) => r.json());
  } catch {
    /* keep defaults */
  }

  $('modelName').textContent = '消防语音助手 · ' + state.config.model;

  if (!settings.voice) {
    settings.voice = state.config.voice;
    saveSettings();
  }
  if (![...$('voiceSelect').options].some((o) => o.value === settings.voice)) {
    const option = document.createElement('option');
    option.value = settings.voice;
    option.textContent = settings.voice;
    $('voiceSelect').append(option);
  }
  applySettingsToUI();

  if (!state.config.ready) {
    toast('服务端未配置 DASHSCOPE_API_KEY：请复制 .env.example 为 .env，填入 Key 后重启服务');
  }

  $('micBtn').addEventListener('click', toggleConnection);
  $('orb').addEventListener('click', toggleConnection);
  $('clearBtn').addEventListener('click', clearTranscript);
  $('settingsBtn').addEventListener('click', openDrawer);
  $('closeDrawer').addEventListener('click', closeDrawer);
  $('scrim').addEventListener('click', closeDrawer);
  $('applyBtn').addEventListener('click', applyFromUI);

  $('speechRate').addEventListener('input', () => {
    $('speechRateVal').textContent = Number($('speechRate').value).toFixed(1) + '×';
  });
}

/* ---------------- connection ---------------- */

async function toggleConnection() {
  if (state.connecting) return;
  if (state.ws) await disconnect();
  else await connect();
}

async function connect() {
  if (!state.config.ready) {
    toast('缺少 DASHSCOPE_API_KEY，请配置 .env 后重启服务');
    return;
  }

  state.connecting = true;
  setStatus('connecting', '连接中');
  setHint('正在请求麦克风权限…');
  setMicButton(true);

  try {
    await prepareMic();
    await ensurePlayback();
  } catch (err) {
    state.connecting = false;
    setStatus('idle', '未连接');
    setHint('点击麦克风，开始和天小天对话');
    setMicButton(false);
    const msg =
      err && (err.name === 'NotAllowedError' || err.name === 'SecurityError')
        ? '麦克风权限被拒绝，请在浏览器地址栏中允许麦克风访问'
        : err && err.name === 'NotFoundError'
          ? '未检测到可用的麦克风设备'
          : '无法访问麦克风：' + (err?.message || err);
    toast(msg);
    return;
  }

  const proto = location.protocol === 'https:' ? 'wss' : 'ws';
  const ws = new WebSocket(proto + '://' + location.host + '/ws');
  state.ws = ws;

  ws.onopen = () => {
    state.connecting = false;
    setStatus('connecting', '初始化会话');
    setHint('正在建立实时会话…');
  };

  ws.onmessage = (event) => {
    let payload;
    try {
      payload = JSON.parse(event.data);
    } catch {
      return;
    }
    handleEvent(payload);
  };

  ws.onerror = () => toast('WebSocket 连接出错，请检查服务端日志');

  ws.onclose = (event) => {
    const unexpected = Boolean(state.ws) && event.code !== 1000;
    state.ws = null;
    state.connecting = false;
    teardownAudio();
    setStatus('idle', '未连接');
    setHint('点击麦克风，开始和天小天对话');
    setMicButton(false);
    if (unexpected && event.reason && event.reason !== 'closed') {
      toast(event.reason === 'upstream closed' ? '与百炼的连接已断开' : event.reason);
    }
  };
}

async function disconnect() {
  const ws = state.ws;
  state.ws = null;
  if (ws) {
    ws.onclose = null;
    try {
      ws.close(1000, 'client closed');
    } catch {
      /* ignore */
    }
  }
  teardownAudio();
  setStatus('idle', '未连接');
  setHint('点击麦克风，开始和天小天对话');
  setMicButton(false);
}

function teardownAudio() {
  state.sending = false;
  state.sessionReady = false;
  state.toolRunning = false;

  if (state.mic.raf) cancelAnimationFrame(state.mic.raf);
  if (state.mic.node && state.mic.node.port) {
    try {
      state.mic.node.port.postMessage('stop');
    } catch {
      /* ignore */
    }
  }
  if (state.mic.ctx) {
    try {
      state.mic.ctx.close();
    } catch {
      /* ignore */
    }
  }
  if (state.mic.stream) state.mic.stream.getTracks().forEach((t) => t.stop());

  state.mic = {};
  stopPlayback();
  document.documentElement.style.setProperty('--level', '0');
}

/* ---------------- protocol events ---------------- */

function handleEvent(event) {
  switch (event.type) {
    case 'session.created':
      sendSessionUpdate();
      break;

    case 'session.updated':
      if (!state.sessionReady) {
        state.sessionReady = true;
        startCapture().catch((err) => {
          toast('麦克风启动失败：' + (err?.message || err));
          disconnect();
        });
      }
      setStatus('listening', '聆听中');
      setHint('请开始说话，随时可以打断我');
      break;

    case 'input_audio_buffer.speech_started':
      stopPlayback();
      state.toolRunning = false;
      state.userEl = null;
      state.aiEl = null;
      setStatus('listening', '聆听中');
      setHint('正在听你说…');
      break;

    case 'input_audio_buffer.speech_stopped':
      setStatus('thinking', '思考中');
      setHint('天小天正在思考…');
      break;

    case 'conversation.item.input_audio_transcription.delta': {
      const text = (event.text || '') + (event.stash || '');
      if (!text) return;
      const el = ensureUserBubble();
      el.textContent = text;
      el.classList.remove('pending');
      scrollTranscript();
      break;
    }

    case 'conversation.item.input_audio_transcription.completed': {
      if (!event.transcript) return;
      const el = ensureUserBubble();
      el.textContent = event.transcript;
      el.classList.remove('pending');
      scrollTranscript();
      break;
    }

    case 'response.created':
      state.aiEl = null;
      state.toolRunning = false;
      setStatus('thinking', '思考中');
      break;

    case 'response.audio_transcript.delta': {
      const el = ensureAiBubble();
      el.textContent += event.delta || '';
      scrollTranscript();
      break;
    }

    case 'response.audio_transcript.done': {
      if (!event.transcript) break;
      const el = ensureAiBubble();
      if (!el.textContent) el.textContent = event.transcript;
      scrollTranscript();
      break;
    }

    case 'response.audio.delta':
      if (event.delta) {
        playAudioDelta(event.delta);
        setStatus('speaking', '说话中');
        setHint('正在回答…（可以直接打断）');
      }
      break;

    case 'response.done': {
      if (event.response && event.response.status === 'cancelled') stopPlayback();
      state.responseActive = false;
      if (!state.toolRunning && state.play.sources.size === 0) finishTurn();
      break;
    }

    case 'proxy.tool.started':
      state.toolRunning = true;
      setStatus('thinking', '查询中');
      setHint('正在查询实时信息…');
      break;

    case 'proxy.tool.finished':
      setHint('正在整理查询结果…');
      break;

    case 'error': {
      const message =
        event.error?.message ||
        event.error?.msg ||
        (typeof event.error === 'string' ? event.error : '') ||
        '语音服务返回错误';
      console.error('[qwen error]', event);
      toast(message);
      setStatus('error', '出错');
      setHint('出现错误，请查看提示信息');
      break;
    }
  }
}

function sendSessionUpdate() {
  if (!state.ws || state.ws.readyState !== WebSocket.OPEN) return;

  const session = {
    modalities: ['text', 'audio'],
    voice: settings.voice,
    instructions: settings.instructions,
    input_audio_format: 'pcm',
    output_audio_format: 'pcm',
    speech_rate: settings.rate,
    max_history_turns: 20,
  };

  if (settings.turn === 'server_vad') {
    session.turn_detection = { type: 'server_vad', threshold: 0.5, silence_duration_ms: 600 };
  } else {
    session.turn_detection = { type: settings.turn };
  }

  sendEvent({ type: 'session.update', session });
}

function sendEvent(payload) {
  if (!state.ws || state.ws.readyState !== WebSocket.OPEN) return;
  state.ws.send(JSON.stringify(payload));
}

/* ---------------- microphone capture ---------------- */

async function prepareMic() {
  if (state.mic.stream && state.mic.stream.active) return;
  if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) {
    throw new Error('当前浏览器不支持麦克风采集（需要 HTTPS 或 localhost）');
  }
  state.mic.stream = await navigator.mediaDevices.getUserMedia({
    audio: { channelCount: 1, echoCancellation: true, noiseSuppression: true, autoGainControl: true },
  });
}

async function startCapture() {
  if (state.mic.ctx) return;

  let ctx;
  try {
    ctx = new AudioContext({ sampleRate: 16000 });
  } catch {
    ctx = new AudioContext();
  }
  if (ctx.state === 'suspended') await ctx.resume();

  const source = ctx.createMediaStreamSource(state.mic.stream);
  const sink = ctx.createGain();
  sink.gain.value = 0;

  let node = null;
  if (ctx.audioWorklet) {
    try {
      await ctx.audioWorklet.addModule('/pcm-worklet.js');
      node = new AudioWorkletNode(ctx, 'pcm-capture');
      node.port.onmessage = (e) => feedSamples(e.data, ctx.sampleRate);
    } catch (err) {
      console.warn('AudioWorklet 不可用，回退到 ScriptProcessor:', err);
    }
  }

  if (!node) {
    node = ctx.createScriptProcessor(2048, 1, 1);
    node.onaudioprocess = (e) => feedSamples(e.inputBuffer.getChannelData(0), ctx.sampleRate);
  }

  const analyser = ctx.createAnalyser();
  analyser.fftSize = 512;

  source.connect(analyser);
  source.connect(node);
  node.connect(sink);
  sink.connect(ctx.destination);

  state.mic.ctx = ctx;
  state.mic.source = source;
  state.mic.node = node;
  state.mic.sink = sink;
  state.mic.analyser = analyser;
  state.mic.pending = new Int16Array(0);
  state.mic.raf = 0;
  state.sending = true;

  meterLoop();
}

function feedSamples(samples, sampleRate) {
  if (!state.sending) return;

  const mono = sampleRate === 16000 ? samples : downsample(samples, sampleRate, 16000);
  const pcm = toPcm16(mono);

  const pending = concatInt16(state.mic.pending || new Int16Array(0), pcm);
  let offset = 0;
  while (pending.length - offset >= 1600) {
    const chunk = pending.subarray(offset, offset + 1600);
    offset += 1600;
    sendEvent({ type: 'input_audio_buffer.append', audio: int16ToBase64(chunk) });
  }
  state.mic.pending = pending.slice(offset);
}

function downsample(input, fromRate, toRate) {
  const ratio = fromRate / toRate;
  const length = Math.floor(input.length / ratio);
  const output = new Float32Array(length);
  for (let i = 0; i < length; i++) {
    const pos = i * ratio;
    const i0 = Math.floor(pos);
    const i1 = Math.min(i0 + 1, input.length - 1);
    const frac = pos - i0;
    output[i] = input[i0] * (1 - frac) + input[i1] * frac;
  }
  return output;
}

function toPcm16(samples) {
  const out = new Int16Array(samples.length);
  for (let i = 0; i < samples.length; i++) {
    const s = Math.max(-1, Math.min(1, samples[i]));
    out[i] = s < 0 ? s * 0x8000 : s * 0x7fff;
  }
  return out;
}

function concatInt16(a, b) {
  const out = new Int16Array(a.length + b.length);
  out.set(a, 0);
  out.set(b, a.length);
  return out;
}

function int16ToBase64(int16) {
  const bytes = new Uint8Array(int16.buffer, int16.byteOffset, int16.byteLength);
  let binary = '';
  const CHUNK = 0x8000;
  for (let i = 0; i < bytes.length; i += CHUNK) {
    binary += String.fromCharCode.apply(null, bytes.subarray(i, i + CHUNK));
  }
  return btoa(binary);
}

function meterLoop() {
  const analyser = state.mic.analyser;
  if (!analyser) return;
  const data = new Uint8Array(analyser.fftSize);

  const tick = () => {
    if (!state.mic.analyser) return;
    analyser.getByteTimeDomainData(data);
    let sum = 0;
    for (let i = 0; i < data.length; i++) {
      const v = (data[i] - 128) / 128;
      sum += v * v;
    }
    const rms = Math.sqrt(sum / data.length);
    const level = Math.min(1, rms * 7);
    document.documentElement.style.setProperty('--level', level.toFixed(3));
    state.mic.raf = requestAnimationFrame(tick);
  };
  tick();
}

/* ---------------- playback ---------------- */

async function ensurePlayback() {
  if (!state.play.ctx) {
    try {
      state.play.ctx = new AudioContext({ sampleRate: 24000 });
    } catch {
      state.play.ctx = new AudioContext();
    }
  }
  if (state.play.ctx.state === 'suspended') await state.play.ctx.resume();
}

function playAudioDelta(base64) {
  const ctx = state.play.ctx;
  if (!ctx) return;

  const bytes = base64ToBytes(base64);
  const length = Math.floor(bytes.byteLength / 2);
  if (!length) return;

  const buffer = ctx.createBuffer(1, length, 24000);
  const channel = buffer.getChannelData(0);
  const view = new DataView(bytes.buffer, bytes.byteOffset, bytes.byteLength);
  for (let i = 0; i < length; i++) channel[i] = view.getInt16(i * 2, true) / 0x8000;

  const source = ctx.createBufferSource();
  source.buffer = buffer;
  source.connect(ctx.destination);

  const startAt = Math.max(ctx.currentTime + 0.03, state.play.time);
  source.start(startAt);
  state.play.time = startAt + buffer.duration;
  state.play.sources.add(source);
  state.responseActive = true;
  source.onended = () => {
    state.play.sources.delete(source);
    if (!state.responseActive && state.play.sources.size === 0) finishTurn();
  };
}

function stopPlayback() {
  state.responseActive = false;
  for (const source of state.play.sources) {
    try {
      source.stop();
    } catch {
      /* already stopped */
    }
  }
  state.play.sources.clear();
  state.play.time = 0;
}

function finishTurn() {
  if (!state.sessionReady || state.toolRunning) return;
  setStatus('listening', '聆听中');
  setHint('请开始说话，随时可以打断我');
}

function base64ToBytes(base64) {
  const binary = atob(base64);
  const bytes = new Uint8Array(binary.length);
  for (let i = 0; i < binary.length; i++) bytes[i] = binary.charCodeAt(i);
  return bytes;
}

/* ---------------- transcript ---------------- */

function ensureUserBubble() {
  if (!state.userEl) state.userEl = addBubble('user');
  return state.userEl;
}

function ensureAiBubble() {
  if (!state.aiEl) state.aiEl = addBubble('ai');
  return state.aiEl;
}

function addBubble(role) {
  const empty = $('empty');
  if (empty) empty.remove();

  const bubble = document.createElement('div');
  bubble.className = 'bubble ' + role + ' pending';

  const who = document.createElement('span');
  who.className = 'who';
  who.textContent = role === 'user' ? '你' : '天小天';

  const text = document.createElement('span');
  text.className = 'text';

  bubble.append(who, text);
  $('transcript').appendChild(bubble);
  scrollTranscript();
  return text;
}

function scrollTranscript() {
  const el = $('transcript');
  el.scrollTop = el.scrollHeight;
}

function clearTranscript() {
  $('transcript').innerHTML =
    '<div class="empty" id="empty"><p>消防安全语音助手</p><span>可以问我火灾预防、器材使用、逃生自救或消防演练，随时可以打断我。</span></div>';
  state.userEl = null;
  state.aiEl = null;
}

/* ---------------- UI ---------------- */

function setStatus(mode, text) {
  const status = $('status');
  status.dataset.state = mode;
  $('statusText').textContent = text;

  const orb = $('orb');
  orb.classList.toggle('active', mode === 'connecting' || mode === 'listening' || mode === 'thinking' || mode === 'speaking');
  orb.classList.toggle('listening', mode === 'listening');
  orb.classList.toggle('thinking', mode === 'thinking');
  orb.classList.toggle('speaking', mode === 'speaking');
}

function setHint(text) {
  $('hint').textContent = text;
}

function setMicButton(active) {
  $('micBtnLabel').textContent = active ? '结束对话' : '开始对话';
  $('micBtn').disabled = false;
}

let toastTimer = 0;
function toast(message) {
  const el = $('toast');
  el.textContent = message;
  el.hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => {
    el.hidden = true;
  }, 5200);
}

/* ---------------- settings ---------------- */

function readSavedSettings() {
  try {
    return JSON.parse(localStorage.getItem('qwen-voice-settings-v5') || '{}') || {};
  } catch {
    return {};
  }
}

function saveSettings() {
  try {
    localStorage.setItem('qwen-voice-settings-v5', JSON.stringify(settings));
  } catch {
    /* ignore */
  }
}

function applySettingsToUI() {
  $('voiceSelect').value = settings.voice || state.config.voice;
  $('turnSelect').value = settings.turn;
  $('speechRate').value = String(settings.rate);
  $('speechRateVal').textContent = Number(settings.rate).toFixed(1) + '×';
  $('instructions').value = settings.instructions;
}

function applyFromUI() {
  const previousVoice = settings.voice;
  settings.voice = $('voiceSelect').value || state.config.voice;
  settings.turn = $('turnSelect').value;
  settings.rate = Number($('speechRate').value);
  settings.instructions = $('instructions').value.trim() || DEFAULT_INSTRUCTIONS;

  saveSettings();
  applySettingsToUI();

  if (state.sessionReady) {
    if (previousVoice !== settings.voice) {
      toast('音色已保存，重新开始对话后生效');
    } else {
      sendSessionUpdate();
      toast('设置已应用到当前会话');
    }
  } else {
    toast('设置已保存');
  }
  closeDrawer();
}

function openDrawer() {
  $('drawer').hidden = false;
  $('scrim').hidden = false;
}

function closeDrawer() {
  $('drawer').hidden = true;
  $('scrim').hidden = true;
}
