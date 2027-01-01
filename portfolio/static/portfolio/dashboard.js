const chart = document.querySelector("#equity-chart");
const chartStatus = document.querySelector("#equity-chart-status");
const startInput = document.querySelector("#start-date");
const endInput = document.querySelector("#end-date");
const currencyInput = document.querySelector("#equity-currency");
const comparisonInput = document.querySelector("#compare-sp500");
let benchmarkLevels = JSON.parse(
    document.querySelector("#sp500-benchmark-data").textContent
);
const rangeButtons = [...document.querySelectorAll("[data-range]")];
let equityPoints = JSON.parse(
    document.querySelector("#equity-snapshot-data").textContent
);

if (equityPoints.length) {
    startInput.value = equityPoints[0].date;
    endInput.value = equityPoints[equityPoints.length - 1].date;
}

function setPressed(buttons, selected) {
    for (const button of buttons) {
        button.setAttribute("aria-pressed", String(button === selected));
    }
}

function dateForRange(endDate, range) {
    const start = new Date(`${endDate}T12:00:00Z`);

    if (range === "1D") {
        start.setUTCDate(start.getUTCDate() - 1);
    } else if (range === "1W") {
        start.setUTCDate(start.getUTCDate() - 7);
    } else {
        const months = { "1M": 1, "1Y": 12, "3Y": 36, "5Y": 60 };
        const day = start.getUTCDate();
        start.setUTCDate(1);
        start.setUTCMonth(start.getUTCMonth() - months[range]);

        const lastDay = new Date(Date.UTC(
            start.getUTCFullYear(), start.getUTCMonth() + 1, 0
        )).getUTCDate();

        start.setUTCDate(Math.min(day, lastDay));
    }

    return start.toISOString().slice(0, 10);
}

function updateSnapshotMetrics(snapshots, currency) {
    const pnlTile = document.querySelector("#metric-period-pnl");
    const returnTile = document.querySelector("#metric-period-return");
    pnlTile.classList.remove("loss");
    returnTile.classList.remove("loss");
    pnlTile.textContent = "Unavailable";
    returnTile.textContent = "Unavailable";

    // The first displayed snapshot is the baseline.
    const intervals = snapshots.slice(1);
    if (!currency || !intervals.length) return;

    if (intervals.some((point) => point.pending_cash_flow?.[currency])) {
        pnlTile.textContent = "Pending";
        returnTile.textContent = "Pending";
        return;
    }

    const pnlValues = intervals.map((point) => point.daily_pnl[currency]);
    if (pnlValues.every((value) => value != null)) {
        const pnl = pnlValues.reduce((sum, value) => sum + Number(value), 0);
        pnlTile.classList.toggle("loss", pnl < 0);
        pnlTile.textContent = new Intl.NumberFormat("en-US", {
            style: "currency",
            currency,
            signDisplay: "exceptZero",
        }).format(pnl);
    }

    const returns = intervals.map((point) => point.daily_return[currency]);
    if (returns.every((value) => value != null)) {
        const growth = returns.reduce((factor, value) => factor * (1 + Number(value)), 1);
        returnTile.classList.toggle("loss", growth < 1);
        returnTile.textContent = new Intl.NumberFormat("en-US", {
            style: "percent",
            maximumFractionDigits: 2,
            signDisplay: "exceptZero",
        }).format(growth - 1);
    }
}

function mean(values) {
    return values.reduce((sum, value) => sum + value, 0) / values.length;
}

function calculateBeta(points) {
    if (points.length < 3) return null;

    const portfolioReturns = [];
    const benchmarkReturns = [];

    for (let index = 1; index < points.length; index += 1) {
        const previous = points[index - 1];
        const current = points[index];
        if (previous.value <= 0 || previous.benchmark <= 0) return null;

        portfolioReturns.push(current.value / previous.value - 1);
        benchmarkReturns.push(current.benchmark / previous.benchmark - 1);
    }

    const portfolioMean = mean(portfolioReturns);
    const benchmarkMean = mean(benchmarkReturns);
    let crossProducts = 0;
    let benchmarkSquares = 0;

    for (let index = 0; index < benchmarkReturns.length; index += 1) {
        const benchmarkDifference = benchmarkReturns[index] - benchmarkMean;
        crossProducts += (portfolioReturns[index] - portfolioMean) * benchmarkDifference;
        benchmarkSquares += benchmarkDifference ** 2;
    }

    return benchmarkSquares > 0 ? crossProducts / benchmarkSquares : null;
}

