(() => {
    const $ = id => document.getElementById(id);
    const urls = $("fx").dataset, pair = $("pair");
    const periods = {"1W":5, "1M":21, "3M":63, "6M":126, "1Y":252};
    const price = (id, n) => Number.isFinite(n) ? n.toFixed(id.endsWith("JPY") ? 3 : 5) : "—";
    const pct = n => Number.isFinite(n) ? (n > 0 ? "+" : "") + n.toFixed(2) + "%" : "—";
    const tone = n => n > 0 ? "gain" : n < 0 ? "loss" : "";
    const stamp = t => new Date(t * 1000).toLocaleString();
    let period = "3M", quotes = {}, histories = {}, gateway, quoteError, historyError;
    const rows = new Map();

    function series(bars, count, width, height) {
        const samples = bars.slice(-count - 1);
        const values = samples.map(b => b[1]);
        const lo = Math.min(...values), hi = Math.max(...values);
        const points = values.map((v, i) => {
            const x = i * width / (values.length - 1);
            const y = hi === lo ? height / 2 : height * (hi - v) / (hi - lo);
            return x.toFixed(1) + "," + y.toFixed(1);
        }).join(" ");
        const move = 100 * (values.at(-1) / values[0] - 1);
        return {samples, lo, hi, points, move, color:move >= 0 ? "var(--green)" : "var(--loss)"};
    }

    function draw() {
        const id = pair.value, history = histories[id], bars = history?.bars;
        $("title").textContent = pair.selectedOptions[0].text + " · Daily midpoint";
        $("subtitle").textContent = pair.selectedOptions[0].dataset.name;
        for (const b of $("ranges").children) b.setAttribute("aria-pressed", b.textContent === period);
        const available = bars?.length >= 2;
        $("chart").style.display = available ? "block" : "none";
        $("history-status").textContent = [
            historyError ? "History refresh failed" : "",
            available ? "Through " + bars.at(-1)[0] + " · IBKR history retrieved " + stamp(history.updated) : "Waiting for daily history",
            available && Date.now()/1000 - history.updated > 7200 ? "Cached history" : ""
        ].filter(Boolean).join(" · ");
        if (!available) {
            $("change").textContent = $("range").textContent = "";
            return;
        }
        const {samples, lo, hi, points, move, color} = series(bars, periods[period], 640, 235);
        const label = samples.length <= periods[period] ? (samples.length - 1) + " sessions" : period;
        $("change").className = tone(move);
        $("change").textContent = label + " return " + pct(move);
        $("range").textContent = "Low " + price(id,lo) + " · High " + price(id,hi);
        const axes = Array.from({length:5}, (_,j) => {
            const day = samples[Math.round(j*(samples.length-1)/4)][0].slice(5);
            const y = 24 + j * 58.75;
            return `<path d="M88 ${y}h640" stroke="var(--line)"/>
                <text x="78" y="${y+5}" text-anchor="end">${price(id,hi-(hi-lo)*j/4)}</text>
                <text x="${88+160*j}" y="295" text-anchor="${j===4?"end":"middle"}">${day}</text>`;
        }).join("");
        $("chart").innerHTML = axes + `<g transform="translate(88 24)">
            <polygon points="0,235 ${points} 640,235" fill="${color}" opacity=".08"/>
            <polyline points="${points}" stroke="${color}" stroke-width="2.8" fill="none" stroke-linejoin="round"/></g>`;
    }

    function renderQuotes() {
        const id = pair.value, q = quotes[id] || {};
        const stats = [["Spot", price(id,q.spot)], ["Day change", pct(q.change)], ["Bid", price(id,q.bid)],
            ["Ask", price(id,q.ask)], ["Spread", q.spread == null ? "—" : q.spread.toFixed(1) + " pips"]];
        $("stats").innerHTML = stats.map(([k,v],i) =>
            `<div><dt>${k}</dt><dd class="${i===1?tone(q.change):""}">${v}</dd></div>`).join("");
        $("feed").textContent = ["IBKR", quoteError ? "Quote refresh failed" : q.status || "Waiting for FX worker",
            q.at && stamp(q.at), gateway === "attention" && "Check IB Gateway sign-in",
            gateway === "reconnecting" && "Gateway reconnecting"].filter(Boolean).join(" · ");
        for (const [code, row] of rows) {
            const quote = quotes[code] || {};
            row.classList.toggle("active", code === id);
            row.querySelector("button").setAttribute("aria-pressed", code === id);
            row.cells[1].innerHTML = price(code,quote.spot) + "<small>" + (quote.status || "—") + "</small>";
            row.cells[2].textContent = pct(quote.change);
            row.cells[2].className = tone(quote.change);
        }
    }

    function renderHistory() {
        for (const [code, row] of rows) {
            const bars = histories[code]?.bars;
            row.cells[3].textContent = "—";
            if (!bars || bars.length < 22) continue;
            const {points,color} = series(bars,21,56,20);
            row.cells[3].innerHTML = `<svg width="58" height="24" aria-label="One month trend">
                <polyline transform="translate(1 2)" points="${points}" stroke="${color}" stroke-width="1.6" fill="none"/></svg>`;
        }
        draw();
    }

    for (const option of pair.options) {
        const row = $("list").insertRow();
        row.innerHTML = "<td><button></button></td><td></td><td></td><td>—</td>";
        row.querySelector("button").textContent = option.text;
        row.onclick = () => { pair.value = option.value; pair.onchange(); };
        rows.set(option.value,row);
    }
    for (const key of Object.keys(periods)) {
        const b = document.createElement("button");
        b.textContent = key;
        b.onclick = () => { period = key; draw(); };
        $("ranges").append(b);
    }
    pair.onchange = () => { renderQuotes(); draw(); };

    function poll(url, update, interval) {
        let busy = false;
        async function refresh() {
            if (document.hidden || busy) return;
            busy = true;
            const controller = new AbortController();
            const timeout = setTimeout(() => controller.abort(),10000);
            let body;
            try {
                const response = await fetch(url, {signal:controller.signal, redirect:"error", cache:"no-store"});
                if (response.ok) body = await response.json();
            } catch { /* Show the failed refresh in the relevant panel. */ }
            finally { clearTimeout(timeout); busy = false; }
            update(body);
        }
        document.addEventListener("visibilitychange", refresh);
        setInterval(refresh, interval);
        refresh();
    }
    pair.onchange();
    poll(urls.live, body => {
        quoteError = !body;
        quotes = body?.quotes || {};
        gateway = body?.gateway;
        renderQuotes();
    }, 5000);
    poll(urls.history, body => {
        historyError = !body;
        if (body) histories = body;
        renderHistory();
    }, 30000);
})();
