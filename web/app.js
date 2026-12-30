const IS_LOCAL_API =
  window.location.hostname === "127.0.0.1" || window.location.hostname === "localhost";
const SAVED_BUILDING_KEY = "dh_bangbae_default_building";
const VISITOR_ID_KEY = "dh_bangbae_visitor_id";

// 상단 배너(서울법대 공인중개사사무소) 랜덤 문구 목록
const BANNER_MESSAGES = [
  "주차는 편하게, 매매·전세는 든든하게",
  "빈자리 찾는 센스, 좋은 매물 찾는 안목",
  "절세를 위한 교환·매매 상담 상시 가능",
  "디에이치방배 전문 · 믿고 맡기는 중개",
  "디에이치방배 실시간 시세·매물 문의",
  "매매·전월세·교환, 지금 바로 무료 상담",
];
const BANNER_PERIODIC_TEXT = "서울법대공인중개사사무소";

// 하단 배너(머리편한신경과·내과) 랜덤 문구 목록
const BOTTOM_BANNER_MESSAGES = [
  "디에이치방배 3층 · 머리편한신경과·내과",
  "두통·어지럼 · 뇌혈관질환 · 인지장애",
  "신경과·내과 진료 | 서영배 원장",
  "머리편한신경과·내과 예약 02-6242-1119",
  "디에이치방배 상가 3층 225호",
  "두통·어지럼증 정밀진료 | 신경과·내과",
  "뇌혈관·인지장애 클리닉 | 신경과·내과",
  "우리 단지 3층 머리편한신경과·내과",
];

function startRotatingBanner(elementId, messages, intervalMs = 8000, periodicText = "", periodicEvery = 0) {
  const el = document.getElementById(elementId);
  if (!el || !messages || messages.length === 0) return;

  let currentIdx = Math.floor(Math.random() * messages.length);
  let tick = 1;
  el.textContent = messages[currentIdx];

  if (messages.length > 1 || periodicText) {
    setInterval(() => {
      tick += 1;
      let nextText;
      if (periodicText && periodicEvery > 0 && tick % periodicEvery === 0) {
        nextText = periodicText;
      } else {
        let nextIdx = currentIdx;
        if (messages.length > 1) {
          while (nextIdx === currentIdx) {
            nextIdx = Math.floor(Math.random() * messages.length);
          }
        }
        currentIdx = nextIdx;
        nextText = messages[currentIdx];
      }
      el.style.opacity = "0";
      setTimeout(() => {
        el.textContent = nextText;
        el.style.opacity = "1";
      }, 220);
    }, intervalMs);
  }
}

startRotatingBanner("header-banner-text", BANNER_MESSAGES, 8000, BANNER_PERIODIC_TEXT, 3);
startRotatingBanner("bottom-banner-text", BOTTOM_BANNER_MESSAGES, 8000);

function getVisitorId() {
  let vid = localStorage.getItem(VISITOR_ID_KEY);
  if (!vid) {
    vid =
      typeof crypto !== "undefined" && crypto.randomUUID
        ? crypto.randomUUID()
        : `v_${Date.now().toString(36)}_${Math.random().toString(36).slice(2, 10)}`;
    localStorage.setItem(VISITOR_ID_KEY, vid);
  }
  return vid;
}

const CLIENT_IP_KEY = "dh_bangbae_client_ip";

async function getClientIp() {
  const cached = sessionStorage.getItem(CLIENT_IP_KEY);
  if (cached !== null) return cached;
  try {
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), 1500);
    const res = await fetch("https://api64.ipify.org?format=json", { signal: controller.signal });
    clearTimeout(timer);
    const data = await res.json();
    const ip = String(data.ip || "").trim();
    sessionStorage.setItem(CLIENT_IP_KEY, ip);
    return ip;
  } catch {
    return "";
  }
}

async function sendStatEvent(eventName, building = "ALL", zoneId = "") {
  const endpoint = (window.STATS_ENDPOINT || "").trim();
  if (!endpoint || IS_LOCAL_API) return;
  const device = window.innerWidth <= 900 ? "mobile" : "desktop";
  const clientIp = await getClientIp();
  const payload = JSON.stringify({
    visitor_id: getVisitorId(),
    client_ip: clientIp,
    event: eventName,
    building: building || "ALL",
    zone_id: zoneId || "",
    device,
  });
  try {
    fetch(endpoint, {
      method: "POST",
      mode: "no-cors",
      headers: { "Content-Type": "text/plain;charset=utf-8" },
      body: payload,
      keepalive: true,
    }).catch(() => {});
  } catch {
    // ignore analytics errors
  }
}

