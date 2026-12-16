// Side Panel UI controller for ThaiCue Live (minimal zero-config edition)
const el = (id) => document.getElementById(id);

let settings = { port: 18765, token: "", overlayMode: "bilingual", fontSize: 18 };
let currentSessionId = null;
let currentCues = [];
let capturing = false;
let autoScroll = true;
let activeVideoKey = "";
let focusedVideoKey = "";
let activeCueId = null;
let manualExpanded = {}; // videoKey -> boolean (reset when user switches video)
let selectedVideoKeys = new Set(); // default unchecked; user checks before export
let toastTimer = null;

function formatMs(ms) {
  const total = Math.max(0, Math.floor((Number(ms) || 0) / 1000));
  const h = Math.floor(total / 3600);
  const m = Math.floor((total % 3600) / 60);
  const s = total % 60;
  const pad = (n) => String(n).padStart(2, "0");
  return h > 0 ? `${pad(h)}:${pad(m)}:${pad(s)}` : `${pad(m)}:${pad(s)}`;
}

function showToast(text, isError = false) {
  const node = el("toast");
  if (!node || !text) return;
  if (toastTimer) clearTimeout(toastTimer);
  node.textContent = text;
  node.className = "toast" + (isError ? " err" : "");
  toastTimer = setTimeout(() => {
    node.classList.add("hidden");
  }, 2400);
}

async function readBundledLocalConfig() {
  try {
    const resp = await fetch(chrome.runtime.getURL("config.local.json"));
    if (!resp.ok) return null;
    const data = await resp.json();
    if (data && typeof data.token === "string" && data.token.trim()) {
      return {
        port: Number(data.port) || 18765,
        token: data.token.trim(),
      };
    }
  } catch (_) {}
  return null;
}

async function apiFetch(path, options = {}) {
  const url = `http://127.0.0.1:${settings.port}${path}`;
  const headers = new Headers(options.headers || {});
  if (settings.token) {
    headers.set("Authorization", `Bearer ${settings.token}`);
  }
  const resp = await fetch(url, { ...options, headers });
  const data = await resp.json().catch(() => ({}));
  if (!resp.ok) {
    throw new Error(data.error || `本机服务错误 (${resp.status})`);
  }
  return data;
}

async function getActiveTabId() {
  const tabs = await chrome.tabs.query({ active: true, currentWindow: true });
  return tabs && tabs[0] ? tabs[0].id : null;
}

function extractVideoFacts(cuesList) {
  const prices = [];
  const priceSet = new Set();
  const specs = [];
  const specSet = new Set();
  const promoTags = [];
  const promoSet = new Set();

  for (const c of cuesList || []) {
    const th = String(c.th || c.text || "");
    const zh = String(c.zh || "");
    const combined = `${th} ${zh}`;

    const priceRegex = /(\d+(?:\.\d+)?)\s*(?:บาท|泰铢|฿)/g;
    let m;
    while ((m = priceRegex.exec(combined)) !== null) {
      if (!priceSet.has(m[1])) {
        priceSet.add(m[1]);
        prices.push(m[1]);
      }
    }

    const specRegex = /\b(\d+(?:\.\d+)?\s*(?:%|ml|mL|g|mg|kg|oz|pcs|ชิ้น))\b/gi;
    while ((m = specRegex.exec(th)) !== null) {
      const val = m[1].replace(/\s+/g, "");
      if (!specSet.has(val.toLowerCase())) {
        specSet.add(val.toLowerCase());
        specs.push(val);
      }
    }

    const addTag = (label) => {
      if (!promoSet.has(label)) {
        promoSet.add(label);
        promoTags.push(label);
      }
    };
    if (/ส่งฟรี|包邮|免运费/.test(combined)) {
      addTag(/ถึงจะ|满.*才/.test(combined) ? "满额包邮" : "包邮");
    }
    if (/ไม่รวม|不含运费|另计/.test(combined)) addTag("不含运费/另计");
    if (/แถม|买.*送|买一送|附赠|赠/.test(combined)) addTag("买赠");
    if (/คูปอง|โค้ด|优惠券|折扣码|领券/.test(combined)) addTag("优惠券/折扣码");
    if (/จำนวนจำกัด|เฉพาะวันนี้|หมดเขต|限时|限量|仅限今/.test(combined)) addTag("限时/限量");
  }
  return { prices, specs, promoTags };
}

