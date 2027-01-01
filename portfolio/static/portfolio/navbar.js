(() => {
    const menu = document.querySelector(".derivatives-menu");
    document.addEventListener("click", event => {
        if (!menu.contains(event.target)) menu.open = false;
    });
    document.addEventListener("keydown", event => {
        if (menu.open && event.key === "Escape") {
            menu.open = false;
            menu.querySelector("summary").focus();
        }
    });
})();
