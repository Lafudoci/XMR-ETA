/* Lightweight Standalone Embed Widget Controller (/embed/{chart_id}) */

(function () {
  const parts = window.location.pathname.split("/").filter(Boolean);
  const chartId = parts[parts.length - 1] || "wait-time";
  const params = new URLSearchParams(window.location.search);

  function detectEmbedLang() {
    const q = params.get("lang");
    if (q) return q.toLowerCase().startsWith("en") ? "en" : "zh-TW";
    const langs = (navigator.languages && navigator.languages.length ? navigator.languages : [navigator.language || "zh-TW"]);
    return String(langs[0] || "zh-TW").toLowerCase().startsWith("zh") ? "zh-TW" : "en";
  }

  function detectEmbedTheme() {
    const q = params.get("theme");
    if (q === "light" || q === "dark") return q;
    return window.matchMedia && window.matchMedia("(prefers-color-scheme: light)").matches ? "light" : "dark";
  }

  const VALID_RANGES = new Set(["6h", "24h", "7d", "30d", "90d", "1y", "all"]);
  const VALID_LEVELS = new Set(["smooth", "busy", "congested"]);
  const VALID_TIERS = new Set(["slow", "normal", "fast", "fastest"]);
  const esc = (val) => (window.escapeHtml ? window.escapeHtml(val) : String(val == null ? "" : val));

  const rawRange = (params.get("range") || "24h").toLowerCase();
  const range = VALID_RANGES.has(rawRange) ? rawRange : "24h";
  const waitMode = (params.get("mode") || "p90").toLowerCase() === "p50" ? "p50" : "p90";
  const theme = detectEmbedTheme();
  const lang = detectEmbedLang();
  const currency = (params.get("currency") || (lang.startsWith("zh") ? "TWD" : "USD")).toUpperCase() === "USD" ? "USD" : "TWD";
  const refreshSec = Math.max(30, Math.min(3600, parseInt(params.get("refresh") || "60", 10) || 60));

  document.documentElement.setAttribute("lang", lang);
  document.documentElement.setAttribute("data-theme", theme);

  const titleKeyMap = {
    "wait-time": "chartWaitTitle",
    "block-usage": "chartUsageTitle",
    "block-size": "chartSizeTitle",
    "mempool": "chartMempoolTitle",
    "mempool-tiers": "chartTiersTitle",
    "tph": "chartTphTitle",
    "summary": "embedSummaryTitle",
  };

  let chartInstance = null;
  let refreshInFlight = false;
  let lastRefreshMs = 0;

  function renderSummary(statusJson) {
    const data = statusJson && statusJson.data;
    const meta = (statusJson && statusJson.meta) || {};
    const container = document.getElementById("embed-body");
    if (!data) {
      container.textContent = "";
      const div = document.createElement("div");
      div.className = "embed-meta";
      div.textContent = window.t(lang, "noData");
      container.appendChild(div);
      return;
    }

    const tiers = (data.fees && data.fees.tiers) || {};
    const price = statusJson && statusJson.price;
    const rawRec = data.recommendation || { tier: "normal", code: "smooth_any" };
    const recTierKey = VALID_TIERS.has(rawRec.tier) ? rawRec.tier : "normal";
    const recCodeKey = typeof rawRec.code === "string" && /^[a-z0-9_]+$/.test(rawRec.code) ? rawRec.code : "smooth_any";
    const rawLevel = data.status_level || "smooth";
    const level = VALID_LEVELS.has(rawLevel) ? rawLevel : "smooth";
    const isStale = Boolean(meta.stale);
    const isSyncing = data.synchronized === false || meta.synchronized === false;
    const pillLevel = isStale || (isSyncing && meta.source === "live") ? "busy" : level;
    const levelKey = isStale
      ? "statusStale"
      : isSyncing && meta.source === "live"
      ? "statusNodeSyncing"
      : level === "congested"
      ? "statusCongested"
      : level === "busy"
      ? "statusBusy"
      : "statusSmooth";
    const recTier = tiers[recTierKey] || tiers.normal;

    const tierOrder = [
      { key: "slow", label: window.t(lang, "tierSlow") },
      { key: "normal", label: window.t(lang, "tierNormal") },
      { key: "fast", label: window.t(lang, "tierFast") },
      { key: "fastest", label: window.t(lang, "tierFastest") },
    ];

    const poolTxs = Number.isFinite(Number(data.mempool && data.mempool.txs)) ? Number(data.mempool.txs) : 0;
    const poolKb = Number.isFinite(Number(data.mempool && data.mempool.weight_kb)) ? Number(data.mempool.weight_kb) : 0;
    const heightNum = Number.isFinite(Number(data.height)) ? Number(data.height) : 0;
    document.getElementById("embed-meta").textContent = window.t(lang, "poolSummary", {
      txs: poolTxs,
      kb: poolKb.toFixed(0),
      height: heightNum.toLocaleString(),
    });

    const recLow = recTier ? (recTier.mean_min || recTier.p50_min) : null;
    const recRange = recTier
      ? (recTier.capped
          ? window.t(lang, "overTime", { time: window.formatEtaMinutes(Math.round(recLow), lang) })
          : window.t(lang, "aboutTime", { time: window.formatEtaRange(recLow, recTier.p90_min, lang) }))
      : "--";
    const recNameKey = { slow: "tierSlow", normal: "tierNormal", fast: "tierFast", fastest: "tierFastest" }[recTierKey] || "tierNormal";
    const bannerHtml = `<div class="embed-rec-banner">
      <div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap;">
        <span class="status-pill ${pillLevel}" style="padding:2px 9px;font-size:12px;">
          <span class="status-dot"></span>${esc(window.t(lang, levelKey))}
        </span>
        <strong>${esc(window.t(lang, "heroRecLabel"))}：${esc(window.t(lang, recNameKey))}</strong>
        <span class="embed-meta">${esc(window.t(lang, `recShort_${recCodeKey}`))}</span>
      </div>
      <span style="color:var(--accent);font-weight:800;font-variant-numeric:tabular-nums;">${esc(recRange)}</span>
    </div>`;

    const cardsHtml = tierOrder
      .map(({ key, label }) => {
        const item = tiers[key];
        if (!item) return "";
        const isRec = key === recTierKey;
        const isCheapest = key === "slow" && item.est_blocks === 1 && level === "smooth";
        const lowMin = Number(item.mean_min || item.p50_min || 0);
        const rangeStr = window.formatEtaRange(lowMin, item.p90_min, lang);
        const mainText = item.capped
          ? window.t(lang, "overTime", { time: window.formatEtaMinutes(Math.round(lowMin), lang) })
          : window.t(lang, "aboutTime", { time: rangeStr });
        const warnCls = lowMin >= 30 ? " slow" : lowMin >= 10 ? " warn" : "";
        const feeXmrNum = Number(item.typical_fee_xmr);
        const fiatStr = window.formatFiatFee(feeXmrNum, price, currency);
        const xmrStr = Number.isFinite(feeXmrNum) && feeXmrNum > 0 ? `${feeXmrNum.toFixed(6)} XMR` : "";
        const feeTip = window.t(lang, "feeRateTooltip", {
          rate: Number(item.fee_per_byte || 0).toLocaleString(),
          mult: Number(item.multiplier || 1),
        });
        const feeLine = fiatStr
          ? `<div class="tier-fee" style="margin-top:6px;padding-top:6px;" title="${esc(feeTip)}"><span class="tier-fee-fiat" style="font-size:12.5px;">${esc(fiatStr)}</span><span class="tier-fee-xmr" style="font-size:10.5px;">${esc(xmrStr)}</span></div>`
          : xmrStr
          ? `<div class="tier-fee" style="margin-top:6px;padding-top:6px;"><span class="tier-fee-xmr">~${esc(xmrStr)}</span></div>`
          : "";
        return `<div class="tier-card${isRec ? " featured" : ""}${isCheapest ? " cheapest" : ""}" style="padding:11px 12px;">
          <div class="tier-head" style="margin-bottom:5px;">
            <div class="tier-head-left">
              <span class="tier-name" style="font-size:13px;">${esc(label)}</span>
              <span class="tier-rec-tag">${esc(window.t(lang, "recBadge"))}</span>
              <span class="tier-save-tag">${esc(window.t(lang, "saveBadge"))}</span>
            </div>
          </div>
          <div class="tier-eta-main${warnCls}" style="font-size:19px;">${esc(mainText)}</div>
          <div class="tier-eta-sub" style="font-size:11px;margin:3px 0 6px;">${esc(window.formatEtaBlocksSub(item, lang))}</div>
          ${feeLine}
        </div>`;
      })
      .join("");

    container.className = "embed-summary-wrap";
    container.innerHTML = `${bannerHtml}<div class="embed-summary-grid">${cardsHtml}</div>`;
  }

  async function refresh(force) {
    if (refreshInFlight) return;
    if (!force && document.visibilityState === "hidden") return;
    refreshInFlight = true;
    try {
      if (chartId === "summary") {
        const resp = await fetch("/api/v1/status");
        if (resp.ok) renderSummary(await resp.json());
        lastRefreshMs = Date.now();
        return;
      }

      const resp = await fetch(`/api/v1/history?range=${encodeURIComponent(range)}`);
      if (!resp.ok) return;
      const history = await resp.json();
      const tsArr = (history.series && history.series.ts) || [];
      if (tsArr.length > 0) {
        const last = new Date(tsArr[tsArr.length - 1] * 1000).toLocaleTimeString();
        document.getElementById("embed-meta").textContent = `${range.toUpperCase()} · ${last}`;
      }

      if (!chartInstance && typeof echarts !== "undefined") {
        chartInstance = echarts.init(document.getElementById("embed-body"));
      }
      window.XmrCharts.renderChart(chartInstance, chartId, history, theme, lang, { waitMode });
      lastRefreshMs = Date.now();
    } catch (err) {
      console.error("Embed refresh failed:", err);
    } finally {
      refreshInFlight = false;
    }
  }

  document.addEventListener("DOMContentLoaded", () => {
    document.getElementById("embed-title").textContent = window.t(
      lang,
      titleKeyMap[chartId] || "title"
    );
    refresh(true);
    setInterval(() => refresh(false), refreshSec * 1000);
    document.addEventListener("visibilitychange", () => {
      if (document.visibilityState === "visible" && Date.now() - lastRefreshMs >= refreshSec * 1000) {
        refresh(true);
      }
    });
    window.addEventListener("resize", () => chartInstance && chartInstance.resize());
  });
})();