const state = {
  data: null,
  collector: null,
  blockFilter: "ALL",
  buildingFilter: "ALL",
  floorFilter: "ALL",
  selectedZoneId: null,
  initializedDefault: false,
  showHighlight: true,
  showNumbers: true,
  zoom: 1,
  panX: 0,
  panY: 0,
  lastImageKey: "",
};

const els = {
  collectorBanner: document.getElementById("collector-banner"),
  kpiTotalEmpty: document.getElementById("kpi-total-empty"),
  btnCollect: document.getElementById("btn-collect"),
  tabAll: document.getElementById("tab-all"),
  tabA: document.getElementById("tab-a"),
  tabB: document.getElementById("tab-b"),
  buildingSelect: document.getElementById("building-select"),
  btnMyBuilding: document.getElementById("btn-my-building"),
  btnResetFilter: document.getElementById("btn-reset-filter"),
  welcomeModal: document.getElementById("welcome-modal"),
  modalBuildingSelect: document.getElementById("modal-building-select"),
  btnModalConfirm: document.getElementById("btn-modal-confirm"),
  btnModalSkip: document.getElementById("btn-modal-skip"),
  floorFilters: document.getElementById("floor-filters"),
  zoneList: document.getElementById("zone-list"),
  zoneListCount: document.getElementById("zone-list-count"),
  currentZoneTitle: document.getElementById("current-zone-title"),
  currentZoneBadge: document.getElementById("current-zone-badge"),
  zoomLabel: document.getElementById("zoom-label"),
  btnZoomIn: document.getElementById("btn-zoom-in"),
  btnZoomOut: document.getElementById("btn-zoom-out"),
  btnZoomReset: document.getElementById("btn-zoom-reset"),
  mapViewport: document.getElementById("map-viewport"),
  mapStage: document.getElementById("map-stage"),
  mapImage: document.getElementById("map-image"),
  markerLayer: document.getElementById("marker-layer"),
  emptyState: document.getElementById("empty-state"),
  emptyStateTitle: document.getElementById("empty-state-title"),
};

async function fetchStatus() {
  const ts = Date.now();
  if (IS_LOCAL_API) {
    try {
      const [statusRes, colRes] = await Promise.all([
        fetch(`/api/status?t=${ts}`),
        fetch(`/api/collector?t=${ts}`),
      ]);
      if (statusRes.ok) {
        state.data = await statusRes.json();
        state.collector = colRes.ok ? await colRes.json() : null;
      } else {
        throw new Error("local api unavailable");
      }
    } catch {
      const res = await fetch(`./data/parking_status.json?t=${ts}`);
      state.data = await res.json();
      state.collector = null;
    }
  } else {
    const res = await fetch(`./data/parking_status.json?t=${ts}`, { cache: "no-store" });
    state.data = await res.json();
    state.collector = null;
  }

  if (!state.initializedDefault && state.data.zones.length > 0) {
    state.initializedDefault = true;
    const saved = localStorage.getItem(SAVED_BUILDING_KEY);
    if (saved) {
      state.buildingFilter = saved;
      updateMyBuildingButtonLabel(saved);
    } else {
      openWelcomeModal();
    }
    ensureSelectedZoneInFilter();
    sendStatEvent("visit", saved || "ALL", state.selectedZoneId || "");
  }

  if (!state.selectedZoneId && state.data.zones.length > 0) {
    const firstActive = state.data.zones.find((z) => z.has_capture);
    state.selectedZoneId = (firstActive || state.data.zones[0]).id;
  }
  renderAll();
}

function getAllBuildingNames() {
  if (!state.data) return [];
  const set = new Set();
  for (const z of state.data.zones) {
    for (const b of z.buildings || []) set.add(b);
  }
  return [...set].sort((a, b) => (parseInt(a, 10) || 0) - (parseInt(b, 10) || 0));
}

function updateMyBuildingButtonLabel(saved) {
  if (!els.btnMyBuilding) return;
  els.btnMyBuilding.textContent =
    saved && saved !== "ALL" ? `🏠 내 동: ${saved}` : "🏠 내 동 설정";
}

function openWelcomeModal() {
  const buildings = getAllBuildingNames();
  const saved = localStorage.getItem(SAVED_BUILDING_KEY) || "";
  const opts = [`<option value="">동을 선택해 주세요</option>`];
  for (const b of buildings) {
    opts.push(`<option value="${b}" ${saved === b ? "selected" : ""}>${b}</option>`);
  }
  els.modalBuildingSelect.innerHTML = opts.join("");
  els.welcomeModal.classList.remove("hidden");
}

