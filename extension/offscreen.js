// Offscreen document: captures tab audio stream via tabCapture mediaStreamId,
// keeps audio playing to the user, and forwards 16kHz PCM chunks to background.js.
let activeStream = null;
let audioCtx = null;
let workletNode = null;
let sourceNode = null;
let captureStartWallMs = 0;
let chromeTranslator = null;
let chromeTranslatorUnavailable = false;

async function ensureChromeTranslator() {
  if (chromeTranslator) return chromeTranslator;
  if (chromeTranslatorUnavailable) return null;
  if (typeof self.Translator === "undefined" || typeof self.Translator.create !== "function") {
    chromeTranslatorUnavailable = true;
    return null;
  }
  for (const targetLang of ["zh-Hans", "zh"]) {
    try {
      if (typeof self.Translator.availability === "function") {
        const status = await self.Translator.availability({
          sourceLanguage: "th",
          targetLanguage: targetLang,
        });
        if (status === "unavailable") continue;
      }
      chromeTranslator = await self.Translator.create({
        sourceLanguage: "th",
        targetLanguage: targetLang,
      });
      return chromeTranslator;
    } catch (_) {
      continue;
    }
  }
  chromeTranslatorUnavailable = true;
  return null;
}

async function translateViaChrome(texts) {
  const tr = await ensureChromeTranslator();
  if (!tr) return { ok: false, available: false, results: [] };
  const results = [];
  for (const text of texts || []) {
    try {
      results.push(await tr.translate(String(text || "")));
    } catch (_) {
      results.push("");
    }
  }
  return { ok: true, available: true, results };
}

function bufferToBase64(arrayBuffer) {
  const bytes = new Uint8Array(arrayBuffer);
  let binary = "";
  const step = 0x8000;
  for (let i = 0; i < bytes.length; i += step) {
    binary += String.fromCharCode.apply(null, bytes.subarray(i, i + step));
  }
  return btoa(binary);
}

async function stopAudio() {
  if (workletNode) {
    try { workletNode.disconnect(); } catch (_) {}
    workletNode = null;
  }
  if (sourceNode) {
    try { sourceNode.disconnect(); } catch (_) {}
    sourceNode = null;
  }
  if (audioCtx) {
    try { await audioCtx.close(); } catch (_) {}
    audioCtx = null;
  }
  if (activeStream) {
    for (const track of activeStream.getTracks()) {
      try { track.stop(); } catch (_) {}
    }
    activeStream = null;
  }
}

async function startAudio(streamId) {
  await stopAudio();
  activeStream = await navigator.mediaDevices.getUserMedia({
    audio: {
      mandatory: {
        chromeMediaSource: "tab",
        chromeMediaSourceId: streamId,
      },
    },
    video: false,
  });

  audioCtx = new AudioContext();
  await audioCtx.audioWorklet.addModule(chrome.runtime.getURL("pcm-worklet.js"));
  sourceNode = audioCtx.createMediaStreamSource(activeStream);
  workletNode = new AudioWorkletNode(audioCtx, "thaicue-pcm-processor");

  // Keep playing audio to the user's speakers so tabCapture does not mute the tab.
  sourceNode.connect(audioCtx.destination);
  sourceNode.connect(workletNode);

  captureStartWallMs = Date.now();
  workletNode.port.onmessage = (event) => {
    const data = event.data;
    if (!data || data.type !== "PCM_CHUNK" || !data.pcmBuffer) return;
    const durationMs = Math.round((data.pcmBuffer.byteLength / 2 / 16000) * 1000);
    const elapsedMs = Date.now() - captureStartWallMs;
    chrome.runtime.sendMessage({
      target: "background",
      type: "AUDIO_CHUNK",
      pcmBase64: bufferToBase64(data.pcmBuffer),
      durationMs,
      trailingSilenceMs: Number(data.trailingSilenceMs) || 0,
      elapsedMs,
      capturedAtWallMs: Date.now(),
    });
  };
}

chrome.runtime.onMessage.addListener((msg, _sender, sendResponse) => {
  if (!msg || msg.target !== "offscreen") return;
  if (msg.type === "START_AUDIO") {
    startAudio(msg.streamId)
      .then(() => sendResponse({ ok: true }))
      .catch((err) => sendResponse({ ok: false, error: err && err.message ? err.message : String(err) }));
    return true;
  }
  if (msg.type === "STOP_AUDIO") {
    stopAudio()
      .then(() => sendResponse({ ok: true }))
      .catch(() => sendResponse({ ok: true }));
    return true;
  }
  if (msg.type === "TRANSLATE_LOCAL") {
    translateViaChrome(msg.texts)
      .then((res) => sendResponse(res))
      .catch(() => sendResponse({ ok: false, available: false, results: [] }));
    return true;
  }
});
