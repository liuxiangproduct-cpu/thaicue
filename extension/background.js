// ThaiCue Live background service worker (Manifest V3)
const DEFAULT_SETTINGS = {
  port: 18765,
  token: "",
  overlayMode: "bilingual", // bilingual | zh | th | off
  fontSize: 18,
};

let state = {
  capturing: false,
  tabId: null,
  sessionId: null,
  sessionTitle: "",
  activeVideoKey: "",
  activeVideoTitle: "",
  busyChunks: 0,
  lastWarning: "",
};

const chunkQueue = [];
let draining = false;
const coveredRangesByVideo = {}; // videoKey -> [[startMs, endMs], ...]
const cuesByVideo = {};          // videoKey -> [cue, ...]

function isRangeAlreadyCovered(videoKey, startMs, endMs) {
  if (!videoKey || endMs <= startMs) return false;
  const ranges = coveredRangesByVideo[videoKey];
  if (!ranges || !ranges.length) return false;
  const dur = endMs - startMs;
  let overlap = 0;
  for (const [a, b] of ranges) {
    const lo = Math.max(startMs, a);
    const hi = Math.min(endMs, b);
    if (hi > lo) overlap += hi - lo;
  }
  return overlap / dur >= 0.65;
}

function recordCoveredRange(videoKey, startMs, endMs) {
  if (!videoKey || endMs <= startMs) return;
  const list = coveredRangesByVideo[videoKey] || [];
  list.push([startMs, endMs]);
  list.sort((x, y) => x[0] - y[0]);
  const merged = [];
  for (const [a, b] of list) {
    if (!merged.length || a > merged[merged.length - 1][1] + 250) {
      merged.push([a, b]);
    } else {
      merged[merged.length - 1][1] = Math.max(merged[merged.length - 1][1], b);
    }
  }
  coveredRangesByVideo[videoKey] = merged;
}

chrome.runtime.onInstalled.addListener(() => {
  if (chrome.sidePanel && chrome.sidePanel.setPanelBehavior) {
    // Handle action clicks manually so clicking the icon on a new tab always grants activeTab
    // and opens the side panel at the same time.
    chrome.sidePanel.setPanelBehavior({ openPanelOnActionClick: false }).catch(() => {});
  }
});

chrome.action.onClicked.addListener(async (tab) => {
  if (tab && tab.windowId && chrome.sidePanel && chrome.sidePanel.open) {
    chrome.sidePanel.open({ windowId: tab.windowId }).catch(() => {});
  }
  if (tab && tab.id) {
    broadcastToSidePanel({ type: "TAB_AUTHORIZED", tabId: tab.id, title: tab.title || "" });
  }
});

async function readBundledLocalConfig() {
  try {
    const resp = await fetch(chrome.runtime.getURL("config.local.json"));
    if (!resp.ok) return null;
    const data = await resp.json();
    if (data && typeof data.token === "string" && data.token.trim()) {
      return {
        port: Number(data.port) || DEFAULT_SETTINGS.port,
        token: data.token.trim(),
      };
    }
  } catch (_) {}
  return null;
}

async function getSettings() {
  const stored = await chrome.storage.local.get(Object.keys(DEFAULT_SETTINGS));
  const merged = { ...DEFAULT_SETTINGS, ...stored };
  const bundled = await readBundledLocalConfig();
  if (bundled && (bundled.token !== merged.token || bundled.port !== merged.port)) {
    merged.port = bundled.port;
    merged.token = bundled.token;
    await chrome.storage.local.set({ port: merged.port, token: merged.token });
  }
  return merged;
}

function base64ToUint8Array(b64) {
  const binary = atob(b64);
  const bytes = new Uint8Array(binary.length);
  for (let i = 0; i < binary.length; i++) {
    bytes[i] = binary.charCodeAt(i);
  }
  return bytes;
}

async function apiFetch(path, options = {}) {
  const settings = await getSettings();
  const url = `http://127.0.0.1:${settings.port}${path}`;
  const headers = new Headers(options.headers || {});
  if (settings.token) {
    headers.set("Authorization", `Bearer ${settings.token}`);
  }
  const resp = await fetch(url, { ...options, headers });
  const data = await resp.json().catch(() => ({}));
  if (!resp.ok) {
    throw new Error(data.error || `本机服务返回错误 (${resp.status})`);
  }
  return data;
}

