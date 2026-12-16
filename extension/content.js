// Content script injected on demand: renders a draggable bilingual subtitle overlay
// inside a Shadow DOM, tracks <video> switching (TikTok feed / live / VOD), replays
// cached cues on loop without re-translating, seeks on click, and reads native TextTracks.
(() => {
  if (window.__thaicueContentLoaded) return;
  window.__thaicueContentLoaded = true;

  let overlayMode = "bilingual"; // bilingual | zh | th | off
  let fontSize = 18;
  let lastCue = null;
  let lastRenderedCueId = null;
  let liveHoldUntil = 0;
  let hostEl = null;
  let thEl = null;
  let zhEl = null;
  let badgeEl = null;
  let boxEl = null;

  const IS_TIKTOK = /(^|\.)tiktok\.com$/i.test(location.hostname);
  const POS_STORAGE_KEY = "thaicue_overlay_pos_v1";

  let currentVideoKey = "";
  let currentVideoTitle = "";
  let cachedCuesByVideo = {}; // videoKey -> [cue, ...]
  let trackerTimer = null;

  function pickMainVideo() {
    const videos = Array.from(document.querySelectorAll("video")).filter((v) => {
      const r = v.getBoundingClientRect();
      return r.width >= 120 && r.height >= 80 && r.bottom > 0 && r.top < window.innerHeight;
    });
    if (!videos.length) return document.querySelector("video");
    const midY = window.innerHeight / 2;
    const midX = window.innerWidth / 2;
    function score(v) {
      const r = v.getBoundingClientRect();
      const visibleW = Math.max(0, Math.min(r.right, window.innerWidth) - Math.max(r.left, 0));
      const visibleH = Math.max(0, Math.min(r.bottom, window.innerHeight) - Math.max(r.top, 0));
      const area = visibleW * visibleH;
      const inCenter = r.top <= midY && r.bottom >= midY && r.left <= midX && r.right >= midX;
      const playing = !v.paused && !v.ended && v.readyState >= 2;
      return (playing ? 1e9 : 0) + (inCenter ? 5e8 : 0) + (!v.muted ? 1e8 : 0) + area;
    }
    videos.sort((a, b) => score(b) - score(a));
    return videos[0];
  }

  function cleanText(s, maxLen = 48) {
    return String(s || "").replace(/\s+/g, " ").trim().slice(0, maxLen);
  }

  function identifyVideo(videoEl) {
    const urlPath = location.origin + location.pathname;
    // 1. Direct video/live URL (e.g. tiktok.com/@user/video/12345 or /live, youtube.com/watch?v=...)
    const ytMatch = location.search.match(/[?&]v=([^&]+)/);
    if (ytMatch) {
      return {
        videoKey: `yt:${ytMatch[1]}`,
        videoTitle: cleanText(document.title.replace(/\s*-\s*YouTube$/i, "")) || `YouTube ${ytMatch[1]}`,
      };
    }
    if (/\/(video|photo)\/\d+/i.test(location.pathname) || /\/live\/?$/i.test(location.pathname)) {
      const rawSrc = videoEl ? (videoEl.currentSrc || videoEl.src || "").split("?")[0] : "";
      const srcSuffix = rawSrc && !rawSrc.startsWith("blob:") ? `#${rawSrc.slice(-24)}` : "";
      return {
        videoKey: `url:${urlPath}${srcSuffix}`,
        videoTitle: cleanText(document.title.replace(/\s*\|\s*TikTok$/i, "")) || urlPath,
      };
    }

    // 2. TikTok feed / multi-video SPA: inspect nearest card container around the active <video>
    if (videoEl) {
      const card = videoEl.closest(
        '[data-e2e="recommend-list-item-container"], [data-e2e="feed-video"], article, section'
      );
      if (card) {
        const videoLink = card.querySelector('a[href*="/video/"], a[href*="/photo/"]');
        const authorEl = card.querySelector('[data-e2e="video-author-uniqueid"], [data-e2e="video-author-nickname"], h3, h4');
        const descEl = card.querySelector('[data-e2e="video-desc"]');
        const author = cleanText(authorEl ? authorEl.textContent : "", 24);
        const desc = cleanText(descEl ? descEl.textContent : "", 32);
        const title = [author ? `@${author.replace(/^@/, "")}` : "", desc].filter(Boolean).join(" · ")
          || cleanText(document.title, 40);
        if (videoLink && videoLink.getAttribute("href")) {
          const hrefPath = videoLink.getAttribute("href").split("?")[0];
          return { videoKey: `card:${hrefPath}`, videoTitle: title || hrefPath };
        }
        const rawSrc = videoEl.currentSrc || videoEl.src || "";
        const stableSrc = rawSrc.split("?")[0];
        if (stableSrc && !stableSrc.startsWith("blob:")) {
          return { videoKey: `src:${stableSrc}`, videoTitle: title || "当前视频" };
        }
        if (author || desc) {
          return { videoKey: `meta:${author}|${desc}`, videoTitle: title };
        }
      }
      const rawSrc = videoEl.currentSrc || videoEl.src || "";
      if (rawSrc) {
        return {
          videoKey: `vsrc:${rawSrc.split("?")[0]}`,
          videoTitle: cleanText(document.title, 40) || "网页视频",
        };
      }
    }
    return {
      videoKey: `page:${urlPath}`,
      videoTitle: cleanText(document.title, 40) || "网页视频",
    };
  }

  function getVideoState() {
    const v = pickMainVideo();
    const id = identifyVideo(v);
    const isLive = !v || !Number.isFinite(v.duration) || v.duration <= 0;
    const currentTimeMs = v && Number.isFinite(v.currentTime) ? Math.round(v.currentTime * 1000) : -1;
    const durationMs = v && Number.isFinite(v.duration) && v.duration > 0 ? Math.round(v.duration * 1000) : 0;
    return {
      ok: Boolean(v),
      videoKey: id.videoKey,
      videoTitle: id.videoTitle,
      currentTimeMs,
      durationMs,
      isLive,
      paused: v ? Boolean(v.paused || v.ended) : false,
    };
  }

  function removeOrphanOverlays() {
    document.querySelectorAll("#thaicue-live-overlay-host").forEach((node) => {
      if (node !== hostEl) node.remove();
    });
  }

  function ensureOverlay() {
    removeOrphanOverlays();
    if (hostEl && hostEl.isConnected) return;
    hostEl = document.createElement("div");
    hostEl.id = "thaicue-live-overlay-host";
    const defaultBottom = IS_TIKTOK ? 112 : 54;
    hostEl.style.cssText =
      `position:fixed;left:50%;bottom:${defaultBottom}px;transform:translateX(-50%);z-index:2147483647;pointer-events:none;`;
    try {
      const saved = JSON.parse(localStorage.getItem(POS_STORAGE_KEY) || "null");
      if (saved && typeof saved.left === "number" && typeof saved.top === "number") {
        hostEl.style.transform = "none";
        hostEl.style.bottom = "auto";
        hostEl.style.left = Math.max(8, Math.min(window.innerWidth - 180, saved.left)) + "px";
        hostEl.style.top = Math.max(8, Math.min(window.innerHeight - 60, saved.top)) + "px";
      }
    } catch (_) {}

    const shadow = hostEl.attachShadow({ mode: "open" });
    shadow.innerHTML = `
      <style>
        .tc-box {
          pointer-events: auto;
          max-width: min(82vw, 860px);
          min-width: 220px;
          padding: 10px 16px;
          border-radius: 12px;
          background: rgba(12, 16, 24, 0.84);
          backdrop-filter: blur(8px);
          border: 1px solid rgba(255, 255, 255, 0.14);
          color: #f8fafc;
          font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", "Microsoft YaHei", "Noto Sans Thai", sans-serif;
          text-align: center;
          box-shadow: 0 8px 28px rgba(0, 0, 0, 0.42);
          cursor: move;
          user-select: none;
          display: none;
        }
        .tc-box.visible { display: block; }
        .tc-zh {
          font-size: var(--tc-size, 18px);
          font-weight: 600;
          line-height: 1.45;
          color: #ffffff;
          text-shadow: 0 1px 3px rgba(0, 0, 0, 0.6);
        }
        .tc-th {
          margin-top: 4px;
          font-size: calc(var(--tc-size, 18px) * 0.82);
          line-height: 1.4;
          color: #cbd5e1;
        }
        .tc-badge {
          margin-top: 6px;
          font-size: 11px;
          color: #fbbf24;
          display: none;
        }
        .tc-badge.show { display: block; }
      </style>
      <div class="tc-box" id="tc-box" title="拖动可调整字幕位置">
        <div class="tc-zh" id="tc-zh"></div>
        <div class="tc-th" id="tc-th"></div>
        <div class="tc-badge" id="tc-badge"></div>
      </div>
    `;

    boxEl = shadow.getElementById("tc-box");
    zhEl = shadow.getElementById("tc-zh");
    thEl = shadow.getElementById("tc-th");
    badgeEl = shadow.getElementById("tc-badge");

    let dragging = false;
    let startX = 0;
    let startY = 0;
    let origLeft = 0;
    let origTop = 0;
    boxEl.addEventListener("mousedown", (e) => {
      dragging = true;
      const rect = hostEl.getBoundingClientRect();
      hostEl.style.transform = "none";
      hostEl.style.bottom = "auto";
      hostEl.style.left = rect.left + "px";
      hostEl.style.top = rect.top + "px";
      origLeft = rect.left;
      origTop = rect.top;
      startX = e.clientX;
      startY = e.clientY;
    });
    window.addEventListener("mousemove", (e) => {
      if (!dragging) return;
      hostEl.style.left = origLeft + (e.clientX - startX) + "px";
      hostEl.style.top = origTop + (e.clientY - startY) + "px";
    });
    window.addEventListener("mouseup", () => {
      if (dragging) {
        dragging = false;
        try {
          const rect = hostEl.getBoundingClientRect();
          localStorage.setItem(POS_STORAGE_KEY, JSON.stringify({ left: rect.left, top: rect.top }));
        } catch (_) {}
      }
    });

    const mount = document.fullscreenElement || document.body || document.documentElement;
    mount.appendChild(hostEl);
  }

  document.addEventListener("fullscreenchange", () => {
    if (!hostEl) return;
    const mount = document.fullscreenElement || document.body || document.documentElement;
    if (mount && hostEl.parentElement !== mount) {
      mount.appendChild(hostEl);
    }
  });

  function renderCue() {
    ensureOverlay();
    boxEl.style.setProperty("--tc-size", `${fontSize}px`);
    if (!lastCue || overlayMode === "off") {
      boxEl.classList.remove("visible");
      return;
    }
    const thText = lastCue.th || lastCue.text || "";
    const zhText = lastCue.zh || "";
    zhEl.textContent = overlayMode === "th" ? "" : (zhText || thText);
    thEl.textContent =
      overlayMode === "bilingual" ? (zhText ? thText : "") :
      overlayMode === "th" ? thText : "";
    const issues = Array.isArray(lastCue.issues) ? lastCue.issues : [];
    if (issues.length) {
      badgeEl.textContent = "核对提示：" + issues[0];
      badgeEl.classList.add("show");
    } else {
      badgeEl.textContent = "";
      badgeEl.classList.remove("show");
    }
    boxEl.classList.add("visible");
  }

  function startVideoTracker() {
    if (trackerTimer) return;
    trackerTimer = setInterval(() => {
      // Self-destruct cleanly if this content script belongs to a reloaded/removed extension.
      if (!chrome.runtime || !chrome.runtime.id) {
        clearInterval(trackerTimer);
        trackerTimer = null;
        if (hostEl && hostEl.isConnected) hostEl.remove();
        return;
      }
      const st = getVideoState();
      if (!st.videoKey) return;
      if (st.videoKey !== currentVideoKey) {
        currentVideoKey = st.videoKey;
        currentVideoTitle = st.videoTitle;
        lastRenderedCueId = null;
        // Clear previous video's subtitle immediately on switch
        lastCue = null;
        renderCue();
        try {
          chrome.runtime.sendMessage({
            target: "background",
            type: "VIDEO_CHANGED",
            videoKey: st.videoKey,
            videoTitle: st.videoTitle,
            isLive: st.isLive,
            durationMs: st.durationMs,
          }).catch(() => {});
        } catch (_) {}
      }

      // Replay cached cues with <100ms precision on single-video loop without re-translating
      const list = cachedCuesByVideo[currentVideoKey];
      if (!st.isLive && list && list.length && st.currentTimeMs >= 0) {
        const t = st.currentTimeMs;
        // Prefer the latest cue whose spoken interval covers t (never stick on an expired cue).
        let hit = null;
        for (let i = list.length - 1; i >= 0; i--) {
          const c = list[i];
          if (t >= (c.start - 100) && t <= (c.end + 120)) {
            hit = c;
            break;
          }
        }
        if (hit && hit.id !== lastRenderedCueId) {
          lastRenderedCueId = hit.id;
          lastCue = hit;
          liveHoldUntil = 0;
          renderCue();
          try {
            chrome.runtime.sendMessage({
              target: "background",
              type: "ACTIVE_CUE_CHANGED",
              videoKey: currentVideoKey,
              cueId: hit.id,
            }).catch(() => {});
          } catch (_) {}
        } else if (
          !hit &&
          lastCue &&
          lastRenderedCueId !== null &&
          Date.now() > liveHoldUntil &&
          (t < lastCue.start - 300 || t > lastCue.end + 650)
        ) {
          lastRenderedCueId = null;
          lastCue = null;
          renderCue();
        }
      }
    }, 100);
  }

  function grabTextTracks() {
    const video = pickMainVideo();
    if (!video || !video.textTracks || !video.textTracks.length) {
      return { ok: false, error: "当前视频未提供原生 TextTrack 字幕轨" };
    }
    let chosen = null;
    for (const track of Array.from(video.textTracks)) {
      if ((track.language || "").toLowerCase().startsWith("th")) {
        chosen = track;
        break;
      }
    }
    if (!chosen) {
      chosen = Array.from(video.textTracks).find((t) => t.cues && t.cues.length > 0);
    }
    if (!chosen) {
      return { ok: false, error: "未检测到已加载的字幕轨道（可先在播放器打开字幕后再试）" };
    }
    if (chosen.mode === "disabled") {
      chosen.mode = "hidden";
    }
    const id = identifyVideo(video);
    const items = [];
    for (const c of Array.from(chosen.cues || [])) {
      const text = String(c.text || "").replace(/<[^>]+>/g, " ").replace(/\s+/g, " ").trim();
      if (!text) continue;
      items.push({
        start: Math.max(0, Math.round(c.startTime * 1000)),
        end: Math.max(200, Math.round(c.endTime * 1000)),
        text,
        origin: "page_track",
        video_key: id.videoKey,
        video_title: id.videoTitle,
      });
    }
    if (!items.length) {
      return { ok: false, error: "字幕轨道当前为空（部分平台需播放几秒后才加载）" };
    }
    return { ok: true, items, videoKey: id.videoKey, videoTitle: id.videoTitle };
  }

  removeOrphanOverlays();
  startVideoTracker();

  chrome.runtime.onMessage.addListener((msg, _sender, sendResponse) => {
    if (!msg) return;
    if (msg.type === "PING") {
      removeOrphanOverlays();
  startVideoTracker();
      sendResponse({ ok: true });
      return;
    }
    if (msg.type === "OVERLAY_CONFIG") {
      if (msg.overlayMode) overlayMode = msg.overlayMode;
      if (msg.fontSize) fontSize = Number(msg.fontSize) || 18;
      renderCue();
      sendResponse({ ok: true });
      return;
    }
    if (msg.type === "SYNC_VIDEO_CUES") {
      if (msg.videoKey && Array.isArray(msg.cues)) {
        cachedCuesByVideo[msg.videoKey] = msg.cues;
      }
      sendResponse({ ok: true });
      return;
    }
    if (msg.type === "SHOW_CUE") {
      lastCue = msg.cue || null;
      lastRenderedCueId = lastCue ? lastCue.id : null;
      liveHoldUntil = lastCue ? Date.now() + 4000 : 0;
      if (lastCue && lastCue.video_key) {
        const arr = cachedCuesByVideo[lastCue.video_key] || [];
        if (!arr.some((c) => c.id === lastCue.id)) {
          arr.push(lastCue);
          cachedCuesByVideo[lastCue.video_key] = arr;
        }
      }
      renderCue();
      sendResponse({ ok: true });
      return;
    }
    if (msg.type === "CLEAR_CUE") {
      lastCue = null;
      lastRenderedCueId = null;
      renderCue();
      sendResponse({ ok: true });
      return;
    }
    if (msg.type === "GET_VIDEO_STATE") {
      sendResponse(getVideoState());
      return;
    }
    if (msg.type === "GET_VIDEO_TIME") {
      const st = getVideoState();
      sendResponse({ ok: st.ok, currentTimeMs: st.currentTimeMs });
      return;
    }
    if (msg.type === "SEEK_VIDEO") {
      const v = pickMainVideo();
      if (!v) {
        sendResponse({ ok: false, error: "当前页面未找到视频元素" });
        return;
      }
      if (!Number.isFinite(v.duration) || v.duration <= 0) {
        if (msg.cue) {
          lastCue = msg.cue;
          renderCue();
        }
        sendResponse({ ok: false, live: true, error: "直播流不支持进度条回跳，已将该句重新显示在字幕浮层" });
        return;
      }
      const targetSec = Math.max(0, Math.min(v.duration, (Number(msg.timeMs) || 0) / 1000));
      v.currentTime = targetSec;
      v.play().catch(() => {});
      sendResponse({ ok: true, currentTime: targetSec });
      return;
    }
    if (msg.type === "GRAB_TEXT_TRACKS") {
      sendResponse(grabTextTracks());
    }
  });
})();
