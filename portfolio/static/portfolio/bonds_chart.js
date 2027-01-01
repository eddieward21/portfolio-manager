(() => {
    const canvas = document.querySelector("#treasury-curve");
    if (!canvas) return;

    const points = JSON.parse(document.querySelector("#treasury-curve-data").textContent);
    const context = canvas.getContext("2d");
    if (!context) return;

    const controls = document.querySelector("#treasury-model-controls");
    const buttons = controls.querySelectorAll("[data-model]");
    const horizonControl = document.querySelector("#treasury-horizon-control");
    const horizon = document.querySelector("#treasury-horizon");
    const status = document.querySelector("#treasury-model-status");
    const assumptions = document.querySelector("#treasury-model-assumptions");
    const modelHeading = document.querySelector("#treasury-model-heading");
    const modelCells = document.querySelectorAll("[data-model-yield]");
    const rateFormat = new Intl.NumberFormat(undefined, {
        minimumFractionDigits: 2,
        maximumFractionDigits: 2,
    });
    let activeButton = buttons[0];
    let modelPoints = [];
    let modelRequest;

    function updateTable() {
        modelHeading.hidden = modelPoints.length === 0;
        modelHeading.textContent = activeButton.textContent;
        const byMaturity = new Map(modelPoints.map((point) => [point.months, point.yield]));
        for (const cell of modelCells) {
            const rate = byMaturity.get(Number(cell.dataset.modelYield));
            cell.hidden = modelHeading.hidden;
            cell.textContent = rate === undefined ? "—" : rateFormat.format(rate) + "%";
        }
    }

    async function updateModel() {
        modelRequest?.abort();
        const model = activeButton.dataset.model;
        modelPoints = [];
        updateTable();
        draw();
        horizonControl.hidden = model === "treasury" || model === "nelson-siegel";
        assumptions.hidden = true;
        status.textContent = model === "treasury" ? "" : "Loading model…";
        if (model === "treasury") return;

        const request = new AbortController();
        modelRequest = request;
        const url = new URL(controls.dataset.url, window.location.origin);
        url.searchParams.set("model", model);
        url.searchParams.set("horizon", horizon.value);
        url.searchParams.set("as_of", controls.dataset.asOf);

        try {
            const response = await fetch(url, { signal: request.signal });
            const result = await response.json();
            if (!response.ok) throw new Error(result.error || "Model unavailable.");
            if (request.signal.aborted) return;
            modelPoints = result.points;
            assumptions.textContent = result.assumptions;
            assumptions.hidden = false;
            const mode = model === "nelson-siegel" ? "Same-day fit" : "Illustrative scenario";
            status.textContent = `Treasury (green) · ${activeButton.textContent} (blue) · ${mode}`;
            updateTable();
            draw();
        } catch (error) {
            if (!request.signal.aborted) status.textContent = error.message;
        }
    }

    for (const button of buttons) {
        button.addEventListener("click", () => {
            activeButton.setAttribute("aria-pressed", "false");
            activeButton = button;
            activeButton.setAttribute("aria-pressed", "true");
            updateModel();
        });
    }
    horizon.addEventListener("change", updateModel);

    function draw() {
        const palette = getComputedStyle(document.documentElement);
        const { width, height } = canvas.getBoundingClientRect();
        if (!width || !height) return;
        const density = window.devicePixelRatio || 1;
        canvas.width = Math.round(width * density);
        canvas.height = Math.round(height * density);
        context.scale(density, density);

        const left = 60;
        const right = width - 20;
        const top = 30;
        const bottom = height - 50;
        const yields = [...points, ...modelPoints].map((point) => point.yield);
        const min = Math.min(...yields);
        const max = Math.max(...yields);
        const padding = Math.max((max - min) * 0.1, 0.05);
        const low = min - padding;
        const high = max + padding;
        const x = (months) => left + (months / 360) * (right - left);
        const y = (rate) => bottom - ((rate - low) / (high - low)) * (bottom - top);

        context.font = "12px system-ui";
        context.fillStyle = palette.getPropertyValue("--muted");
        context.textAlign = "right";
        context.textBaseline = "middle";
        for (let step = 0; step <= 4; step++) {
            const rate = low + (step / 4) * (high - low);
            context.strokeStyle = palette.getPropertyValue("--line");
            context.beginPath();
            context.moveTo(left, y(rate));
            context.lineTo(right, y(rate));
            context.stroke();
            context.fillText(rate.toFixed(2) + "%", left - 8, y(rate));
        }

        context.textAlign = "center";
        const ticks = width < 460 ? [0, 120, 240, 360] : [0, 60, 120, 240, 360];
        for (const months of ticks) {
            context.fillText(months ? months / 12 + "Y" : "0", x(months), bottom + 15);
        }
        context.fillText("Maturity", (left + right) / 2, height - 11);

        function drawSeries(series, color) {
            if (!series.length) return;

            context.strokeStyle = color;
            context.lineWidth = 2;
            context.beginPath();
            for (const [index, point] of series.entries()) {
                const position = [x(point.months), y(point.yield)];
                if (index === 0) context.moveTo(...position);
                else context.lineTo(...position);
            }
            context.stroke();

            context.fillStyle = color;
            for (const point of series) {
                context.beginPath();
                context.arc(x(point.months), y(point.yield), 3, 0, 2 * Math.PI);
                context.fill();
            }
        }

        drawSeries(points, palette.getPropertyValue("--green"));
        drawSeries(modelPoints, palette.getPropertyValue("--comparison"));
    }

    document.addEventListener("themechange", draw);
    new ResizeObserver(draw).observe(canvas);
})();