async function ensureOffscreen() {
  if (chrome.offscreen.hasDocument && (await chrome.offscreen.hasDocument())) {
    return;
  }
  await chrome.offscreen.createDocument({
    url: "offscreen.html",
    reasons: ["USER_MEDIA"],
    justification: "Capture current tab audio for local ThaiCue speech translation.",
  });
}

async function ensureContentScript(tabId) {
  try {
    const res = await chrome.tabs.sendMessage(tabId, { type: "PING" });
    if (res && res.ok) return true;
  } catch (_) {
    // Not injected yet.
  }
  try {
    await chrome.scripting.executeScript({
      target: { tabId },
      files: ["content.js"],
    });
    const settings = await getSettings();
    await chrome.tabs.sendMessage(tabId, {
      type: "OVERLAY_CONFIG",
      overlayMode: settings.overlayMode,
      fontSize: settings.fontSize,
    });
    return true;
  } catch (_) {
    return false;
  }
}

function broadcastToSidePanel(payload) {
  chrome.runtime.sendMessage({ target: "sidepanel", ...payload }).catch(() => {});
}

async function getVideoState(tabId, fallbackMs) {
  if (!tabId) {
    return { videoKey: "", videoTitle: "", currentTimeMs: fallbackMs, isLive: true, paused: false };
  }
  for (let attempt = 0; attempt < 2; attempt++) {
    try {
      const res = await chrome.tabs.sendMessage(tabId, { type: "GET_VIDEO_STATE" });
      if (res && typeof res.currentTimeMs === "number") {
        return {
          videoKey: res.videoKey || "",
          videoTitle: res.videoTitle || "",
          currentTimeMs: res.currentTimeMs >= 0 ? res.currentTimeMs : fallbackMs,
          durationMs: res.durationMs || 0,
          isLive: Boolean(res.isLive),
          paused: Boolean(res.paused),
        };
      }
    } catch (_) {
      if (attempt === 0) {
        // Tab navigated or extension reloaded: re-inject content.js and retry once.
        await ensureContentScript(tabId);
      }
    }
  }
  return { videoKey: "", videoTitle: "", currentTimeMs: fallbackMs, isLive: true, paused: false };
}

async function fillMissingWithBrowserTranslator(sid, cues) {
  const missing = (cues || []).filter((c) => !c.zh && (c.th || c.text));
  if (!missing.length) return { cues, facts: null, usedBrowser: false };
  try {
    await ensureOffscreen();
    const resp = await chrome.runtime.sendMessage({
      target: "offscreen",
      type: "TRANSLATE_LOCAL",
      texts: missing.map((c) => c.th || c.text),
    });
    if (!resp || !resp.ok || !Array.isArray(resp.results)) {
      return { cues, facts: null, usedBrowser: false };
    }
    let latestFacts = null;
    for (let i = 0; i < missing.length; i++) {
      const zh = String(resp.results[i] || "").trim();
      if (!zh) continue;
      missing[i].zh = zh;
      try {
        const saved = await apiFetch(`/api/sessions/${sid}/cues/${missing[i].id}/translate`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ zh }),
        });
        if (saved && saved.cue) Object.assign(missing[i], saved.cue);
        if (saved && saved.facts) latestFacts = saved.facts;
      } catch (_) {}
    }
    return { cues, facts: latestFacts, usedBrowser: true };
  } catch (_) {
    return { cues, facts: null, usedBrowser: false };
  }
}

