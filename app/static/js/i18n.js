window.XMR_I18N = {
  "zh-TW": {
    title: "XMR-ETA",
    subtitle: "門羅幣（Monero）即時交易確認時間與手續費預估",
    embedBtn: "嵌入圖表",
    embedChartTip: "嵌入此圖表 (iframe)",
    themeLight: "淺色",
    themeDark: "深色",
    themeToggleToLight: "切換至淺色模式",
    themeToggleToDark: "切換至深色模式",
    currencyToggleTip: "切換顯示幣別（目前：{cur}，點擊切換至 {next}）",
    langToggleTip: "切換語言（目前：繁體中文，點擊切換至 English）",
    statusSmooth: "交易順暢",
    statusBusy: "交易忙碌",
    statusCongested: "交易尖峰",
    statusUnknown: "資料同步中",
    statusStale: "資料暫時過期",
    statusNodeSyncing: "節點同步中",
    heroEtaLabel: "預估確認時間",
    heroRecLabel: "建議手續費",
    heroLoadLabel: "區塊負載",
    blockScalingBadge: "區塊動態擴容中",
    blockScalingTipExpanded: "Monero 動態區塊機制已啟動，目前無懲罰基準（M100）已擴容至 {kb} kB",
    blockScalingTipActive: "近期區塊負載已超過 100%，Monero 正在自動放寬區塊上限以消化交易量",
    heroEtaSub: "高機率於下 {blocks} 個區塊內確認",
    etaSubNextBlock: "高機率於下 1 個區塊確認",
    etaSubOneTwoBlocks: "高機率於下 1–2 個區塊確認",
    etaSubBlocks: "高機率於下 {blocks} 個區塊內確認",
    etaSubCapped: "預估需超過 {blocks} 個區塊",
    recBadge: "推薦",
    saveBadge: "最便宜",
    recShort_smooth_any: "錢包預設最穩妥 · 不急可選低速",
    recShort_slow_queued: "低速排隊中，建議選標準",
    recShort_busy_normal_1blk: "交易量上升，選標準仍於下個區塊確認",
    recShort_busy_normal_or_fast: "稍有排隊，急件可選快速",
    recShort_congested_fast: "交易尖峰，建議改選快速",
    recShort_congested_fastest: "流量尖峰，急件建議選極速",
    recTip_smooth_any: "目前交易池清閒，低速與標準皆可於下個區塊確認。建議維持錢包預設的「標準」檔位以兼顧隱私並避免突發排隊；若不趕時間，也可選擇「低速」節省手續費。",
    recTip_slow_queued: "低速手續費目前有排隊情形（約 {slowTime}），建議維持錢包預設的「標準」檔位，即可於下個區塊確認。",
    recTip_busy_normal_1blk: "交易池待確認筆數增加（目前 {txs} 筆），但使用「標準」手續費仍可於下個區塊確認，無須加價改選快速。",
    recTip_busy_normal_or_fast: "目前稍有排隊，使用「標準」約需 {recTime}；若趕時間可改選「快速」，預估縮短至 {fastTime}。",
    recTip_congested_fast: "目前交易量處於尖峰且區塊正在自動擴容，「標準」可能需等待 {normalTime}，建議改選「快速」以優先確認。",
    recTip_congested_fastest: "目前交易量處於高尖峰，急件建議改用「極速」以確保優先確認。",
    tierSlow: "低速",
    tierNormal: "標準",
    tierFast: "快速",
    tierFastest: "極速",
    tierTipSlowClear: "基準費率 · 目前清閒最便宜，但遇突發流量較容易排隊",
    tierTipSlowQueued: "基準費率 · 目前低費率排隊中，建議改選標準",
    tierTipNormal: "錢包預設 · 兼顧隱私一致性，較不受突發流量影響",
    tierTipFast: "交易忙碌或急件時可優先確認",
    tierTipFastest: "僅限極端尖峰時使用，平常無須選用",
    cardSub: "高機率於下 {blocks} 個區塊內確認",
    aboutTime: "約 {time}",
    overTime: "超過 {time}",
    minUnit: "分鐘",
    trendSection: "即時趨勢",
    advancedSection: "進階鏈上數據",
    kpiLoad: "區塊負載",
    kpiMempool: "待確認交易池",
    kpiLongest: "最久等待時間",
    kpiInterval: "平均出塊時間",
    kpiTph: "每小時交易量",
    chartWaitTitle: "預估等待時間",
    chartWaitTip: "各手續費等級的預估確認時間。「保守估計」代表 90% 交易可在此時間內確認（較保險，對齊上方卡片）；「一般情況」代表半數交易的常見等待時間（中位數）。",
    waitModeP90: "保守估計",
    waitModeP50: "一般情況",
    waitModeP90Tip: "保守估計：90% 的交易可在此時間內完成確認（較保險）",
    waitModeP50Tip: "一般情況：50% 的交易可在此時間內完成確認（中位數）",
    chartUsageTitle: "動態區塊負載",
    chartUsageTip: "近 60 個區塊（約 2 小時）指數加權負載相對 M100 基準的比例；超過 100% 時區塊會自動擴容",
    chartMempoolTitle: "待確認交易池",
    chartMempoolTip: "未確認交易總容量 (kB) 與筆數，黃線為單一區塊 300 kB 免懲罰上限",
    chartTiersTitle: "手續費等級分佈",
    chartTiersTip: "交易池依手續費等級堆疊，可看出排隊來自低費率交易或一般轉帳",
    chartSizeTitle: "動態區塊容量",
    chartSizeTip: "近 30 個區塊平均大小、M100 無懲罰基準與 2×M100 動態硬上限",
    chartTphTitle: "交易量與出塊時間",
    chartTphTip: "依實際區塊時間戳計算的每小時交易筆數與平均出塊秒數",
    blocksSummaryToggle: "最近 20 個區塊明細",
    colHeight: "區塊高度",
    colTime: "時間",
    colWeight: "區塊大小 (kB)",
    colTxs: "交易筆數",
    colReward: "區塊獎勵 (XMR)",
    modalTitle: "嵌入即時圖表 (iframe)",
    modalChart: "選擇圖表",
    modalRange: "時間區間",
    modalTheme: "外觀主題",
    modalPreview: "即時預覽",
    embedOptSummary: "即時總覽 (Summary)",
    modalCopy: "複製程式碼",
    modalCopied: "已複製",
    modalClose: "關閉",
    embedSummaryTitle: "XMR 即時確認預估",
    noData: "資料採集中，請稍候...",
    seriesSlowP90: "低速",
    seriesNormalP90: "標準",
    seriesFastP90: "快速",
    seriesSlowP50: "低速",
    seriesNormalP50: "標準",
    seriesFastP50: "快速",
    seriesUsage: "負載率 (%)",
    seriesAvg30: "近 30 區塊平均",
    seriesM100: "M100 基準",
    seriesLimit: "動態硬上限",
    seriesPoolKb: "總容量 (kB)",
    seriesPoolTxs: "交易筆數",
    seriesTph: "每小時筆數",
    seriesInterval: "出塊間隔 (秒)",
    feeRateTooltip: "費率 {rate} piconero/B（{mult} 倍基準）",
    poolSummary: "{txs} 筆待確認 ({kb} kB) · 區塊 #{height}",
    kpiPoolValue: "{kb} kB · {txs} 筆",
    kpiTphValue: "{tph} 筆/時",
    kpiIntervalValue: "{sec} 秒",
    footerApi: "JSON API",
    footerBadge: "SVG 狀態徽章",
    footerUpdated: "更新於 {time}",
  },
  "en": {
    title: "XMR-ETA",
    subtitle: "Real-time Monero (XMR) confirmation time & fee estimator",
    embedBtn: "Embed",
    embedChartTip: "Embed this chart (iframe)",
    themeLight: "Light",
    themeDark: "Dark",
    themeToggleToLight: "Switch to light mode",
    themeToggleToDark: "Switch to dark mode",
    currencyToggleTip: "Switch currency (current: {cur}, click for {next})",
    langToggleTip: "Switch language (current: English, click for 繁體中文)",
    statusSmooth: "On-Chain Clear",
    statusBusy: "On-Chain Busy",
    statusCongested: "Peak Traffic",
    statusUnknown: "Syncing",
    statusStale: "Data Stale",
    statusNodeSyncing: "Node Syncing",
    heroEtaLabel: "Est. Confirmation",
    heroRecLabel: "Recommended Fee",
    heroLoadLabel: "Block Load",
    blockScalingBadge: "Dynamic Scaling",
    blockScalingTipExpanded: "Monero dynamic block sizing is active; penalty-free median (M100) expanded to {kb} kB",
    blockScalingTipActive: "Recent block load exceeded 100%; Monero is dynamically expanding block capacity",
    heroEtaSub: "Likely within {blocks} blocks",
    etaSubNextBlock: "Likely in the next block",
    etaSubOneTwoBlocks: "Likely within 1–2 blocks",
    etaSubBlocks: "Likely within {blocks} blocks",
    etaSubCapped: "Likely over {blocks} blocks",
    recBadge: "Recommended",
    saveBadge: "Lowest Fee",
    recShort_smooth_any: "Wallet default · Slow saves fee",
    recShort_slow_queued: "Slow queuing · Use Normal",
    recShort_busy_normal_1blk: "Busier pool · Normal still next block",
    recShort_busy_normal_or_fast: "Slight queue · Fast if urgent",
    recShort_congested_fast: "Peak traffic · Use Fast",
    recShort_congested_fastest: "Heavy load · Use Fastest",
    recTip_smooth_any: "Mempool is clear so both Slow and Normal confirm next block. Normal matches wallet defaults for privacy and burst protection; Slow minimizes fee.",
    recTip_slow_queued: "Slow-tier transactions are queuing (~{slowTime}). Use wallet default Normal.",
    recTip_busy_normal_1blk: "Mempool activity is up ({txs} txs), but Normal still confirms next block without paying extra.",
    recTip_busy_normal_or_fast: "Minor queue: Normal takes ~{recTime}, Fast confirms in ~{fastTime}.",
    recTip_congested_fast: "Traffic is peaking; Normal may take ~{normalTime}. Use Fast for priority.",
    recTip_congested_fastest: "Heavy peak traffic. Use Fastest for urgent transfers.",
    tierSlow: "Slow",
    tierNormal: "Normal",
    tierFast: "Fast",
    tierFastest: "Fastest",
    tierTipSlowClear: "Base rate · Lowest fee while clear, queues first on spikes",
    tierTipSlowQueued: "Base rate · Currently queuing, prefer Normal",
    tierTipNormal: "Wallet default · Privacy consistency & burst buffer",
    tierTipFast: "Priority inclusion when busy or urgent",
    tierTipFastest: "Extreme peak traffic only",
    cardSub: "Likely within {blocks} blocks",
    aboutTime: "~{time}",
    overTime: "> {time}",
    minUnit: "min",
    trendSection: "Live Trends",
    advancedSection: "On-Chain Details",
    kpiLoad: "Block Load",
    kpiMempool: "Mempool",
    kpiLongest: "Oldest Tx",
    kpiInterval: "Avg Block Time",
    kpiTph: "Throughput",
    chartWaitTitle: "Wait Time",
    chartWaitTip: "Estimated confirmation time by fee tier. 'Conservative' means 90% of transactions confirm within this time; 'Typical' shows the median (50%) wait time.",
    waitModeP90: "Conservative",
    waitModeP50: "Typical",
    waitModeP90Tip: "Conservative: 90% of transactions confirm within this time",
    waitModeP50Tip: "Typical: 50% of transactions confirm within this time (median)",
    chartUsageTitle: "Dynamic Block Load",
    chartUsageTip: "60-block (~2h) EWMA load vs M100; above 100% triggers dynamic expansion",
    chartMempoolTitle: "Mempool",
    chartMempoolTip: "Pending weight (kB) & tx count vs 300 kB single-block base",
    chartTiersTitle: "Fee Breakdown",
    chartTiersTip: "Stacked mempool weight by priority tier",
    chartSizeTitle: "Block Weight",
    chartSizeTip: "30-block avg vs M100 median vs 2×M100 hard ceiling",
    chartTphTitle: "TPH & Block Time",
    chartTphTip: "Actual transactions per hour and average block interval",
    blocksSummaryToggle: "Last 20 Blocks",
    colHeight: "Height",
    colTime: "Time",
    colWeight: "Weight (kB)",
    colTxs: "Txs",
    colReward: "Reward (XMR)",
    modalTitle: "Embed Live Chart (iframe)",
    modalChart: "Chart",
    modalRange: "Range",
    modalTheme: "Theme",
    modalPreview: "Live Preview",
    embedOptSummary: "Live Summary",
    modalCopy: "Copy Code",
    modalCopied: "Copied",
    modalClose: "Close",
    embedSummaryTitle: "XMR Live ETA",
    noData: "Collecting data...",
    seriesSlowP90: "Slow",
    seriesNormalP90: "Normal",
    seriesFastP90: "Fast",
    seriesSlowP50: "Slow",
    seriesNormalP50: "Normal",
    seriesFastP50: "Fast",
    seriesUsage: "Load (%)",
    seriesAvg30: "30-Block Avg",
    seriesM100: "M100 Base",
    seriesLimit: "Hard Ceiling",
    seriesPoolKb: "Size (kB)",
    seriesPoolTxs: "Txs",
    seriesTph: "Tx / hr",
    seriesInterval: "Interval (s)",
    feeRateTooltip: "Rate {rate} piconero/B ({mult}× base)",
    poolSummary: "{txs} pending ({kb} kB) · Block #{height}",
    kpiPoolValue: "{kb} kB · {txs} txs",
    kpiTphValue: "{tph} /hr",
    kpiIntervalValue: "{sec} s",
    footerApi: "JSON API",
    footerBadge: "SVG Badge",
    footerUpdated: "Updated {time}",
  },
};

