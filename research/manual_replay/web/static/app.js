// Begonya Manual Replay - Client Application Logic
(function() {
  let sessionId = null;
  let activeSymbol = "NAS100";
  let activeTimeframe = "15m";
  let isPlaying = false;
  let playInterval = null;
  let stepInFlight = false;
  let currentClockMs = null;
  let playbackSpeed = 5;

  let chart = null;
  let candleSeries = null;
  let chartLogScaleEnabled = false;
  let entryPriceLine = null;
  let slPriceLine = null;
  let tpPriceLine = null;
  let model1PriceLines = [];
  let model1MarkersPlugin = null;
  let latestScannerState = null;
  let latestCandleMaxSec = null;
  let sessionBoxCanvas = null;
  let activeDrawTool = "cursor";
  let drawDraft = null;
  let manualDrawings = [];
  let lastBalance = 10000.0;

  let currentDirection = "BUY";
  let currentOrderType = "MARKET";
  let orderLineElements = {};
  let pendingOrderForEditing = null;
  let pendingOrderDraft = null;
  let activePositionForChart = null;
  let orderLineDragChanged = false;
  function pricePrecision(symbol = activeSymbol) { if (symbol.endsWith("JPY")) return 3; if (["BTCUSD", "ETHUSD", "SOLUSD", "XAUUSD", "NAS100", "MNQ"].includes(symbol) || symbol.startsWith("BLIND_NAS100")) return 2; return 5; }
  function formatPrice(value) { return Number(value).toFixed(pricePrecision()); }

  // Elements
  const symbolSelect = document.getElementById("symbol-select");
  const clockTimeVal = document.getElementById("clock-time-val");
  const btnNewSession = document.getElementById("btn-new-session");
  const btnSaveSession = document.getElementById("btn-save-session");
  const savedSessionSelect = document.getElementById("saved-session-select");
  const btnLoadSession = document.getElementById("btn-load-session");
  const btnPlayPause = document.getElementById("btn-play-pause");
  const btnStep1 = document.getElementById("btn-step-1");
  const btnStep5 = document.getElementById("btn-step-5");
  const btnStepBack = document.getElementById("btn-step-back");
  const speedSelect = document.getElementById("speed-select");
  const tfButtons = document.querySelectorAll(".tf-btn");

  // Macro HUD
  const macroGateBadge = document.getElementById("macro-gate-badge");
  const macroVerifiedBadge = document.getElementById("macro-verified-badge");
  const macroRegimeVal = document.getElementById("macro-regime-val");
  const macroRiskVal = document.getElementById("macro-risk-val");
  const macroMultVal = document.getElementById("macro-mult-val");

  // Order Elements
  const toggleBuy = document.getElementById("toggle-buy");
  const toggleSell = document.getElementById("toggle-sell");
  const toggleMarket = document.getElementById("toggle-market");
  const toggleLimit = document.getElementById("toggle-limit");
  const limitPriceGroup = document.getElementById("limit-price-group");
  const inputLimitPrice = document.getElementById("input-limit-price");
  const inputSl = document.getElementById("input-sl");
  const inputTp = document.getElementById("input-tp");
  const inputRiskPct = document.getElementById("input-risk-pct");
  const inputLots = document.getElementById("input-lots");
  const inputReason = document.getElementById("input-reason");
  const btnPlaceOrder = document.getElementById("btn-place-order");

  // Active Position
  const activePosPanel = document.getElementById("active-position-panel");
  const posDirBadge = document.getElementById("pos-dir-badge");
  const posLotsVal = document.getElementById("pos-lots-val");
  const posEntryVal = document.getElementById("pos-entry-val");
  const posCurrentVal = document.getElementById("pos-current-val");
  const posPnlVal = document.getElementById("pos-pnl-val");
  const btnClosePosition = document.getElementById("btn-close-position");
  const pendingOrderPanel = document.getElementById("pending-order-panel");
  const pendingOrderInfo = document.getElementById("pending-order-info");
  const btnCancelOrder = document.getElementById("btn-cancel-order");

  // Metrics
  const metricBal = document.getElementById("metric-bal");
  const metricPnl = document.getElementById("metric-pnl");
  const metricR = document.getElementById("metric-r");
  const metricWr = document.getElementById("metric-wr");
  const metricPf = document.getElementById("metric-pf");
  const metricExp = document.getElementById("metric-exp");
  const metricDd = document.getElementById("metric-dd");
  const metricTrades = document.getElementById("metric-trades");
  const journalTbody = document.getElementById("journal-tbody");

  // Initialize Lightweight Chart
  function initChart() {
    const container = document.getElementById("chart-container");
    chart = LightweightCharts.createChart(container, {
      width: container.clientWidth,
      height: container.clientHeight,
      layout: {
        background: { type: 'solid', color: '#131722' },
        textColor: '#d1d4dc',
      },
      grid: {
        vertLines: { color: '#2b2e3a' },
        horzLines: { color: '#2b2e3a' },
      },
      crosshair: {
        mode: 1,
      },
      timeScale: {
        timeVisible: true,
        secondsVisible: false,
      },
    });

    candleSeries = chart.addSeries(LightweightCharts.CandlestickSeries, {
      upColor: '#26a69a',
      downColor: '#ef5350',
      borderVisible: false,
      wickUpColor: '#26a69a',
      wickDownColor: '#ef5350',
      priceFormat: { type: 'price', precision: pricePrecision(), minMove: Math.pow(10, -pricePrecision()) },
    });
    if (typeof LightweightCharts.createSeriesMarkers === "function") {
      model1MarkersPlugin = LightweightCharts.createSeriesMarkers(candleSeries, []);
    }
    initSessionBoxCanvas(container);
    initDraggableOrderLines(container);
    initChartScaleControls();

    window.addEventListener("resize", () => {
      if (chart && container) {
        chart.applyOptions({
          width: container.clientWidth,
          height: container.clientHeight,
        });
      }
    });
  }


  function initChartScaleControls() {
    const autoButton = document.getElementById("btn-chart-auto-scale");
    const logButton = document.getElementById("btn-chart-log-scale");
    if (!autoButton || !logButton || !chart) return;
    autoButton.addEventListener("click", () => {
      chart.priceScale("right").applyOptions({ autoScale: true });
      autoButton.classList.add("active");
      autoButton.setAttribute("aria-pressed", "true");
    });
    logButton.addEventListener("click", () => {
      chartLogScaleEnabled = !chartLogScaleEnabled;
      const mode = chartLogScaleEnabled ? LightweightCharts.PriceScaleMode.Logarithmic : LightweightCharts.PriceScaleMode.Normal;
      chart.priceScale("right").applyOptions({ mode, autoScale: true });
      logButton.classList.toggle("active", chartLogScaleEnabled);
      logButton.setAttribute("aria-pressed", String(chartLogScaleEnabled));
      autoButton.classList.add("active");
      autoButton.setAttribute("aria-pressed", "true");
    });
  }

  function initDraggableOrderLines(container) {
    const specs = [
      { key: "entry", label: "LIMIT", color: "#2962ff", input: inputLimitPrice, visible: () => !activePositionForChart && (currentOrderType === "LIMIT" || !!pendingOrderDraft), read: () => pendingOrderDraft ? pendingOrderDraft.requested_price : Number(inputLimitPrice.value), write: value => { if (pendingOrderDraft) pendingOrderDraft.requested_price = value; inputLimitPrice.value = formatPrice(value); } },
      { key: "sl", label: "SL", color: "#ef5350", input: inputSl, visible: () => !activePositionForChart, read: () => pendingOrderDraft ? pendingOrderDraft.stop_loss : Number(inputSl.value), write: value => { if (pendingOrderDraft) pendingOrderDraft.stop_loss = value; inputSl.value = formatPrice(value); } },
      { key: "tp", label: "TP", color: "#26a69a", input: inputTp, visible: () => !activePositionForChart, read: () => pendingOrderDraft ? pendingOrderDraft.take_profit : Number(inputTp.value), write: value => { if (pendingOrderDraft) pendingOrderDraft.take_profit = value; inputTp.value = formatPrice(value); } }
    ];
    container.style.position = "relative";
    for (const spec of specs) {
      const line = document.createElement("div"); line.className = "replay-order-line"; line.style.borderTopColor = spec.color; line.dataset.level = spec.key;
      const label = document.createElement("span"); label.className = "replay-order-line-label"; label.style.background = spec.color; line.appendChild(label);
      line.addEventListener("pointerdown", (event) => {
        const startPrice = spec.read();
        if (!spec.visible() || !Number.isFinite(startPrice) || startPrice <= 0) return;
        event.preventDefault(); pausePlay(); orderLineDragChanged = false;
        const originalDraft = pendingOrderDraft ? { ...pendingOrderDraft } : null;
        line.setPointerCapture(event.pointerId);
        const move = (e) => {
          const rect = container.getBoundingClientRect(); const price = candleSeries.coordinateToPrice(e.clientY - rect.top);
          if (!Number.isFinite(price) || price <= 0) return;
          const rounded = Number(formatPrice(price));
          if (Math.abs(spec.read() - rounded) >= Math.pow(10, -pricePrecision()) / 2) { orderLineDragChanged = true; spec.write(rounded); positionOrderLines(); }
        };
        const end = async () => {
          line.removeEventListener("pointermove", move); line.removeEventListener("pointerup", end); line.removeEventListener("pointercancel", end);
          if (orderLineDragChanged && pendingOrderForEditing && pendingOrderDraft) {
            try { await savePendingOrderEdit(); }
            catch (err) {
              alert("Pending order was not changed: " + err.message);
              try { updateUI(await api("/api/session/" + sessionId + "/snapshot")); }
              catch (refreshErr) { console.error("Could not restore pending order after rejected edit:", refreshErr); pendingOrderDraft = originalDraft; positionOrderLines(); }
            }
          }
          orderLineDragChanged = false;
        };
        line.addEventListener("pointermove", move); line.addEventListener("pointerup", end); line.addEventListener("pointercancel", end);
      });
      container.appendChild(line); orderLineElements[spec.key] = { element: line, spec }; spec.input.addEventListener("input", positionOrderLines);
    }
    chart.timeScale().subscribeVisibleLogicalRangeChange(positionOrderLines); positionOrderLines();
  }

  function positionOrderLines() {
    if (!candleSeries) return;
    for (const { element, spec } of Object.values(orderLineElements)) {
      const price = spec.read(); const valid = spec.visible() && Number.isFinite(price) && price > 0;
      const y = valid ? candleSeries.priceToCoordinate(price) : null;
      element.style.display = valid && y !== null ? "block" : "none"; if (y !== null) element.style.top = y + "px";
      element.querySelector(".replay-order-line-label").textContent = spec.label + (valid ? " " + formatPrice(price) : "");
    }
  }

  async function savePendingOrderEdit() {
    if (!sessionId || !pendingOrderForEditing || !pendingOrderDraft) return;
    pausePlay();
    const id = pendingOrderForEditing.order_id;
    const response = await api("/api/session/" + sessionId + "/order/" + id + "/amend", { method: "PATCH", body: JSON.stringify({ price: pendingOrderDraft.requested_price, stop_loss: pendingOrderDraft.stop_loss, take_profit: pendingOrderDraft.take_profit }) });
    updateUI(response.snapshot);
  }

  // API Client Calls
  async function api(path, options = {}) {
    const res = await fetch(path, {
      headers: { "Content-Type": "application/json" },
      ...options,
    });
    if (!res.ok) {
      const err = await res.json().catch(() => ({ detail: res.statusText }));
      throw new Error(err.detail || "API request failed");
    }
    return res.json();
  }

  async function createSession(symbol = activeSymbol) {
    pausePlay();
    try {
      const data = await api("/api/session/create", {
        method: "POST",
        body: JSON.stringify({ symbol, initial_balance: 10000.0 }),
      });
      sessionId = data.session_id;
      pendingOrderForEditing = null; pendingOrderDraft = null;
      inputLimitPrice.value = ""; inputSl.value = ""; inputTp.value = ""; inputLots.value = "";
      activeSymbol = data.symbol;
      symbolSelect.value = activeSymbol;
      candleSeries.applyOptions({ priceFormat: { type: "price", precision: pricePrecision(), minMove: Math.pow(10, -pricePrecision()) } });
      await refreshCandles();
      updateUI(data);
    } catch (err) {
      alert("Failed to initialize replay session: " + err.message);
    }
  }

  async function refreshCandles() {
    if (!sessionId) return;
    try {
      const data = await api(`/api/session/${sessionId}/candles?timeframe=${activeTimeframe}&include_forming=true`);
      if (candleSeries && data.candles) {
        candleSeries.setData(data.candles);
        latestCandleMaxSec = data.candles.length ? data.candles[data.candles.length - 1].time : null;
        renderModel1ChartOverlays(latestScannerState);
      }
    } catch (err) {
      console.error("Error loading candles:", err);
    }
  }

  async function step(count = 1) {
    if (!sessionId || stepInFlight) return;
    stepInFlight = true;
    try {
      const snapshot = await api(`/api/session/${sessionId}/step`, {
        method: "POST",
        body: JSON.stringify({ timeframe: activeTimeframe, count }),
      });
      await refreshCandles();
      updateUI(snapshot);
      positionOrderLines();
    } catch (err) {
      console.error("Error stepping clock:", err);
    } finally {
      stepInFlight = false;
    }
  }

  function startPlay() {
    isPlaying = true;
    btnPlayPause.textContent = "⏸ Pause";
    btnPlayPause.className = "ctrl-btn pause-btn";
    const delay = Math.max(50, Math.floor(1000 / playbackSpeed));
    playInterval = setInterval(() => {
      step(1);
    }, delay);
  }

  function pausePlay() {
    isPlaying = false;
    btnPlayPause.textContent = "▶ Play";
    btnPlayPause.className = "ctrl-btn play-btn";
    if (playInterval) {
      clearInterval(playInterval);
      playInterval = null;
    }
  }

  function updatePriceLines(pos, pendingOrders) {
    // Clear lines
    if (entryPriceLine) { candleSeries.removePriceLine(entryPriceLine); entryPriceLine = null; }
    if (slPriceLine) { candleSeries.removePriceLine(slPriceLine); slPriceLine = null; }
    if (tpPriceLine) { candleSeries.removePriceLine(tpPriceLine); tpPriceLine = null; }

    if (pos) {
      entryPriceLine = candleSeries.createPriceLine({
        price: pos.entry_price,
        color: '#2962ff',
        lineWidth: 2,
        lineStyle: 0,
        axisLabelVisible: true,
        title: `ENTRY (${pos.direction} ${pos.volume_lots}L)`,
      });
      if (pos.stop_loss) {
        slPriceLine = candleSeries.createPriceLine({
          price: pos.stop_loss,
          color: '#ef5350',
          lineWidth: 2,
          lineStyle: 1,
          axisLabelVisible: true,
          title: 'SL',
        });
      }
      if (pos.take_profit) {
        tpPriceLine = candleSeries.createPriceLine({
          price: pos.take_profit,
          color: '#26a69a',
          lineWidth: 2,
          lineStyle: 1,
          axisLabelVisible: true,
          title: 'TP',
        });
      }
    }
  }

  function updateUI(snapshot) {
    if (!snapshot) return;
    if (snapshot.balance != null) lastBalance = Number(snapshot.balance);
    renderModel1Scanner(snapshot);

    // Clock
    currentClockMs = snapshot.clock.current_time;
    clockTimeVal.textContent = snapshot.clock.current_time_iso.replace("T", " ").replace("+00:00", "");

    // Macro HUD
    const m = snapshot.macro || {};
    macroRegimeVal.textContent = m.primary_regime || "--";
    macroRiskVal.textContent = m.volatility_risk_score ?? "--";
    macroMultVal.textContent = m.recommended_risk_multiplier != null ? `${m.recommended_risk_multiplier}x` : "--";
    const pitVerified = m.status === "AVAILABLE" && m.as_of_verified === true;
    macroVerifiedBadge.textContent = pitVerified ? "● PIT Doğrulandı" : "● PIT Doğrulanmadı / Yok";
    macroVerifiedBadge.style.color = pitVerified ? "var(--accent-green)" : "var(--accent-yellow)";

    macroGateBadge.className = "gate-badge " + (
      m.bias_gate === "LONG_ONLY" ? "long" :
      m.bias_gate === "SHORT_ONLY" ? "short" :
      m.bias_gate === "NEUTRAL_RANGE" ? "neutral" : "unavailable"
    );
    macroGateBadge.textContent = m.bias_gate || "UNAVAILABLE";

    // Active Position
    const pos = snapshot.open_position;
    activePositionForChart = pos || null;
    if (pos) {
      activePosPanel.style.display = "block";
      posDirBadge.textContent = pos.direction;
      posDirBadge.className = "gate-badge " + (pos.direction === "BUY" ? "long" : "short");
      posLotsVal.textContent = `${pos.volume_lots} Lot`;
      posEntryVal.textContent = formatPrice(pos.entry_price);

      const latest = snapshot.clock.latest_price ?? pos.entry_price;
      posCurrentVal.textContent = formatPrice(latest);

      const cost = snapshot.cost_profile || {};
      const halfSpread = (Number(cost.spread_pips) || 0) * (Number(cost.pip_size) || 0) / 2;
      const estimatedExit = pos.direction === "BUY" ? latest - halfSpread : latest + halfSpread;
      const diff = pos.direction === "BUY" ? estimatedExit - pos.entry_price : pos.entry_price - estimatedExit;
      const lotSize = Number(cost.lot_size) || 100000;
      const usdConversion = ["USDJPY", "USDCAD"].includes(snapshot.symbol) && estimatedExit > 0 ? 1 / estimatedExit : 1;
      const estPnl = diff * pos.volume_lots * lotSize * usdConversion - (Number(pos.commission_usd) || 0);
      posPnlVal.textContent = `${estPnl.toFixed(2)} est.`;
      posPnlVal.style.color = estPnl >= 0 ? "var(--accent-green)" : "var(--accent-red)";
    } else {
      activePosPanel.style.display = "none";
    }

    const pendingOrders = snapshot.pending_orders || [];
    if (pendingOrders.length > 0) {
      const order = pendingOrders[0];
      pendingOrderForEditing = order;
      pendingOrderDraft = { order_id: order.order_id, requested_price: Number(order.requested_price), stop_loss: Number(order.stop_loss), take_profit: Number(order.take_profit) };
      currentDirection = order.direction; currentOrderType = "LIMIT";
      inputLimitPrice.value = formatPrice(order.requested_price); inputSl.value = formatPrice(order.stop_loss); inputTp.value = formatPrice(order.take_profit);
      toggleBuy.classList.toggle("active", order.direction === "BUY"); toggleSell.classList.toggle("active", order.direction === "SELL");
      toggleLimit.classList.add("active"); toggleMarket.classList.remove("active"); limitPriceGroup.style.display = "block";
      pendingOrderPanel.style.display = "block";
      pendingOrderInfo.textContent = `${order.direction} LIMIT @ ${formatPrice(order.requested_price)} · SL ${formatPrice(order.stop_loss)} · TP ${formatPrice(order.take_profit)} · drag lines to amend`;
      btnCancelOrder.dataset.orderId = order.order_id;
    } else {
      pendingOrderForEditing = null; pendingOrderDraft = null; pendingOrderPanel.style.display = "none"; btnCancelOrder.dataset.orderId = "";
    }
    btnPlaceOrder.disabled = pendingOrders.length > 0 || !!snapshot.open_position;
    btnPlaceOrder.title = btnPlaceOrder.disabled ? "Resolve the existing pending order or open position first" : "Place simulated order";

    updatePriceLines(pos, pendingOrders);
    positionOrderLines();

    // Metrics
    const metrics = snapshot.metrics || {};
    metricBal.textContent = `${Number(snapshot.balance ?? 10000).toLocaleString('en-US', { minimumFractionDigits: 2 })}`;
    metricPnl.textContent = `$${(metrics.net_pnl_usd || 0).toFixed(2)}`;
    metricPnl.style.color = (metrics.net_pnl_usd || 0) >= 0 ? "var(--accent-green)" : "var(--accent-red)";
    metricR.textContent = `${(metrics.total_r || 0).toFixed(1)}R`;
    metricWr.textContent = `${(metrics.win_rate_pct || 0).toFixed(1)}%`;
    metricPf.textContent = `${metrics.profit_factor || 0}`;
    metricExp.textContent = `${(metrics.expectancy_r || 0).toFixed(2)}R`;
    metricDd.textContent = `$${(metrics.max_drawdown_usd || 0).toFixed(2)}`;
    metricTrades.textContent = metrics.total_trades || 0;

    // Instrument-aware starter values; these are convenience presets, not a strategy.
    const currentPrice = snapshot.clock.latest_price;
    if (currentPrice && !inputSl.value && !inputTp.value) {
      const cost = snapshot.cost_profile || {};
      const offset = Math.max(Math.abs(currentPrice) * 0.002, (Number(cost.pip_size) || 0.0001) * 20);
      if (currentDirection === "BUY") {
        inputSl.value = formatPrice(currentPrice - offset);
        inputTp.value = formatPrice(currentPrice + offset * 2);
      } else {
        inputSl.value = formatPrice(currentPrice + offset);
        inputTp.value = formatPrice(currentPrice - offset * 2);
      }
    }
    renderJournal(snapshot);
    positionOrderLines();
  }

  // Event Listeners
  symbolSelect.addEventListener("change", (e) => {
    createSession(e.target.value);
  });

  btnNewSession.addEventListener("click", () => {
    if (confirm("Start a new replay session for " + activeSymbol + "?")) {
      createSession(activeSymbol);
    }
  });

  btnSaveSession.addEventListener("click", async () => {
    if (!sessionId) return;
    pausePlay();
    try {
      const res = await api(`/api/session/${sessionId}/save`, { method: "POST" });
      alert("Session saved successfully.");
      await refreshSavedSessions();
    } catch (err) {
      alert("Failed to save session: " + err.message);
    }
  });

  btnLoadSession.addEventListener("click", async () => {
    const savedId = savedSessionSelect && savedSessionSelect.value;
    if (!savedId) {
      alert("Select a saved session first.");
      return;
    }
    pausePlay();
    try {
      const snapshot = await api("/api/session/load", {
        method: "POST",
        body: JSON.stringify({ session_id: savedId }),
      });
      sessionId = snapshot.session_id;
      activeSymbol = snapshot.symbol;
      symbolSelect.value = activeSymbol;
      await refreshCandles();
      updateUI(snapshot);
    } catch (err) {
      alert("Could not load saved session: " + err.message);
    }
  });

  tfButtons.forEach(btn => {
    btn.addEventListener("click", () => {
      tfButtons.forEach(b => b.classList.remove("active"));
      btn.classList.add("active");
      activeTimeframe = btn.dataset.tf;
      refreshCandles();
    });
  });

  btnStep1.addEventListener("click", () => step(1));
  btnStep5.addEventListener("click", () => step(5));
  btnStepBack.addEventListener("click", async () => {
    if (!sessionId || currentClockMs == null) return;
    const intervals = { "1m": 60_000, "5m": 300_000, "15m": 900_000, "1h": 3_600_000, "4h": 14_400_000 };
    try {
      pausePlay();
      const snapshot = await api(`/api/session/${sessionId}/jump`, {
        method: "POST",
        body: JSON.stringify({ timestamp_ms: currentClockMs - intervals[activeTimeframe] }),
      });
      await refreshCandles();
      updateUI(snapshot);
    } catch (err) {
      alert("Cannot step back: " + err.message);
    }
  });

  btnPlayPause.addEventListener("click", () => {
    if (isPlaying) pausePlay();
    else startPlay();
  });

  speedSelect.addEventListener("change", (e) => {
    playbackSpeed = parseInt(e.target.value, 10);
    if (isPlaying) {
      pausePlay();
      startPlay();
    }
  });

  // Order Toggles
  toggleBuy.addEventListener("click", () => {
    currentDirection = "BUY";
    toggleBuy.classList.add("active");
    toggleSell.classList.remove("active");
  });

  toggleSell.addEventListener("click", () => {
    currentDirection = "SELL";
    toggleSell.classList.add("active");
    toggleBuy.classList.remove("active");
  });

  toggleMarket.addEventListener("click", () => {
    currentOrderType = "MARKET";
    toggleMarket.classList.add("active");
    toggleLimit.classList.remove("active");
    limitPriceGroup.style.display = "none";
    positionOrderLines();
  });

  toggleLimit.addEventListener("click", () => {
    currentOrderType = "LIMIT";
    toggleLimit.classList.add("active");
    toggleMarket.classList.remove("active");
    limitPriceGroup.style.display = "block";
    positionOrderLines();
  });

  // Place Order
  btnPlaceOrder.addEventListener("click", async () => {
    if (!sessionId) return;
    pausePlay();
    try {
      const snap = await api(`/api/session/${sessionId}/snapshot`);
      const currentPrice = snap.clock.latest_price;
      const reqPrice = currentOrderType === "MARKET" ? currentPrice : Number(inputLimitPrice.value);
      const sl = Number(inputSl.value);
      const tp = Number(inputTp.value);
      const riskPct = Number(inputRiskPct.value);
      const lots = inputLots.value.trim() ? Number(inputLots.value) : null;
      const reason = inputReason.value || "Manual Replay Entry";

      if (![reqPrice, sl, tp, riskPct].every(Number.isFinite) || reqPrice <= 0 || sl <= 0 || tp <= 0 || riskPct <= 0) {
        alert("Enter finite positive entry, SL, TP, and risk values.");
        return;
      }
      if (lots !== null && (!Number.isFinite(lots) || lots <= 0)) {
        alert("Volume must be greater than zero or left empty for automatic sizing.");
        return;
      }

      const res = await api(`/api/session/${sessionId}/order`, {
        method: "POST",
        body: JSON.stringify({
          order_type: currentOrderType,
          direction: currentDirection,
          price: reqPrice,
          stop_loss: sl,
          take_profit: tp,
          risk_percent: riskPct,
          volume_lots: lots,
          reason_tag: reason,
        }),
      });
      updateUI(res.snapshot);
    } catch (err) {
      alert("Order placement failed: " + err.message);
    }
  });

  btnCancelOrder.addEventListener("click", async () => {
    if (!sessionId || !btnCancelOrder.dataset.orderId) return;
    pausePlay();
    try {
      const orderId = btnCancelOrder.dataset.orderId;
      const res = await api(`/api/session/${sessionId}/order/${orderId}/cancel`, { method: "POST" });
      updateUI(res.snapshot);
    } catch (err) {
      alert("Cancel order failed: " + err.message);
    }
  });

  // Close Position
  btnClosePosition.addEventListener("click", async () => {
    if (!sessionId) return;
    pausePlay();
    try {
      const res = await api(`/api/session/${sessionId}/close`, { method: "POST" });
      updateUI(res.snapshot);
    } catch (err) {
      alert("Close position failed: " + err.message);
    }
  });

  function renderJournal(snapshot) {
    if (!journalTbody || !Array.isArray(snapshot.orders)) return;
    journalTbody.replaceChildren();
    const tradesByOrder = new Map((snapshot.trades || []).map(trade => [trade.order_id, trade]));
    if (snapshot.open_position) tradesByOrder.set(snapshot.open_position.order_id, snapshot.open_position);
    const orders = [...snapshot.orders].sort((a, b) => (b.placed_at_ts || 0) - (a.placed_at_ts || 0));

    for (const order of orders) {
      const trade = tradesByOrder.get(order.order_id);
      const macro = (trade && trade.macro_snapshot) || order.macro_snapshot || {};
      const row = document.createElement("tr");
      row.id = `tr-order-${order.order_id}`;
      const values = [
        (order.order_id || "").replace("ord_", ""),
        (order.placed_at_iso || "").replace("T", " ").replace("+00:00", ""),
        order.direction || "--",
        order.volume_lots != null ? `${order.volume_lots}L` : "--",
        Number.isFinite(Number(order.requested_price)) ? formatPrice(order.requested_price) : "--",
        trade && trade.status === "CLOSED" && trade.exit_price != null ? formatPrice(trade.exit_price) : "--",
        trade ? (trade.status === "CLOSED" ? (trade.exit_reason || "CLOSED") : "OPEN") : (order.status || "--"),
        trade && trade.status === "CLOSED" ? `$${Number(trade.net_pnl_usd || 0).toFixed(2)}` : "--",
        trade && trade.status === "CLOSED" ? `${Number(trade.realized_r || 0).toFixed(2)}R` : "--"
      ];
      for (let i = 0; i < values.length; i++) {
        const cell = document.createElement("td");
        cell.textContent = String(values[i]);
        if (i === 2) {
          cell.style.color = order.direction === "BUY" ? "var(--accent-green)" : "var(--accent-red)";
          cell.style.fontWeight = "700";
        }
        if (i === 7 && trade && trade.status === "CLOSED") {
          cell.style.color = Number(trade.net_pnl_usd) >= 0 ? "var(--accent-green)" : "var(--accent-red)";
          cell.style.fontWeight = "700";
        }
        row.appendChild(cell);
      }
      const macroCell = document.createElement("td");
      const badge = document.createElement("span");
      badge.className = "gate-badge " + (
        macro.bias_gate === "LONG_ONLY" ? "long" :
        macro.bias_gate === "SHORT_ONLY" ? "short" :
        macro.bias_gate === "NEUTRAL_RANGE" ? "neutral" : "unavailable"
      );
      badge.textContent = macro.bias_gate || "UNAVAILABLE";
      macroCell.appendChild(badge);
      row.appendChild(macroCell);
      const reasonCell = document.createElement("td");
      reasonCell.textContent = order.reason_tag || "--";
      row.appendChild(reasonCell);
      journalTbody.appendChild(row);
    }
  }

  async function refreshSavedSessions() {
    if (!savedSessionSelect) return;
    try {
      const data = await api("/api/sessions/saved");
      const previous = savedSessionSelect.value;
      savedSessionSelect.replaceChildren();
      const placeholder = document.createElement("option");
      placeholder.value = "";
      placeholder.textContent = "Saved sessions…";
      savedSessionSelect.appendChild(placeholder);
      for (const item of (data.saved_sessions || [])) {
        const option = document.createElement("option");
        option.value = item.session_id || "";
        option.textContent = `${item.symbol || "?"} · ${item.created_at || "unknown date"} · ${item.total_trades || 0} trades`;
        savedSessionSelect.appendChild(option);
      }
      if (previous) savedSessionSelect.value = previous;
    } catch (err) {
      console.error("Could not list saved sessions:", err);
    }
  }

  async function refreshSymbolsDropdown() {
    if (!symbolSelect) return;
    try {
      const data = await api("/api/symbols");
      const items = data.symbols || [];
      if (!items.length) return;
      symbolSelect.replaceChildren();
      for (const item of items) {
        const opt = document.createElement("option");
        opt.value = item.symbol;
        opt.textContent = `${item.symbol} (${item.name})`;
        symbolSelect.appendChild(opt);
      }
      symbolSelect.value = items[0].symbol;
      activeSymbol = items[0].symbol;
    } catch (err) {
      console.error("Could not refresh symbols:", err);
    }
  }

  function initSessionBoxCanvas(container) {
    if (!container) return;
    sessionBoxCanvas = document.createElement("canvas");
    sessionBoxCanvas.id = "session-box-overlay";
    sessionBoxCanvas.style.cssText = "position:absolute; inset:0; pointer-events:none; z-index:4;";
    container.style.position = "relative";
    container.appendChild(sessionBoxCanvas);

    const redraw = () => drawSessionBoxes(latestScannerState);
    chart.timeScale().subscribeVisibleTimeRangeChange(redraw);
    chart.subscribeCrosshairMove(redraw);
    window.addEventListener("resize", redraw);

    // Interactive Drawing Tools (H-Line, Finite Ray, Fibonacci, SL/TP 2R Calculator)
    const toolButtons = document.querySelectorAll(".draw-tool-btn");
    const rrReadout = document.getElementById("rr-calc-readout");
    const clearBtn = document.getElementById("btn-clear-drawings");

    function setDrawTool(tool) {
      activeDrawTool = tool;
      drawDraft = null;
      toolButtons.forEach(b => b.classList.toggle("active", b.dataset.tool === tool));
      sessionBoxCanvas.style.pointerEvents = (tool === "cursor") ? "none" : "auto";
      sessionBoxCanvas.style.cursor = (tool === "cursor") ? "default" : "crosshair";
      redraw();
    }

    toolButtons.forEach(btn => {
      btn.addEventListener("click", () => setDrawTool(btn.dataset.tool || "cursor"));
    });

    if (clearBtn) {
      clearBtn.addEventListener("click", () => {
        manualDrawings = [];
        drawDraft = null;
        if (rrReadout) rrReadout.textContent = "";
        redraw();
      });
    }

    function coordToPoint(e) {
      const rect = sessionBoxCanvas.getBoundingClientRect();
      const x = e.clientX - rect.left;
      const y = e.clientY - rect.top;
      const time = chart.timeScale().coordinateToTime(x);
      const price = candleSeries.coordinateToPrice(y);
      if (time == null || price == null || !Number.isFinite(price)) return null;
      return { time: Number(time), price: Number(price), x, y };
    }

    sessionBoxCanvas.addEventListener("mousemove", (e) => {
      if (activeDrawTool === "cursor" || !drawDraft) return;
      const pt = coordToPoint(e);
      if (pt) {
        drawDraft.p2 = pt;
        redraw();
      }
    });

    sessionBoxCanvas.addEventListener("click", (e) => {
      if (activeDrawTool === "cursor") return;
      const pt = coordToPoint(e);
      if (!pt) return;

      if (activeDrawTool === "hline") {
        manualDrawings.push({ type: "hline", p1: pt });
        setDrawTool("cursor");
        return;
      }

      if (!drawDraft) {
        drawDraft = { type: activeDrawTool, p1: pt, p2: pt };
        redraw();
      } else {
        drawDraft.p2 = pt;
        manualDrawings.push(drawDraft);
        if (drawDraft.type === "rr") {
          const entry = drawDraft.p1.price;
          const sl = drawDraft.p2.price;
          const stopPts = Math.abs(entry - sl);
          const dir = entry > sl ? "BUY" : "SELL";
          const tp = dir === "BUY" ? entry + 2.0 * stopPts : entry - 2.0 * stopPts;
          const riskUsd = lastBalance * 0.004; // %0.40 locked Model-1 risk
          const warn = stopPts < 12.0 ? " [MIN 12pt!]" : "";
          if (rrReadout) {
            rrReadout.textContent = `${dir} | Giriş=${entry.toFixed(2)} | SL=${sl.toFixed(2)} (${stopPts.toFixed(1)}pt${warn}) | 2R TP=${tp.toFixed(2)} | Risk=$${riskUsd.toFixed(2)}`;
          }
          // Auto-fill order form & Model-1 card
          if (inputSl) inputSl.value = sl.toFixed(2);
          if (inputTp) inputTp.value = tp.toFixed(2);
          if (inputRiskPct) inputRiskPct.value = "0.40";
          const m1Stop = document.getElementById("m1-stop-pts");
          const m1Dir = document.getElementById("m1-dir");
          if (m1Stop) m1Stop.value = Math.max(12, stopPts).toFixed(1);
          if (m1Dir) m1Dir.value = dir;
          if (dir === "BUY" && toggleBuy) toggleBuy.click();
          if (dir === "SELL" && toggleSell) toggleSell.click();
        }
        drawDraft = null;
        setDrawTool("cursor");
      }
    });
  }

  function drawManualShapes(ctx, ts, w) {
    const allShapes = drawDraft ? [...manualDrawings, drawDraft] : manualDrawings;
    for (const sh of allShapes) {
      if (sh.type === "hline") {
        const y = candleSeries.priceToCoordinate(sh.p1.price);
        if (y == null) continue;
        ctx.strokeStyle = "#facc15";
        ctx.lineWidth = 1.5;
        ctx.setLineDash([]);
        ctx.beginPath();
        ctx.moveTo(0, y);
        ctx.lineTo(w, y);
        ctx.stroke();
        ctx.fillStyle = "#facc15";
        ctx.font = "bold 10px sans-serif";
        ctx.fillText(`H: ${sh.p1.price.toFixed(2)}`, 8, y - 4);
      } else if (sh.type === "ray") {
        const x1 = ts.timeToCoordinate(sh.p1.time);
        const y1 = candleSeries.priceToCoordinate(sh.p1.price);
        const x2 = ts.timeToCoordinate(sh.p2.time);
        const y2 = candleSeries.priceToCoordinate(sh.p2.price);
        if (x1 == null || y1 == null || x2 == null || y2 == null) continue;
        ctx.strokeStyle = "#60a5fa";
        ctx.lineWidth = 2;
        ctx.setLineDash([]);
        ctx.beginPath();
        ctx.moveTo(x1, y1);
        ctx.lineTo(x2, y2);
        ctx.stroke();
      } else if (sh.type === "fib") {
        const x1 = ts.timeToCoordinate(sh.p1.time);
        const x2 = ts.timeToCoordinate(sh.p2.time);
        if (x1 == null || x2 == null) continue;
        const leftX = Math.min(x1, x2);
        const rightX = Math.max(x1, x2, leftX + 60);
        const diff = sh.p2.price - sh.p1.price;
        const levels = [
          { r: 0.0, c: "#94a3b8" },
          { r: 0.382, c: "#38bdf8" },
          { r: 0.5, c: "#facc15" },
          { r: 0.618, c: "#22c55e" },
          { r: 0.705, c: "#a855f7" },
          { r: 0.786, c: "#fb7185" },
          { r: 1.0, c: "#94a3b8" },
        ];
        for (const lv of levels) {
          const px = sh.p2.price - diff * lv.r;
          const y = candleSeries.priceToCoordinate(px);
          if (y == null) continue;
          ctx.strokeStyle = lv.c;
          ctx.lineWidth = lv.r === 0.618 || lv.r === 0.5 ? 1.5 : 1;
          ctx.setLineDash([4, 3]);
          ctx.beginPath();
          ctx.moveTo(leftX, y);
          ctx.lineTo(rightX, y);
          ctx.stroke();
          ctx.fillStyle = lv.c;
          ctx.font = "bold 10px sans-serif";
          ctx.fillText(`${lv.r.toFixed(3)} (${px.toFixed(2)})`, rightX + 4, y + 3);
        }
        ctx.setLineDash([]);
      } else if (sh.type === "rr") {
        const x1 = ts.timeToCoordinate(sh.p1.time);
        const x2 = ts.timeToCoordinate(sh.p2.time);
        const entry = sh.p1.price;
        const sl = sh.p2.price;
        const stopPts = Math.abs(entry - sl);
        const isBuy = entry > sl;
        const tp = isBuy ? entry + 2.0 * stopPts : entry - 2.0 * stopPts;
        const yEn = candleSeries.priceToCoordinate(entry);
        const ySl = candleSeries.priceToCoordinate(sl);
        const yTp = candleSeries.priceToCoordinate(tp);
        if (x1 == null || x2 == null || yEn == null || ySl == null || yTp == null) continue;
        const boxX = Math.min(x1, x2);
        const boxW = Math.max(80, Math.abs(x2 - x1));
        // Risk box (red)
        ctx.fillStyle = "rgba(239, 83, 80, 0.20)";
        ctx.fillRect(boxX, Math.min(yEn, ySl), boxW, Math.abs(ySl - yEn));
        // Reward 2R box (green)
        ctx.fillStyle = "rgba(38, 166, 154, 0.20)";
        ctx.fillRect(boxX, Math.min(yEn, yTp), boxW, Math.abs(yTp - yEn));
        ctx.fillStyle = "#fff";
        ctx.font = "bold 10px sans-serif";
        ctx.fillText(`TP 2R: ${tp.toFixed(2)}`, boxX + 4, yTp + (isBuy ? 12 : -4));
        ctx.fillText(`SL (${stopPts.toFixed(1)}pt): ${sl.toFixed(2)}`, boxX + 4, ySl + (isBuy ? -4 : 12));
      }
    }
  }

  function drawSessionBoxes(sc) {
    if (!sessionBoxCanvas || !chart || !candleSeries) return;
    const container = sessionBoxCanvas.parentElement;
    if (!container) return;
    const w = container.clientWidth;
    const h = container.clientHeight;
    if (sessionBoxCanvas.width !== w || sessionBoxCanvas.height !== h) {
      sessionBoxCanvas.width = w;
      sessionBoxCanvas.height = h;
    }
    const ctx = sessionBoxCanvas.getContext("2d");
    ctx.clearRect(0, 0, w, h);
    const ts = chart.timeScale();
    if (sc && sc.session_boxes && sc.session_boxes.length) {
      const tfMap = { "1m": 60, "5m": 300, "15m": 900, "1h": 3600, "4h": 14400 };
      const tfSec = tfMap[activeTimeframe] || 900;

      for (const box of sc.session_boxes) {
        const t1 = Math.floor((Number(box.start_ms) / 1000) / tfSec) * tfSec;
        const t2 = Math.floor((Number(box.end_ms) / 1000) / tfSec) * tfSec;
        const x1 = ts.timeToCoordinate(t1);
        const x2Raw = ts.timeToCoordinate(t2);
        const yTop = candleSeries.priceToCoordinate(Number(box.high));
        const yBot = candleSeries.priceToCoordinate(Number(box.low));
        if (x1 == null || x2Raw == null || yTop == null || yBot == null) continue;

        const xLeft = Math.min(x1, x2Raw) - 4;
        const xRight = Math.max(x1, x2Raw) + 8;
        const rectW = Math.max(6, xRight - xLeft);
        const rectH = Math.max(2, yBot - yTop);

        ctx.fillStyle = box.fill_color || "rgba(56, 189, 248, 0.12)";
        ctx.fillRect(xLeft, yTop, rectW, rectH);
        ctx.strokeStyle = box.border_color || "#38bdf8";
        ctx.lineWidth = 1;
        ctx.strokeRect(xLeft, yTop, rectW, rectH);

        ctx.fillStyle = box.border_color || "#38bdf8";
        ctx.font = "bold 10px sans-serif";
        ctx.fillText(box.label || "", xLeft + 4, Math.max(12, yTop + 11));

        // Vertical dashed lines at NY Killzone boundaries (09:30 ET and 11:30 ET)
        if (String(box.id || "").endsWith("_NY_KZ")) {
          ctx.save();
          ctx.setLineDash([5, 4]);
          ctx.lineWidth = 1.5;
          ctx.strokeStyle = "#22c55e";
          ctx.beginPath();
          ctx.moveTo(x1, 0);
          ctx.lineTo(x1, h);
          ctx.stroke();
          ctx.fillStyle = "#22c55e";
          ctx.fillText("09:30 ET", x1 + 3, 14);

          ctx.strokeStyle = "#eab308";
          ctx.beginPath();
          ctx.moveTo(x2Raw, 0);
          ctx.lineTo(x2Raw, h);
          ctx.stroke();
          ctx.fillStyle = "#eab308";
          ctx.fillText("11:30 ET", x2Raw + 3, 14);
          ctx.restore();
        }
      }
    }
    // Draw active Model-1 FVG zone on chart if detected
    if (sc && sc.model1_pipeline && sc.model1_pipeline.fvg) {
      const fvg = sc.model1_pipeline.fvg;
      const fx = ts.timeToCoordinate(Math.floor((Number(fvg.start_ms) / 1000) / (({ "1m": 60, "5m": 300, "15m": 900, "1h": 3600, "4h": 14400 })[activeTimeframe] || 900)) * (({ "1m": 60, "5m": 300, "15m": 900, "1h": 3600, "4h": 14400 })[activeTimeframe] || 900));
      const fy1 = candleSeries.priceToCoordinate(Number(fvg.top));
      const fy2 = candleSeries.priceToCoordinate(Number(fvg.bottom));
      if (fx != null && fy1 != null && fy2 != null) {
        const fw = Math.max(60, w - fx - 60);
        ctx.fillStyle = fvg.direction === "BUY" ? "rgba(34, 197, 94, 0.22)" : "rgba(239, 83, 80, 0.22)";
        ctx.fillRect(fx, Math.min(fy1, fy2), fw, Math.max(2, Math.abs(fy2 - fy1)));
        ctx.fillStyle = "#fff";
        ctx.font = "bold 10px sans-serif";
        ctx.fillText(`FVG (${fvg.direction})`, fx + 4, Math.min(fy1, fy2) + 11);
      }
    }
    // Draw short finite dashed liquidity lines (PDH, PDL, PD Open, Asya/Londra H/L, EQH/EQL)
    if (sc) {
      const tfMap = { "1m": 60, "5m": 300, "15m": 900, "1h": 3600, "4h": 14400 };
      const tfSec = tfMap[activeTimeframe] || 900;
      const anchorXRaw = latestCandleMaxSec != null ? ts.timeToCoordinate(latestCandleMaxSec) : null;
      const rightEdge = anchorXRaw != null ? Math.min(w - 70, anchorXRaw + 24) : (w - 80);
      const shortLen = 95;

      const drawFiniteLine = (price, label, color, startTsMs = null) => {
        if (price == null || !Number.isFinite(Number(price))) return;
        const y = candleSeries.priceToCoordinate(Number(price));
        if (y == null) return;
        let xStart = rightEdge - shortLen;
        if (startTsMs != null) {
          const sx = ts.timeToCoordinate(Math.floor((Number(startTsMs) / 1000) / tfSec) * tfSec);
          if (sx != null) xStart = Math.max(8, Math.min(sx, rightEdge - 35));
        }
        const xEnd = Math.max(xStart + 35, rightEdge);
        ctx.save();
        ctx.strokeStyle = color;
        ctx.lineWidth = 1.25;
        ctx.setLineDash([4, 4]);
        ctx.beginPath();
        ctx.moveTo(xStart, y);
        ctx.lineTo(xEnd, y);
        ctx.stroke();
        ctx.fillStyle = color;
        ctx.font = "bold 10px sans-serif";
        ctx.fillText(`${label} ${Number(price).toFixed(1)}`, xEnd + 4, y + 3);
        ctx.restore();
      };

      const lv = sc.locked_levels || {};
      drawFiniteLine(lv.PDH, "PDH", "#f59e0b");
      drawFiniteLine(lv.PDL, "PDL", "#f59e0b");
      drawFiniteLine(lv.PD_OPEN, "PD Open", "#a855f7");
      drawFiniteLine(lv.ASIA_HIGH, "Asya H", "#38bdf8");
      drawFiniteLine(lv.ASIA_LOW, "Asya L", "#38bdf8");
      drawFiniteLine(lv.LONDON_HIGH, "Lon H", "#c084fc");
      drawFiniteLine(lv.LONDON_LOW, "Lon L", "#c084fc");

      for (const eq of (sc.equal_highs || []).slice(-2)) {
        drawFiniteLine(eq.price, "EQH", "#fb7185", eq.ts_ms);
      }
      for (const eq of (sc.equal_lows || []).slice(-2)) {
        drawFiniteLine(eq.price, "EQL", "#34d399", eq.ts_ms);
      }
    }
    drawManualShapes(ctx, ts, w);
  }

  function renderModel1ChartOverlays(sc) {
    if (!candleSeries) return;
    // Clear any legacy full-width price lines so chart stays clean
    for (const pl of model1PriceLines) {
      try { candleSeries.removePriceLine(pl); } catch (_) {}
    }
    model1PriceLines = [];

    if (!sc) {
      if (model1MarkersPlugin) model1MarkersPlugin.setMarkers([]);
      drawSessionBoxes(null);
      return;
    }

    // 2) Draw Sweep, EQH/EQL, & Session markers snapped to active timeframe bucket
    if (model1MarkersPlugin) {
      const tfMap = { "1m": 60, "5m": 300, "15m": 900, "1h": 3600, "4h": 14400 };
      const tfSec = tfMap[activeTimeframe] || 900;
      const markers = [];

      for (const ev of (sc.session_events || [])) {
        const t = Math.floor((Number(ev.timestamp_ms) / 1000) / tfSec) * tfSec;
        if (latestCandleMaxSec != null && t > latestCandleMaxSec) continue;
        markers.push({
          time: t,
          position: "aboveBar",
          color: ev.color || "#38bdf8",
          shape: "circle",
          text: ev.label,
        });
      }

      for (const eq of (sc.equal_highs || [])) {
        const t = Math.floor((Number(eq.ts_ms) / 1000) / tfSec) * tfSec;
        if (latestCandleMaxSec != null && t > latestCandleMaxSec) continue;
        markers.push({ time: t, position: "aboveBar", color: "#fb7185", shape: "square", text: "EQH" });
      }
      for (const eq of (sc.equal_lows || [])) {
        const t = Math.floor((Number(eq.ts_ms) / 1000) / tfSec) * tfSec;
        if (latestCandleMaxSec != null && t > latestCandleMaxSec) continue;
        markers.push({ time: t, position: "belowBar", color: "#34d399", shape: "square", text: "EQL" });
      }

      for (const al of (sc.all_alerts || sc.recent_alerts || [])) {
        const t = Math.floor((Number(al.timestamp_ms) / 1000) / tfSec) * tfSec;
        if (latestCandleMaxSec != null && t > latestCandleMaxSec) continue;
        const isBear = al.sweep_direction === "BEARISH_SWEEP";
        markers.push({
          time: t,
          position: isBear ? "aboveBar" : "belowBar",
          color: isBear ? "#ef5350" : "#26a69a",
          shape: isBear ? "arrowDown" : "arrowUp",
          text: `SWEEP ${al.level_name}`,
        });
      }

      markers.sort((a, b) => a.time - b.time);
      model1MarkersPlugin.setMarkers(markers);
    }

    drawSessionBoxes(sc);
  }

  function renderModel1Scanner(snapshot) {
    const sc = snapshot && snapshot.model1_scanner;
    latestScannerState = sc || null;
    renderModel1ChartOverlays(latestScannerState);
    const nyTimeEl = document.getElementById("m1-ny-time");
    const pdhlEl = document.getElementById("m1-pdhl");
    const alhlEl = document.getElementById("m1-alhl");
    const guardsEl = document.getElementById("m1-guards");
    const badgeEl = document.getElementById("m1-window-badge");
    const alertsEl = document.getElementById("m1-alerts-box");
    if (!nyTimeEl) return;
    if (!sc) {
      nyTimeEl.textContent = "Tarayıcı pasif (NAS100 dışı)";
      if (badgeEl) badgeEl.textContent = "KAPALI";
      return;
    }
    nyTimeEl.textContent = sc.ny_time_et || "--";
    const lv = sc.locked_levels || {};
    pdhlEl.textContent = `${lv.PDH != null ? lv.PDH.toFixed(2) : "--"} / ${lv.PDL != null ? lv.PDL.toFixed(2) : "--"}`;
    alhlEl.textContent = `${lv.ASIA_LONDON_HIGH != null ? lv.ASIA_LONDON_HIGH.toFixed(2) : "--"} / ${lv.ASIA_LONDON_LOW != null ? lv.ASIA_LONDON_LOW.toFixed(2) : "--"}`;
    guardsEl.textContent = `${sc.trades_today}/1 • ${Number(sc.weekly_net_r || 0).toFixed(2)}R${sc.weekly_locked ? " [HAFTALIK KİLİT]" : ""}`;
    if (badgeEl) {
      badgeEl.textContent = sc.event_freeze ? "HABER KİLİDİ" : (sc.in_entry_window ? "09:30-11:30 AÇIK" : "BEKLE");
      badgeEl.className = "gate-badge " + (sc.event_freeze ? "short" : (sc.in_entry_window ? "long" : "unavailable"));
    }
    if (alertsEl) {
      const list = sc.recent_alerts || [];
      alertsEl.textContent = list.length ? list.slice(-3).reverse().map(a => a.message).join(" | ") : "Henüz sweep uyarısı yok (09:30–11:30 ET)";
    }
    // Render sequential 5-step Model-1 pipeline & live score
    const pipe = sc.model1_pipeline || {};
    const scoreEl = document.getElementById("m1-live-score");
    const stepsEl = document.getElementById("m1-pipeline-steps");
    if (scoreEl) {
      const scVal = Number(pipe.score || 0);
      const dirTxt = pipe.direction ? ` (${pipe.direction} • ${pipe.poi_name || ""})` : "";
      scoreEl.textContent = `${scVal} / 5${dirTxt}`;
      scoreEl.style.color = scVal >= 4 ? "#22c55e" : (scVal >= 2 ? "#f5c542" : "#94a3b8");
      const m1ScoreInp = document.getElementById("m1-score");
      if (m1ScoreInp && scVal > 0) m1ScoreInp.value = String(scVal);
    }
    if (stepsEl) {
      stepsEl.replaceChildren();
      for (const st of (pipe.steps || [])) {
        const d = document.createElement("div");
        d.textContent = `${st.done ? "✅" : "⬜"} ${st.label}`;
        d.style.color = st.done ? "#22c55e" : "#64748b";
        d.style.fontWeight = st.done ? "700" : "400";
        stepsEl.appendChild(d);
      }
    }
  }

  async function logModel1Decision(decision) {
    if (!sessionId) return;
    const payload = {
      blind_id: (document.getElementById("m1-blind-id")?.value || activeSymbol || "").trim(),
      direction: document.getElementById("m1-dir")?.value || "BUY",
      htf_poi: (document.getElementById("m1-htf-poi")?.value || "").trim(),
      decision,
      pass_reason: (document.getElementById("m1-pass-reason")?.value || "").trim(),
      score_5: Number(document.getElementById("m1-score")?.value || 0),
      stop_pts: Number(document.getElementById("m1-stop-pts")?.value || 12),
      notes: (document.getElementById("m1-notes")?.value || "").trim(),
    };
    try {
      const res = await api(`/api/session/${sessionId}/model1/log`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      if (res && res.snapshot) renderModel1Scanner(res.snapshot);
      alert(`Kaydedildi (${decision}): raw_r=${res.logged.raw_r}`);
    } catch (err) {
      alert("Kayıt hatası: " + err.message);
    }
  }

  document.getElementById("btn-m1-log-girildi")?.addEventListener("click", () => logModel1Decision("GIRILDI"));
  document.getElementById("btn-m1-log-pas")?.addEventListener("click", () => logModel1Decision("PAS"));

  // Checklist Modal
  const checklistModal = document.getElementById("checklist-modal");
  document.getElementById("btn-checklist")?.addEventListener("click", () => {
    if (checklistModal) checklistModal.style.display = "flex";
  });
  document.getElementById("btn-close-checklist")?.addEventListener("click", () => {
    if (checklistModal) checklistModal.style.display = "none";
  });
  document.getElementById("btn-reset-checklist")?.addEventListener("click", () => {
    document.querySelectorAll(".chk-m1").forEach(cb => { cb.checked = false; });
  });
  checklistModal?.addEventListener("click", (e) => {
    if (e.target === checklistModal) checklistModal.style.display = "none";
  });
  document.getElementById("btn-m1-export-csv")?.addEventListener("click", async () => {
    if (!sessionId) return;
    try {
      const res = await api(`/api/session/${sessionId}/model1/export-csv`);
      alert(`CSV dışa aktarıldı (${res.count} kayıt): ${res.file_path}`);
    } catch (err) {
      alert("CSV hatası: " + err.message);
    }
  });

  // Bootstrap
  initChart();
  refreshSavedSessions();
  refreshSymbolsDropdown().then(() => createSession(activeSymbol));
})();