async function drainChunkQueue() {
  if (draining) return;
  draining = true;
  try {
    while (chunkQueue.length > 0 && state.capturing && state.sessionId) {
      const item = chunkQueue.shift();
      // Prefer the exact video timestamp snapshotted when the chunk finished recording
      // (avoids 1-3s late drift caused by waiting behind previous ASR/translation calls).
      const vstate = item.vstate || (await getVideoState(state.tabId, item.elapsedMs));
      if (vstate.paused) {
        continue;
      }
      const tailSil = Math.min(Math.max(0, Number(item.trailingSilenceMs) || 0), Math.floor(item.durationMs * 0.4));
      const speechDur = Math.max(300, item.durationMs - tailSil);
      const endMs = Math.max(0, vstate.currentTimeMs - tailSil);
      const startMs = Math.max(0, endMs - speechDur);
      const vkey = vstate.videoKey || state.activeVideoKey || "default";
      const vtitle = vstate.videoTitle || state.activeVideoTitle || state.sessionTitle || "当前视频";

      if (vkey !== state.activeVideoKey) {
        state.activeVideoKey = vkey;
        state.activeVideoTitle = vtitle;
        broadcastToSidePanel({ type: "VIDEO_CHANGED", videoKey: vkey, videoTitle: vtitle });
      }

      // Skip re-translating already covered intervals on single-video loop playback (VOD)
      if (!vstate.isLive && isRangeAlreadyCovered(vkey, startMs, endMs)) {
        continue;
      }

      try {
        const bytes = base64ToUint8Array(item.pcmBase64);
        const res = await apiFetch(`/api/sessions/${state.sessionId}/chunk`, {
          method: "POST",
          headers: {
            "Content-Type": "application/octet-stream",
            "X-Video-Start-Ms": String(startMs),
            "X-Video-End-Ms": String(endMs),
            "X-Video-Key": encodeURIComponent(vkey),
            "X-Video-Title": encodeURIComponent(vtitle),
          },
          body: bytes,
        });
        if (!vstate.isLive) {
          recordCoveredRange(vkey, startMs, endMs);
        }
        if (res.warning) {
          state.lastWarning = res.warning;
        }
        if (res.added && res.added.length > 0) {
          const filled = await fillMissingWithBrowserTranslator(state.sessionId, res.added);
          const finalCues = filled.cues;
          const finalFacts = filled.facts || res.facts;
          cuesByVideo[vkey] = (cuesByVideo[vkey] || []).concat(finalCues).sort((a, b) => {
            const sa = Number(a.start) || 0;
            const sb = Number(b.start) || 0;
            if (sa !== sb) return sa - sb;
            const ea = Number(a.end) || 0;
            const eb = Number(b.end) || 0;
            if (ea !== eb) return ea - eb;
            return (Number(a.id) || 0) - (Number(b.id) || 0);
          });
          const latest = finalCues[finalCues.length - 1];
          if (state.tabId) {
            chrome.tabs.sendMessage(state.tabId, {
              type: "SYNC_VIDEO_CUES",
              videoKey: vkey,
              cues: cuesByVideo[vkey],
            }).catch(() => {});
            chrome.tabs.sendMessage(state.tabId, {
              type: "SHOW_CUE",
              cue: latest,
            }).catch(() => {});
          }
          broadcastToSidePanel({
            type: "NEW_CUES",
            sessionId: state.sessionId,
            videoKey: vkey,
            videoTitle: vtitle,
            cues: finalCues,
            facts: finalFacts,
            warning: res.warning || "",
            usedBrowserTranslator: filled.usedBrowser,
          });
        }
      } catch (err) {
        broadcastToSidePanel({
          type: "RUNTIME_ERROR",
          error: err && err.message ? err.message : String(err),
        });
      }
    }
  } finally {
    draining = false;
  }
}