window.escapeHtml = function (val) {
  return String(val == null ? "" : val)
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
};

window.t = function (lang, key, vars) {
  const dict = window.XMR_I18N[lang] || window.XMR_I18N["zh-TW"];
  let text = dict[key] || window.XMR_I18N["en"][key] || key;
  if (vars) {
    Object.keys(vars).forEach((k) => {
      text = text.replace(new RegExp(`\\{${k}\\}`, "g"), vars[k]);
    });
  }
  return text;
};

window.formatEtaMinutes = function (minutes, lang) {
  if (minutes === null || minutes === undefined || isNaN(minutes)) return "--";
  const isZh = (lang || "zh-TW").startsWith("zh");
  if (minutes >= 60) {
    const h = Math.floor(minutes / 60);
    const m = Math.round(minutes % 60);
    if (isZh) return m > 0 ? `${h} 小時 ${m} 分` : `${h} 小時`;
    return m > 0 ? `${h}h ${m}m` : `${h}h`;
  }
  const val = minutes < 10 ? minutes.toFixed(1) : String(Math.round(minutes));
  return isZh ? `${val} 分鐘` : `${val} min`;
};

window.formatEtaRange = function (lowMin, highMin, lang) {
  if (lowMin === null || lowMin === undefined || isNaN(lowMin)) return "--";
  const isZh = (lang || "zh-TW").startsWith("zh");
  const lo = Math.max(1, Math.round(lowMin));
  const hi = Math.max(lo, Math.round(highMin !== null && highMin !== undefined && !isNaN(highMin) ? highMin : lowMin));
  if (hi >= 60) {
    if (lo === hi) return window.formatEtaMinutes(lo, lang);
    return `${window.formatEtaMinutes(lo, lang)} – ${window.formatEtaMinutes(hi, lang)}`;
  }
  if (lo === hi) {
    return isZh ? `${lo} 分鐘` : `${lo} min`;
  }
  return isZh ? `${lo}–${hi} 分鐘` : `${lo}–${hi} min`;
};

