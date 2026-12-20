(() => {
    const panel = document.querySelector(".market-overview");
    if (!panel) return;
    const status = panel.querySelector("[data-market-status]");
    const cards = panel.querySelectorAll("[data-market-index]");
    const labels = {
        live: "● Live", delayed: "Delayed", frozen: "Frozen", "delayed frozen": "Delayed frozen",
        cached: "Cached", unavailable: "Unavailable", connecting: "Connecting…",
    };
    const clock = new Intl.DateTimeFormat("en-US", {
        timeZone: "America/New_York", month: "short", day: "numeric", hour: "numeric",
        minute: "2-digit", second: "2-digit", timeZoneName: "short",
    });
    function format(value, decimals, signed, suffix) {
        if (!Number.isFinite(value)) return "—";
        return value.toLocaleString("en-US", {
            minimumFractionDigits: decimals, maximumFractionDigits: decimals,
            signDisplay: signed ? "exceptZero" : "auto",
        }) + suffix;
    }

    function render(indices) {
        let lastReceived = 0;
        for (const card of cards) {
            const symbol = card.dataset.marketIndex;
            const quote = indices[symbol] ?? {status: "unavailable"};
            const yieldIndex = symbol === "TNX";
            const change = card.querySelector("[data-change]");
            const source = card.querySelector("[data-source]");
            card.querySelector("[data-level]").textContent =
                format(quote.value, yieldIndex ? 3 : 2, false, yieldIndex ? "%" : "");
            change.textContent = format(quote.change, yieldIndex ? 1 : 2, true, yieldIndex ? " bp" : "%");
            change.classList.toggle("gain", quote.change > 0);
            change.classList.toggle("loss", quote.change < 0);
            source.dataset.mode = quote.status;
            source.textContent = labels[quote.status];
            const stamp = Date.parse(quote.as_of);
            const arrival = Number.isFinite(quote.received) ? quote.received * 1000 : 0;
            lastReceived = Math.max(lastReceived, arrival);
            card.title = [
                Number.isFinite(stamp) && "As of " + clock.format(stamp),
                arrival && "Received " + clock.format(arrival),
            ].filter(Boolean).join("\n");
        }
        status.textContent = lastReceived ? "Last data received · " + clock.format(lastReceived) :
            Object.values(indices).some(q => Number.isFinite(q.value)) ? "Receipt time unavailable" :
            Object.values(indices).some(q => q.status === "connecting") ? "Connecting…" : "No quotes available";
    }

    let timer, request;
    async function poll() {
        if (document.hidden || request) return;
        const current = new AbortController();
        request = current;
        try {
            const response = await fetch(panel.dataset.url, {
                cache: "no-store", signal: AbortSignal.any([current.signal, AbortSignal.timeout(5000)]),
            });
            if (!response.ok) throw new Error("Market data unavailable");
            const data = await response.json();
            if (!current.signal.aborted) render(data.indices);
        } catch {
            if (current.signal.aborted) return;
            for (const card of cards) {
                const source = card.querySelector("[data-source]");
                source.dataset.mode = card.title ? "cached" : "unavailable";
                source.textContent = labels[source.dataset.mode];
            }
            status.textContent = "Feed offline · Retrying";
        } finally {
            if (request === current) {
                request = null;
                timer = setTimeout(poll, 3000);
            }
        }
    }

    function stop() {
        clearTimeout(timer);
        request?.abort();
        request = null;
    }
    document.addEventListener("visibilitychange", () => document.hidden ? stop() : poll());
    window.addEventListener("pagehide", stop);
    window.addEventListener("pageshow", event => { if (event.persisted) poll(); });
    poll();
})();
