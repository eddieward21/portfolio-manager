const searchForm = document.querySelector("#research-search");

if (searchForm) {
    const query = searchForm.querySelector("#research-search-input");
    const results = searchForm.querySelector("#research-search-results");
    const add = searchForm.querySelector('button[type="submit"]');
    const status = searchForm.querySelector("#research-search-status");
    let timer;
    let request;

    function resetResults() {
        results.replaceChildren();
        results.hidden = true;
        results.disabled = true;
        add.disabled = true;
    }

    async function findCompanies(value) {
        const current = new AbortController();
        request = current;
        const url = new URL(searchForm.dataset.url, window.location.origin);
        url.searchParams.set("q", value);
        status.textContent = "Searching…";

        try {
            const response = await fetch(url, {signal: current.signal});
            if (!response.ok) throw new Error("Search unavailable");
            const {matches} = await response.json();
            if (current.signal.aborted) return;
            if (matches.length === 0) {
                status.textContent = "No matching companies.";
                return;
            }

            const placeholder = new Option("Select a company", "", true, true);
            placeholder.disabled = true;
            results.append(placeholder);
            for (const company of matches) {
                const exchange = company.exchange ? " · " + company.exchange : "";
                results.append(new Option(company.name + " (" + company.ticker + ")" + exchange,
                                          company.ticker));
            }
            results.hidden = false;
            results.disabled = false;
            status.textContent = "Select a company to add.";
        } catch {
            if (!current.signal.aborted) status.textContent = "Company search unavailable. Try again.";
        }
    }

    query.addEventListener("input", () => {
        clearTimeout(timer);
        request?.abort();
        resetResults();
        status.textContent = "";
        const value = query.value.trim();
        if (value.length >= 2) timer = setTimeout(() => findCompanies(value), 300);
    });

    results.addEventListener("change", () => {
        add.disabled = !results.value;
    });
}
