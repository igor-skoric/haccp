(function () {
  function parsePayload(el) {
    if (!el) return null;
    var raw = el.textContent || el.innerText || "";
    if (!raw.trim()) return null;
    try {
      return JSON.parse(raw);
    } catch (err) {
      return null;
    }
  }

  function formatTick(label) {
    if (!label) return "";
    var d = new Date(label);
    if (Number.isNaN(d.getTime())) return "";
    return d.toLocaleString("sr-RS", {
      day: "2-digit",
      month: "2-digit",
      hour: "2-digit",
      minute: "2-digit",
    });
  }

  function formatTooltipTime(label) {
    if (!label) return "";
    var d = new Date(label);
    if (Number.isNaN(d.getTime())) return "";
    return d.toLocaleString("sr-RS", {
      day: "2-digit",
      month: "2-digit",
      year: "numeric",
      hour: "2-digit",
      minute: "2-digit",
      second: "2-digit",
    });
  }

  function isNarrow() {
    return typeof window.matchMedia === "function"
      ? window.matchMedia("(max-width: 430px)").matches
      : window.innerWidth <= 430;
  }

  function indexNear(labels, iso) {
    if (!iso) return -1;
    var target = new Date(iso).getTime();
    if (Number.isNaN(target)) return -1;
    var best = -1;
    var bestDiff = Infinity;
    for (var i = 0; i < labels.length; i++) {
      if (!labels[i]) continue;
      var t = new Date(labels[i]).getTime();
      if (Number.isNaN(t)) continue;
      var diff = Math.abs(t - target);
      if (diff < bestDiff) {
        bestDiff = diff;
        best = i;
      }
    }
    return best;
  }

  function collectMarkers(ep) {
    var markers = [];
    if (!ep) return markers;
    if (ep.started_at) {
      markers.push({ key: "start", iso: ep.started_at, color: "rgba(138, 75, 0, 0.85)", dash: [4, 3] });
    }
    if (ep.triggered_at) {
      markers.push({ key: "trigger", iso: ep.triggered_at, color: "rgba(154, 31, 31, 0.9)", dash: [] });
    }
    if (ep.recovered_at) {
      markers.push({ key: "recover", iso: ep.recovered_at, color: "rgba(11, 107, 79, 0.85)", dash: [2, 2] });
    }
    return markers;
  }

  function episodeMarkersPlugin(payload) {
    return {
      id: "episodeMarkers",
      afterDatasetsDraw: function (chart) {
        var labels = chart.data.labels || [];
        var x = chart.scales.x;
        var area = chart.chartArea;
        var ctx = chart.ctx;
        if (!area || !x) return;

        var ep = (payload.episodes && payload.episodes[0]) || null;
        if (ep && ep.started_at) {
          var startIdx = indexNear(labels, ep.started_at);
          var endIdx = ep.recovered_at ? indexNear(labels, ep.recovered_at) : labels.length - 1;
          if (startIdx >= 0) {
            var startX = x.getPixelForValue(startIdx);
            var endX = endIdx >= 0 ? x.getPixelForValue(endIdx) : area.right;
            ctx.save();
            ctx.fillStyle = "rgba(154, 31, 31, 0.08)";
            ctx.fillRect(startX, area.top, Math.max(2, endX - startX), area.bottom - area.top);
            ctx.restore();
          }
        }

        if (payload.limit_min != null && payload.limit_max != null) {
          var y = chart.scales.y;
          var top = y.getPixelForValue(payload.limit_max);
          var bottom = y.getPixelForValue(payload.limit_min);
          ctx.save();
          ctx.fillStyle = "rgba(11, 107, 79, 0.07)";
          ctx.fillRect(area.left, top, area.right - area.left, Math.max(1, bottom - top));
          ctx.restore();
        }

        var markers = collectMarkers(ep);
        if (!markers.length) return;

        var drawn = [];
        markers.forEach(function (m) {
          var idx = indexNear(labels, m.iso);
          if (idx < 0) return;
          var px = x.getPixelForValue(idx);
          drawn.push({ px: px, marker: m });
        });

        var minGap = isNarrow() ? 18 : 14;
        var showText = true;
        for (var i = 1; i < drawn.length; i++) {
          if (Math.abs(drawn[i].px - drawn[i - 1].px) < minGap) {
            showText = false;
            break;
          }
        }

        drawn.forEach(function (item) {
          var px = item.px;
          var m = item.marker;
          ctx.save();
          ctx.strokeStyle = m.color;
          ctx.lineWidth = m.key === "trigger" ? 1.6 : 1.2;
          ctx.setLineDash(m.dash || []);
          ctx.beginPath();
          ctx.moveTo(px, area.top);
          ctx.lineTo(px, area.bottom);
          ctx.stroke();
          ctx.setLineDash([]);

          // Diskretna tačka na dnu — bez tekstualnih labela na platnu (legenda je ispod)
          ctx.fillStyle = m.color;
          ctx.beginPath();
          ctx.arc(px, area.bottom - 2, showText ? 2.5 : 2, 0, Math.PI * 2);
          ctx.fill();
          ctx.restore();
        });
      },
    };
  }

  function mount(canvasId, payloadId) {
    var canvas = document.getElementById(canvasId);
    var payloadEl = document.getElementById(payloadId);
    if (!canvas || typeof Chart === "undefined") return;
    var payload = parsePayload(payloadEl);
    if (!payload) return;

    var useAgg = payload.aggregated && payload.aggregated.length;
    var labels = useAgg
      ? payload.aggregated.map(function (row) { return row.bucket_start; })
      : payload.labels;
    var datasets;
    var narrow = isNarrow();

    if (useAgg) {
      datasets = [
        {
          label: "Min (" + payload.unit + ")",
          data: payload.aggregated.map(function (row) { return row.min; }),
          borderColor: "#0f5363",
          borderWidth: 1.5,
          pointRadius: 0,
          spanGaps: false,
          tension: 0.1,
        },
        {
          label: "Max (" + payload.unit + ")",
          data: payload.aggregated.map(function (row) { return row.max; }),
          borderColor: "#9a1f1f",
          borderWidth: 1.5,
          pointRadius: 0,
          spanGaps: false,
          tension: 0.1,
        },
      ];
    } else {
      var numericPoints = (payload.values || []).filter(function (v) {
        return v != null && !Number.isNaN(v);
      }).length;
      var singlePoint = numericPoints === 1;
      datasets = [
        {
          label: payload.parameter_label + " (" + payload.unit + ")",
          data: payload.values,
          borderColor: "#0f5363",
          backgroundColor: "rgba(15, 83, 99, 0.08)",
          borderWidth: 2,
          pointRadius: singlePoint ? (narrow ? 5 : 6) : (narrow ? 2 : 3),
          pointHoverRadius: singlePoint ? 7 : 4,
          spanGaps: false,
          tension: 0.15,
        },
      ];
      if (payload.limit_min != null && payload.limit_max != null) {
        datasets.push({
          label: "Donja granica",
          data: payload.values.map(function (v) {
            return v === null ? null : payload.limit_min;
          }),
          borderColor: "rgba(11, 107, 79, 0.55)",
          borderDash: [6, 4],
          borderWidth: 1,
          pointRadius: 0,
          spanGaps: false,
        });
        datasets.push({
          label: "Gornja granica",
          data: payload.values.map(function (v) {
            return v === null ? null : payload.limit_max;
          }),
          borderColor: "rgba(154, 31, 31, 0.55)",
          borderDash: [6, 4],
          borderWidth: 1,
          pointRadius: 0,
          spanGaps: false,
        });
      }
    }

    new Chart(canvas, {
      type: "line",
      data: { labels: labels, datasets: datasets },
      options: {
        responsive: true,
        maintainAspectRatio: false,
        layout: {
          padding: { top: 4, right: 6, bottom: 2, left: 2 },
        },
        interaction: { mode: "index", intersect: false },
        plugins: {
          legend: {
            display: !narrow,
            labels: { boxWidth: 10, boxHeight: 10, font: { size: 11 } },
          },
          tooltip: {
            callbacks: {
              title: function (items) {
                var idx = items[0] && items[0].dataIndex;
                return formatTooltipTime(labels[idx]);
              },
              label: function (item) {
                var val = item.parsed && item.parsed.y;
                if (val == null || Number.isNaN(val)) return item.dataset.label + ": —";
                var unit = payload.unit ? " " + payload.unit : "";
                return item.dataset.label + ": " + val + unit;
              },
            },
          },
        },
        scales: {
          x: {
            ticks: {
              maxRotation: 0,
              minRotation: 0,
              autoSkip: true,
              maxTicksLimit: narrow ? 3 : 6,
              font: { size: narrow ? 10 : 11 },
              callback: function (value) {
                var label = labels[value];
                return formatTick(label);
              },
            },
            grid: { display: false },
          },
          y: {
            title: {
              display: !narrow,
              text: payload.unit || "",
              font: { size: 11 },
            },
            ticks: { font: { size: narrow ? 10 : 11 } },
          },
        },
      },
      plugins: useAgg ? [] : [episodeMarkersPlugin(payload)],
    });
  }

  document.addEventListener("DOMContentLoaded", function () {
    mount("temp-history-chart", "temp-history-data");
  });
})();