function updateRiskAlert(tile, value) {
    const badge = tile.nextElementSibling;
    if (!badge) return;

    const limit = Number(badge.dataset.limit);
    const kind = badge.dataset.kind;
    const label = kind === "minimum" ? "Min" : kind === "maximum" ? "Max" : "Limit";
    let level = "";
    if (Number.isFinite(value)) {
        // Preserve signed ratios, but compare drawdown and volatility as positive percentages.
        const actual = kind ? value : Math.abs(value) * 100;
        const distance = kind === "minimum" ? actual - limit : limit - actual;
        const margin = (Math.abs(limit) || 1) / 10;
        if (distance <= 1e-10) level = "Critical";
        else if (distance <= margin + 1e-10) level = "Warning";
    }
    badge.dataset.level = level;
    const detail = `${label} ${kind ? limit.toFixed(2) : limit + "%"}`;
    if (tile.id === "metric-beta") {
        badge.textContent = level ? `${level} · ${detail}` : "";
        return;
    }
    tile.classList.toggle("gain", Number.isFinite(value) && !level);
    tile.classList.toggle("loss", level === "Critical");
    tile.classList.toggle("near-limit", level === "Warning");
    badge.title = detail;
    badge.textContent = level;
}

function updateSnapshotRiskMetrics(snapshots, currency) {
    const sharpeTile = document.querySelector("#metric-sharpe");
    const drawdownTile = document.querySelector("#metric-drawdown");
    const volatilityTile = document.querySelector("#metric-volatility");
    for (const tile of [sharpeTile, drawdownTile, volatilityTile]) {
        updateRiskAlert(tile);
        tile.textContent = "Unavailable";
    }

    if (!currency || snapshots.length < 2) return;

    // The first displayed snapshot is the baseline for the selected period.
    const intervals = snapshots.slice(1);
    if (intervals.some((point) => point.pending_cash_flow?.[currency])) {
        for (const tile of [sharpeTile, drawdownTile, volatilityTile]) {
            tile.textContent = "Pending";
        }
        return;
    }

    const dailyReturns = intervals.map((point) => point.daily_return[currency]);
    if (dailyReturns.some((value) => value == null)) return;

    const returns = dailyReturns.map(Number);
    if (returns.some((value) => !Number.isFinite(value))) return;

    const percent = new Intl.NumberFormat("en-US", {
        style: "percent",
        minimumFractionDigits: 2,
        maximumFractionDigits: 2,
    });

    // A cumulative index tracks drawdown while portfolio equity stays nonnegative.
    if (returns.every((value) => value >= -1)) {
        let value = 1;
        let peak = 1;
        let maxDrawdown = 0;

        for (const dailyReturn of returns) {
            value *= 1 + dailyReturn;
            peak = Math.max(peak, value);
            maxDrawdown = Math.min(maxDrawdown, value / peak - 1);
        }

        drawdownTile.textContent = percent.format(maxDrawdown);
        updateRiskAlert(drawdownTile, maxDrawdown);
    }

    if (returns.length < 2) return;

    function sampleVolatility(values) {
        const average = mean(values);
        const squaredDeviations = values.reduce(
            (sum, value) => sum + (value - average) ** 2,
            0
        );
        return Math.sqrt(squaredDeviations / (values.length - 1));
    }

    const annualization = Math.sqrt(365);
    const volatility = sampleVolatility(returns) * annualization;
    volatilityTile.textContent = percent.format(volatility);
    updateRiskAlert(volatilityTile, volatility);

    if (currency !== "USD") return;

    const rates = intervals.map((point) => point.sofr_daily_return);
    if (rates.some((rate) => !Number.isFinite(rate))) return;

    const excessReturns = returns.map((value, index) => value - rates[index]);
    const excessVolatility = sampleVolatility(excessReturns);
    if (excessVolatility > 0) {
        const sharpe = mean(excessReturns) / excessVolatility * annualization;
        sharpeTile.textContent = sharpe.toFixed(2);
        updateRiskAlert(sharpeTile, sharpe);
    }
}