function closeWelcomeModal() {
  els.welcomeModal.classList.add("hidden");
}

function applySavedBuilding(building) {
  localStorage.setItem(SAVED_BUILDING_KEY, building);
  updateMyBuildingButtonLabel(building);
  state.blockFilter = "ALL";
  state.buildingFilter = building;
  state.floorFilter = "ALL";
  document.querySelectorAll(".tab-btn").forEach((b) => {
    b.classList.toggle("active", b.dataset.block === "ALL");
  });
  ensureSelectedZoneInFilter();
  closeWelcomeModal();
  renderAll();
  sendStatEvent("set_home", building, state.selectedZoneId || "");
}

async function handleActionButton() {
  if (!IS_LOCAL_API) {
    els.btnCollect.disabled = true;
    els.btnCollect.textContent = "새로고침 중...";
    try {
      state.lastImageKey = "";
      await fetchStatus();
    } finally {
      els.btnCollect.disabled = false;
      els.btnCollect.textContent = "↻ 최신 현황 새로고침";
    }
    return;
  }

  els.btnCollect.disabled = true;
  els.btnCollect.textContent = "수집 시작 중...";
  try {
    const res = await fetch("/api/collect-now", { method: "POST" });
    const body = await res.json();
    els.collectorBanner.textContent = body.message;
    await fetchStatus();
  } catch {
    els.collectorBanner.textContent = "수집 요청 실패: 서버 상태를 확인해 주세요.";
  } finally {
    updateCollectButton();
  }
}

function updateCollectButton() {
  const updatedText = `마지막 업데이트: ${formatTime(state.data?.updated_at)}`;
  if (!IS_LOCAL_API) {
    els.btnCollect.style.display = "none";
    els.collectorBanner.textContent = "";
    els.collectorBanner.style.display = "none";
    return;
  }

  els.btnCollect.style.display = "";
  const running =
    state.collector && (state.collector.process_running || state.collector.state === "running");
  els.btnCollect.disabled = !!running;
  els.btnCollect.textContent = running ? "수집 진행 중..." : "▶ 지금 전체 수집";
  if (running && state.collector && state.collector.message) {
    const progress =
      state.collector.collected != null ? ` (${state.collector.collected}개 완료)` : "";
    els.collectorBanner.textContent = `${state.collector.message}${progress}`;
  } else {
    els.collectorBanner.textContent = updatedText;
  }
}

function formatTime(iso) {
  if (!iso) return "-";
  const d = new Date(iso);
  const day = d.getDate();
  const time = d.toLocaleTimeString("ko-KR", { hour12: false });
  return `${day}일 ${time}`;
}

function getZonesByBlockAndBuilding() {
  if (!state.data) return [];
  return state.data.zones.filter((z) => {
    if (state.blockFilter !== "ALL" && z.block !== state.blockFilter) return false;
    if (state.buildingFilter !== "ALL") {
      const bList = z.buildings || [];
      if (!bList.includes(state.buildingFilter)) return false;
    }
    return true;
  });
}

function getFilteredZones() {
  return getZonesByBlockAndBuilding().filter((z) => {
    if (state.floorFilter !== "ALL" && z.floor !== state.floorFilter) return false;
    return true;
  });
}

function renderBuildingSelect() {
  const pool =
    state.blockFilter === "ALL"
      ? state.data.zones
      : state.data.zones.filter((z) => z.block === state.blockFilter);

  const bMap = new Map();
  for (const z of pool) {
    for (const b of z.buildings || []) {
      if (!bMap.has(b)) {
        bMap.set(b, { empty: 0, total: 0, floors: new Set() });
      }
      const info = bMap.get(b);
      info.empty += z.empty_count || 0;
      info.total += z.total_spots || 0;
      info.floors.add(z.floor);
    }
  }

  const sortedBuildings = [...bMap.keys()].sort((a, b) => {
    const na = parseInt(a, 10) || 0;
    const nb = parseInt(b, 10) || 0;
    return na - nb;
  });

  if (state.buildingFilter !== "ALL" && !bMap.has(state.buildingFilter)) {
    state.buildingFilter = "ALL";
  }

  const opts = [`<option value="ALL">전체 동</option>`];
  for (const b of sortedBuildings) {
    opts.push(
      `<option value="${b}" ${state.buildingFilter === b ? "selected" : ""}>${b}</option>`
    );
  }
  els.buildingSelect.innerHTML = opts.join("");
}

