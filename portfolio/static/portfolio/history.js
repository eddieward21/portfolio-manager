document.querySelectorAll("[data-history]").forEach((label) => {
    async function poll() {
        try {
            const response = await fetch(label.dataset.history, {cache: "no-store"});
            if (!response.ok || response.redirected) return;
            const status = await response.json();
            label.textContent = status.message;
            const changed = label.dataset.state && (
                label.dataset.state !== status.state ||
                Number(label.dataset.results) !== Object.keys(status.accounts).length ||
                Number(label.dataset.attempt) !== status.attempts
            );
            if (!status.pending || changed) {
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