function distillZhGroupTitle(rawTitle, cuesList) {
  const zhLines = (cuesList || []).map((c) => String(c.zh || "").trim()).filter(Boolean);
  if (!zhLines.length) return rawTitle || "当前视频";
  const facts = extractVideoFacts(cuesList);
  const tags = [];
  if (facts.prices.length) tags.push(`${facts.prices[0]}฿`);
  for (const t of facts.promoTags) {
    const short = t.split("/")[0];
    if (!tags.includes(short)) tags.push(short);
    if (tags.length >= 3) break;
  }
  let best = "";
  for (const line of zhLines) {
    const cleaned = line
      .replace(/^[，。！？、\s]*(大家好|哈喽|欢迎来到直播间|姐妹们|宝宝们|各位)[，。！？、\s]*/g, "")
      .replace(/^[，。！？、\s]+|[，。！？、\s]+$/g, "");
    if (cleaned.length >= 6) {
      best = cleaned;
      if (/(泰铢|买|送|包邮|色号|号色|适合|成分|优惠|折扣)/.test(cleaned)) break;
    }
  }
  if (!best) best = zhLines[0];
  const snippet = best.length > 18 ? best.slice(0, 18) + "…" : best;
  const authorMatch = String(rawTitle || "").match(/@[\w.\-]+/);
  const author = authorMatch ? authorMatch[0] + " · " : "";
  const prefix = tags.length ? `[${tags.join(" ")}] ` : "";
  return `${author}${prefix}${snippet}`;
}

function compareCuesByTime(a, b) {
  const sa = Number(a.start) || 0;
  const sb = Number(b.start) || 0;
  if (sa !== sb) return sa - sb;
  const ea = Number(a.end) || 0;
  const eb = Number(b.end) || 0;
  if (ea !== eb) return ea - eb;
  return (Number(a.id) || 0) - (Number(b.id) || 0);
}

function buildVideoGroups(cuesList) {
  const groups = [];
  const map = new Map();
  for (const c of cuesList || []) {
    const vkey = c.video_key || "default";
    let g = map.get(vkey);
    if (!g) {
      g = {
        key: vkey,
        rawTitle: c.video_title || (vkey === "default" ? "当前视频" : vkey),
        title: c.video_title || (vkey === "default" ? "当前视频" : vkey),
        cues: [],
      };
      map.set(vkey, g);
      groups.push(g);
    }
    g.cues.push(c);
  }
  for (const g of groups) {
    g.cues.sort(compareCuesByTime);
    g.title = distillZhGroupTitle(g.rawTitle, g.cues);
  }
  return { groups, map };
}

async function checkHealth() {
  const dot = el("health-dot");
  const txt = el("health-text");
  try {
    const data = await apiFetch("/api/health");
    if (data.auth_ok === false) {
      dot.className = "dot err";
      txt.textContent = "本机服务认证未同步（请点右侧刷新）";
      return false;
    }
    dot.className = "dot ok";
    const asrMode = data.asr && data.asr.mode === "demo" ? "演示模式" :
      (data.asr && data.asr.ready ? "本机语音就绪" : "未装语音模型");
    const trInfo = data.translator || {};
    const tr = trInfo.configured
      ? `${trInfo.model || trInfo.backend}`
      : (trInfo.backend === "browser-fallback" ? "Chrome 端侧翻译" : "仅泰文");
    txt.textContent = `已连接 · ${asrMode} · ${tr}`;
    return true;
  } catch (_) {
    dot.className = "dot err";
    txt.textContent = "未检测到本机服务（请点右侧刷新或重启服务）";
    return false;
  }
}