const OFFICIAL_TOTAL_CAPACITY = 5557;

function renderKpis() {
  const d = state.data;
  const cap = OFFICIAL_TOTAL_CAPACITY;
  const pct = cap > 0 ? Math.round((d.total_empty / cap) * 100) : 0;
  els.kpiTotalEmpty.textContent = `${d.total_empty} / ${cap} (${pct}%)`;

  const aZones = d.zones.filter((z) => z.block === "A");
  const bZones = d.zones.filter((z) => z.block === "B");
  const aEmpty = aZones.reduce((s, z) => s + (z.empty_count || 0), 0);
  const bEmpty = bZones.reduce((s, z) => s + (z.empty_count || 0), 0);
  els.tabAll.textContent = `전체 (${d.total_zones})`;
  els.tabA.textContent = `A블록 (${aEmpty})`;
  els.tabB.textContent = `B블록 (${bEmpty})`;

  updateCollectButton();
}

function renderFloorFilters() {
  const pool = getZonesByBlockAndBuilding();

  const uniqueFloors = [...new Set(pool.map((z) => z.floor))].sort();
  const floors = ["ALL", ...uniqueFloors];

  if (!floors.includes(state.floorFilter)) {
    state.floorFilter = "ALL";
  }

  els.floorFilters.innerHTML = floors
    .map((f) => {
      const fEmpty =
        f === "ALL"
          ? null
          : pool.filter((z) => z.floor === f).reduce((s, z) => s + (z.empty_count || 0), 0);
      const label = f === "ALL" ? "전체 층" : `${f} (${fEmpty})`;
      return `<button class="floor-chip ${state.floorFilter === f ? "active" : ""}" data-floor="${f}" type="button">${label}</button>`;
    })
    .join("");

  els.floorFilters.querySelectorAll(".floor-chip").forEach((btn) => {
    btn.addEventListener("click", () => {
      state.floorFilter = btn.dataset.floor;
      ensureSelectedZoneInFilter();
      renderFloorFilters();
      renderZoneList();
      renderViewer();
    });
  });
}

function ensureSelectedZoneInFilter() {
  const filtered = getFilteredZones();
  if (filtered.length > 0 && !filtered.some((z) => z.id === state.selectedZoneId)) {
    state.selectedZoneId = filtered[0].id;
    resetZoom();
  }
}

function renderZoneList() {
  const zones = getFilteredZones();
  els.zoneListCount.textContent = `${zones.length}개`;

  els.zoneList.innerHTML = zones
    .map((z) => {
      const isSelected = z.id === state.selectedZoneId;
      const badge = z.has_capture
        ? `<span class="zone-badge live">${z.empty_count} / ${z.total_spots || z.empty_count}</span>`
        : `<span class="zone-badge pending">대기중</span>`;
      return `
        <li class="zone-item ${isSelected ? "selected" : ""}" data-id="${z.id}">
          <div class="zone-item-main">
            <span class="zone-code">${z.id} · ${z.block}블록 ${z.floor}</span>
          </div>
          ${badge}
        </li>
      `;
    })
    .join("");

  els.zoneList.querySelectorAll(".zone-item").forEach((item) => {
    item.addEventListener("click", () => {
      state.selectedZoneId = item.dataset.id;
      resetZoom();
      renderZoneList();
      renderViewer();
    });
  });
}

function resolveMapUrl(zone) {
  if (!zone.map_url) return null;
  if (!IS_LOCAL_API && zone.map_url.startsWith("/assets/maps/")) {
    return `./maps/${zone.map_url.split("/").pop()}`;
  }
  return zone.map_url;
}

function renderViewer() {
  const zone = state.data.zones.find((z) => z.id === state.selectedZoneId);
  if (!zone) return;

  els.currentZoneTitle.textContent = zone.buildings_label
    ? `${zone.buildings_label} (${zone.floor})`
    : `${zone.id} (${zone.floor})`;

  const mapUrl = resolveMapUrl(zone);
  if (!zone.has_capture || !mapUrl) {
    els.currentZoneBadge.textContent = "미수집 구역";
    els.mapStage.style.display = "none";
    els.emptyState.classList.remove("hidden");
    els.emptyStateTitle.textContent = `${zone.id} 구역 데이터가 아직 없습니다`;
    return;
  }

  els.emptyState.classList.add("hidden");
  els.mapStage.style.display = "inline-block";
  const zTotal = zone.total_spots || zone.empty_count;
  const zoneUpdated = zone.updated_at ? ` · 업데이트 ${formatTime(zone.updated_at)}` : "";
  els.currentZoneBadge.textContent = `빈자리 ${zone.empty_count} / 전체 ${zTotal}대${zoneUpdated}`;

  const imgKey = `${zone.id}|${zone.updated_at || ""}`;
  if (state.lastImageKey !== imgKey) {
    els.mapImage.src = `${mapUrl}?t=${encodeURIComponent(zone.updated_at || Date.now())}`;
    state.lastImageKey = imgKey;
  }

  renderMarkers(zone);
}

