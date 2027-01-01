const panel = document.querySelector("#research-chart");

if (panel) {
    const toggles = [...document.querySelectorAll("[data-chart-symbol]")];
    const title = document.querySelector("#research-chart-title");
    let activeToggle = null;
    const buttons = [...panel.querySelectorAll("[data-research-range]")];
    const summary = document.querySelector("#research-chart-summary");
    const status = document.querySelector("#research-chart-status");
    const priceText = document.querySelector("#research-chart-price");
    const changeText = document.querySelector("#research-chart-change");
    const datesText = document.querySelector("#research-chart-dates");
    const dateFormat = new Intl.DateTimeFormat("en-US", {
        year: "numeric", month: "short", day: "numeric", timeZone: "UTC",
    });
    const chart = document.querySelector("#research-price-chart");
    const context = chart.getContext("2d");
    const source = panel.querySelector("#chart-source");
    const tools = panel.querySelector("#intraday-tools");
    const barInfo = panel.querySelector("#bar-info");
    const colors = {sma50: "#a65a00", sma200: "#7745a3", vwap: "#007687"};
    const enabled = new Set();
    const candleButton = tools.querySelector("#candles");
    const marketClock = new Intl.DateTimeFormat("en-US", {
        timeZone: "America/New_York", hourCycle: "h23", hour: "2-digit", minute: "2-digit",
        second: "2-digit", timeZoneName: "short",
    });
    let request;
    let data;

    function formatPrice(value, signed = false) {
        return new Intl.NumberFormat("en-US", {
            ...(data.currency ? {style: "currency", currency: data.currency} : {}),
            minimumFractionDigits: 2,
            maximumFractionDigits: 2,
            signDisplay: signed ? "exceptZero" : "auto",
        }).format(value);
    }

    function describeBar(index) {
        const bar = data.bars[index];
        const values = data.indicators[index];
        const parts = [marketClock.format(bar.time), "5 min",
            ...["open", "high", "low", "close"].map(key => key[0].toUpperCase() + " " + formatPrice(bar[key])),
            "Vol " + (bar.volume?.toLocaleString() ?? "—")];
        for (const key of Object.keys(colors)) {
            if (enabled.has(key)) parts.push(key.toUpperCase() + " " +
                (values[key] == null ? "—" : formatPrice(values[key])));
        }
        barInfo.textContent = parts.join("  ·  ");
    }

    function drawCandles(x, y, bottom, height, spacing) {
        const bars = data.bars;
        const body = Math.max(1, Math.min(14, spacing * 0.7));
        const peak = Math.max(...bars.map(bar => bar.volume ?? 0));
        bars.forEach((bar, index) => {
            const center = x(index);
            context.fillStyle = context.strokeStyle = bar.close >= bar.open ? "#087956" : "#b34436";
            context.beginPath();
            context.moveTo(center, y(bar.high));
            context.lineTo(center, y(bar.low));
            context.stroke();
            context.fillRect(center - body / 2, y(Math.max(bar.close, bar.open)), body,
                Math.max(1, Math.abs(y(bar.open) - y(bar.close))));
            if (enabled.has("volume") && peak && bar.volume) {
                context.globalAlpha = 0.48;
                context.fillRect(center - body / 2, height - 28, body,
                    -(height - bottom - 38) * bar.volume / peak);
                context.globalAlpha = 1;
            }
        });
        for (const [key, color] of Object.entries(colors)) {
            if (!enabled.has(key)) continue;
            context.beginPath();
            context.strokeStyle = color;
            context.lineWidth = 1.7;
            data.indicators.forEach((point, i) => {
                if (point[key] != null) context.lineTo(x(i), y(point[key]));
            });
            context.stroke();
        }
        describeBar(bars.length - 1);
        chart.onpointermove = event => {
            const index = Math.round((event.offsetX - x(0)) / spacing);
            describeBar(Math.max(0, Math.min(index, bars.length - 1)));
        };
        chart.onpointerleave = () => describeBar(bars.length - 1);
    }

    function draw() {
        const palette = getComputedStyle(document.documentElement);
        const width = chart.clientWidth;
        const height = chart.clientHeight;
        if (!data || !context || width < 120 || height < 60) return;

        const ratio = window.devicePixelRatio || 1;
        chart.width = width * ratio;
        chart.height = height * ratio;
        context.scale(ratio, ratio);
        context.font = "12px system-ui";
        context.textBaseline = "middle";

        const prices = data.points.map((point) => point.price);
        const candles = candleButton.getAttribute("aria-pressed") === "true" && data.bars?.length;
        barInfo.hidden = !candles;
        chart.onpointermove = chart.onpointerleave = null;
        if (candles) {
            data.bars.forEach((bar, index) => {
                prices.push(bar.low, bar.high);
                for (const key of enabled) {
                    const value = data.indicators[index][key];
                    if (Number.isFinite(value)) prices.push(value);
                }
            });
        }
        const low = Math.min(...prices);
        const high = Math.max(...prices);
        const padding = Math.max((high - low) * 0.08, high * 0.002, 0.01);
        const min = low - padding;
        const max = high + padding;
        const left = Math.max(context.measureText(formatPrice(min)).width,
                              context.measureText(formatPrice(max)).width) + 10;
        const right = width - 10;
        const top = 12;
        const bottom = height - 28 - (candles && enabled.has("volume") ? height * 0.22 : 0);
        const first = data.points[0].time;
        const span = data.points[data.points.length - 1].time - first;
        const x = (time) => span ? left + (time - first) / span * (right - left) : (left + right) / 2;
        const y = (value) => bottom - (value - min) / (max - min) * (bottom - top);

        context.strokeStyle = palette.getPropertyValue("--line");
        context.fillStyle = palette.getPropertyValue("--muted");
        for (let i = 0; i <= 4; i += 1) {
            const value = min + (max - min) * i / 4;
            context.beginPath();
            context.moveTo(left, y(value));
            context.lineTo(right, y(value));
            context.stroke();
            context.fillText(formatPrice(value), 0, y(value));
        }
        context.fillText(data.first_label, left, height - 12);
        if (data.first_label !== data.last_label) {
            context.textAlign = "right";
            context.fillText(data.last_label, right, height - 12);
        }

        if (candles) {
            const spacing = (right - left) / candles;
            drawCandles(i => left + (i + 0.5) * spacing, y, bottom, height, spacing);
            return;
        }

        context.beginPath();
        context.strokeStyle = palette.getPropertyValue("--green");
        context.fillStyle = palette.getPropertyValue("--green");
        context.lineWidth = 2;
        for (const [index, point] of data.points.entries()) {
            if (index === 0) context.moveTo(x(point.time), y(point.price));
            else context.lineTo(x(point.time), y(point.price));
        }
        context.stroke();
        if (data.points.length === 1) {
            context.beginPath();
            context.arc(x(first), y(prices[0]), 3, 0, Math.PI * 2);
            context.fill();
        }
    }

    function render(result) {
        data = result;
        const range = data.range;
        tools.hidden = !data.bars?.length;
        if (!tools.hidden) data.indicators = equitySeries.indicators(data.bars, data.warmup);
        chart.onpointermove = chart.onpointerleave = null;
        const percent = new Intl.NumberFormat("en-US", {
            style: "percent", maximumFractionDigits: 2, signDisplay: "exceptZero",
        });
        priceText.textContent = formatPrice(data.latest);
        changeText.textContent = data.change == null
            ? "Change unavailable"
            : `${formatPrice(data.change, true)} (${percent.format(data.change_percent)})`;
        changeText.classList.toggle("gain", data.change > 0);
        changeText.classList.toggle("loss", data.change < 0);
        const lastDate = dateFormat.format(new Date(data.last_date));
        datesText.textContent = !data.baseline_date
            ? lastDate
            : range === "1D"
                ? `${lastDate} · 1D change vs. previous close`
                : `${dateFormat.format(new Date(data.baseline_date))} – ${lastDate}`;
        status.textContent = "";
        status.hidden = true;
        summary.hidden = false;
        chart.hidden = false;
        draw();
    }

    function load(range) {
        request?.abort();
        const current = new AbortController();
        request = current;
        const {signal} = current;
        const symbol = activeToggle.dataset.chartSymbol;
        const intraday = range === "1D";
        const canStream = intraday && activeToggle.dataset.saved === "true";
        let history, stream, lastGood;
        let ticks = [], session, since = 0;
        let historyFailed = false, connecting = canStream;
        let pollTimer, historyTimer, expiry;
        let renderedHistory;
        signal.addEventListener("abort", () => {
            clearTimeout(pollTimer);
            clearTimeout(historyTimer);
            clearTimeout(expiry);
        });
        data = null;
        chart.onpointermove = chart.onpointerleave = null;
        chart.hidden = summary.hidden = tools.hidden = true;
        status.hidden = false;
        status.textContent = "Loading price history…";
        for (const button of buttons) {
            button.setAttribute("aria-pressed", String(button.dataset.researchRange === range));
        }

        function refresh() {
            if (signal.aborted) return;
            const result = stream ? equitySeries.merge(history, stream) : history;
            const live = Boolean(stream && result !== history);
            const cached = !live && (historyFailed || history?.cached);
            source.hidden = !intraday || (!result && !lastGood && !connecting);
            source.dataset.mode = live ? "live" : connecting ? "connecting" : cached ? "cached" : "historical";
            source.textContent = live ? "● Live · IBKR · " + marketClock.format(stream.as_of)
                : connecting ? "Connecting to IBKR…" : cached ? "Cached · Last available"
                : history?.finalized ? "Daily close · Yahoo Finance" : "Historical · Yahoo Finance";
            if (result) {
                lastGood = result;
                if (live || result !== renderedHistory) render(result);
                renderedHistory = live ? null : result;
            } else if (lastGood) {
                render(lastGood);
            } else if (historyFailed) {
                status.textContent = "Price history unavailable. Select a range to retry.";
            }
        }

        async function read(path, params, timeout) {
            const url = new URL(path, window.location.origin);
            url.search = new URLSearchParams({symbol, ...params});
            const response = await fetch(url, {
                cache: "no-store", signal: AbortSignal.any([signal, AbortSignal.timeout(timeout)]),
            });
            if (!response.ok) throw new Error("Chart request failed");
            return response.json();
        }

        async function loadHistory() {
            try {
                history = await read(panel.dataset.url, {range}, 20000);
                historyFailed = false;
                if (history.finalized && session && history.last_date >= session) {
                    stream = null;
                    ticks = [];
                    since = 0;
                }
            } catch {
                historyFailed = true;
            }
            if (signal.aborted) return;
            refresh();
            if (intraday) historyTimer = setTimeout(loadHistory, historyFailed ? 30000 : 120000);
        }

        async function poll() {
            try {
                const started = performance.now();
                const result = await read(panel.dataset.liveUrl, {since}, 4500);
                if (signal.aborted) return;
                const remaining = result.remaining_ms - (performance.now() - started);
                stream = result.status === "live" && result.symbol === symbol && remaining > 0 ? result : null;
                clearTimeout(expiry);
                if (stream) {
                    if (session !== result.session) ticks = [];
                    session = result.session;
                    ticks.push(...result.points);
                    since = result.as_of;
                    stream.points = ticks;
                    expiry = setTimeout(() => {
                        stream = null;
                        refresh();
                    }, remaining);
                }
            } catch {
                stream = null;
            }
            if (signal.aborted) return;
            connecting = false;
            refresh();
            pollTimer = setTimeout(poll, 4000);
        }

        refresh();
        loadHistory();
        if (canStream) poll();
    }

    candleButton.onclick = () => {
        const show = candleButton.getAttribute("aria-pressed") !== "true";
        candleButton.setAttribute("aria-pressed", show);
        if (!show) {
            enabled.clear();
            for (const button of tools.querySelectorAll("[data-indicator]")) button.setAttribute("aria-pressed", false);
        }
        draw();
    };

    for (const button of tools.querySelectorAll("[data-indicator]")) {
        const key = button.dataset.indicator;
        if (colors[key]) button.style.setProperty("--indicator", colors[key]);
        button.addEventListener("click", () => {
            candleButton.setAttribute("aria-pressed", true);
            if (enabled.has(key)) enabled.delete(key);
            else enabled.add(key);
            button.setAttribute("aria-pressed", String(enabled.has(key)));
            draw();
        });
    }

    for (const toggle of toggles) {
        toggle.addEventListener("click", () => {
            const closing = toggle === activeToggle && !panel.hidden;
            if (activeToggle) {
                activeToggle.setAttribute("aria-expanded", "false");
            }

            panel.hidden = closing;
            activeToggle = closing ? null : toggle;
            if (closing) {
                request?.abort();
                return;
            }

            toggle.setAttribute("aria-expanded", "true");
            title.textContent = toggle.dataset.chartSymbol + " price history";
            chart.setAttribute("aria-label", title.textContent);
            load("1D");
            panel.scrollIntoView({ block: "start" });
        });
    }
    for (const button of buttons) {
        button.addEventListener("click", () => load(button.dataset.researchRange));
    }
    // Suspend requests in background tabs and renew demand when the page returns.
    function visibilityChanged() {
        if (panel.hidden || !activeToggle) return;
        if (document.hidden) request?.abort();
        else if (request?.signal.aborted) load(buttons.find(b => b.getAttribute("aria-pressed") === "true").dataset.researchRange);
    }
    document.addEventListener("visibilitychange", visibilityChanged);
    window.addEventListener("pagehide", () => request?.abort());
    window.addEventListener("pageshow", visibilityChanged);
    document.addEventListener("themechange", draw);
    new ResizeObserver(draw).observe(chart);
}