async function refreshSessions() {
  const select = el("session-select");
  if (!settings.token) return;
  try {
    const data = await apiFetch("/api/sessions");
    const sessions = data.sessions || [];
    select.innerHTML = `<option value="">-- 历史回顾 (${sessions.length}) --</option>`;
    for (const s of sessions) {
      const opt = document.createElement("option");
      opt.value = s.id;
      opt.textContent = `${s.title} (${s.cue_count}句)`;
      if (s.id === currentSessionId) opt.selected = true;
      select.appendChild(opt);
    }
  } catch (_) {}
}

async function loadSession(sid) {
  if (!sid) {
    currentSessionId = null;
    currentCues = [];
    focusedVideoKey = "";
    selectedVideoKeys.clear();
    renderTimeline();
    return;
  }
  try {
    const data = await apiFetch(`/api/sessions/${sid}`);
    currentSessionId = data.id;
    currentCues = data.cues || [];
    selectedVideoKeys.clear();
    manualExpanded = {};
    focusedVideoKey = "";
    renderTimeline();
  } catch (err) {
    showToast(err.message, true);
  }
}

function renderFactsForGroup(group) {
  const card = el("facts-card");
  const titleEl = el("facts-title");
  const tags = el("facts-tags");
  const meta = el("facts-meta");
  if (!group || !group.cues.length) {
    card.classList.add("hidden");
    return;
  }
  const facts = extractVideoFacts(group.cues);
  if (!facts.prices.length && !facts.promoTags.length && !facts.specs.length) {
    card.classList.add("hidden");
    return;
  }
  card.classList.remove("hidden");
  const shortTitle = group.title.length > 18 ? group.title.slice(0, 18) + "…" : group.title;
  titleEl.textContent = `电商关键信息 · ${shortTitle}`;
  meta.textContent = `${facts.prices.length} 价格 · ${facts.promoTags.length} 促销`;
  tags.innerHTML = "";
  for (const p of facts.prices.slice(0, 8)) {
    const span = document.createElement("span");
    span.className = "tag price";
    span.textContent = `${p} 泰铢`;
    tags.appendChild(span);
  }
  for (const tag of facts.promoTags) {
    const span = document.createElement("span");
    span.className = "tag promo";
    span.textContent = tag;
    tags.appendChild(span);
  }
  for (const sp of facts.specs.slice(0, 6)) {
    const span = document.createElement("span");
    span.className = "tag";
    span.textContent = sp;
    tags.appendChild(span);
  }
}

function isKeyCue(c) {
  if (c.issues && c.issues.length) return true;
  const hay = `${c.th || c.text || ""} ${c.zh || ""}`;
  return /(\d+\s*(บาท|泰铢|฿)|แถม|จำกัด|เฉพาะวันนี้|买.*送|限时|限量|包邮)/.test(hay);
}

function updateFooterState(allGroups) {
  const totalGroups = allGroups.length;
  const selectedCount = allGroups.filter((g) => selectedVideoKeys.has(g.key)).length;
  const selectAllEl = el("select-all-toggle");
  selectAllEl.disabled = totalGroups === 0;
  selectAllEl.checked = totalGroups > 0 && selectedCount === totalGroups;
  selectAllEl.indeterminate = selectedCount > 0 && selectedCount < totalGroups;

  el("cue-count").textContent = `已选 ${selectedCount}/${totalGroups} 份`;
  const exportBtn = el("export-txt-btn");
  exportBtn.classList.toggle("is-muted", selectedCount === 0);
  exportBtn.textContent = selectedCount > 0 ? `导出字幕.TXT (${selectedCount})` : "导出字幕.TXT";
}