function renderMarkers(zone) {
  const frag = document.createDocumentFragment();

  if (state.showHighlight) {
    for (const spot of zone.spots || []) {
      const el = document.createElement("div");
      const kindCls =
        spot.kind === "disabled"
          ? "disabled"
          : spot.kind === "compact"
            ? "compact"
            : "regular";
      el.className = `spot-marker ${kindCls}`;
      el.style.left = `${(spot.x_pct * 100).toFixed(3)}%`;
      el.style.top = `${(spot.y_pct * 100).toFixed(3)}%`;
      el.title =
        spot.kind === "disabled"
          ? `장애인 빈자리 #${spot.id}`
          : spot.kind === "compact"
            ? `경차 빈자리 #${spot.id}`
            : `빈칸 #${spot.id}`;
      if (state.showNumbers) {
        el.textContent = String(spot.id);
      }
      frag.appendChild(el);
    }
  }

  els.markerLayer.innerHTML = "";
  els.markerLayer.appendChild(frag);
}

function applyTransform() {
  els.mapStage.style.transform = `translate(${state.panX}px, ${state.panY}px) scale(${state.zoom})`;
  els.zoomLabel.textContent = `${Math.round(state.zoom * 100)}%`;
}

function resetZoom() {
  state.zoom = 1;
  state.panX = 0;
  state.panY = 0;
  applyTransform();
}

function renderAll() {
  renderKpis();
  renderBuildingSelect();
  renderFloorFilters();
  renderZoneList();
  renderViewer();
}

// Event bindings
document.querySelectorAll(".tab-btn").forEach((btn) => {
  btn.addEventListener("click", () => {
    document.querySelectorAll(".tab-btn").forEach((b) => b.classList.remove("active"));
    btn.classList.add("active");
    state.blockFilter = btn.dataset.block;
    state.buildingFilter = "ALL";
    state.floorFilter = "ALL";
    ensureSelectedZoneInFilter();
    renderAll();
  });
});

els.buildingSelect.addEventListener("change", (e) => {
  state.buildingFilter = e.target.value;
  state.floorFilter = "ALL";
  ensureSelectedZoneInFilter();
  renderFloorFilters();
  renderZoneList();
  renderViewer();
  if (state.buildingFilter !== "ALL") {
    sendStatEvent("building", state.buildingFilter, state.selectedZoneId || "");
  }
});

els.btnResetFilter.addEventListener("click", () => {
  state.blockFilter = "ALL";
  state.buildingFilter = "ALL";
  state.floorFilter = "ALL";
  document.querySelectorAll(".tab-btn").forEach((b) => {
    b.classList.toggle("active", b.dataset.block === "ALL");
  });
  ensureSelectedZoneInFilter();
  renderAll();
});

els.btnMyBuilding.addEventListener("click", openWelcomeModal);

els.btnModalConfirm.addEventListener("click", () => {
  const chosen = els.modalBuildingSelect.value;
  if (!chosen) {
    els.modalBuildingSelect.focus();
    return;
  }
  applySavedBuilding(chosen);
});

els.btnModalSkip.addEventListener("click", () => {
  applySavedBuilding("ALL");
});

els.welcomeModal.addEventListener("click", (e) => {
  if (e.target === els.welcomeModal && localStorage.getItem(SAVED_BUILDING_KEY)) {
    closeWelcomeModal();
  }
});

els.btnCollect.addEventListener("click", handleActionButton);

els.btnZoomIn.addEventListener("click", () => {
  state.zoom = Math.min(3, +(state.zoom + 0.25).toFixed(2));
  applyTransform();
});

els.btnZoomOut.addEventListener("click", () => {
  state.zoom = Math.max(0.6, +(state.zoom - 0.25).toFixed(2));
  applyTransform();
});

