(() => {
    const dialog = document.querySelector("#paper-ticket");
    const form = dialog.querySelector("form");
    const {symbol, quantity, side, account_id} = form.elements;
    const submit = form.querySelector("button");
    const status = dialog.querySelector("#paper-price");
    const amount = dialog.querySelector("#paper-estimate");
    const usd = new Intl.NumberFormat("en-US", {style: "currency", currency: "USD", maximumFractionDigits: 6});
    let quote, timer, request;

    function estimate() {
        submit.disabled = !quote || !form.checkValidity();
        amount.textContent = "";
        if (submit.disabled) return;
        const buy = side.value === "buy";
        const value = Number(quantity.value) * Number(buy ? quote.ask : quote.bid);
        amount.textContent = (buy ? "Estimated cost " : "Estimated proceeds ") + usd.format(value);
    }

    function clear() {
        clearTimeout(timer);
        request?.abort();
        quote = null;
        status.textContent = "Checking IBKR quote…";
        estimate();
    }

    async function poll() {
        const controller = request = new AbortController();
        const params = new URLSearchParams({symbol: symbol.value, account_id: account_id.value});
        try {
            const response = await fetch(form.dataset.url + "?" + params, {
                cache: "no-store", signal: AbortSignal.any([controller.signal, AbortSignal.timeout(6000)]),
            });
            if (response.status === 404 || response.redirected) return location.assign(location.pathname);
            const data = await response.json();
            if (controller.signal.aborted) return;
            quote = data.status === "live" ? data : null;
            status.textContent = quote
                ? data.name + " · Bid " + usd.format(data.bid) + " · Ask " + usd.format(data.ask)
                : data.status;
        } catch {
            if (controller.signal.aborted) return;
            quote = null;
            status.textContent = "Pricing unavailable. Retrying…";
        }
        estimate();
        timer = setTimeout(poll, 3000);
    }

    symbol.oninput = () => {
        clear();
        if (symbol.value.trim()) timer = setTimeout(poll, 400);
    };
    quantity.oninput = side.onchange = estimate;
    form.onsubmit = () => {
        if (submit.disabled) return false;
        clear();
    };
    new MutationObserver(() => {
        clear();
        if (dialog.open) poll();
    }).observe(dialog, {attributes: true, attributeFilter: ["open"]});
})();
