/* Minimalist XMR-ETA Dashboard Controller */

(function () {
  const CHART_IDS = ["wait-time", "block-usage", "block-size", "mempool", "mempool-tiers", "tph"];
  const VALID_RANGES = new Set(["6h", "24h", "7d", "30d", "90d", "1y", "all"]);
  const VALID_STATUS_LEVELS = new Set(["smooth", "busy", "congested"]);
  const instances = {};

  const urlParams = new URLSearchParams(window.location.search);
  const isEmbedded = urlParams.get("embedded") === "1" || urlParams.get("embedded") === "true";
  let lastReportedHeight = 0;
  let lastReportedTheme = "";
  let refreshInFlight = false;
  let lastRefreshMs = 0;

  function safeStorageGet(key) {
    try {
      return window.localStorage.getItem(key);
    } catch (_) {
      return null;
    }
  }

  function safeStorageSet(key, value) {
    try {
      window.localStorage.setItem(key, value);
    } catch (_) {}
  }

  const configuredParentOrigins = (function () {
    const origins = new Set(["https://xmr-tw.org"]);
    const meta = document.querySelector('meta[name="xmr-eta-frame-ancestors"]');
    if (meta && meta.content) {
      meta.content.split(/\s+/).forEach((tok) => {
        if (!tok) return;
        try {
          const u = new URL(tok);
          if (u.protocol === "http:" || u.protocol === "https:") origins.add(u.origin);
        } catch (_) {}
      });
    }
    return origins;
  })();

  function isAllowedParentOrigin(origin) {
    if (!origin) return false;
    if (configuredParentOrigins.has(origin) || origin === window.location.origin) return true;
    try {
      const u = new URL(origin);
      return (u.protocol === "http:" || u.protocol === "https:") &&
        (u.hostname === "localhost" || u.hostname === "127.0.0.1");
    } catch (_) {
      return false;
    }
  }

  function resolveParentOrigin() {
    if (!document.referrer) return null;
    try {
      const origin = new URL(document.referrer).origin;
      return isAllowedParentOrigin(origin) ? origin : null;
    } catch (_) {
      return null;
    }
  }

  let parentTargetOrigin = resolveParentOrigin() || "*";

  function detectLang() {
    const q = urlParams.get("lang");
    if (q) return q.toLowerCase().startsWith("en") ? "en" : "zh-TW";
    const saved = safeStorageGet("xmr_eta_lang");
    if (saved === "zh-TW" || saved === "en") return saved;
    const langs = (navigator.languages && navigator.languages.length ? navigator.languages : [navigator.language || "zh-TW"]);
    const primary = String(langs[0] || "zh-TW").toLowerCase();
    return primary.startsWith("zh") ? "zh-TW" : "en";
  }

  function detectCurrency(lang) {
    const q = urlParams.get("currency");
    if (q) return q.toUpperCase() === "USD" ? "USD" : "TWD";
    const saved = safeStorageGet("xmr_eta_currency");
    if (saved === "TWD" || saved === "USD") return saved;
    return lang.startsWith("zh") ? "TWD" : "USD";
  }

  function detectTheme() {
    const q = urlParams.get("theme");
    if (q === "light" || q === "dark") return q;
    if (isEmbedded) return "light";
    const saved = safeStorageGet("xmr_eta_theme");
    if (saved === "light" || saved === "dark") return saved;
    if (window.matchMedia && window.matchMedia("(prefers-color-scheme: light)").matches) {
      return "light";
    }
    return "dark";
  }

  function detectWaitMode() {
    const q = (urlParams.get("mode") || "").toLowerCase();
    if (q === "p50" || q === "p90") return q;
    const saved = safeStorageGet("xmr_eta_wait_mode");
    return saved === "p50" ? "p50" : "p90";
  }

  function detectRange() {
    const q = (urlParams.get("range") || "").toLowerCase();
    if (VALID_RANGES.has(q)) return q;
    const saved = (safeStorageGet("xmr_eta_range") || "").toLowerCase();
    if (VALID_RANGES.has(saved)) return saved;
    return "24h";
  }

  const initialLang = detectLang();
  const state = {
    range: detectRange(),
    waitMode: detectWaitMode(),
    theme: detectTheme(),
    lang: initialLang,
    currency: detectCurrency(initialLang),
    publicBaseUrl: "",
    status: null,
    history: null,
    blocks: [],
  };

  function reportEmbeddedHeight(force) {
    if (!isEmbedded || !window.parent || window.parent === window) return;
    const container = document.querySelector(".container");
    if (!container) return;
    const h = Math.ceil(container.getBoundingClientRect().height);
    if (h < 100) return;
    if (!force && Math.abs(h - lastReportedHeight) < 2 && state.theme === lastReportedTheme) {
      return;
    }
    lastReportedHeight = h;
    lastReportedTheme = state.theme;
    try {
      window.parent.postMessage(
        { type: "xmr-eta:resize", height: h, theme: state.theme },
        parentTargetOrigin
      );
    } catch (_) {}
  }

  function applyTheme() {
    document.documentElement.setAttribute("data-theme", state.theme);
    const btn = document.getElementById("theme-toggle");
    if (btn) {
      const tip = state.theme === "dark"
        ? window.t(state.lang, "themeToggleToLight")
        : window.t(state.lang, "themeToggleToDark");
      btn.title = tip;
      btn.setAttribute("aria-label", tip);
    }
    if (isEmbedded) {
      requestAnimationFrame(() => reportEmbeddedHeight(true));
    }
  }

  function applyI18n() {
    document.documentElement.setAttribute("lang", state.lang);
    document.title =
      state.lang === "en"
        ? "XMR-ETA · Monero Confirmation Time & Fee Estimator"
        : "XMR-ETA · 門羅幣即時交易確認時間與手續費預估 | Monero Confirmation Estimator";
    document.querySelectorAll("[data-i18n]").forEach((el) => {
      el.textContent = window.t(state.lang, el.getAttribute("data-i18n"));
    });
    document.querySelectorAll("[data-i18n-tip]").forEach((el) => {
      const tip = window.t(state.lang, el.getAttribute("data-i18n-tip"));
      el.title = tip;
      if (el.tagName === "BUTTON") el.setAttribute("aria-label", tip);
    });
    const langBtn = document.getElementById("lang-toggle");
    const langLabel = document.getElementById("lang-label");
    if (langLabel) langLabel.textContent = state.lang === "zh-TW" ? "繁中" : "EN";
    if (langBtn) {
      const langTip = window.t(state.lang, "langToggleTip");
      langBtn.title = langTip;
      langBtn.setAttribute("aria-label", langTip);
    }
    const curBtn = document.getElementById("currency-toggle");
    const curLabel = document.getElementById("currency-label");
    if (curLabel) curLabel.textContent = state.currency;
    if (curBtn) {
      const nextCur = state.currency === "TWD" ? "USD" : "TWD";
      const curTip = window.t(state.lang, "currencyToggleTip", { cur: state.currency, next: nextCur });
      curBtn.title = curTip;
      curBtn.setAttribute("aria-label", curTip);
    }
    applyTheme();
  }

  function tierLabel(key) {
    const map = { slow: "tierSlow", normal: "tierNormal", fast: "tierFast", fastest: "tierFastest" };
    return window.t(state.lang, map[key] || "tierNormal");
  }

  function renderStatus() {
    const data = state.status && state.status.data;
    const meta = (state.status && state.status.meta) || {};
    const pill = document.getElementById("status-pill");
    const pillText = document.getElementById("status-text");

    if (!data) {
      pill.className = "status-pill busy";
      pillText.textContent = window.t(state.lang, "statusUnknown");
      return;
    }

    const rawLevel = data.status_level || "smooth";
    const level = VALID_STATUS_LEVELS.has(rawLevel) ? rawLevel : "smooth";
    const isStale = Boolean(meta.stale);
    const isSyncing = data.synchronized === false || meta.synchronized === false;

    if (isStale) {
      pill.className = "status-pill busy";
      pillText.textContent = window.t(state.lang, "statusStale");
    } else if (isSyncing && meta.source === "live") {
      pill.className = "status-pill busy";
      pillText.textContent = window.t(state.lang, "statusNodeSyncing");
    } else {
      pill.className = `status-pill ${level}`;
      const levelKey = level === "congested" ? "statusCongested" : level === "busy" ? "statusBusy" : "statusSmooth";
      pillText.textContent = window.t(state.lang, levelKey);
    }

    const tiers = (data.fees && data.fees.tiers) || {};
    const price = state.status && state.status.price;
    const rec = data.recommendation || { tier: "normal", code: "smooth_any" };
    const recTier = tiers[rec.tier] || tiers.normal;

    // Hero Col 1: Confirmation Time
    if (recTier) {
      const recLow = recTier.mean_min || recTier.p50_min;
      document.getElementById("hero-time-value").textContent = recTier.capped
        ? window.t(state.lang, "overTime", { time: window.formatEtaMinutes(Math.round(recLow), state.lang) })
        : window.t(state.lang, "aboutTime", { time: window.formatEtaRange(recLow, recTier.p90_min, state.lang) });
      document.getElementById("hero-time-sub").textContent = window.formatEtaBlocksSub(recTier, state.lang);

      // Hero Col 2: Recommended Fee + progressive tooltip
      document.getElementById("hero-rec-name").textContent = tierLabel(rec.tier);
      const heroFiat = window.formatFiatFee(recTier.typical_fee_xmr, price, state.currency);
      document.getElementById("hero-rec-fee").textContent =
        heroFiat || (recTier.typical_fee_xmr > 0 ? `~${recTier.typical_fee_xmr.toFixed(5)} XMR` : "");
      document.getElementById("hero-rec-short").textContent = window.t(state.lang, `recShort_${rec.code}`);
      document.getElementById("hero-rec-tip").title = window.t(state.lang, `recTip_${rec.code}`, {
        txs: data.mempool.txs,
        slowTime: tiers.slow ? window.formatEtaRange(tiers.slow.mean_min || tiers.slow.p50_min, tiers.slow.p90_min, state.lang) : "--",
        normalTime: tiers.normal ? window.formatEtaRange(tiers.normal.mean_min || tiers.normal.p50_min, tiers.normal.p90_min, state.lang) : "--",
        fastTime: tiers.fast ? window.formatEtaRange(tiers.fast.mean_min || tiers.fast.p50_min, tiers.fast.p90_min, state.lang) : "--",
        recTime: window.formatEtaRange(recLow, recTier.p90_min, state.lang),
      });
    }

    // Hero Col 3: Visual Block Load Progress Bar (0-120% scale)
    const loadPct = data.blocks.usage_pct;
    const medianKb = Number(data.blocks.weight_median_kb || 0);
    const isExpanded = medianKb > 293.5; // > 300,000 B baseline (292.97 kB)
    const isScaling = loadPct >= 100 || isExpanded;
    document.getElementById("hero-load-pct").textContent = `${loadPct.toFixed(1)}%`;
    const scalingEl = document.getElementById("hero-scaling-badge");
    if (scalingEl) {
      scalingEl.hidden = !isScaling;
      if (isScaling) {
        scalingEl.title = isExpanded
          ? window.t(state.lang, "blockScalingTipExpanded", { kb: medianKb.toFixed(0) })
          : window.t(state.lang, "blockScalingTipActive");
      }
    }
    const fillEl = document.getElementById("hero-load-fill");
    fillEl.style.width = `${Math.min(100, Math.max(3, (loadPct / 120) * 100)).toFixed(1)}%`;
    fillEl.className = "load-bar-fill" + (loadPct >= 100 ? " congested" : loadPct >= 80 ? " busy" : "");
    document.getElementById("hero-load-sub").textContent = window.t(state.lang, "poolSummary", {
      txs: data.mempool.txs,
      kb: data.mempool.weight_kb.toFixed(0),
      height: Number(data.height).toLocaleString(),
    });

    // Clean 4 Fee-Tier Cards
    const tipKeyMap = {
      normal: "tierTipNormal",
      fast: "tierTipFast",
      fastest: "tierTipFastest",
    };

    ["slow", "normal", "fast", "fastest"].forEach((key) => {
      const item = tiers[key];
      if (!item) return;
      const card = document.getElementById(`tier-${key}`);
      if (!card) return;
      card.classList.toggle("featured", key === rec.tier);
      card.classList.toggle("cheapest", key === "slow" && item.est_blocks === 1 && level === "smooth");

      const tipKey = key === "slow"
        ? (item.est_blocks === 1 ? "tierTipSlowClear" : "tierTipSlowQueued")
        : tipKeyMap[key];
      const rateInfo = window.t(state.lang, "feeRateTooltip", {
        rate: Number(item.fee_per_byte).toLocaleString(),
        mult: item.multiplier,
      });
      card.querySelector(".tier-tip").title = `${window.t(state.lang, tipKey)}\n${rateInfo}`;

      const mainEl = card.querySelector(".tier-eta-main");
      const lowMin = item.mean_min || item.p50_min;
      const rangeStr = window.formatEtaRange(lowMin, item.p90_min, state.lang);
      mainEl.textContent = item.capped
        ? window.t(state.lang, "overTime", { time: window.formatEtaMinutes(Math.round(lowMin), state.lang) })
        : window.t(state.lang, "aboutTime", { time: rangeStr });
      mainEl.className = "tier-eta-main" + (lowMin >= 30 ? " slow" : lowMin >= 10 ? " warn" : "");

      card.querySelector(".tier-eta-sub").textContent = window.formatEtaBlocksSub(item, state.lang);

      const fiatStr = window.formatFiatFee(item.typical_fee_xmr, price, state.currency);
      const xmrStr = item.typical_fee_xmr > 0 ? `${item.typical_fee_xmr.toFixed(6)} XMR` : "--";
      const fiatEl = card.querySelector(".tier-fee-fiat");
      const xmrEl = card.querySelector(".tier-fee-xmr");
      if (fiatStr) {
        fiatEl.textContent = fiatStr;
        xmrEl.textContent = xmrStr;
      } else {
        fiatEl.textContent = `~${xmrStr}`;
        xmrEl.textContent = "";
      }
    });

    // Advanced KPI strip
    document.getElementById("kpi-load-val").textContent = `${loadPct.toFixed(1)}%`;
    document.getElementById("kpi-mempool-val").textContent = window.t(state.lang, "kpiPoolValue", {
      kb: data.mempool.weight_kb.toFixed(0),
      txs: data.mempool.txs,
    });
    document.getElementById("kpi-longest-val").textContent = window.formatDurationHuman(
      data.mempool.longest_wait_s,
      state.lang
    );
    document.getElementById("kpi-interval-val").textContent = window.t(state.lang, "kpiIntervalValue", {
      sec: data.blocks.avg_interval_s.toFixed(0),
    });
    document.getElementById("kpi-tph-val").textContent = window.t(state.lang, "kpiTphValue", {
      tph: Math.round(data.blocks.tph).toLocaleString(),
    });

    // Quiet footer metadata (safe DOM construction, no innerHTML)
    const refText = window.formatRefPrice(price, state.currency);
    const updatedStr = Number.isFinite(Number(data.ts)) ? new Date(Number(data.ts) * 1000).toLocaleTimeString() : "";
    const footerEl = document.getElementById("footer-meta");
    if (footerEl) {
      footerEl.textContent = "";
      const appendSep = () => {
        if (footerEl.childNodes.length > 0) footerEl.appendChild(document.createTextNode(" · "));
      };
      if (!isEmbedded) {
        footerEl.appendChild(document.createTextNode("XMR-ETA · "));
        const link = document.createElement("a");
        link.href = "https://xmr-tw.org/xmr-eta/";
        link.target = "_blank";
        link.rel = "noopener noreferrer";
        link.textContent = "xmr-tw.org";
        footerEl.appendChild(link);
      }
      if (refText) {
        appendSep();
        footerEl.appendChild(document.createTextNode(refText));
      }
      if (updatedStr) {
        appendSep();
        footerEl.appendChild(document.createTextNode(window.t(state.lang, "footerUpdated", { time: updatedStr })));
      }
    }
  }

  function renderBlocks() {
    const tbody = document.getElementById("blocks-tbody");
    if (!tbody) return;
    const rows = (state.blocks || []).slice(0, 20);
    const maxW = Math.max(300, ...rows.map((b) => (Number.isFinite(Number(b.weight_kb)) ? Number(b.weight_kb) : 0)));
    const frag = document.createDocumentFragment();
    rows.forEach((b) => {
      const weightKb = Number.isFinite(Number(b.weight_kb)) ? Number(b.weight_kb) : 0;
      const heightNum = Number.isFinite(Number(b.height)) ? Number(b.height) : 0;
      const numTxes = Number.isFinite(Number(b.num_txes)) ? Number(b.num_txes) : 0;
      const rewardXmr = Number.isFinite(Number(b.reward_xmr)) ? Number(b.reward_xmr) : 0;
      const tsNum = Number.isFinite(Number(b.timestamp)) ? Number(b.timestamp) : 0;
      const pct = Math.min(100, Math.max(4, (weightKb / maxW) * 100));
      const timeStr = tsNum > 0 ? new Date(tsNum * 1000).toLocaleTimeString() : "--";

      const tr = document.createElement("tr");

      const tdHeight = document.createElement("td");
      const strong = document.createElement("strong");
      strong.textContent = heightNum.toLocaleString();
      tdHeight.appendChild(strong);
      tr.appendChild(tdHeight);

      const tdTime = document.createElement("td");
      tdTime.textContent = timeStr;
      tr.appendChild(tdTime);

      const tdWeight = document.createElement("td");
      const bar = document.createElement("span");
      bar.className = "weight-bar";
      bar.style.width = `${pct.toFixed(0)}px`;
      tdWeight.appendChild(bar);
      tdWeight.appendChild(document.createTextNode(weightKb.toFixed(1)));
      tr.appendChild(tdWeight);

      const tdTxs = document.createElement("td");
      tdTxs.textContent = String(numTxes);
      tr.appendChild(tdTxs);

      const tdReward = document.createElement("td");
      tdReward.textContent = rewardXmr.toFixed(4);
      tr.appendChild(tdReward);

      frag.appendChild(tr);
    });
    tbody.textContent = "";
    tbody.appendChild(frag);
  }

  function renderAllCharts() {
    if (!state.history || typeof echarts === "undefined") return;
    const opts = { waitMode: state.waitMode };
    CHART_IDS.forEach((id) => {
      const el = document.getElementById(`chart-${id}`);
      if (!el) return;
      if (!instances[id]) {
        instances[id] = echarts.init(el);
      }
      window.XmrCharts.renderChart(instances[id], id, state.history, state.theme, state.lang, opts);
    });
  }

  async function refreshAll(force) {
    if (refreshInFlight) return;
    if (!force && document.visibilityState === "hidden") return;
    refreshInFlight = true;
    try {
      const [statusResp, histResp, blocksResp] = await Promise.all([
        fetch("/api/v1/status"),
        fetch(`/api/v1/history?range=${encodeURIComponent(state.range)}`),
        fetch("/api/v1/blocks?limit=20"),
      ]);
      if (statusResp.ok) {
        state.status = await statusResp.json();
        if (state.status.ui && state.status.ui.public_base_url) {
          state.publicBaseUrl = state.status.ui.public_base_url;
        }
        renderStatus();
      }
      if (histResp.ok) {
        state.history = await histResp.json();
        renderAllCharts();
      }
      if (blocksResp.ok) {
        const bJson = await blocksResp.json();
        state.blocks = bJson.blocks || [];
        renderBlocks();
      }
      lastRefreshMs = Date.now();
      reportEmbeddedHeight(false);
    } catch (err) {
      console.error("Failed to refresh XMR-ETA data:", err);
    } finally {
      refreshInFlight = false;
    }
  }

  function updateEmbedSnippet() {
    const chart = document.getElementById("embed-chart-select").value;
    const range = document.getElementById("embed-range-select").value;
    const theme = document.getElementById("embed-theme-select").value;
    const base = state.publicBaseUrl || window.location.origin;
    const height = chart === "summary" ? 225 : 320;
    const curParam = chart === "summary" ? `&currency=${state.currency}` : "";
    const modeParam = chart === "wait-time" && state.waitMode === "p50" ? "&mode=p50" : "";
    const relUrl = `/embed/${chart}?range=${range}&theme=${theme}&lang=${state.lang}${curParam}${modeParam}`;
    const url = `${base}${relUrl}`;
    const snippet = `<iframe\n  src="${url}"\n  width="100%"\n  height="${height}"\n  style="border:0;border-radius:12px;overflow:hidden;"\n  loading="lazy"\n  title="XMR-ETA ${chart}">\n</iframe>`;
    document.getElementById("embed-code").textContent = snippet;

    const dimEl = document.getElementById("embed-preview-dim");
    if (dimEl) dimEl.textContent = `100% × ${height}px`;
    const stageEl = document.getElementById("embed-preview-stage");
    if (stageEl) stageEl.setAttribute("data-preview-theme", theme);
    const frameEl = document.getElementById("embed-preview-frame");
    if (frameEl) {
      frameEl.style.height = `${height}px`;
      if (frameEl.getAttribute("src") !== relUrl) {
        frameEl.setAttribute("src", relUrl);
      }
    }
  }

  function closeEmbedModal() {
    const modal = document.getElementById("embed-modal");
    if (modal) modal.classList.remove("open");
    const frameEl = document.getElementById("embed-preview-frame");
    if (frameEl) frameEl.setAttribute("src", "about:blank");
  }

  function openEmbedModal(preselectChart) {
    if (preselectChart) {
      document.getElementById("embed-chart-select").value = preselectChart;
    }
    document.getElementById("embed-range-select").value = state.range;
    document.getElementById("embed-theme-select").value = state.theme;
    updateEmbedSnippet();
    document.getElementById("embed-modal").classList.add("open");
  }

  function initEvents() {
    document.querySelectorAll(".range-btn").forEach((btn) => {
      const r = btn.getAttribute("data-range");
      btn.classList.toggle("active", r === state.range);
      btn.addEventListener("click", () => {
        if (!VALID_RANGES.has(r)) return;
        state.range = r;
        safeStorageSet("xmr_eta_range", r);
        document.querySelectorAll(".range-btn").forEach((b) => b.classList.toggle("active", b === btn));
        refreshAll(true);
      });
    });

    document.querySelectorAll(".mini-toggle-btn[data-wait-mode]").forEach((btn) => {
      const m = btn.getAttribute("data-wait-mode");
      btn.classList.toggle("active", m === state.waitMode);
      btn.addEventListener("click", () => {
        if (m !== "p50" && m !== "p90") return;
        if (state.waitMode === m) return;
        state.waitMode = m;
        safeStorageSet("xmr_eta_wait_mode", m);
        document.querySelectorAll(".mini-toggle-btn[data-wait-mode]").forEach((b) =>
          b.classList.toggle("active", b === btn)
        );
        if (state.history && instances["wait-time"]) {
          window.XmrCharts.renderChart(
            instances["wait-time"],
            "wait-time",
            state.history,
            state.theme,
            state.lang,
            { waitMode: state.waitMode }
          );
        }
      });
    });

    document.getElementById("currency-toggle").addEventListener("click", () => {
      state.currency = state.currency === "TWD" ? "USD" : "TWD";
      safeStorageSet("xmr_eta_currency", state.currency);
      applyI18n();
      renderStatus();
    });

    document.getElementById("theme-toggle").addEventListener("click", () => {
      state.theme = state.theme === "dark" ? "light" : "dark";
      safeStorageSet("xmr_eta_theme", state.theme);
      applyTheme();
      renderAllCharts();
    });

    document.getElementById("lang-toggle").addEventListener("click", () => {
      state.lang = state.lang === "zh-TW" ? "en" : "zh-TW";
      safeStorageSet("xmr_eta_lang", state.lang);
      applyI18n();
      renderStatus();
      renderAllCharts();
    });

    document.getElementById("open-embed-btn").addEventListener("click", () => openEmbedModal("wait-time"));
    document.querySelectorAll("[data-embed-chart]").forEach((btn) => {
      btn.addEventListener("click", () => openEmbedModal(btn.getAttribute("data-embed-chart")));
    });

    ["embed-chart-select", "embed-range-select", "embed-theme-select"].forEach((id) => {
      document.getElementById(id).addEventListener("change", updateEmbedSnippet);
    });

    document.getElementById("copy-embed-btn").addEventListener("click", async () => {
      const code = document.getElementById("embed-code").textContent;
      try {
        await navigator.clipboard.writeText(code);
        const btn = document.getElementById("copy-embed-btn");
        btn.textContent = window.t(state.lang, "modalCopied");
        setTimeout(() => (btn.textContent = window.t(state.lang, "modalCopy")), 1500);
      } catch (_) {}
    });

    document.getElementById("close-embed-btn").addEventListener("click", closeEmbedModal);
    const closeXBtn = document.getElementById("close-embed-x");
    if (closeXBtn) closeXBtn.addEventListener("click", closeEmbedModal);

    document.getElementById("embed-modal").addEventListener("click", (ev) => {
      if (ev.target.id === "embed-modal") closeEmbedModal();
    });

    document.addEventListener("keydown", (ev) => {
      if (ev.key === "Escape" && document.getElementById("embed-modal").classList.contains("open")) {
        closeEmbedModal();
      }
    });

    window.addEventListener("resize", () => {
      Object.values(instances).forEach((inst) => inst && inst.resize());
      reportEmbeddedHeight(false);
    });

    if (isEmbedded) {
      document.documentElement.classList.add("embedded-dashboard");
      const container = document.querySelector(".container");
      if (container && typeof ResizeObserver !== "undefined") {
        const ro = new ResizeObserver(() => reportEmbeddedHeight(false));
        ro.observe(container);
      }
      document.querySelectorAll("details.table-card").forEach((el) => {
        el.addEventListener("toggle", () => requestAnimationFrame(() => reportEmbeddedHeight(true)));
      });
      window.addEventListener("message", (ev) => {
        if (ev.source !== window.parent) return;
        if (!isAllowedParentOrigin(ev.origin)) return;
        if (ev.data && ev.data.type === "xmr-eta:ping") {
          parentTargetOrigin = ev.origin;
          reportEmbeddedHeight(true);
        }
      });
    }

    document.addEventListener("visibilitychange", () => {
      if (document.visibilityState === "visible" && Date.now() - lastRefreshMs >= 25000) {
        refreshAll(true);
      }
    });
  }

  document.addEventListener("DOMContentLoaded", () => {
    applyI18n();
    initEvents();
    reportEmbeddedHeight(true);
    refreshAll(true);
    setInterval(() => refreshAll(false), 30000);
  });
})();
