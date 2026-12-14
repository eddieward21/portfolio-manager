function setupNewsToggle(section, list) {
    const limit = 5;
    const count = list.children.length;
    section.querySelector("[data-news-count]").textContent =
        count + (count === 1 ? " article" : " articles");
    if (count <= limit) return;

    const toggle = section.querySelector("[data-news-toggle]");
    const extra = [...list.children].slice(limit);
    function display(expanded) {
        for (const item of extra) item.hidden = !expanded;
        toggle.setAttribute("aria-expanded", String(expanded));
        toggle.textContent = expanded ? "Show less ▴" :
            `Show ${extra.length} more ${extra.length === 1 ? "article" : "articles"} ▾`;
        if (!toggle.hidden && !expanded && toggle.getBoundingClientRect().bottom < 0) {
            section.scrollIntoView({block: "start"});
        }
    }
    display(false);
    toggle.hidden = false;
    toggle.addEventListener("click", () => display(toggle.getAttribute("aria-expanded") !== "true"));
}

async function loadCompanyNews() {
    const page = document.querySelector("#company-news");
    const dateFormat = new Intl.DateTimeFormat(undefined, {
        dateStyle: "medium",
        timeStyle: "short",
    });

    for (const section of page.querySelectorAll("[data-news-symbol]")) {
        const status = section.querySelector("[data-news-status]");
        const list = section.querySelector("[data-news-articles]");
        const url = new URL(page.dataset.url, window.location.origin);
        url.searchParams.set("symbol", section.dataset.newsSymbol);
        status.textContent = "Loading news…";

        try {
            const response = await fetch(url, { headers: { Accept: "application/json" } });
            if (!response.ok) throw new Error("News request failed");

            const { articles } = await response.json();
            for (const article of articles) {
                const item = document.createElement("li");
                const link = document.createElement("a");
                const published = document.createElement("time");

                link.href = article.url;
                link.textContent = article.title;
                published.dateTime = article.published_at;
                published.textContent = dateFormat.format(new Date(article.published_at));

                item.append(link, article.publisher ? ` · ${article.publisher} · ` : " · ", published);
                list.append(item);
            }

            setupNewsToggle(section, list);
            list.hidden = articles.length === 0;
            status.textContent = articles.length ? "" : "No articles found in the last seven days.";
            status.hidden = articles.length > 0;
        } catch {
            status.textContent = "News is temporarily unavailable.";
        }
    }
}

loadCompanyNews();
