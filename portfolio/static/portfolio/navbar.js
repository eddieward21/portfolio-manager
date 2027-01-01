(() => {
    const sidebar = document.getElementById("sidebar");
    document.querySelector(".menu-button").addEventListener("click", () => sidebar.showModal());
    sidebar.addEventListener("click", event => {
        if (event.clientX > sidebar.getBoundingClientRect().right) sidebar.close();
    });

    const root = document.documentElement;
    const toggle = document.getElementById("dark-mode");
    toggle.checked = root.dataset.theme === "dark";
    toggle.addEventListener("change", () => {
        root.dataset.theme = toggle.checked ? "dark" : "light";
        try {
            localStorage.setItem("quantforge-theme", root.dataset.theme);
        } catch {
            // Storage can be disabled. Keep the choice for the current page.
        }
        document.dispatchEvent(new Event("themechange"));
    });
})();