els.btnZoomReset.addEventListener("click", resetZoom);

els.mapViewport.addEventListener("wheel", (e) => {
  e.preventDefault();
  const delta = e.deltaY < 0 ? 0.15 : -0.15;
  state.zoom = Math.min(3.5, Math.max(0.6, +(state.zoom + delta).toFixed(2)));
  applyTransform();
});

let dragging = false;
let startX = 0;
let startY = 0;

els.mapViewport.addEventListener("mousedown", (e) => {
  dragging = true;
  startX = e.clientX - state.panX;
  startY = e.clientY - state.panY;
  els.mapViewport.classList.add("dragging");
});

window.addEventListener("mousemove", (e) => {
  if (!dragging) return;
  state.panX = e.clientX - startX;
  state.panY = e.clientY - startY;
  applyTransform();
});

window.addEventListener("mouseup", () => {
  dragging = false;
  els.mapViewport.classList.remove("dragging");
});

// Touch pan, pinch-to-zoom, and double-tap zoom for mobile devices (iOS/Android/KakaoTalk)
let touchDragging = false;
let touchStartX = 0;
let touchStartY = 0;
let pinchStartDist = 0;
let pinchStartZoom = 1;
let lastTapTime = 0;

function getTouchDist(touches) {
  const dx = touches[0].clientX - touches[1].clientX;
  const dy = touches[0].clientY - touches[1].clientY;
  return Math.hypot(dx, dy);
}

els.mapViewport.addEventListener(
  "touchstart",
  (e) => {
    els.mapStage.classList.add("interacting");
    if (e.touches.length === 1) {
      const now = Date.now();
      if (now - lastTapTime < 280) {
        e.preventDefault();
        if (state.zoom > 1.2) {
          resetZoom();
        } else {
          state.zoom = 2.0;
          applyTransform();
        }
        lastTapTime = 0;
        touchDragging = false;
        return;
      }
      lastTapTime = now;
      touchDragging = true;
      touchStartX = e.touches[0].clientX - state.panX;
      touchStartY = e.touches[0].clientY - state.panY;
    } else if (e.touches.length === 2) {
      e.preventDefault();
      touchDragging = false;
      pinchStartDist = getTouchDist(e.touches);
      pinchStartZoom = state.zoom;
    }
  },
  { passive: false }
);

els.mapViewport.addEventListener(
  "touchmove",
  (e) => {
    if (e.touches.length === 1 && touchDragging) {
      e.preventDefault();
      state.panX = e.touches[0].clientX - touchStartX;
      state.panY = e.touches[0].clientY - touchStartY;
      applyTransform();
    } else if (e.touches.length === 2 && pinchStartDist > 0) {
      e.preventDefault();
      const dist = getTouchDist(e.touches);
      const nextZoom = pinchStartZoom * (dist / pinchStartDist);
      state.zoom = Math.min(4.0, Math.max(0.6, +nextZoom.toFixed(2)));
      applyTransform();
    }
  },
  { passive: false }
);

els.mapViewport.addEventListener("touchend", (e) => {
  if (e.touches.length === 1) {
    // Transition smoothly from pinch to single-finger pan
    pinchStartDist = 0;
    touchDragging = true;
    touchStartX = e.touches[0].clientX - state.panX;
    touchStartY = e.touches[0].clientY - state.panY;
  } else {
    touchDragging = false;
    pinchStartDist = 0;
    els.mapStage.classList.remove("interacting");
  }
});

// Auto-poll: 3s while collecting locally, 15s local idle, 20s on public GitHub Pages
async function pollLoop() {
  try {
    await fetchStatus();
  } catch {
    // ignore transient network errors
  }
  const running =
    IS_LOCAL_API &&
    state.collector &&
    (state.collector.process_running || state.collector.state === "running");
  const nextMs = IS_LOCAL_API ? (running ? 3000 : 15000) : 20000;
  setTimeout(pollLoop, nextMs);
}

// Immediately fetch latest data when user returns to the tab or unlocks phone;
// also log a new visit if returning after 5+ minutes with the tab left open.
let lastVisitLogTs = Date.now();
document.addEventListener("visibilitychange", () => {
  if (document.visibilityState === "visible") {
    fetchStatus().catch(() => {});
    const now = Date.now();
    if (now - lastVisitLogTs >= 5 * 60 * 1000) {
      lastVisitLogTs = now;
      sendStatEvent("visit", state.buildingFilter || "ALL", state.selectedZoneId || "");
    }
  }
});

pollLoop();
