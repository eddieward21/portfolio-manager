function setupResearchFilters(table) {
    const search = document.querySelector("#company-filter");
    const filter = document.querySelector("#sector-filter");
    const rows = [...table.tBodies[0].rows];
    const news = new Map([...document.querySelectorAll("[data-news-symbol]")]
        .map(section => [section.dataset.newsSymbol, section]));
    const emptyNews = document.querySelector("[data-news-empty]");
    const emptyResearch = document.querySelector("[data-research-empty]");

    function applyFilter() {
        const query = search.value.trim().toLowerCase();
        let visibleRows = 0;
        let visibleNews = 0;
        for (const row of rows) {
            const toggle = row.querySelector("[data-chart-symbol]");
            const company = row.querySelector("[data-company-name]").textContent;
            const matchesSearch = toggle.dataset.chartSymbol.toLowerCase().includes(query)
                || company.toLowerCase().includes(query);
            const matchesSector = !filter.value || row.dataset.sector === filter.value;
            row.hidden = !matchesSearch || !matchesSector;
            if (!row.hidden) visibleRows++;
            // Reuse the chart's close handler to abort requests and polling.
            if (row.hidden && toggle.getAttribute("aria-expanded") === "true") toggle.click();
            const section = news.get(toggle.dataset.chartSymbol);
            if (section) {
                section.hidden = row.hidden;
                if (!row.hidden) visibleNews++;
            }
        }
        emptyResearch.hidden = visibleRows > 0;
        emptyNews.hidden = visibleNews > 0 || !news.size;
    }

    function register(row, sector) {
        row.dataset.sector = sector;
        row.querySelector("[data-sector-name]").textContent = sector;
        const options = [...filter.options];
        if (!options.some(option => option.value === sector)) {
            const next = options.find(option => option.value && sector.localeCompare(option.value) < 0);
            filter.add(new Option(sector, sector), next ?? null);
        }
        filter.disabled = false;
    }

    for (const row of rows) {
        if (row.dataset.sector) register(row, row.dataset.sector);
    }
    search.addEventListener("input", applyFilter);
    filter.addEventListener("change", applyFilter);
    applyFilter();
    return (row, sector) => {
        register(row, sector || "Unclassified");
        applyFilter();
    };
}

async function loadResearchRows(table) {
    const updateSector = setupResearchFilters(table);
    for (const row of table.querySelectorAll("[data-load-ticker]")) {
        const status = row.querySelector("[data-row-status]");
        const cells = row.querySelectorAll("[data-research-metric]");
        const url = new URL(table.dataset.companyDataUrl, window.location.origin);
        url.searchParams.set("symbol", row.dataset.loadTicker);

        try {
            const response = await fetch(url, {
                headers: { Accept: "application/json" },
            });
            if (!response.ok) throw new Error("Research data unavailable");

            const result = await response.json();
            if (!Array.isArray(result.cells) || result.cells.length !== cells.length) {
                throw new Error("Unexpected research response");
            }

            cells.forEach((cell, index) => {
                cell.textContent = result.cells[index];
            });
            row.querySelector("[data-company-name]").textContent = result.company_name || "—";
            updateSector(row, result.sector);
            status.hidden = true;
        } catch {
            status.textContent = "Unavailable";
            updateSector(row, "Unclassified");
        }
    }
}

const researchTable = document.querySelector("[data-company-data-url]");
if (researchTable) loadResearchRows(researchTable);