async function startCapture(tabId) {
  if (state.capturing) {
    await stopCapture();
  }
  const tab = await chrome.tabs.get(tabId);
  if (!tab || !tab.id) throw new Error("未找到活动标签页");
  const tabUrl = String(tab.url || "");
  if (!/^https?:\/\//i.test(tabUrl)) {
    throw new Error("无法捕获浏览器内置页面（chrome:// / edge://）。请先切换到 TikTok 或其他网页视频标签页，再点击开始。");
  }

  const session = await apiFetch("/api/sessions", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ title: tab.title || "网页视频", url: tabUrl }),
  });

  await ensureContentScript(tab.id);
  await ensureOffscreen();

  const streamId = await new Promise((resolve, reject) => {
    chrome.tabCapture.getMediaStreamId({ targetTabId: tab.id }, (id) => {
      if (chrome.runtime.lastError || !id) {
        const rawMsg = chrome.runtime.lastError ? chrome.runtime.lastError.message : "";
        if (/activeTab|not been invoked/i.test(rawMsg)) {
          reject(new Error("当前标签页尚未授权采集音频：请在这个视频页面点一下浏览器右上角的 ThaiCue 扩展图标，然后再点「开始实时翻译」。"));
        } else {
          reject(new Error(rawMsg || "无法捕获当前标签页音频"));
        }
      } else {
        resolve(id);
      }
    });
  });

  const resp = await chrome.runtime.sendMessage({
    target: "offscreen",
    type: "START_AUDIO",
    streamId,
  });
  if (!resp || !resp.ok) {
    throw new Error((resp && resp.error) || "音频采集启动失败");
  }

  chunkQueue.length = 0;
  for (const k of Object.keys(coveredRangesByVideo)) delete coveredRangesByVideo[k];
  for (const k of Object.keys(cuesByVideo)) delete cuesByVideo[k];
  const initialVideo = await getVideoState(tab.id, 0);
  state = {
    capturing: true,
    tabId: tab.id,
    sessionId: session.id,
    sessionTitle: session.title,
    activeVideoKey: initialVideo.videoKey || "default",
    activeVideoTitle: initialVideo.videoTitle || session.title,
    busyChunks: 0,
    lastWarning: "",
  };
  broadcastToSidePanel({ type: "STATE_CHANGED", state });
  return { ok: true, session, state };
}

async function stopCapture() {
  chunkQueue.length = 0;
  const oldTab = state.tabId;
  state.capturing = false;
  try {
    await chrome.runtime.sendMessage({ target: "offscreen", type: "STOP_AUDIO" });
  } catch (_) {}
  if (oldTab) {
    chrome.tabs.sendMessage(oldTab, { type: "CLEAR_CUE" }).catch(() => {});
  }
  broadcastToSidePanel({ type: "STATE_CHANGED", state });
  return { ok: true, state };
}

async function grabPageSubtitles(tabId) {
  const tab = await chrome.tabs.get(tabId);
  if (!tab || !tab.id) throw new Error("未找到活动标签页");
  await ensureContentScript(tab.id);
  const grabbed = await chrome.tabs.sendMessage(tab.id, { type: "GRAB_TEXT_TRACKS" });
  if (!grabbed || !grabbed.ok || !grabbed.items || !grabbed.items.length) {
    throw new Error((grabbed && grabbed.error) || "当前页面视频未暴露可读取的原生字幕轨道");
  }
  let sid = state.sessionId;
  let created = null;
  if (!sid) {
    created = await apiFetch("/api/sessions", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ title: tab.title || "网页字幕", url: tab.url || "" }),
    });
    sid = created.id;
    state.sessionId = sid;
    state.tabId = tab.id;
    state.sessionTitle = created.title;
  }
  const items = grabbed.items.slice(0, 100);
  const res = await apiFetch(`/api/sessions/${sid}/ingest`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ items }),
  });
  const filled = await fillMissingWithBrowserTranslator(sid, res.added || []);
  const grabbedKey = grabbed.videoKey || "page_track";
  const grabbedTitle = grabbed.videoTitle || tab.title || "页面字幕";
  broadcastToSidePanel({
    type: "NEW_CUES",
    sessionId: sid,
    videoKey: grabbedKey,
    videoTitle: grabbedTitle,
    cues: filled.cues,
    facts: filled.facts || res.facts,
    warning: res.warning || "",
    usedBrowserTranslator: filled.usedBrowser,
  });
  return { ok: true, sessionId: sid, videoKey: grabbedKey, count: filled.cues.length, created };
}

chrome.tabs.onRemoved.addListener((removedTabId) => {
  if (state.capturing && state.tabId === removedTabId) {
    stopCapture();
  }
});