function comparisonPoints(snapshots, startDate, endDate) {
    const matches = [];
    let lastSession = "";

    snapshots.forEach((snapshot, index) => {
        const session = snapshot.market_session;
        if (!session || (startDate && session < startDate) || (endDate && session > endDate)) return;
        const level = Number(benchmarkLevels[session]);

        if (session > lastSession && Number.isFinite(level) && level > 0) {
            matches.push({ index, session, level, estimated: snapshot.estimated_market_session });
            lastSession = session;
        }
    });

    if (matches.length < 2) return [];

    const baseline = matches[0];
    const last = matches[matches.length - 1];
    const portfolioValues = new Map([[baseline.index, 100]]);
    let value = 100;

    // Compound each intervening return, including any weekend snapshots.
    for (let index = baseline.index + 1; index <= last.index; index += 1) {
        const dailyReturn = snapshots[index].daily_return.USD;
        if (dailyReturn == null) return [];

        const dailyFactor = 1 + Number(dailyReturn);
        if (!Number.isFinite(dailyFactor) || dailyFactor < 0) return [];

        value *= dailyFactor;
        portfolioValues.set(index, value);
    }

    return matches.map(({ index, session, level, estimated }) => ({
        estimated,
        snapshotIndex: index,
        date: session,
        time: Date.parse(session),
        value: portfolioValues.get(index),
        benchmark: 100 * level / baseline.level,
    }));
}

function comparisonSeries(snapshots, baseline, startDate, endDate) {
    const portfolio = [{ date: baseline.date, time: baseline.time, value: 100 }];
    let value = 100;

    for (const snapshot of snapshots.slice(baseline.snapshotIndex + 1)) {
        const dailyReturn = snapshot.daily_return.USD;
        if (dailyReturn == null) break;

        const factor = 1 + Number(dailyReturn);
        if (!Number.isFinite(factor) || factor < 0) break;

        value *= factor;
        const date = snapshot.market_session || snapshot.date;
        if (date <= portfolio[portfolio.length - 1].date || date > endDate) continue;
        portfolio.push({ date, time: Date.parse(date), value });
    }

    const baselineLevel = Number(benchmarkLevels[baseline.date]);
    const benchmark = Object.entries(benchmarkLevels)
        .filter(([date, level]) =>
            date >= startDate && date <= endDate &&
            Number.isFinite(Number(level)) && Number(level) > 0
        )
        .sort(([a], [b]) => a.localeCompare(b))
        .map(([date, level]) => ({
            date,
            time: Date.parse(date),
            value: 100 * Number(level) / baselineLevel,
        }));

    return { portfolio, benchmark };
}