function renderTimeline() {
  const box = el("timeline");
  const empty = el("empty-state");
  const q = el("search-input").value.trim().toLowerCase();
  const onlyKey = el("only-key-toggle").checked;

  const { groups: allGroups, map: allGroupMap } = buildVideoGroups(currentCues);
  updateFooterState(allGroups);

  const filtered = currentCues.filter((c) => {
    if (onlyKey && !isKeyCue(c)) return false;
    if (!q) return true;
    return `${c.th || c.text || ""} ${c.zh || ""}`.toLowerCase().includes(q);
  });

  box.innerHTML = "";
  if (!filtered.length) {
    box.appendChild(empty);
    empty.classList.remove("hidden");
    renderFactsForGroup(null);
    return;
  }

  const groups = [];
  const groupMap = new Map();
  for (const c of filtered) {
    const vkey = c.video_key || "default";
    let g = groupMap.get(vkey);
    if (!g) {
      const fullGroup = allGroupMap.get(vkey);
      g = {
        key: vkey,
        title: (fullGroup && fullGroup.title) || c.video_title || (vkey === "default" ? "当前视频" : vkey),
        cues: [],
      };
      groupMap.set(vkey, g);
      groups.push(g);
    }
    g.cues.push(c);
  }
  for (const g of groups) {
    g.cues.sort(compareCuesByTime);
  }

  const effectiveActiveKey =
    (activeVideoKey && groupMap.has(activeVideoKey))
      ? activeVideoKey
      : groups[groups.length - 1].key;

  const expandedKeys = [];
  for (const g of groups) {
    const isActive = g.key === effectiveActiveKey;
    const isExpanded = q
      ? true
      : (Object.prototype.hasOwnProperty.call(manualExpanded, g.key)
          ? manualExpanded[g.key]
          : isActive);
    if (isExpanded) expandedKeys.push(g.key);

    const groupEl = document.createElement("div");
    groupEl.className = "video-group" + (isActive ? " active" : "") + (isExpanded ? "" : " collapsed");

    const header = document.createElement("div");
    header.className = "video-group-header";
    header.title = isExpanded ? "点击折叠此视频字幕" : "点击展开此视频字幕并查看电商关键信息";

    const titleWrap = document.createElement("div");
    titleWrap.className = "video-group-title";

    const cb = document.createElement("input");
    cb.type = "checkbox";
    cb.className = "group-checkbox";
    cb.checked = selectedVideoKeys.has(g.key);
    cb.title = "勾选以导出字幕.TXT";
    cb.addEventListener("click", (e) => e.stopPropagation());
    cb.addEventListener("change", () => {
      if (cb.checked) selectedVideoKeys.add(g.key);
      else selectedVideoKeys.delete(g.key);
      updateFooterState(allGroups);
    });

    const arrow = document.createElement("span");
    arrow.textContent = isExpanded ? "▾" : "▸";

    const label = document.createElement("span");
    label.className = "label";
    label.textContent = g.title;

    titleWrap.appendChild(cb);
    titleWrap.appendChild(arrow);
    titleWrap.appendChild(label);

    const metaWrap = document.createElement("div");
    metaWrap.className = "video-group-meta";
    if (isActive) {
      const badge = document.createElement("span");
      badge.className = "badge-live";
      badge.textContent = "当前";
      metaWrap.appendChild(badge);
    }
    const cnt = document.createElement("span");
    cnt.textContent = `${g.cues.length} 句`;
    metaWrap.appendChild(cnt);

    header.appendChild(titleWrap);
    header.appendChild(metaWrap);

    header.addEventListener("click", () => {
      const nextOpen = !isExpanded;
      manualExpanded[g.key] = nextOpen;
      if (nextOpen) {
        focusedVideoKey = g.key;
      } else if (focusedVideoKey === g.key) {
        focusedVideoKey = "";
      }
      renderTimeline();
    });
    groupEl.appendChild(header);

    const body = document.createElement("div");
    body.className = "video-group-body";

    for (const c of g.cues) {
      const item = document.createElement("div");
      item.className =
        "cue-item" +
        (c.issues && c.issues.length ? " has-issue" : "") +
        (activeCueId && c.id === activeCueId ? " playing" : "");
      item.title = "点击跳转到视频对应时间";

      const meta = document.createElement("div");
      meta.className = "cue-meta";
      meta.textContent = `${formatMs(c.start)} – ${formatMs(c.end)}`;
      item.appendChild(meta);

      if (c.zh) {
        const zh = document.createElement("div");
        zh.className = "cue-zh";
        zh.textContent = c.zh;
        item.appendChild(zh);
      }

      const th = document.createElement("div");
      th.className = "cue-th";
      th.textContent = c.th || c.text || "";
      item.appendChild(th);

      if (c.issues && c.issues.length) {
        const iss = document.createElement("div");
        iss.className = "cue-issues";
        iss.textContent = "提醒：" + c.issues.join("；");
        item.appendChild(iss);
      }

      item.addEventListener("click", async () => {
        const tabId = await getActiveTabId();
        chrome.runtime.sendMessage({ type: "SEEK_VIDEO", tabId, timeMs: c.start, cue: c }, (resp) => {
          if (resp && !resp.ok && resp.error) {
            showToast(resp.error, false);
          }
        });
      });

      body.appendChild(item);
    }

    groupEl.appendChild(body);
    box.appendChild(groupEl);
  }

  let factsKey = "";
  if (focusedVideoKey && expandedKeys.includes(focusedVideoKey)) {
    factsKey = focusedVideoKey;
  } else if (expandedKeys.includes(effectiveActiveKey)) {
    factsKey = effectiveActiveKey;
  } else if (expandedKeys.length) {
    factsKey = expandedKeys[expandedKeys.length - 1];
  }
  renderFactsForGroup(factsKey ? allGroupMap.get(factsKey) : null);

  if (autoScroll) {
    box.scrollTop = box.scrollHeight;
  }
}

