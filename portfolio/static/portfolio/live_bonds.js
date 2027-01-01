(() => {
    const panel = document.querySelector("#live-bonds");
    if (!panel) return;

    const canvas = panel.querySelector("[data-live-curve]");
    const ctx = canvas.getContext("2d");
    const status = panel.querySelector("[data-live-status]");
    const tbody = panel.querySelector("[data-live-watchlist]");
    const empty = panel.querySelector("[data-watchlist-empty]");
    const tenors = panel.querySelector("[data-tenor-yields]");
    const historyDate = panel.querySelector("[data-history-date]");
    const details = panel.querySelector("[data-selected-bond]");
    const filter = panel.querySelector("[data-security-filter]");
    const search = panel.querySelector("[data-security-search]");
    const series = [...panel.querySelectorAll("[data-series]")];
    const colors = { spot_pct: "#9a530b", par_pct: "#007c95", forward_1y_pct: "#087956", historical: "#7853b3" };
    const feedLabels = {
        live: "IBKR live · Indicative Treasury curve",
        frozen: "IBKR frozen · Indicative Treasury curve",
        "delayed frozen": "IBKR delayed frozen · Indicative Treasury curve",
        cached: "Last saved quotes · No current prices",
        insufficient: "IB Gateway connected · Waiting for enough fresh Treasury quotes",
        disconnected: "IB Gateway disconnected",
        "reference unavailable": "Treasury reference data unavailable",
    };
    let snapshot = { curve: [], securities: [], historical: null };
    let disconnected = false;
    let selected = null;

    const numeric = (value, suffix = "") => Number.isFinite(value) ? value.toFixed(2) + suffix : "—";
    const time = (value) => value ? new Date(value).toLocaleString() : "—";

    function price(value, assetClass) {
        if (!Number.isFinite(value)) return "—";
        if (assetClass !== "UST") return value.toFixed(3);
        const ticks = Math.round(value * 256);
        const whole = Math.floor(ticks / 256);
        const fraction = Math.floor((ticks % 256) / 8).toString().padStart(2, "0");
        const eighths = ticks % 8;
        return whole + "-" + fraction + (eighths === 4 ? "+" : (eighths || ""));
    }

    function table() {
        const query = search.value.trim().toLowerCase();
        const focused = tbody.contains(document.activeElement) ? document.activeElement.dataset.cusip : null;
        const rows = snapshot.securities.filter((bond) =>
            (!filter.value || filter.value === bond.asset_class) &&
            (!query || (bond.cusip + " " + bond.name).toLowerCase().includes(query))
        );
        const fragment = document.createDocumentFragment();
        for (const bond of rows) {
            const tr = document.createElement("tr");
            const security = document.createElement("th");
            security.scope = "row";
            const button = document.createElement("button");
            button.type = "button";
            button.dataset.cusip = bond.cusip;
            button.setAttribute("aria-pressed", String(selected === bond.cusip));
            button.textContent = bond.name;
            const identifier = document.createElement("small");
            identifier.textContent = bond.cusip;
            security.append(button, identifier);
            tr.append(security);
            const rowStatus = disconnected && bond.quote_at ? "cached" : bond.status;
            const values = [
                bond.rating || "—", numeric(bond.coupon, "%"), bond.maturity,
                price(bond.bid, bond.asset_class) + " / " + price(bond.ask, bond.asset_class),
                numeric(bond.bid_ytm, "%") + " / " + numeric(bond.ask_ytm, "%"),
                numeric(bond.z_spread_bps, " bp"), numeric(bond.duration), numeric(bond.convexity),
                Number.isFinite(bond.dv01) ? "$" + bond.dv01.toLocaleString(undefined, { maximumFractionDigits: 0 }) : "—",
                rowStatus + (bond.indicative ? " · Indicative (crossed)" : "") + (bond.quote_at ? " · received " + time(bond.quote_at) : ""),
            ];
            for (const value of values) {
                const cell = document.createElement("td");
                cell.textContent = value;
                tr.append(cell);
            }
            fragment.append(tr);
        }
        tbody.replaceChildren(fragment);
        if (focused) {
            [...tbody.querySelectorAll("[data-cusip]")].find((button) => button.dataset.cusip === focused)
                ?.focus({ preventScroll: true });
        }
        empty.hidden = rows.length > 0;
        empty.textContent = snapshot.securities.length ? "No matching securities." : "No IBKR quotes received.";
        const bond = rows.find((row) => row.cusip === selected);
        details.hidden = !bond;
        if (bond) {
            const prices = price(bond.bid, bond.asset_class) + " / " + price(bond.ask, bond.asset_class);
            details.textContent = bond.name + " · " + bond.cusip + " · Bid / ask " + prices +
                (bond.indicative ? " · Indicative (crossed)" : "") + " · Quote received " + time(bond.quote_at);
        }
    }

    function cards() {
        const fragment = document.createDocumentFragment();
        for (const point of snapshot.curve) {
            const previous = snapshot.historical?.spot[point.months];
            const change = Number.isFinite(previous) && Number.isFinite(point.spot_pct)
                ? (point.spot_pct - previous) * 100 : null;
            const card = document.createElement("div");
            const label = document.createElement("small");
            label.textContent = point.label;
            const value = document.createElement("strong");
            value.textContent = numeric(point.spot_pct, "%");
            const delta = document.createElement("small");
            delta.textContent = Number.isFinite(change) ? (change >= 0 ? "+" : "") + change.toFixed(1) + " bp" : "";
            card.append(label, value, delta);
            fragment.append(card);
        }
        tenors.replaceChildren(fragment);
        const historyEnabled = series.some((input) => input.dataset.series === "historical" && input.checked);
        historyDate.hidden = !historyEnabled || !snapshot.historical;
        if (!historyDate.hidden) {
            historyDate.textContent = "Historical spot comparison · " + snapshot.historical.date;
        }
    }

    function draw() {
        const palette = getComputedStyle(document.documentElement);
        const active = series.filter((input) => input.checked).map((input) => input.dataset.series);
        const points = snapshot.curve.length ? snapshot.curve :
            Object.keys(snapshot.historical?.spot ?? {}).map(Number).sort((a, b) => a - b)
                .map((months) => ({ months, label: months / 12 + "Y" }));
        const getRate = (key, point) => key === "historical" ? snapshot.historical?.spot[point.months] : point[key];
        const values = active.flatMap((key) => points.map((point) => getRate(key, point))).filter(Number.isFinite);
        canvas.hidden = !ctx || !values.length;
        if (canvas.hidden) return;

        const { width, height } = canvas.getBoundingClientRect();
        if (width <= 90 || height <= 70) return;
        const scale = window.devicePixelRatio || 1;
        canvas.width = Math.round(width * scale);
        canvas.height = Math.round(height * scale);
        ctx.scale(scale, scale);
        const min = Math.min(...values);
        const max = Math.max(...values);
        const pad = Math.max(0.03, (max - min) * 0.12);
        const x = (index) => 55 + index * (width - 75) / Math.max(points.length - 1, 1);
        const y = (rate) => height - 30 - (rate - min + pad) / (max - min + 2 * pad) * (height - 50);

        ctx.font = "12px system-ui";
        ctx.fillStyle = palette.getPropertyValue("--muted");
        ctx.strokeStyle = palette.getPropertyValue("--line");
        ctx.textAlign = "right";
        for (let step = 0; step <= 4; step++) {
            const rate = min - pad + step * (max - min + 2 * pad) / 4;
            ctx.beginPath();
            ctx.moveTo(55, y(rate));
            ctx.lineTo(width - 20, y(rate));
            ctx.stroke();
            ctx.fillText(rate.toFixed(2) + "%", 50, y(rate) + 4);
        }
        ctx.textAlign = "center";
        points.forEach((point, index) => {
            if (width > 620 || index % 2 === 0) ctx.fillText(point.label, x(index), height - 9);
        });

        for (const key of active) {
            ctx.strokeStyle = colors[key];
            ctx.fillStyle = colors[key];
            ctx.lineWidth = 2;
            ctx.setLineDash(key === "historical" || key === "forward_1y_pct" ? [4, 4] : []);
            ctx.beginPath();
            let previous = false;
            points.forEach((point, index) => {
                const rate = getRate(key, point);
                if (Number.isFinite(rate)) {
                    if (previous) ctx.lineTo(x(index), y(rate));
                    else ctx.moveTo(x(index), y(rate));
                }
                previous = Number.isFinite(rate);
            });
            ctx.stroke();
            points.forEach((point, index) => {
                const rate = getRate(key, point);
                if (!Number.isFinite(rate)) return;
                ctx.beginPath();
                ctx.arc(x(index), y(rate), 2.5, 0, 2 * Math.PI);
                ctx.fill();
            });
        }
    }

    const receiptClock = new Intl.DateTimeFormat("en-US", {
        timeZone: "America/New_York", month: "short", day: "numeric", hour: "numeric",
        minute: "2-digit", second: "2-digit", timeZoneName: "short",
    });

    function marketTiles() {
        const latest = Math.max(0, ...snapshot.securities.map(row => Date.parse(row.quote_at) || 0));
        panel.querySelector("[data-bond-received]").textContent = latest
            ? "Last data received · " + receiptClock.format(latest) : "No bond quotes received";
        const cached = disconnected || snapshot.status === "cached";
        const yields = [2, 5, 10, 30].map(year => {
            const row = snapshot.securities.find(b => b.benchmark && b.term === year + "-Year");
            return {value: row?.mid_ytm, change: row?.change_bp, status: row?.indicative ? row.status + " · Indicative" : row?.status};
        });
        const [two, , ten] = yields;
        const difference = (a, b) => Number.isFinite(a) && Number.isFinite(b) ? a - b : NaN;
        const spread = {value: difference(ten.value, two.value) * 100,
            change: difference(ten.change, two.change),
            status: ten.status === two.status ? ten.status :
                [ten, two].some(q => q.status?.includes("Indicative")) ? "mixed · Indicative" : "mixed"};
        const quotes = [...yields, spread, snapshot.sofr, snapshot.move];
        const signed = (value, suffix) => Number.isFinite(value)
            ? (value > 0 ? "+" : "") + value.toFixed(suffix ? 1 : 2) + suffix : "—";
        panel.querySelectorAll("[data-bond-tile]").forEach((tile, i) => {
            const {value, change, status} = quotes[i] ?? {};
            const move = i === 6;
            const level = tile.querySelector("[data-level]");
            level.textContent = i === 4 ? signed(value, " bp") : move ? numeric(value)
                : Number.isFinite(value) ? value.toFixed(3) + "%" : "—";
            const delta = tile.querySelector("[data-change]");
            delta.textContent = signed(change, move ? "" : " bp");
            delta.classList.toggle("gain", change > 0);
            delta.classList.toggle("loss", change < 0);
            tile.querySelector("[data-source]").textContent = !Number.isFinite(value)
                ? "Unavailable" : cached && i !== 5 ? "Cached" : status;
        });
    }

    async function refresh() {
        try {
            const response = await fetch(panel.dataset.url, {
                cache: "no-store",
                headers: { Accept: "application/json" },
                signal: AbortSignal.timeout(5000),
            });
            if (!response.ok) throw new Error("Feed unavailable");
            snapshot = await response.json();
            disconnected = snapshot.status === "disconnected";
        } catch {
            disconnected = true;
        }

        let label = feedLabels[disconnected ? "disconnected" : snapshot.status];
        const priced = snapshot.securities.some((bond) => Number.isFinite(bond.bid) || Number.isFinite(bond.ask));
        if (!disconnected && snapshot.status === "insufficient" && priced) {
            label = "Latest available quotes · Insufficient matching Treasury quotes for a curve";
        }
        if (!disconnected && snapshot.status === "insufficient" && snapshot.securities.length && !priced) {
            const delayed = snapshot.securities.every((bond) => bond.status === "delayed");
            label = delayed ? "IBKR reports delayed mode · No bid or ask received" :
                "IB Gateway connected · No bid or ask received";
        }
        if (snapshot.curve.length && snapshot.curve_crosses?.length) {
            label += " · Indicative midpoint from crossed quotes: " + snapshot.curve_crosses.join(", ");
        }
        const message = label + (snapshot.observed_at ? " · Snapshot " + time(snapshot.observed_at) : "");
        if (status.textContent !== message) status.textContent = message;
        marketTiles();
        table();
        cards();
        draw();
        window.setTimeout(refresh, 2000);
    }

    search.addEventListener("input", table);
    filter.addEventListener("change", table);
    tbody.addEventListener("click", (event) => {
        const target = event.target.closest("[data-cusip]");
        if (!target) return;
        selected = target.dataset.cusip;
        table();
    });
    series.forEach((input) => input.addEventListener("change", () => {
        cards();
        draw();
    }));
    document.addEventListener("themechange", draw);
    new ResizeObserver(draw).observe(canvas);
    refresh();
})();