function drawChart() {
    const palette = getComputedStyle(document.documentElement);
    const currency = currencyInput?.value;
    const snapshots = equityPoints.filter(({ date, equity }) =>
        (!startInput.value || date >= startInput.value) &&
        (!endInput.value || date <= endInput.value) &&
        equity[currency] != null
    );

    const flowStatus = document.querySelector("#cash-flow-status");
    document.querySelector("#estimated-history").hidden = !snapshots.some(point => point.estimated);
    // Keep current balances visible, but never compound across an unknown interval.
    const stop = snapshots.findIndex((point, i) => i > 0 && (
        point.pending_cash_flow?.[currency] ||
        Date.parse(point.date) - Date.parse(snapshots[i - 1].date) !== 86_400_000
    ));
    const performance = stop < 0 ? snapshots : snapshots.slice(0, stop);
    const notices = [];
    if (snapshots.some(point => point.partial_coverage)) {
        notices.push("Coverage varies. Each account enters at its first recorded balance, excluded from gains.");
    }
    if (stop > 0) {
        const reason = snapshots[stop].pending_cash_flow?.[currency]
            ? "Cash-flow reconciliation pending" : "Missing daily valuation";
        notices.push(performance.length > 1
            ? `Performance through ${performance.at(-1).date}. ${reason}.`
            : `Performance unavailable. ${reason}.`);
    }
    flowStatus.textContent = notices.join(" ");
    flowStatus.hidden = !notices.length;

    updateSnapshotMetrics(performance, currency);
    updateSnapshotRiskMetrics(performance, currency);

    const startDate = startInput.value || snapshots[0]?.date;
    const performanceEnd = performance.at(-1)?.date;
    const matchedPoints = currency === "USD"
        ? comparisonPoints(performance, startDate, performanceEnd)
        : [];
    const beta = calculateBeta(matchedPoints);
    const estimated = matchedPoints.some((point) => point.estimated);
    document.querySelector("#metric-beta-label").textContent =
        Number.isFinite(beta) && estimated ? "Portfolio beta (estimated)" : "Portfolio beta";
    const betaTile = document.querySelector("#metric-beta");
    betaTile.textContent = Number.isFinite(beta) ? beta.toFixed(2) : "Unavailable";
    updateRiskAlert(betaTile, beta);

    const comparisonRequested = comparisonInput.checked;
    const compare = comparisonRequested && matchedPoints.length >= 2;
    const series = compare
        ? comparisonSeries(performance, matchedPoints[0], startDate, performanceEnd)
        : null;
    const points = series?.portfolio ?? snapshots.map(({ date, equity }) => ({
        date,
        time: Date.parse(date),
        value: Number(equity[currency]),
    }));
    const benchmarkPoints = series?.benchmark ?? [];

    if (compare) {
        chartStatus.textContent = "";
    } else if (comparisonRequested && points.length) {
        chartStatus.textContent = "S&P 500 comparison unavailable. Showing account value.";
    } else {
        chartStatus.textContent = points.length
            ? ""
            : "No complete equity snapshots in this date range.";
    }
    chart.setAttribute(
        "aria-label",
        compare ? "Portfolio and S&P 500 total return comparison" : "Account value from saved snapshots"
    );

    const width = chart.clientWidth;
    const height = chart.clientHeight;
    if (width < 100 || height === 0) return;

    const scale = window.devicePixelRatio || 1;
    chart.width = width * scale;
    chart.height = height * scale;
    const context = chart.getContext("2d");
    context.scale(scale, scale);
    if (!points.length) return;

    const first = points[0];
    const last = points[points.length - 1];
    const values = [...points, ...benchmarkPoints].map(({ value }) => value);
    const low = Math.min(...values);
    const high = Math.max(...values);
    const padding = Math.max((high - low) * 0.1, Math.abs(high) * 0.005, 1);
    const min = low - padding;
    const max = high + padding;
    const tickFormat = new Intl.NumberFormat("en-US", compare
        ? { maximumFractionDigits: 1 }
        : { style: "currency", currency, maximumFractionDigits: 0 });

    context.font = "12px system-ui";
    context.textBaseline = "middle";
    const left = Math.max(
        context.measureText(tickFormat.format(min)).width,
        context.measureText(tickFormat.format(max)).width
    ) + 12;
    const right = width - 12;
    const top = 12;
    const bottom = height - 28;
    const axisStartDate = startInput.value || first.date;
    const axisEndDate = endInput.value || last.date;
    const axisStart = Date.parse(axisStartDate);
    const axisEnd = Date.parse(axisEndDate);

    const x = (time) => axisStart === axisEnd
        ? (left + right) / 2
        : left + ((time - axisStart) / (axisEnd - axisStart)) * (right - left);
    const y = (value) => bottom - (value - min) / (max - min) * (bottom - top);

    context.fillStyle = palette.getPropertyValue("--muted");
    context.strokeStyle = palette.getPropertyValue("--line");
    for (let index = 0; index <= 4; index += 1) {
        const tick = min + (max - min) * index / 4;
        context.beginPath();
        context.moveTo(left, y(tick));
        context.lineTo(right, y(tick));
        context.stroke();
        context.fillText(tickFormat.format(tick), 0, y(tick));
    }

    context.strokeStyle = palette.getPropertyValue("--green");
    context.lineWidth = 2;
    context.beginPath();
    points.forEach((point, index) => {
        const previous = points[index - 1];
        // Split the line where a daily snapshot is missing.
        if (!previous || (!compare && point.time - previous.time > 86_400_000)) {
            context.moveTo(x(point.time), y(point.value));
        } else {
            context.lineTo(x(point.time), y(point.value));
        }
    });
    context.stroke();

    if (benchmarkPoints.length) {
        context.beginPath();
        context.strokeStyle = palette.getPropertyValue("--comparison");
        benchmarkPoints.forEach(({ time, value }, index) => {
            const pointX = x(time);
            const pointY = y(value);
            if (index === 0) context.moveTo(pointX, pointY);
            else context.lineTo(pointX, pointY);
        });
        context.stroke();
    }

    context.fillStyle = palette.getPropertyValue("--green");
    for (const point of points) {
        context.beginPath();
        context.arc(x(point.time), y(point.value), 3, 0, Math.PI * 2);
        context.fill();
    }

    context.fillStyle = palette.getPropertyValue("--muted");
    context.fillText(axisStartDate, left, bottom + 16);
    if (axisStartDate !== axisEndDate) {
        context.textAlign = "right";
        context.fillText(axisEndDate, right, bottom + 16);
    }

    if (!compare) {
        const latestValue = new Intl.NumberFormat(
            "en-US", { style: "currency", currency }
        ).format(last.value);
        chart.setAttribute(
            "aria-label",
            `Account value from ${first.date} to ${last.date}. Latest value: ${latestValue}.`
        );
    }
}

