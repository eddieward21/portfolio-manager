document.querySelectorAll("[data-history]").forEach((label) => {
    async function poll() {
        try {
            const response = await fetch(label.dataset.history, {cache: "no-store"});
            if (!response.ok || response.redirected) return;
            const status = await response.json();
            label.textContent = status.message;
            if (!status.pending) {
                window.location.reload();
                return;
            }
        } catch {
            label.textContent = "Waiting for a status update";
        }
        setTimeout(poll, 10000);
    }
    setTimeout(poll, 5000);
});
