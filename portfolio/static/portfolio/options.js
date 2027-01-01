(() => {
    const $ = id => document.getElementById(id);
    const calendar = $("expiry");
    const today = calendar.min;
    const urls = $("options").dataset;
    const tab = Array.from(crypto.getRandomValues(new Uint32Array(3))).join("-");
    const fmt = (x, n = 2) => Number.isFinite(x) ? x.toFixed(n) : "—";
    const money = x => Number.isFinite(x) ? "$" + fmt(x) : "—";
    const pct = x => Number.isFinite(x) ? fmt(100 * x, 1) + "%" : "—";
    const date = s => s.slice(0, 4) + "-" + s.slice(4, 6) + "-" + s.slice(6);
    const stamp = t => t ? new Date(t * 1000).toLocaleString() : "—";
    let symbol = "SPY", expiry = "", center = "", right = "C", strike = null;
    let data, controller, busy = false, view = 0, greeks = false;

    function tiles(id, values) {
        $(id).replaceChildren(...Object.entries(values).map(([key, val]) => {
            const box = document.createElement("div");
            const title = document.createElement("small"), value = document.createElement("strong");
            title.textContent = key;
            value.textContent = val;
            box.append(title, value);
            return box;
        }));
    }

    function plot(q) {
        $("chart-title").textContent = ["Expiration P&L", "Volatility skew", "ATM volatility"][view];
        const points = view === 0 ? q?.points : view === 1 ?
            data.options.filter(a => a.right === right && a.iv != null).map(a => [a.strike, a.iv * 100]) :
            data.term.map(a => [(Date.parse(date(a.expiry)) - Date.parse(date(data.expiry))) / 86400000 + data.days, a.iv * 100]);
        $("caption").textContent = ["One long contract at mid, before fees · Dashed line marks spot",
            "Model IV by strike · " + (right === "C" ? "Calls" : "Puts"),
            "Model IV by days to expiry · Nearest ATM call across up to six expirations"][view];
        if (view && points?.length) {
            const modes = view === 2 ? data.term.map(a => a.status) :
                data.options.filter(a => a.right === right && a.iv != null).map(a => a.model_status);
            $("caption").textContent += " · " + [...new Set(modes)].join(", ");
        }
        if (!points || points.length < 2) {
            $("plot").textContent = view ? "Two or more IV observations required." : "Waiting for spot and a two-sided quote.";
            return;
        }
        const values = points.map(p => p[1]);
        const pad = Math.max(.1, (Math.max(...values) - Math.min(...values)) * .12);
        const low = Math.min(...values) - pad, high = Math.max(...values) + pad;
        const first = points[0][0], last = points.at(-1)[0];
        const X = x => 78 + 580 * (x - first) / (last - first);
        const Y = y => 175 - 155 * (y - low) / (high - low);
        const path = points.map(([x, y]) => X(x) + "," + Y(y)).join(" ");
        let svg = '<svg viewBox="0 0 700 212" role="img" aria-label="' + $("chart-title").textContent + '">';
        for (let j = 0; j <= 4; j++) {
            const y = low + (high-low)*j/4, x = first + (last-first)*j/4;
            svg += '<path stroke="var(--line)" d="M78 ' + Y(y) + 'H658"/>';
            svg += '<text text-anchor="end" x="70" y="' + (Y(y)+4) + '">' +
                (view ? fmt(y, 1) + "%" : "$" + Math.round(y).toLocaleString()) + '</text>';
            svg += '<text text-anchor="middle" x="' + X(x) + '" y="201">' +
                (view === 2 ? Math.round(x) + "d" : money(x)) + '</text>';
        }
        if (!view) {
            const zero = Y(0);
            for (const [top, bottom, color, id] of [[0, zero, "#087041", "up"], [zero, 181, "#a53737", "down"]]) {
                svg += '<clipPath id="' + id + '"><rect width="700" y="' + top + '" height="' + (bottom-top) + '"/></clipPath>';
                svg += '<g clip-path="url(#' + id + ')"><polygon points="78,' + zero + ' ' + path + ' 658,' + zero +
                    '" fill="' + color + '" opacity=".13"/><polyline points="' + path + '" fill="none" stroke="' + color + '" stroke-width="3"/></g>';
            }
            svg += '<path stroke="#718078" d="M78 ' + zero + 'H658"/><path stroke="#718078" stroke-dasharray="4 4" d="M' + X(data.spot) + ' 18V176"/>';
            svg += '<circle cx="' + X(q.breakeven) + '" cy="' + zero + '" r="5" fill="var(--green)"/>';
        } else {
            svg += '<polyline fill="none" stroke="var(--green)" stroke-width="3" points="' + path + '"/>';
            for (const [x, y] of points) svg += '<circle cx="' + X(x) + '" cy="' + Y(y) +
                '" r="4" fill="var(--green)"><title>' + x + ' · ' + fmt(y) + '%</title></circle>';
        }
        $("plot").innerHTML = svg + "</svg>";
    }

    function table() {
        const headings = greeks ? ["Delta","Gamma","Theta","Vega","IV","Mid"] : ["OI","Volume","IV","Delta","Bid","Ask","Mid"];
        const headers = h => h.map(s => "<th>" + s + "</th>").join("");
        const group = '<th colspan="' + headings.length + '">';
        function cells(k, side) {
            const a = data.options.find(o => o.strike === k && o.right === side);
            if (!a) return '<td colspan="' + headings.length + '">—</td>';
            const active = strike === k && right === side;
            const itm = data.spot && (side === "C" ? k < data.spot : k > data.spot);
            const values = greeks ? [fmt(a.delta,3),fmt(a.gamma,4),fmt(a.theta,3),fmt(a.vega,3),pct(a.iv)] :
                [fmt(a.oi,0),fmt(a.volume,0),pct(a.iv),fmt(a.delta),fmt(a.bid),fmt(a.ask)];
            values.push('<button data-id="' + a.conid + '" aria-label="Inspect ' + k + ' ' + side + '" aria-pressed="' +
                active + '">' + fmt(a.mid) + '</button><small>' + (greeks ? a.model_status : a.status) + '</small>');
            return (side === "C" ? values : values.reverse()).map(value =>
                '<td class="' + (active ? "focus" : itm ? "itm" : "") + '">' + value + '</td>').join("");
        }
        const focus = document.activeElement.dataset.id;
        $("chain").innerHTML = "<thead><tr>" + group + "Calls</th><th></th>" + group + "Puts</th></tr><tr>" +
            headers(headings) + '<th class="strike">Strike</th>' + headers([...headings].reverse()) + "</tr></thead><tbody>" +
            data.strikes.map(k => "<tr>" + cells(k,"C") + '<td class="strike">' + fmt(k, +fmt(k) === k ? 2 : 3) +
                "</td>" + cells(k,"P") + "</tr>").join("") + "</tbody>";
        if (focus) $("chain").querySelector('[data-id="' + Number(focus) + '"]')?.focus({preventScroll:true});
    }

    function switches() {
        for (const [id, index] of [["side", Number(right === "P")], ["views", view], ["columns", Number(greeks)]]) {
            [...$(id).children].forEach((b,i) => b.setAttribute("aria-pressed", i === index));
        }
    }

    function render() {
        switches();
        const {spot, move, options} = data;
        const notes = [];
        if (data.status === "cached") notes.push("Cached chain · Gateway refresh pending");
        if (data.limited) notes.push("Subscription budget reached");
        if (data.invalid) notes.push(data.invalid + " unqualified");
        if (data.pending) notes.push(data.pending + " pending");
        if (!spot) notes.push("Waiting for underlying quote");
        if (options.length && !options.some(o => o.mid != null)) notes.push("No two-sided quotes · Check session and subscriptions");
        $("feed").textContent = ["IBKR", symbol + " " + data.spot_status, stamp(data.spot_at),
            options.filter(o => o.status === "live").length + "/" + options.length + " live contracts", ...notes].join(" · ");
        tiles("summary", {[symbol + " spot"]:money(spot), "Day change":pct(data.change), "ATM call IV":pct(data.atm_iv),
            "Expected move":move == null ? "—" : "±" + money(move), "Lower estimate":move == null ? "—" : money(spot-move),
            "Upper estimate":move == null ? "—" : money(spot+move)});
        if (!center && !data.strikes.includes(strike) && data.strikes.length) {
            strike = data.strikes.reduce((a,b) => Math.abs(a-spot) <= Math.abs(b-spot) ? a : b);
        }
        const q = options.find(o => o.strike === strike && o.right === right &&
            (selected === symbol || o.occ === selected));
        $("title").textContent = symbol + (strike == null ? "" : " $" + strike);
        $("contract").textContent = "Long 1 " + (right === "C" ? "call" : "put") + " · " + date(data.expiry) + " · " + data.days +
            " DTE · " + (q ? q.status + " · Greeks " + q.model_status : "Contract unavailable");
        tiles("details", {"Mid price":money(q?.mid), "Break-even":money(q?.breakeven), "Max loss":money(q?.loss),
            "Max profit":q?.profit === null ? "Unlimited" : money(q?.profit), Delta:fmt(q?.delta,3), Gamma:fmt(q?.gamma,4),
            "Theta / day":fmt(q?.theta,3), "Vega / point":fmt(q?.vega,3)});
        $("watch").disabled = busy || !q;
        $("watch").textContent = saved(q?.conid) ? "✓ Watching · Remove" : "＋ Add to watchlist";
        $("watch").onclick = () => save(q);
        table();
        plot(q);
    }

    function clear(message) {
        data = null;
        $("feed").textContent = message;
        for (const id of ["chain","contract","caption"]) $(id).replaceChildren();
        tiles("summary", {[symbol + " spot"]:"—","Day change":"—","ATM call IV":"—","Expected move":"—","Lower estimate":"—","Upper estimate":"—"});
        tiles("details", {"Mid price":"—","Break-even":"—","Max loss":"—","Max profit":"—",Delta:"—",Gamma:"—",Theta:"—",Vega:"—"});
        switches();
        $("plot").textContent = "No observations available yet.";
        $("title").textContent = symbol;
        $("watch").disabled = true;
        $("watch").textContent = "Add to watchlist";
    }

    async function refresh(reset=false) {
        if (reset) {
            controller?.abort();
            clear("Requesting " + symbol + " from IBKR…");
        } else if (controller || document.hidden) return;
        const call = controller = new AbortController();
        const timer = setTimeout(() => call.abort(), 10000);
        try {
            const params = new URLSearchParams({symbol,expiry,center,tab,depth:$("depth").value,term:Number(view === 2)});
            const res = await fetch(urls.chain + "?" + params, {signal:call.signal, cache:"no-store", redirect:"error"});
            const body = await res.json();
            if (call !== controller) return;
            if (!res.ok) return clear(body.error || "Unable to load chain.");
            if (body.status === "waiting") return clear("Waiting for the options worker and IB Gateway · Retrying every 5s");
            data = body;
            calendar.min = date(body.expirations[0]);
            calendar.max = date(body.expirations.at(-1));
            if (document.activeElement !== calendar || !calendar.value) calendar.value = date(body.expiry);
            render();
        } catch {
            if (call === controller) clear("Refresh failed. Retrying…");
        } finally {
            clearTimeout(timer);
            if (call === controller) controller = null;
        }
    }

    const saved = id => $("saved").querySelector('[data-conid="' + id + '"]');
    async function save(q) {
        if (busy) return;
        const existing = saved(q.conid), action = existing ? "remove" : "add";
        const item = {symbol,expiry:data?.expiry,strike:q.strike,right:q.right,conid:q.conid};
        busy = true;
        $("watch").disabled = true;
        try {
            const body = new URLSearchParams({action,conid:q.conid,csrfmiddlewaretoken:$("saved").querySelector("input").value});
            const res = await fetch(urls.watch,{method:"POST",body,redirect:"error",signal:AbortSignal.timeout(10000)});
            const reply = await res.json();
            if (!res.ok) throw Error(reply.error);
            if (existing) existing.remove();
            else {
                const group = document.createElement("div"), open = document.createElement("button"), remove = document.createElement("button");
                group.className = "button-group";
                Object.assign(group.dataset,item);
                open.textContent = item.symbol + " " + date(item.expiry) + " · $" + item.strike + (item.right === "C" ? " Call" : " Put");
                remove.textContent = "×";
                remove.setAttribute("aria-label","Remove " + open.textContent);
                group.append(open,remove);
                $("saved").append(group);
            }
            $("notice").textContent = existing ? "Contract removed." : "Contract saved.";
        } catch (e) {
            $("notice").textContent = e.message || "Watchlist update failed.";
        } finally {
            busy = false;
            if (data) render();
        }
    }

    $("saved").onclick = e => {
        const group = e.target.closest("[data-conid]");
        if (!group) return;
        const item = group.dataset;
        if (e.target === group.lastElementChild) return save(item);
        selectContract(item);
        $("summary").scrollIntoView();
    };

    const assets = JSON.parse($("universe").textContent);
    const input = $("symbol"), matches = $("matches");
    let asset = "Equity", timer, preview, index = -1, selected = symbol;
    const category = ticker => Object.keys(assets).find(key => assets[key].includes(ticker)) || "Equity";
    function markAsset() {
        for (const button of $("assets").children)
            button.setAttribute("aria-pressed", button.textContent === asset);
    }
    function closeSearch() {
        clearTimeout(timer);
        preview?.abort();
        matches.hidden = true;
        input.setAttribute("aria-expanded", "false");
        input.removeAttribute("aria-activedescendant");
        index = -1;
    }
    function selectContract(item) {
        closeSearch();
        symbol = item.symbol;
        selected = input.value = item.occ || symbol;
        asset = category(symbol);
        markAsset();
        expiry = item.expiry || "";
        calendar.min = today;
        calendar.max = "";
        calendar.value = expiry ? date(expiry) : "";
        strike = item.strike == null ? null : Number(item.strike);
        center = strike ?? "";
        right = item.right || "C";
        refresh(true);
    }
    for (const button of $("assets").children) button.onclick = () => {
        selectContract({symbol:assets[button.textContent][0]});
    };
    markAsset();

    const query = () => input.value.toUpperCase().replace(/\s/g, "");
    const parse = () => /^([A-Z][A-Z.-]{0,19})(\d{0,6})(?:([CP])(\d{0,8}))?$/.exec(query());
    function show(rows, message) {
        matches.replaceChildren();
        index = -1;
        input.removeAttribute("aria-activedescendant");
        for (const row of rows) {
            const option = document.createElement("div");
            option.id = "match-" + matches.childElementCount;
            option.setAttribute("role", "option");
            option.textContent = row.occ
                ? [row.occ, date(row.expiry), "$" + row.strike, row.right === "C" ? "Call" : "Put"].join(" · ")
                : row.symbol + " · " + asset;
            option.onmousedown = e => e.preventDefault();
            option.onclick = () => selectContract(row);
            matches.append(option);
        }
        if (message) {
            const note = document.createElement("div");
            note.textContent = message;
            matches.append(note);
        }
        matches.hidden = false;
        input.setAttribute("aria-expanded", "true");
    }
    async function search() {
        closeSearch();
        const text = query();
        const rows = assets[asset].filter(s => s.startsWith(text)).slice(0, 10).map(symbol => ({symbol}));
        const parts = parse();
        if (!parts || category(parts[1]) !== asset || (parts[3] && parts[2].length !== 6))
            return show(rows, rows.length ? "" : "No matching ticker in " + asset);
        const [, root, digits, side, price = ""] = parts;
        if (!digits && !assets[asset].includes(root) && rows.length) return show(rows);
        if (!digits && !rows.length) rows.push({symbol:root});
        if (root === symbol && data?.options.length && !data.pending && !digits) {
            return show(rows.concat(data.options.filter(q => q.occ).map(q => ({...q, symbol:root}))));
        }
        const params = new URLSearchParams({symbol:root, depth:9, tab:tab + "-find",
            expiry:digits.length === 6 ? "20" + digits : "", center:price.length === 8 ? Number(price)/1000 : ""});
        const call = preview = new AbortController();
        show(rows, "Finding contracts…");
        try {
            for (let attempt = 0; attempt < 8; attempt++) {
                const res = await fetch(urls.chain + "?" + params, {signal:call.signal, redirect:"error"});
                const body = await res.json();
                if (call.signal.aborted || index >= 0) return;
                if (!res.ok) return show(rows, body.error);
                if (body.options) {
                    if (digits && !body.expiry.slice(2).startsWith(digits)) {
                        const next = body.expirations.find(d => d.slice(2).startsWith(digits));
                        if (!next || params.get("expiry")) return show(rows, "No matching expiration");
                        params.set("expiry", next);
                        continue;
                    }
                    const found = body.options.filter(q => q.occ?.startsWith(text) && (!side || q.right === side))
                        .map(q => ({...q, symbol:root}));
                    if (found.length || (!body.pending && body.strikes.length)) {
                        show(rows.concat(found), found.length ? "" : "No matching contracts in this strike window");
                        if (!body.pending) return;
                    }
                }
                await new Promise(resolve => setTimeout(resolve, 1200));
                if (call.signal.aborted || index >= 0) return;
            }
            if (matches.querySelectorAll("[role=option]").length <= rows.length) show(rows, "Chain unavailable · Check IB Gateway");
        } catch {
            if (!call.signal.aborted) show(rows, "Contract search unavailable");
        }
    }
    input.oninput = () => { closeSearch(); timer = setTimeout(search, 300); };
    input.onclick = () => {
        if (!matches.hidden || input.value !== selected) return;
        input.select();
        show(assets[asset].map(symbol => ({symbol})));
    };
    input.onblur = () => { closeSearch(); input.value = selected; };
    input.onkeydown = e => {
        if (e.key === "Escape") { e.preventDefault(); input.blur(); return; }
        if (!["ArrowDown", "ArrowUp"].includes(e.key)) return;
        e.preventDefault();
        if (matches.hidden) return search();
        const options = matches.querySelectorAll("[role=option]");
        if (!options.length) return;
        options[index]?.setAttribute("aria-selected", "false");
        index = e.key === "ArrowDown" ? (index + 1) % options.length : (index <= 0 ? options.length : index) - 1;
        options[index].setAttribute("aria-selected", "true");
        options[index].scrollIntoView({block:"nearest"});
        input.setAttribute("aria-activedescendant", options[index].id);
    };
    $("lookup").onsubmit = e => {
        e.preventDefault();
        if (index >= 0) return matches.children[index].click();
        const parts = parse();
        if (!parts || category(parts[1]) !== asset) return search();
        const [, root, digits, side, price = ""] = parts;
        if (!digits) return selectContract({symbol:root});
        if (digits.length === 6 && side && price.length === 8)
            return selectContract({symbol:root, expiry:"20" + digits, strike:Number(price)/1000, right:side, occ:query()});
        search();
    };
    calendar.onclick = () => calendar.showPicker?.();
    calendar.onchange = () => {
        const requested = calendar.value.replaceAll("-", "");
        if (requested && data && !data.expirations.includes(requested)) {
            const next = data.expirations.find(d => d > requested);
            calendar.setCustomValidity("No listed expiration on this date." + (next ? " Next available: " + date(next) : ""));
            calendar.reportValidity();
            calendar.setCustomValidity("");
            calendar.value = date(data.expiry);
            return;
        }
        selected = input.value = symbol;
        expiry = requested;
        strike = null;
        center = "";
        refresh(true);
    };
    $("depth").onchange = () => { if (!center) strike = null; refresh(true); };
    $("chain").onclick = e => {
        const q = data?.options.find(a => a.conid === Number(e.target.dataset.id));
        if (q) { selected = input.value = q.occ || symbol; strike = q.strike; right = q.right; render(); }
    };
    for (const id of ["views","side","columns"]) {
        [...$(id).children].forEach((b,i) => b.onclick = () => {
            const term = view === 2;
            if (id === "side") { selected = input.value = symbol; right = i ? "P" : "C"; }
            if (id === "columns") greeks = Boolean(i);
            if (id === "views") view = i;
            if (data) render(); else switches();
            if (term !== (view === 2)) refresh(true);
        });
    }
    setInterval(() => refresh(),5000);
    document.addEventListener("visibilitychange", () => refresh());
    refresh(true);
})();