for (const button of rangeButtons) {
    button.addEventListener("click", () => {
        if (!endInput.value) return;
        startInput.value = dateForRange(endInput.value, button.dataset.range);
        setPressed(rangeButtons, button);
        drawChart();
    });
}

let followLatest = true;
for (const input of [startInput, endInput]) {
    input.addEventListener("change", () => {
        if (input === endInput) followLatest = false;
        setPressed(rangeButtons, null);
        drawChart();
    });
}

currencyInput?.addEventListener("change", drawChart);
comparisonInput.addEventListener("change", drawChart);

function applyMetrics({points, benchmark, limits}) {
    const latest = points.at(-1);
    if (latest && followLatest && document.activeElement !== endInput) {
        endInput.value = latest.date;
        const shortcut = rangeButtons.find(button => button.getAttribute("aria-pressed") === "true");
        if (shortcut) startInput.value = dateForRange(latest.date, shortcut.dataset.range);
        else if (!equityPoints.length) startInput.value = points[0].date;
    }
    equityPoints = points;
    benchmarkLevels = benchmark;
    const currencies = Object.keys(latest?.equity ?? {});
    const selected = currencyInput.value;
    if (currencies.join() !== Array.from(currencyInput.options, option => option.value).join()) {
        currencyInput.replaceChildren(...currencies.map(code => new Option(code, code)));
        if (currencies.includes(selected)) currencyInput.value = selected;
        currencyInput.parentElement.hidden = !currencies.length;
    }
    const total = document.querySelector("#metric-total-equity");
    total.textContent = latest ? "" : "Unavailable";
    currencies.forEach((code, index) => {
        if (index) total.append(document.createElement("br"));
        const amount = Number(latest.equity[code]).toLocaleString("en-US", {
            minimumFractionDigits: 2, maximumFractionDigits: 2,
        });
        total.append(code === "USD" ? "$" + amount : amount + " " + code);
    });
    document.querySelector("#snapshot-time").textContent = latest
        ? "Last data received · " + new Date(latest.observed_at).toLocaleString("en-US", {
            timeZone: "America/New_York", month: "short", day: "numeric", hour: "numeric",
            minute: "2-digit", second: "2-digit", timeZoneName: "short",
        })
        : "No complete snapshot yet";

    for (const key of ["sharpe_minimum", "beta_maximum", "drawdown_limit", "volatility_limit"]) {
        const [name, kind] = key.split("_");
        const tile = document.querySelector("#metric-" + name);
        if (limits[key] == null) {
            tile.nextElementSibling?.remove();
            tile.classList.remove("gain", "loss", "near-limit");
            continue;
        }
        const badge = tile.nextElementSibling ?? document.createElement("dd");
        if (!badge.isConnected) {
            badge.className = "risk-alert";
            badge.setAttribute("aria-live", "polite");
            if (kind !== "limit") badge.dataset.kind = kind;
            tile.after(badge);
        }
        badge.dataset.limit = limits[key];
    }
    drawChart();
}

const refreshStatus = document.querySelector("#refresh-status");
const metricsUrl = new URL(location.href);
metricsUrl.searchParams.set("refresh", "metrics");
metricsUrl.searchParams.set("mode", refreshStatus.dataset.paper ? "paper" : "live");

