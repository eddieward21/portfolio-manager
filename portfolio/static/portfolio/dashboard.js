// Draw the sample equity chart and handle the dashboard's date shortcuts.
const chart = document.querySelector("#equity-chart");
const startInput = document.querySelector("#start-date");
const endInput = document.querySelector("#end-date");
const rangeButtons = [...document.querySelectorAll("[data-range]")];
const seriesButtons = [...document.querySelectorAll("[data-series]")];

const sampleSeries = {
    equity: [108500, 109800, 105200, 103500, 107900, 111300,
        113600, 112100, 116400, 108100, 112800, 118300,
        121600, 119200, 127500, 124800, 128450.32],
    returns: [0, 1.1, -1.6, -3.2, -1.1, 1.9, 3.5, 2.7, 5.1,
        0.8, 3.2, 6.9, 8.4, 7.3, 11.9, 10.5, 12.8],
};

let selectedSeries = "equity";

function setPressed(buttons, selected) {
    for (const button of buttons) {
        button.setAttribute("aria-pressed", String(button === selected));
    }
}

function dateForRange(endDate, range) {
    const start = new Date(`${endDate}T12:00:00Z`);

    if (range === "1W") {
        start.setUTCDate(start.getUTCDate() - 7);
    } else {
        const months = { "1M": 1, "1Y": 12, "3Y": 36, "5Y": 60 };
        const day = start.getUTCDate();
        start.setUTCDate(1);
        start.setUTCMonth(start.getUTCMonth() - months[range]);

        const lastDay = new Date(Date.UTC(
            start.getUTCFullYear(), start.getUTCMonth() + 1, 0
        )).getUTCDate();

        start.setUTCDate(Math.min(day, lastDay));
    }

    return start.toISOString().slice(0, 10);
}

function drawChart() {
    const width = chart.clientWidth;
    const height = chart.clientHeight;
    if (width < 100 || height === 0) return;

    const scale = window.devicePixelRatio || 1;
    chart.width = width * scale;
    chart.height = height * scale;

    const context = chart.getContext("2d");
    context.scale(scale, scale);
    context.font = "12px system-ui";
    context.textBaseline = "middle";

    const values = sampleSeries[selectedSeries];
    const isEquity = selectedSeries === "equity";
    const min = isEquity ? 100000 : -5;
    const max = isEquity ? 135000 : 15;
    const left = 72;
    const right = width - 12;
    const top = 12;
    const bottom = height - 30;
    const y = (value) => bottom - (value - min) / (max - min) * (bottom - top);
    const ticks = isEquity
        ? [100000, 110000, 120000, 130000]
        : [-5, 0, 5, 10, 15];

    for (const tick of ticks) {
        context.strokeStyle = "#d9dfd8";
        context.beginPath();
        context.moveTo(left, y(tick));
        context.lineTo(right, y(tick));
        context.stroke();

        context.fillStyle = "#5c6962";
        context.fillText(isEquity ? `$${tick.toLocaleString("en-US")}` : `${tick}%`, 0, y(tick));
    }

    const points = values.map((value, index) => [
        left + index / (values.length - 1) * (right - left),
        y(value),
    ]);

    context.beginPath();
    context.moveTo(left, bottom);
    for (const [x, pointY] of points) context.lineTo(x, pointY);
    context.lineTo(right, bottom);
    context.closePath();
    context.fillStyle = "rgba(20, 84, 64, 0.13)";
    context.fill();

    context.beginPath();
    context.moveTo(...points[0]);
    for (const point of points.slice(1)) context.lineTo(...point);
    context.lineWidth = 2;
    context.strokeStyle = "#145440";
    context.stroke();

    chart.setAttribute("aria-label", isEquity
        ? "Sample account value over time"
        : "Sample cash-flow-adjusted return over time");
}

for (const button of rangeButtons) {
    button.addEventListener("click", () => {
        if (!endInput.value) return;
        startInput.value = dateForRange(endInput.value, button.dataset.range);
        setPressed(rangeButtons, button);
    });
}

for (const input of [startInput, endInput]) {
    input.addEventListener("change", () => setPressed(rangeButtons, null));
}

for (const button of seriesButtons) {
    button.addEventListener("click", () => {
        selectedSeries = button.dataset.series;
        setPressed(seriesButtons, button);
        drawChart();
    });
}

// Open Plaid Link and send its temporary public token to Django.
const plaidForm = document.querySelector("#plaid-link-form");

if (plaidForm) {
    const button = plaidForm.querySelector("button");
    const status = document.querySelector("#plaid-link-status");
    const csrfToken = plaidForm.elements.csrfmiddlewaretoken.value;

    async function postToDjango(url, payload = {}) {
        const response = await fetch(url, {
            method: "POST",
            credentials: "same-origin",
            headers: {
                "Content-Type": "application/json",
                "X-CSRFToken": csrfToken,
            },
            body: JSON.stringify(payload),
        });

        if (response.redirected) {
            throw new Error("Your session expired. Sign in again and retry.");
        }

        const data = await response.json().catch(() => ({}));
        if (!response.ok) {
            throw new Error(data.error || "The brokerage request failed.");
        }
        return data;
    }

    plaidForm.addEventListener("submit", async (event) => {
        event.preventDefault();
        button.disabled = true;
        status.textContent = "Opening Plaid…";

        try {
            if (!window.Plaid) {
                throw new Error("Plaid Link could not load. Reload the page and retry.");
            }

            const { link_token: linkToken } = await postToDjango(
                plaidForm.dataset.linkTokenUrl
            );

            const handler = window.Plaid.create({
                token: linkToken,

                async onSuccess(publicToken) {
                    status.textContent = "Saving your brokerage connection…";
                    try {
                        await postToDjango(plaidForm.dataset.exchangeUrl, {
                            public_token: publicToken,
                        });
                        window.location.reload();
                    } catch (error) {
                        status.textContent = error.message;
                        button.disabled = false;
                    }
                },

                onExit(error) {
                    status.textContent = error ? "Plaid Link ended with an error." : "";
                    button.disabled = false;
                    handler.destroy();
                },
            });

            handler.open();
        } catch (error) {
            status.textContent = error.message;
            button.disabled = false;
        }
    });
}

new ResizeObserver(drawChart).observe(chart);
drawChart();