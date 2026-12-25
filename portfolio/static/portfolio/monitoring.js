(() => {
    const link = document.querySelector("#monitor-link");
    const results = document.querySelector("#monitor-results");
    const state = document.querySelector("#monitor-state");
    const badge = link.querySelector("b");
    let pending = false;

    function showCount(count) {
        badge.textContent = Number(count) ? " · " + count : "";
    }

    async function refresh() {
        if (document.hidden || pending) return;
        pending = true;
        try {
            const response = await fetch(link.href + (results ? "?refresh=1" : "?badge=1"), {
                cache: "no-store", redirect: "error", signal: AbortSignal.timeout(10000),
            });
            if (!response.ok) throw new Error();
            if (!results) return showCount((await response.json()).issues);
            const template = document.createElement("template");
            template.innerHTML = await response.text();
            showCount(template.content.querySelector("[data-issues]").dataset.issues);
            const offsets = Array.from(results.querySelectorAll(".table-scroll"), el => el.scrollLeft);
            results.replaceChildren(template.content);
            results.querySelectorAll(".table-scroll").forEach((el, i) => el.scrollLeft = offsets[i] || 0);
            state.textContent = "Updates every 5s";
            state.className = "muted";
        } catch {
            badge.textContent = " · ?";
            if (state) {
                state.textContent = "Refresh failed · Showing last check";
                state.className = "loss";
            }
        } finally {
            pending = false;
        }
    }

    if (results) {
        showCount(results.querySelector("[data-issues]").dataset.issues);
        document.querySelector("#monitor-refresh").onclick = refresh;
        document.addEventListener("visibilitychange", refresh);
        setInterval(refresh, 5000);
    } else {
        document.querySelector("#account-menu").addEventListener("toggle", event => {
            if (event.newState === "open") refresh();
        });
    }
})();