async function refreshPaperPanels() {
    const response = await fetch(location.href, {cache: "no-store", signal: AbortSignal.timeout(10000)});
    if (!response.ok || response.redirected) return location.assign(location.pathname);
    const page = new DOMParser().parseFromString(await response.text(), "text/html");
    if (page.querySelector("#refresh-status")?.dataset.paper !== refreshStatus.dataset.paper) {
        return location.assign(location.pathname);
    }
    for (const selector of ["#connections", ".allocation", "#trades", "#holdings"]) {
        const panel = document.querySelector(selector);
        if (!panel || panel.contains(document.activeElement)) continue;
        const replacement = page.querySelector(selector);
        if (panel.isEqualNode(replacement)) continue;
        panel.replaceWith(replacement);
        if (selector === ".allocation") setupSectorCharts();
        if (selector === "#holdings") {
            for (const field of ["input", "[data-asset-filter]", "[data-sector-filter]"]) {
                const input = replacement.querySelector(field);
                if (input) input.value = panel.querySelector(field)?.value ?? "";
            }
            setupHoldings(replacement);
        }
    }
}

let refreshing = false;
const gatewayStatus = document.querySelector("#gateway-status");
const alerts = document.querySelector("#gateway-alerts");
let notifiedSince;
function showGateway({state, fresh, total, since}) {
    const messages = {
        live: `IBKR connected · ${fresh} of ${total} bond quotes live within 60s`,
        closed: "IBKR connected · Outside regular US equity hours · No fresh live bond quotes",
        stale: "IBKR connected · No fresh live bond quotes in the last 60 seconds",
        unknown: "IBKR status unavailable · Check the bond worker",
        reconnecting: "IBKR bond feed disconnected · Reconnecting…",
        attention: "IBKR bond feed offline for 5+ minutes. Check Gateway on the Windows VM. Sign-in may be required. Retrying…",
    };
    gatewayStatus.textContent = messages[state];
    gatewayStatus.className = state === "live" ? "gain" : state === "closed" ? "muted" : "loss";
    if (state === "attention" && since !== notifiedSince && window.Notification?.permission === "granted") {
        notifiedSince = since;
        try {
            new Notification("Check IB Gateway", {body: messages[state], tag: "ibkr-offline"});
        } catch { /* Some browsers only support notifications through a service worker. */ }
    }
}
alerts.hidden = window.Notification?.permission !== "default";
alerts.onclick = async () => {
    alerts.hidden = (await Notification.requestPermission()) !== "default";
    metricsTag = null;
    refreshMetrics();
};
let metricsTag;
async function refreshMetrics() {
    if (document.hidden || refreshing) return;
    refreshing = true;
    try {
        const response = await fetch(metricsUrl, {
            cache: "no-store", redirect: "error", signal: AbortSignal.timeout(10000),
            headers: metricsTag ? {"If-None-Match": metricsTag} : {},
        });
        if (response.status === 409 || response.status === 404) return location.assign(location.pathname);
        if (response.status !== 304) {
            if (!response.ok) throw new Error("Dashboard unavailable");
            const data = await response.json();
            if (data.user !== refreshStatus.dataset.user) return location.reload();
            if (String(data.paper_id ?? "") !== refreshStatus.dataset.paper) return location.assign(location.pathname);
            showGateway(data.gateway);
            if (data.paper_id) await refreshPaperPanels();
            applyMetrics(data);
            metricsTag = response.headers.get("ETag");
        }
        refreshStatus.textContent = " · Checks every 5s";
    } catch {
        metricsTag = null;
        gatewayStatus.textContent = "IBKR status unavailable · Dashboard refresh failed";
        gatewayStatus.className = "muted";
        refreshStatus.textContent = " · Refresh failed, retrying";
    } finally {
        refreshing = false;
    }
}
setInterval(refreshMetrics, 5000);
document.addEventListener("visibilitychange", refreshMetrics);

// Open Plaid Link and send its temporary public token to Django.
const plaidForm = document.querySelector("#plaid-link-form");

