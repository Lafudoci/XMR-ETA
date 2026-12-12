/* Reusable Apache ECharts builders for XMR-ETA dashboard & iframe embeds */

window.XmrCharts = (function () {
  function palette(theme) {
    const isLight = theme === "light";
    return {
      text: isLight ? "#334155" : "#9fb0c7",
      grid: isLight ? "rgba(15,23,42,0.08)" : "rgba(148,163,184,0.12)",
      tooltipBg: isLight ? "#ffffff" : "#151b23",
      tooltipBorder: isLight ? "#cbd5e1" : "#334155",
      tooltipText: isLight ? "#0f172a" : "#e6edf3",
      orange: "#ff6600",
      amber: "#f59e0b",
      green: "#10b981",
      blue: "#3b82f6",
      purple: "#a855f7",
      red: "#ef4444",
      slate: "#64748b",
    };
  }

  function formatFullTs(tsMs) {
    return new Date(tsMs).toLocaleString();
  }

  function pair(tsSecArr, valArr) {
    const out = [];
    const n = Math.min(tsSecArr.length, (valArr || []).length);
    for (let i = 0; i < n; i++) {
      out.push([tsSecArr[i] * 1000, valArr[i]]);
    }
    return out;
  }

  function niceMax(val, floor) {
    if (!isFinite(val) || val <= 0) return floor;
    const target = Math.max(floor, val * 1.15);
    if (target <= floor) return floor;
    const mag = Math.pow(10, Math.floor(Math.log10(target)));
    const norm = target / mag;
    let niceNorm;
    if (norm <= 1.2) niceNorm = 1.2;
    else if (norm <= 1.5) niceNorm = 1.5;
    else if (norm <= 2) niceNorm = 2;
    else if (norm <= 2.5) niceNorm = 2.5;
    else if (norm <= 3) niceNorm = 3;
    else if (norm <= 4) niceNorm = 4;
    else if (norm <= 5) niceNorm = 5;
    else if (norm <= 6) niceNorm = 6;
    else if (norm <= 8) niceNorm = 8;
    else niceNorm = 10;
    return Math.max(floor, Math.round(niceNorm * mag));
  }

  function baseOption(history, theme) {
    const p = palette(theme);

    return {
      animationDuration: 150,
      backgroundColor: "transparent",
      tooltip: {
        trigger: "axis",
        backgroundColor: p.tooltipBg,
        borderColor: p.tooltipBorder,
        textStyle: { color: p.tooltipText, fontSize: 12 },
        axisPointer: { type: "cross", label: { backgroundColor: "#334155" } },
        formatter: (params) => {
          if (!params || !params.length) return "";
          const esc = window.escapeHtml || ((s) => String(s == null ? "" : s));
          const firstVal = params[0].value;
          const head = Array.isArray(firstVal) ? formatFullTs(firstVal[0]) : params[0].axisValue;
          const lines = params.map((item) => {
            const v = Array.isArray(item.value) ? item.value[1] : item.value;
            return `<div style="display:flex;justify-content:space-between;gap:14px;">
                <span>${item.marker}${esc(item.seriesName)}</span>
                <strong>${esc(v ?? "-")}</strong>
              </div>`;
          });
          return `<div style="margin-bottom:4px;font-weight:600;">${esc(head)}</div>${lines.join("")}`;
        },
      },
      legend: {
        top: 2,
        textStyle: { color: p.text, fontSize: 11.5 },
        itemWidth: 14,
        itemHeight: 8,
      },
      grid: { left: 48, right: 20, top: 56, bottom: 26, containLabel: true },
      xAxis: {
        type: "time",
        boundaryGap: false,
        axisLine: { lineStyle: { color: p.grid } },
        axisLabel: { color: p.text, fontSize: 11, hideOverlap: true },
        splitLine: { show: false },
      },
      yAxis: {
        type: "value",
        min: 0,
        nameGap: 12,
        splitLine: { lineStyle: { color: p.grid } },
        axisLabel: { color: p.text, fontSize: 11 },
      },
    };
  }

  function buildOption(chartId, history, theme, lang, options) {
    const p = palette(theme);
    const s = history.series || {};
    const ts = s.ts || [];
    const opt = baseOption(history, theme);
    const showSym = ts.length <= 2;

    if (ts.length === 0) {
      return {
        backgroundColor: "transparent",
        graphic: {
          type: "text",
          left: "center",
          top: "middle",
          style: {
            text: window.t(lang, "noData"),
            fill: p.text,
            fontSize: 13,
          },
        },
      };
    }

    const isZh = (lang || "zh-TW").startsWith("zh");

    switch (chartId) {
      case "wait-time": {
        const waitMode = options && options.waitMode === "p50" ? "p50" : "p90";
        const isP90 = waitMode === "p90";
        opt.yAxis.name = window.t(lang, "minUnit");
        opt.yAxis.nameTextStyle = { color: p.text, fontSize: 11 };
        opt.yAxis.max = (v) => niceMax(v.max, 10);
        opt.series = [
          {
            name: window.t(lang, isP90 ? "seriesSlowP90" : "seriesSlowP50"),
            type: "line",
            showSymbol: showSym,
            smooth: true,
            z: 2,
            emphasis: { focus: "series" },
            data: pair(ts, isP90 ? s.eta_slow_p90_min : s.eta_slow_p50_min),
            lineStyle: { color: p.slate, width: 2 },
            itemStyle: { color: p.slate },
          },
          {
            name: window.t(lang, isP90 ? "seriesNormalP90" : "seriesNormalP50"),
            type: "line",
            showSymbol: showSym,
            smooth: true,
            z: 3,
            emphasis: { focus: "series" },
            data: pair(ts, isP90 ? s.eta_normal_p90_min : s.eta_normal_p50_min),
            lineStyle: { color: p.orange, width: 2.4 },
            itemStyle: { color: p.orange },
            areaStyle: {
              color: {
                type: "linear",
                x: 0, y: 0, x2: 0, y2: 1,
                colorStops: [
                  { offset: 0, color: "rgba(255,102,0,0.18)" },
                  { offset: 1, color: "rgba(255,102,0,0.01)" },
                ],
              },
            },
          },
          {
            name: window.t(lang, isP90 ? "seriesFastP90" : "seriesFastP50"),
            type: "line",
            showSymbol: showSym,
            smooth: true,
            z: 1,
            emphasis: { focus: "series" },
            data: pair(ts, isP90 ? s.eta_fast_p90_min : s.eta_fast_p50_min),
            lineStyle: { color: p.green, width: 2 },
            itemStyle: { color: p.green },
          },
        ];
        break;
      }

      case "block-usage":
        opt.yAxis.axisLabel.formatter = "{value}%";
        // Always show at least 0–120% so 100% (M100) threshold is clearly visible and 55% looks half-full, not full
        opt.yAxis.max = (v) => niceMax(v.max, 120);
        opt.series = [
          {
            name: window.t(lang, "seriesUsage"),
            type: "line",
            showSymbol: showSym,
            smooth: true,
            data: pair(ts, s.block_usage_pct),
            lineStyle: { color: p.orange, width: 2.4 },
            itemStyle: { color: p.orange },
            areaStyle: {
              color: {
                type: "linear",
                x: 0, y: 0, x2: 0, y2: 1,
                colorStops: [
                  { offset: 0, color: "rgba(255,102,0,0.32)" },
                  { offset: 1, color: "rgba(255,102,0,0.02)" },
                ],
              },
            },
            markLine: {
              silent: true,
              symbol: "none",
              data: [
                {
                  yAxis: 80,
                  lineStyle: { color: p.amber, type: "dotted", width: 1.2 },
                  label: {
                    position: "insideEndTop",
                    formatter: isZh ? "80% 忙碌門檻" : "80% Busy",
                    color: p.amber,
                    fontSize: 10.5,
                  },
                },
                {
                  yAxis: 100,
                  lineStyle: { color: p.red, type: "dashed", width: 1.5 },
                  label: {
                    position: "insideEndTop",
                    formatter: isZh ? "100% 自動擴容線" : "100% M100 Expansion",
                    color: p.red,
                    fontSize: 11,
                  },
                },
              ],
            },
          },
        ];
        break;

      case "block-size":
        opt.yAxis.name = "kB";
        opt.yAxis.nameTextStyle = { color: p.text, fontSize: 11 };
        opt.yAxis.max = (v) => niceMax(v.max, 650);
        opt.series = [
          {
            name: window.t(lang, "seriesLimit"),
            type: "line",
            showSymbol: false,
            data: pair(ts, s.block_weight_limit_kb),
            lineStyle: { color: p.red, width: 1.5, type: "dashed" },
            itemStyle: { color: p.red },
          },
          {
            name: window.t(lang, "seriesM100"),
            type: "line",
            showSymbol: false,
            data: pair(ts, s.block_weight_median_kb),
            lineStyle: { color: p.amber, width: 2 },
            itemStyle: { color: p.amber },
          },
          {
            name: window.t(lang, "seriesAvg30"),
            type: "line",
            showSymbol: showSym,
            smooth: true,
            data: pair(ts, s.avg_30_weight_kb),
            lineStyle: { color: p.blue, width: 2.3 },
            itemStyle: { color: p.blue },
            areaStyle: { color: "rgba(59,130,246,0.14)" },
          },
        ];
        break;

      case "mempool":
        opt.grid.right = 46;
        opt.yAxis = [
          {
            type: "value",
            min: 0,
            // Anchor to Monero's 300 kB single-block penalty-free baseline so a quiet mempool looks genuinely light
            max: (v) => niceMax(v.max, 350),
            name: "kB",
            nameGap: 12,
            nameTextStyle: { color: p.text, fontSize: 11 },
            splitLine: { lineStyle: { color: p.grid } },
            axisLabel: { color: p.text, fontSize: 11 },
          },
          {
            type: "value",
            min: 0,
            max: (v) => niceMax(v.max, 100),
            name: isZh ? "筆數" : "Txs",
            nameGap: 12,
            nameTextStyle: { color: p.text, fontSize: 11 },
            splitLine: { show: false },
            axisLabel: { color: p.text, fontSize: 11 },
          },
        ];
        opt.series = [
          {
            name: window.t(lang, "seriesPoolKb"),
            type: "line",
            yAxisIndex: 0,
            showSymbol: showSym,
            smooth: true,
            data: pair(ts, s.mempool_weight_kb),
            lineStyle: { color: p.orange, width: 2.2 },
            itemStyle: { color: p.orange },
            areaStyle: { color: "rgba(255,102,0,0.18)" },
            markLine: {
              silent: true,
              symbol: "none",
              lineStyle: { color: p.amber, type: "dashed", width: 1.2 },
              label: {
                position: "insideEndTop",
                formatter: isZh ? "300 kB（單一區塊免懲罰上限）" : "300 kB (1-block base)",
                color: p.amber,
                backgroundColor: p.tooltipBg,
                padding: [2, 5],
                borderRadius: 4,
                fontSize: 10.5,
              },
              data: [{ yAxis: 300 }],
            },
          },
          {
            name: window.t(lang, "seriesPoolTxs"),
            type: "line",
            yAxisIndex: 1,
            showSymbol: showSym,
            smooth: true,
            data: pair(ts, s.mempool_txs),
            lineStyle: { color: p.purple, width: 1.8 },
            itemStyle: { color: p.purple },
          },
        ];
        break;

      case "mempool-tiers":
        opt.yAxis.name = "kB";
        opt.yAxis.nameTextStyle = { color: p.text, fontSize: 11 };
        opt.yAxis.max = (v) => niceMax(v.max, 350);
        opt.series = [
          {
            name: window.t(lang, "tierSlow"),
            type: "line",
            stack: "tiers",
            showSymbol: showSym,
            smooth: true,
            areaStyle: { opacity: 0.45 },
            lineStyle: { width: 1.2 },
            itemStyle: { color: p.slate },
            data: pair(ts, s.tier_slow_kb),
            markLine: {
              silent: true,
              symbol: "none",
              lineStyle: { color: p.amber, type: "dashed", width: 1.2 },
              label: {
                position: "insideEndTop",
                formatter: isZh ? "300 kB（單一區塊免懲罰上限）" : "300 kB (1-block base)",
                color: p.amber,
                backgroundColor: p.tooltipBg,
                padding: [2, 5],
                borderRadius: 4,
                fontSize: 10.5,
              },
              data: [{ yAxis: 300 }],
            },
          },
          {
            name: window.t(lang, "tierNormal"),
            type: "line",
            stack: "tiers",
            showSymbol: showSym,
            smooth: true,
            areaStyle: { opacity: 0.55 },
            lineStyle: { width: 1.2 },
            itemStyle: { color: p.orange },
            data: pair(ts, s.tier_normal_kb),
          },
          {
            name: window.t(lang, "tierFast"),
            type: "line",
            stack: "tiers",
            showSymbol: showSym,
            smooth: true,
            areaStyle: { opacity: 0.6 },
            lineStyle: { width: 1.2 },
            itemStyle: { color: p.green },
            data: pair(ts, s.tier_fast_kb),
          },
          {
            name: window.t(lang, "tierFastest"),
            type: "line",
            stack: "tiers",
            showSymbol: showSym,
            smooth: true,
            areaStyle: { opacity: 0.7 },
            lineStyle: { width: 1.2 },
            itemStyle: { color: p.blue },
            data: pair(ts, s.tier_fastest_kb),
          },
        ];
        break;

      case "tph":
        opt.grid.right = 46;
        opt.yAxis = [
          {
            type: "value",
            min: 0,
            max: (v) => niceMax(v.max, 2500),
            name: isZh ? "筆/時" : "Tx/h",
            nameGap: 12,
            nameTextStyle: { color: p.text, fontSize: 11 },
            splitLine: { lineStyle: { color: p.grid } },
            axisLabel: { color: p.text, fontSize: 11 },
          },
          {
            type: "value",
            min: 0,
            // Center Monero's 120s target block interval right in the middle of 0–240s with 60s steps
            max: (v) => niceMax(v.max, 240),
            interval: 60,
            name: isZh ? "秒" : "s",
            nameGap: 12,
            nameTextStyle: { color: p.text, fontSize: 11 },
            splitLine: { show: false },
            axisLabel: { color: p.text, fontSize: 11 },
          },
        ];
        opt.series = [
          {
            name: window.t(lang, "seriesTph"),
            type: "bar",
            yAxisIndex: 0,
            barMaxWidth: 10,
            itemStyle: { color: "rgba(59,130,246,0.55)", borderRadius: [3, 3, 0, 0] },
            data: pair(ts, s.tph),
          },
          {
            name: window.t(lang, "seriesInterval"),
            type: "line",
            yAxisIndex: 1,
            showSymbol: showSym,
            smooth: true,
            lineStyle: { color: p.green, width: 2 },
            itemStyle: { color: p.green },
            data: pair(ts, s.avg_block_interval_s),
            markLine: {
              silent: true,
              symbol: "none",
              lineStyle: { color: p.slate, type: "dotted", width: 1.4 },
              label: {
                position: "insideEndTop",
                formatter: isZh ? "目標 120 秒" : "Target 120s",
                color: p.text,
                backgroundColor: p.tooltipBg,
                padding: [2, 5],
                borderRadius: 4,
                fontSize: 10.5,
              },
              data: [{ yAxis: 120 }],
            },
          },
        ];
        break;
    }

    return opt;
  }

  function renderChart(instance, chartId, history, theme, lang, options) {
    if (!instance) return;
    instance.setOption(buildOption(chartId, history, theme, lang, options), true);
  }

  return { renderChart, buildOption };
})();