chrome.runtime.onMessage.addListener((msg, _sender, sendResponse) => {
  if (!msg) return;
  if (msg.target === "background" && msg.type === "AUDIO_CHUNK") {
    if (!state.capturing || !state.sessionId) return;
    // Snapshot video.currentTime IMMEDIATELY at chunk arrival so timestamps stay lip-synced.
    (async () => {
      const vstate = await getVideoState(state.tabId, msg.elapsedMs);
      if (!state.capturing || !state.sessionId) return;
      msg.vstate = vstate;
      // Cap backlog at 3 chunks so live translation stays low-latency on slower machines.
      if (chunkQueue.length >= 3) {
        chunkQueue.shift();
      }
      chunkQueue.push(msg);
      drainChunkQueue();
    })();
    return;
  }
  if (msg.target === "background" && msg.type === "VIDEO_CHANGED") {
    if (msg.videoKey) {
      state.activeVideoKey = msg.videoKey;
      state.activeVideoTitle = msg.videoTitle || msg.videoKey;
      if (state.tabId && cuesByVideo[msg.videoKey]) {
        chrome.tabs.sendMessage(state.tabId, {
          type: "SYNC_VIDEO_CUES",
          videoKey: msg.videoKey,
          cues: cuesByVideo[msg.videoKey],
        }).catch(() => {});
      }
      broadcastToSidePanel({
        type: "VIDEO_CHANGED",
        videoKey: state.activeVideoKey,
        videoTitle: state.activeVideoTitle,
      });
    }
    return;
  }
  if (msg.target === "background" && msg.type === "ACTIVE_CUE_CHANGED") {
    broadcastToSidePanel({
      type: "ACTIVE_CUE_CHANGED",
      videoKey: msg.videoKey,
      cueId: msg.cueId,
    });
    return;
  }
  if (msg.type === "GET_STATE") {
    if (state.capturing && state.tabId) {
      ensureContentScript(state.tabId).catch(() => {});
    }
    sendResponse({ ok: true, state });
    return;
  }
  if (msg.type === "START_CAPTURE") {
    startCapture(msg.tabId)
      .then((res) => sendResponse(res))
      .catch((err) => sendResponse({ ok: false, error: err && err.message ? err.message : String(err) }));
    return true;
  }
  if (msg.type === "STOP_CAPTURE") {
    stopCapture()
      .then((res) => sendResponse(res))
      .catch((err) => sendResponse({ ok: false, error: err && err.message ? err.message : String(err) }));
    return true;
  }
  if (msg.type === "GRAB_SUBTITLES") {
    grabPageSubtitles(msg.tabId)
      .then((res) => sendResponse(res))
      .catch((err) => sendResponse({ ok: false, error: err && err.message ? err.message : String(err) }));
    return true;
  }
  if (msg.type === "SEEK_VIDEO") {
    const targetTab = msg.tabId || state.tabId;
    if (!targetTab) {
      sendResponse({ ok: false, error: "当前没有绑定的视频标签页" });
      return;
    }
    ensureContentScript(targetTab)
      .then(() => chrome.tabs.sendMessage(targetTab, { type: "SEEK_VIDEO", timeMs: msg.timeMs, cue: msg.cue }))
      .then((res) => sendResponse(res || { ok: true }))
      .catch((err) => sendResponse({ ok: false, error: err && err.message ? err.message : String(err) }));
    return true;
  }
  if (msg.type === "RESET_AND_RESTART") {
    chunkQueue.length = 0;
    const settingsPromise = getSettings();
    settingsPromise.then((st) => {
      if (!chrome.runtime.sendNativeMessage) {
        sendResponse({ ok: false, nativeAvailable: false, error: "当前浏览器环境不支持原生服务拉起" });
        return;
      }
      chrome.runtime.sendNativeMessage(
        "com.thaicue.host",
        { action: "restart_serve", port: st.port || 18765 },
        (nativeResp) => {
          if (chrome.runtime.lastError || !nativeResp) {
            sendResponse({
              ok: false,
              nativeAvailable: false,
              error: "未检测到本机服务，请先启动 thaicue serve（或让 AI 重启本机服务）",
            });
            return;
          }
          sendResponse({ ok: Boolean(nativeResp.ok), nativeAvailable: true, ...nativeResp });
        }
      );
    });
    return true;
  }
  if (msg.type === "UPDATE_OVERLAY") {
    const targetTab = msg.tabId || state.tabId;
    if (targetTab) {
      chrome.tabs.sendMessage(targetTab, {
        type: "OVERLAY_CONFIG",
        overlayMode: msg.overlayMode,
        fontSize: msg.fontSize,
      }).catch(() => {});
    }
    sendResponse({ ok: true });
  }
});