function updateCaptureButton() {
  const btn = el("capture-btn");
  if (capturing) {
    btn.textContent = "停止实时翻译";
    btn.classList.add("recording");
  } else {
    btn.textContent = "开始实时翻译当前视频";
    btn.classList.remove("recording");
  }
}

function downloadText(filename, content, mime = "text/plain;charset=utf-8") {
  const blob = new Blob([content], { type: mime });
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = filename;
  a.click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

function handleExportTxt() {
  const { groups } = buildVideoGroups(currentCues);
  const chosen = groups.filter((g) => selectedVideoKeys.has(g.key));
  if (!chosen.length) {
    showToast("请先在上方勾选要导出的视频字幕", false);
    return;
  }

  const blocks = [];
  for (const g of chosen) {
    const facts = extractVideoFacts(g.cues);
    const lines = [
      "========================================",
      `视频：${g.title}`,
      "========================================",
      "【电商关键信息速览】",
    ];
    lines.push(
      facts.prices.length
        ? `- 提及价格：${facts.prices.map((p) => `${p} 泰铢`).join("、")}`
        : "- 提及价格：暂无"
    );
    if (facts.promoTags.length) {
      lines.push(`- 促销/买赠：${facts.promoTags.join("、")}`);
    }
    if (facts.specs.length) {
      lines.push(`- 规格参数：${facts.specs.join("、")}`);
    }
    lines.push("", "【双语字幕】");
    for (const c of g.cues) {
      lines.push(`[${formatMs(c.start)} - ${formatMs(c.end)}]`);
      if (c.zh) lines.push(`中文：${c.zh}`);
      lines.push(`泰文：${c.th || c.text || ""}`);
      if (c.issues && c.issues.length) {
        lines.push(`核对提醒：${c.issues.join("；")}`);
      }
      lines.push("");
    }
    blocks.push(lines.join("\n"));
  }

  const safeName = chosen.length === 1
    ? chosen[0].title.replace(/[\\/:*?"<>|]/g, "_").slice(0, 32) || "thaicue"
    : `thaicue_${chosen.length}份字幕`;
  downloadText(`${safeName}.txt`, blocks.join("\n"));
  showToast(`已导出 ${chosen.length} 份字幕`, false);
}

async function init() {
  const bundled = await readBundledLocalConfig();
  const stored = await chrome.storage.local.get(["port", "token", "overlayMode", "fontSize"]);
  settings = { ...settings, ...stored };
  if (bundled) {
    settings.port = bundled.port;
    settings.token = bundled.token;
    await chrome.storage.local.set({ port: settings.port, token: settings.token });
  }

  await checkHealth();
  await refreshSessions();

  chrome.runtime.sendMessage({ type: "GET_STATE" }, (resp) => {
    if (resp && resp.ok && resp.state) {
      capturing = Boolean(resp.state.capturing);
      if (resp.state.activeVideoKey) {
        activeVideoKey = resp.state.activeVideoKey;
        focusedVideoKey = activeVideoKey;
      }
      updateCaptureButton();
      if (resp.state.sessionId) {
        loadSession(resp.state.sessionId);
      }
    }
  });
}

el("capture-btn").addEventListener("click", async () => {
  if (capturing) {
    chrome.runtime.sendMessage({ type: "STOP_CAPTURE" }, (resp) => {
      capturing = false;
      updateCaptureButton();
      refreshSessions();
      if (resp && !resp.ok && resp.error) showToast(resp.error, true);
    });
    return;
  }
  const tabId = await getActiveTabId();
  if (!tabId) {
    showToast("未找到可捕获的活动标签页", true);
    return;
  }
  el("capture-btn").disabled = true;
  chrome.runtime.sendMessage({ type: "START_CAPTURE", tabId }, (resp) => {
    el("capture-btn").disabled = false;
    if (!resp || !resp.ok) {
      showToast((resp && resp.error) || "启动实时翻译失败", true);
      return;
    }
    capturing = true;
    currentSessionId = resp.session.id;
    currentCues = [];
    selectedVideoKeys.clear();
    manualExpanded = {};
    activeVideoKey = (resp.state && resp.state.activeVideoKey) || "";
    focusedVideoKey = activeVideoKey;
    updateCaptureButton();
    renderTimeline();
    refreshSessions();
  });
});

el("grab-sub-btn").addEventListener("click", async () => {
  const tabId = await getActiveTabId();
  chrome.runtime.sendMessage({ type: "GRAB_SUBTITLES", tabId }, (resp) => {
    if (!resp || !resp.ok) {
      showToast((resp && resp.error) || "抓取页面字幕失败", true);
      return;
    }
    currentSessionId = resp.sessionId;
    if (resp.videoKey) {
      activeVideoKey = resp.videoKey;
      focusedVideoKey = resp.videoKey;
    }
    loadSession(resp.sessionId);
    refreshSessions();
    showToast(`已抓取 ${resp.count || 0} 条页面字幕`, false);
  });
});

el("session-select").addEventListener("change", (e) => {
  loadSession(e.target.value);
});

el("delete-session-btn").addEventListener("click", async () => {
  if (!currentSessionId) return;
  try {
    await apiFetch(`/api/sessions/${currentSessionId}`, { method: "DELETE" });
    currentSessionId = null;
    currentCues = [];
    selectedVideoKeys.clear();
    renderTimeline();
    await refreshSessions();
    showToast("已删除该回顾会话", false);
  } catch (err) {
    showToast(err.message, true);
  }
});

el("select-all-toggle").addEventListener("change", (e) => {
  const { groups } = buildVideoGroups(currentCues);
  if (e.target.checked) {
    for (const g of groups) selectedVideoKeys.add(g.key);
  } else {
    selectedVideoKeys.clear();
  }
  renderTimeline();
});

async function handleReconnect() {
  if (!chrome.runtime || !chrome.runtime.id) {
    location.reload();
    return;
  }
  const btn = el("reconnect-btn");
  if (!btn || btn.classList.contains("spinning")) return;
  btn.classList.add("spinning");
  try {
    // Step 1: Reload bundled local pairing config and probe health
    const bundled = await readBundledLocalConfig();
    if (bundled) {
      settings.port = bundled.port;
      settings.token = bundled.token;
      await chrome.storage.local.set({ port: settings.port, token: settings.token });
    }
    const online = await checkHealth();
    if (online) {
      await refreshSessions();
      chrome.runtime.sendMessage({ type: "GET_STATE" }, (resp) => {
        if (resp && resp.ok && resp.state) {
          capturing = Boolean(resp.state.capturing);
          if (resp.state.activeVideoKey) {
            activeVideoKey = resp.state.activeVideoKey;
            focusedVideoKey = activeVideoKey;
          }
          updateCaptureButton();
          renderTimeline();
        }
      });
      showToast("本机服务与页面状态已刷新", false);
      return;
    }
    // Step 2: Offline -> try auto-restarting local thaicue serve via Native Messaging host
    showToast("正在尝试自动重启本机服务…", false);
    const resp = await new Promise((resolve) => {
      chrome.runtime.sendMessage({ type: "RESET_AND_RESTART" }, (r) => resolve(r || {}));
    });
    if (resp && resp.ok) {
      const reBundled = await readBundledLocalConfig();
      if (reBundled) {
        settings.port = reBundled.port;
        settings.token = reBundled.token;
        await chrome.storage.local.set({ port: settings.port, token: settings.token });
      }
      const nowOk = await checkHealth();
      if (nowOk) {
        await refreshSessions();
        showToast("已自动重启本机服务并重新连接", false);
        return;
      }
    }
    showToast((resp && resp.error) || "未连接到本机服务，请启动 thaicue serve", true);
  } finally {
    btn.classList.remove("spinning");
  }
}

el("reconnect-btn").addEventListener("click", handleReconnect);

el("search-input").addEventListener("input", renderTimeline);
el("only-key-toggle").addEventListener("change", renderTimeline);
el("export-txt-btn").addEventListener("click", handleExportTxt);

el("timeline").addEventListener("scroll", (e) => {
  const node = e.target;
  autoScroll = node.scrollHeight - node.scrollTop - node.clientHeight < 48;
});

chrome.runtime.onMessage.addListener((msg) => {
  if (!msg || msg.target !== "sidepanel") return;
  if (msg.type === "STATE_CHANGED" && msg.state) {
    capturing = Boolean(msg.state.capturing);
    if (msg.state.activeVideoKey) {
      activeVideoKey = msg.state.activeVideoKey;
      focusedVideoKey = activeVideoKey;
      manualExpanded = {};
    }
    updateCaptureButton();
    renderTimeline();
  } else if (msg.type === "VIDEO_CHANGED") {
    if (msg.videoKey && msg.videoKey !== activeVideoKey) {
      activeVideoKey = msg.videoKey;
      focusedVideoKey = msg.videoKey;
      activeCueId = null;
      manualExpanded = {};
      renderTimeline();
    }
  } else if (msg.type === "ACTIVE_CUE_CHANGED") {
    if (msg.cueId !== activeCueId) {
      activeCueId = msg.cueId;
      renderTimeline();
    }
  } else if (msg.type === "NEW_CUES") {
    if (!currentSessionId || msg.sessionId === currentSessionId) {
      currentSessionId = msg.sessionId;
      if (msg.videoKey && msg.videoKey !== activeVideoKey) {
        activeVideoKey = msg.videoKey;
        focusedVideoKey = msg.videoKey;
        manualExpanded = {};
      }
      currentCues = currentCues.concat(msg.cues || []);
      renderTimeline();
      refreshSessions();
    }
  } else if (msg.type === "TAB_AUTHORIZED") {
    showToast("已授权当前视频页，点击开始实时翻译", false);
  } else if (msg.type === "RUNTIME_ERROR" && msg.error) {
    showToast(msg.error, true);
  }
});

init();