if (plaidForm) {
    const button = plaidForm.querySelector("button");
    const status = document.querySelector("#plaid-link-status");
    const csrfToken = plaidForm.elements.csrfmiddlewaretoken.value;

    async function postToDjango(url, payload = {}) {
        const response = await fetch(url, {
            method: "POST",
            credentials: "same-origin",
            headers: {
                "Content-Type": "application/json",
                "X-CSRFToken": csrfToken,
            },
            body: JSON.stringify(payload),
        });

        if (response.redirected) {
            throw new Error("Your session expired. Sign in again and retry.");
        }

        const data = await response.json().catch(() => ({}));
        if (!response.ok) {
            throw new Error(data.error || "The brokerage request failed.");
        }
        return data;
    }

    plaidForm.addEventListener("submit", async (event) => {
        event.preventDefault();
        button.disabled = true;
        status.textContent = "Opening Plaid…";

        try {
            if (!window.Plaid) {
                throw new Error("Plaid Link could not load. Reload the page and retry.");
            }

            const { link_token: linkToken } = await postToDjango(
                plaidForm.dataset.linkTokenUrl
            );

            const handler = window.Plaid.create({
                token: linkToken,

                async onSuccess(publicToken) {
                    status.textContent = "Saving your brokerage connection…";
                    try {
                        const linked = await postToDjango(plaidForm.dataset.exchangeUrl, {
                            public_token: publicToken,
                        });
                        window.location.assign(linked.import_url || window.location.href);
                    } catch (error) {
                        status.textContent = error.message;
                        button.disabled = false;
                    }
                },

                onExit(error) {
                    status.textContent = error ? "Plaid Link ended with an error." : "";
                    button.disabled = false;
                    handler.destroy();
                },
            });

            handler.open();
        } catch (error) {
            status.textContent = error.message;
            button.disabled = false;
        }
    });
}

document.addEventListener("themechange", drawChart);
new ResizeObserver(drawChart).observe(chart);
drawChart();
function setupSectorCharts() {
    const colors = ["#146450", "#ce8032", "#426eaa", "#a14868", "#699843", "#7753a3",
        "#178b9a", "#bc5741", "#998336", "#57747b", "#b778a3", "#439878"];
    for (const layout of document.querySelectorAll(".sector-layout")) {
        const items = [...layout.querySelectorAll("[data-index]")];
        for (const item of items) {
            const index = Number(item.dataset.index);
            item.style.setProperty("--sector", colors[index] ?? `hsl(${index * 137.5} 45% 42%)`);
            item.addEventListener("pointerenter", () => {
                for (const other of items) other.classList.toggle("highlight", other.dataset.index === item.dataset.index);
            });
            item.addEventListener("pointerleave", () => {
                for (const other of items) other.classList.remove("highlight");
            });
        }
    }
}

function setupHoldings(panel) {
    const search = panel.querySelector("input");
    if (!search) return;
    const asset = panel.querySelector("[data-asset-filter]");
    const sector = panel.querySelector("[data-sector-filter]");
    const tables = [...panel.querySelectorAll("table")];

    function filter() {
        const query = search.value.trim().toLowerCase();
        let count = 0;
        for (const table of tables) {
            const before = count;
            for (const row of table.tBodies[0].rows) {
                const text = row.cells[0].textContent + " " + row.cells[1].textContent;
                row.hidden = !text.toLowerCase().includes(query) ||
                    (asset.value !== "" && asset.value !== row.dataset.asset) ||
                    (sector.value !== "" && sector.value !== row.dataset.sector);
                if (!row.hidden) count++;
            }
            table.parentElement.hidden = count === before;
        }
        panel.querySelector("[data-count]").textContent = count + (count === 1 ? " position" : " positions");
        panel.querySelector("[data-empty]").hidden = count !== 0;
    }
    panel.addEventListener("input", filter);
    filter();

    for (const table of tables) {
        const body = table.tBodies[0];
        const headers = [...table.tHead.rows[0].cells];
        headers.forEach((header, index) => {
            const button = document.createElement("button");
            button.textContent = header.textContent;
            header.replaceChildren(button);
            button.addEventListener("click", () => {
                const ascending = header.getAttribute("aria-sort") !== "ascending";
                headers.forEach((cell) => cell.removeAttribute("aria-sort"));
                header.setAttribute("aria-sort", ascending ? "ascending" : "descending");
                const rows = [...body.rows].sort((left, right) => {
                    const a = left.cells[index], b = right.cells[index];
                    if (a.dataset.value === "" || b.dataset.value === "") {
                        return Number(a.dataset.value === "") - Number(b.dataset.value === "");
                    }
                    const delta = a.hasAttribute("data-value")
                        ? Number(a.dataset.value) - Number(b.dataset.value)
                        : a.textContent.localeCompare(b.textContent);
                    return ascending ? delta : -delta;
                });
                body.append(...rows);
            });
        });
    }
}

setupSectorCharts();
setupHoldings(document.querySelector("#holdings"));