window.formatEtaBlocksSub = function (item, lang) {
  if (!item) return "--";
  if (item.capped) {
    return window.t(lang, "etaSubCapped", { blocks: item.est_blocks });
  }
  if (item.est_blocks <= 1) {
    if (typeof item.spill_prob === "number" && item.spill_prob >= 0.20) {
      return window.t(lang, "etaSubOneTwoBlocks");
    }
    return window.t(lang, "etaSubNextBlock");
  }
  return window.t(lang, "etaSubBlocks", { blocks: item.est_blocks });
};

window.formatDurationHuman = function (sec, lang) {
  const isZh = (lang || "zh-TW").startsWith("zh");
  if (!sec || sec <= 0) return isZh ? "0 秒" : "0s";
  const h = Math.floor(sec / 3600);
  const m = Math.floor((sec % 3600) / 60);
  const s = Math.floor(sec % 60);
  if (isZh) {
    if (h > 0) return `${h} 小時 ${m} 分`;
    if (m > 0) return `${m} 分 ${s} 秒`;
    return `${s} 秒`;
  }
  if (h > 0) return `${h}h ${m}m`;
  if (m > 0) return `${m}m ${s}s`;
  return `${s}s`;
};

window.formatFiatFee = function (xmrAmount, priceObj, currency) {
  if (!priceObj || !xmrAmount || xmrAmount <= 0) return "";
  const cur = (currency || "TWD").toUpperCase();
  if (cur === "USD") {
    const val = xmrAmount * Number(priceObj.usd || 0);
    if (!isFinite(val) || val <= 0) return "";
    if (val < 0.01) return "< $0.01";
    return `≈ $${val.toFixed(2)}`;
  }
  const val = xmrAmount * Number(priceObj.twd || 0);
  if (!isFinite(val) || val <= 0) return "";
  if (val < 0.1) return "< NT$0.1";
  if (val < 10) return `≈ NT$${val.toFixed(1)}`;
  return `≈ NT$${Math.round(val).toLocaleString()}`;
};

window.formatRefPrice = function (priceObj, currency) {
  if (!priceObj) return "";
  const cur = (currency || "TWD").toUpperCase();
  if (cur === "USD" && priceObj.usd > 0) {
    return `1 XMR ≈ $${Number(priceObj.usd).toLocaleString(undefined, { maximumFractionDigits: 2 })}`;
  }
  if (priceObj.twd > 0) {
    return `1 XMR ≈ NT$${Math.round(Number(priceObj.twd)).toLocaleString()}`;
  }
  return "";
};
