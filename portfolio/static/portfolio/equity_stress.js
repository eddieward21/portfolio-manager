(() => {
    const root = document.getElementById("stress-test");
    const positions = JSON.parse(document.getElementById("stress-positions").textContent);
    const inputs = [...root.querySelectorAll("input")];
    const rows = root.querySelectorAll("tbody tr");
    const usd = new Intl.NumberFormat("en-US", {style: "currency", currency: "USD"});
    const capital = positions.reduce((sum, p) => sum + p.value, 0);

    function show(element, value, label) {
        element.textContent = (value > 0 ? "+" : "") + label;
        element.classList.toggle("var-loss", value < 0);
        element.classList.toggle("gain", value > 0);
    }

    function update() {
        const shocks = inputs.map(input => {
            const bps = input.hasAttribute("data-bps");
            const sigma = input.hasAttribute("data-sigma");
            const percent = sigma ? input.valueAsNumber.toFixed(1) + "σ" : bps ? input.value + " bp" : input.valueAsNumber.toFixed(1) + "%";
            input.previousElementSibling.textContent = percent;
            input.setAttribute("aria-valuetext", percent);
            return sigma ? input.valueAsNumber : input.valueAsNumber / (bps ? 10000 : 100);
        });
        if (!shocks.some(Boolean)) {
            root.querySelector("#shock-total").textContent = "Move a slider to test a shock";
            root.querySelector("#shock-value").textContent = "—";
            rows.forEach(row => { row.cells[1].textContent = row.cells[2].textContent = "—"; });
            return;
        }
        let total = 0;
        positions.forEach(({value, beta}, index) => {
            const move = beta.reduce((sum, b, k) => sum + b * shocks[k], 0);
            const change = value * move;
            total += change;
            const cells = rows[index].cells;
            show(cells[1], move, (move * 100).toFixed(2) + "%");
            show(cells[2], change, usd.format(change));
        });
        show(root.querySelector("#shock-total"), total, usd.format(total));
        root.querySelector("#shock-value").textContent = usd.format(capital + total);
    }

    root.addEventListener("input", update);
    root.querySelector("#reset-shocks").addEventListener("click", () => {
        inputs.forEach(input => { input.value = 0; });
        update();
    });
    update();
})();
