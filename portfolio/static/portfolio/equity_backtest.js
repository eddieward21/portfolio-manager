const $ = (id) => document.getElementById(id),
  sum = (a) => a.reduce((s, x) => s + x, 0),
  pct = (n) => (n * 100).toFixed(1) + "%",
  usd = (n) => n.toLocaleString("en-US", { style: "currency", currency: "USD", maximumFractionDigits: 0 });
const research = JSON.parse($("research-symbols").textContent);
const sectors = [...new Set(research.map(a => a.sector))];
const assets = research.map(a => ({ ...a, c: sectors.indexOf(a.sector) }));
const colors = ["#145440", "#41957b", "#6688b6", "#d3963f", "#8968a1", "#bb6856", "#908744", "#5096a6"];
const presets = ["No portfolio", "Equal-weight Research"];
const weights = [{}, Object.fromEntries(assets.map(a => [a.s, 100 / assets.length]))];
const portfolioName = r => r.assets ? presets[r.c.base] : "Archived sample";
const methods = ["Historical replay", "Walk-forward", "Monte Carlo"],
  key = "equity-backtests-v1-" + $("equity-backtest").dataset.user,
  screens = ["Universe selection", "Strategy builder", "Portfolio selection", "Capital allocation", "Backtest method"];
let cfg,
  page,
  query = "",
  focusSector = -1,
  current,
  saved = [],
  filterOnly = false;
try {
  const runs = JSON.parse(localStorage.getItem(key) || "[]");
  if (Array.isArray(runs)) saved = runs;
} catch {}
const esc = (s) =>
  String(s)
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;");
const dot = (c) => '<span class="dot" style="background:' + colors[c % colors.length] + '"></span>',
  btn = (t, fn, cl = "") => '<button class="' + cl + '" onclick="' + fn + '">' + t + "</button>";
const opts = (arr, n) =>
  arr
    .map((s, i) => '<option value="' + i + '" ' + (i === n ? "selected" : "") + ">" + esc(s) + "</option>")
    .join("");
const field = (label, k, a) =>
  "<label>" +
  label +
  '<select onchange="cfg.' +
  k +
  '=+this.value;draw()">' +
  opts(a, cfg[k]) +
  "</select></label>";
function fresh(blank = false) {
  cfg = {
    name: "Equity momentum",
    ids: blank ? [] : assets.map((_, i) => i),
    rules: sectors.map(() => 0),
    look: 1,
    frequency: 0,
    cost: 5,
    capital: 100000,
    sizing: 0,
    allocations: [{}, {}, {}],
    period: 1,
    method: 0,
    base: 1,
    share: 1,
  };
  focusSector = -1;
  query = "";
  filterOnly = false;
  current = null;
  go(0);
}
function go(p) {
  page = p;
  $("message").textContent = "";
  draw();
  scrollTo(0, 0);
}
const picked = () => assets.filter((a, i) => cfg.ids.includes(i)),
  groups = () => sectors.map((_, i) => i).filter((c) => picked().some((a) => a.c === c));
function draw() {
  $("total").textContent = saved.length;
  if (page === "library" || page === "result") {
    $("steps").innerHTML = "";
    $("screen").innerHTML = page === "library" ? library() : result();
    return;
  }
  $("steps").innerHTML = screens
    .map(
      (s, i) =>
        "<button " +
        (!cfg.ids.length && i ? "disabled" : "") +
        ' onclick="go(' +
        i +
        ')" class="' +
        (page === i ? "active" : page > i ? "done" : "") +
        '"><i>' +
        (page > i ? "✓" : i + 1) +
        "</i><span>" +
        esc(s) +
        "<small>" +
        ["Choose stocks", "Set sector signals", "Choose a baseline", "Size positions", "Configure the test"][i] +
        "</small></span></button>",
    )
    .join("");
  let gs = groups(),
    n = 0,
    parts = gs.map((c) => {
      let start = n;
      n += (picked().filter((a) => a.c === c).length * 100) / cfg.ids.length;
      return colors[c % colors.length] + " " + start + "% " + n + "%";
    });
  let side =
    "<h2>" +
    (page >= 2 ? "Test summary" : "Your universe") +
    '</h2><div class="ring" style="background:' +
    (n ? "conic-gradient(" + parts.join(",") + ")" : "#edf1eb") +
    '"><div><b>' +
    cfg.ids.length +
    "</b><small>stocks</small></div></div>";
  side +=
    gs
      .map(
        (c) =>
          '<div class="row line"><span>' +
          dot(c) +
          esc(sectors[c]) +
          "</span><b>" +
          picked().filter((a) => a.c === c).length +
          "</b></div>",
      )
      .join("") || "<small>Choose at least one stock.</small>";
  side +=
    '<hr><h3>Selected stocks</h3><p class="muted">' +
    picked()
      .map((a) => esc(a.s))
      .join(" · ") +
    "</p>";
  if (page >= 2)
    side +=
      "<hr><h3>" +
      methods[cfg.method] +
      '</h3><p id="starting-value">' +
      usd(cfg.capital) +
      ' starting value</p><small id="strategy-cost">' +
      pct(share(cfg)) +
      " strategy allocation · " +
      cfg.cost +
      " bps per trade</small>";
  side +=
    '<button class="wide primary" ' +
    (!cfg.ids.length ? "disabled" : "") +
    ' onclick="' +
    (page === screens.length - 1 ? "run()" : "go(" + (page + 1) + ")") +
    '">' +
    ["Build strategy →", "Choose portfolio →", "Allocate capital →", "Choose method →", "Run backtest →"][page] +
    "</button>";
  if (page) side += btn("← Back", "go(" + (page - 1) + ")", "link wide");
  $("screen").innerHTML =
    '<div class="grid"><div>' +
    [universeUI, strategy, portfolio, allocation, setup][page]() +
    "</div><article>" +
    side +
    "</article></div>";
  if (page === 3) refreshAllocation();
  if (!page && assets.length) table();
}
function universeUI() {
  if (!assets.length) return "<article><h2>No stocks in Research</h2></article>";
  return (
    '<article><div class="row"><h2>Choose your universe</h2><div class="pair">' +
    btn("Select all", "cfg.ids=assets.map((_,i)=>i);draw()", "link") +
    btn("Clear", "cfg.ids=[];draw()", "link") +
    '</div></div><p class="muted">Choose sectors or individual stocks. Only stocks saved in Research appear here.</p><div class="picks">' +
    sectors
      .map((s, c) => {
        const total = assets.filter(a => a.c === c).length;
        let n = picked().filter((a) => a.c === c).length;
        return btn(
          '<span class="row"><span>' +
            dot(c) +
            esc(s) +
            "</span><i>" +
            (n === total ? "✓" : n ? "−" : "") +
            "</i></span><small>" +
            n +
            " of " + total + " selected</small>",
          "toggleSector(" + c + ")",
          "pick " + (n ? "active" : ""),
        );
      })
      .join("") +
    '</div><div class="row"><input type="search" value="' +
    esc(query) +
    '" placeholder="Search stocks" aria-label="Search" oninput="query=this.value;table()"><select aria-label="Sector" onchange="focusSector=this.selectedIndex-1;table()">' +
    opts(["All sectors", ...sectors], focusSector + 1) +
    '</select><label><input type="checkbox" ' +
    (filterOnly ? "checked" : "") +
    ' onchange="filterOnly=this.checked;table()"> Selected only</label></div><div class="scroll" style="max-height:398px;margin-top:16px" id="catalog"></div></article>'
  );
}
function toggleSector(c) {
  let ids = assets.map((a, i) => (a.c === c ? i : -1)).filter((i) => i >= 0);
  cfg.ids = ids.every((i) => cfg.ids.includes(i))
    ? cfg.ids.filter((i) => !ids.includes(i))
    : [...new Set([...cfg.ids, ...ids])];
  draw();
}
function toggle(i) {
  let top = $("catalog").scrollTop;
  cfg.ids = cfg.ids.includes(i) ? cfg.ids.filter((j) => j !== i) : [...cfg.ids, i];
  draw();
  $("catalog").scrollTop = top;
}
function table() {
  let rows = assets
    .map((a, i) =>
      (focusSector < 0 || a.c === focusSector) &&
      (!filterOnly || cfg.ids.includes(i)) &&
      (a.s + " " + a.name).toLowerCase().includes(query.trim().toLowerCase())
        ? '<tr><td><label><input type="checkbox" ' +
          (cfg.ids.includes(i) ? "checked" : "") +
          ' onchange="toggle(' +
          i +
          ')"> &nbsp; <b>' +
          esc(a.s) +
          "</b></label></td><td>" +
          esc(a.name) +
          "</td><td>" +
          dot(a.c) +
          esc(sectors[a.c]) +
          "</td></tr>"
        : "",
    )
    .join("");
  $("catalog").innerHTML =
    '<table><thead style="position:sticky;top:0"><tr><th>Symbol</th><th>Company</th><th>Sector</th></tr></thead><tbody>' +
    rows +
    "</tbody></table>" +
    (rows ? "" : "<p>No stocks match these filters.</p>");
}
const ruleNames = (c) => [
  "Momentum · Buy strength",
  "Mean reversion · Buy weakness",
  "Buy and hold",
  "Stay in cash",
];
function strategy() {
  return (
    '<article><h2>Strategy builder</h2><p class="muted">Set position sizes in Capital allocation. Inactive allocations stay in cash.</p><label style="display:block;margin-top:16px">Strategy name<input style="display:block;width:100%" value="' +
    esc(cfg.name) +
    '" maxlength="60" oninput="cfg.name=this.value"></label><div class="fields">' +
    field("Signal lookback", "look", ["1 month", "3 months", "6 months", "12 months"]) +
    field("Rebalance", "frequency", ["Monthly", "Quarterly", "Every 6 months"]) +
    "</div>" +
    groups()
      .map(
        (c) =>
          '<div class="rule"><div><b>' +
          dot(c) +
          esc(sectors[c]) +
          "</b><small>" +
          picked()
            .filter((a) => a.c === c)
            .map((a) => esc(a.s))
            .join(", ") +
          '</small></div><select aria-label="' +
          esc(sectors[c]) +
          ' signal" onchange="cfg.rules[' +
          c +
          ']=+this.value">' +
          opts(ruleNames(c), cfg.rules[c]) +
          "</select></div>",
      )
      .join("") +
    "<hr><small>Strength enters after positive cumulative returns over the lookback. Weakness enters after negative returns. Signals use prior months only. All exposures are long or cash.</small></article>"
  );
}
const share = (c) => (c.base ? [0.1, 0.25, 0.5, 1][c.share] : 1);
function updateSummary() {
  $("starting-value").textContent = usd(cfg.capital) + " starting value";
  $("strategy-cost").textContent = pct(share(cfg)) + " strategy allocation · " + cfg.cost + " bps per trade";
}
const sizingMethods = ["Equal Weight", "Custom Percentage", "Fixed Dollar Amount"];
const budget = c => c.capital * share(c);
const money = n => n.toLocaleString("en-US", {style: "currency", currency: "USD"});

function positionWeights(c) {
  const divisor = c.sizing === 2 ? budget(c) : 100;
  return Object.fromEntries(c.ids.map(i => {
    const amount = c.allocations?.[c.sizing]?.[assets[i].s] ?? 0;
    return [i, c.sizing ? amount / divisor : 1 / c.ids.length];
  }));
}
function allocationError(c) {
  if (!(c.capital >= 1 && c.capital <= 1e9)) return "Check starting capital in Capital allocation.";
  const w = Object.values(positionWeights(c));
  if (w.some(x => !Number.isFinite(x) || x < 0) || sum(w) > 1 + 1e-12)
    return "Enter nonnegative amounts within the strategy budget in Capital allocation.";
  return "";
}
function refreshAllocation() {
  const w = positionWeights(cfg), error = allocationError(cfg);
  updateSummary();
  $("message").textContent = error;
  $("available").textContent = "Strategy capital · " + money(budget(cfg));
  $("remaining").textContent = error ? "" : "Unallocated cash · " + money(budget(cfg) * Math.max(0, 1 - sum(Object.values(w))));
  for (const i of cfg.ids)
    $("amount-" + i).textContent = error ? "—" : money(w[i] * budget(cfg));
}
function allocation() {
  const dollar = cfg.sizing === 2;
  const inputs = cfg.ids.map(i => {
    const symbol = assets[i].s;
    const value = cfg.allocations[cfg.sizing][symbol] ?? 0;
    return `<tr><th>${esc(symbol)}</th><td>` + (cfg.sizing
      ? `<input type="number" aria-label="${esc(symbol)} ${dollar ? 'USD' : '%'}" min="0" step="0.01"
           value="${esc(value)}" oninput="cfg.allocations[cfg.sizing][assets[${i}].s]=Number(this.value);refreshAllocation()">`
      : pct(1 / cfg.ids.length)) + `</td><td id="amount-${i}"></td></tr>`;
  }).join("");
  return `<article><h2>Capital allocation</h2><div class="fields">
    <label>Starting capital · USD<input type="number" min="1" max="1000000000" value="${cfg.capital}"
      oninput="cfg.capital=this.valueAsNumber;refreshAllocation()"></label>` +
    (cfg.base ? field("Allocate to strategy", "share", ["10%", "25%", "50%", "100%"]) : "") +
    field("Allocation method", "sizing", sizingMethods) +
    `</div><h3 id="available"></h3><p>Dollar amounts set initial weights. These weights apply monthly.
    Unallocated and inactive capital stays in cash.</p><div class="scroll"><table>
    <tr><th>Stock</th><th>${dollar ? 'USD' : 'Weight (%)'}</th><th>Initial allocation</th></tr>
    ${inputs}</table></div><p id="remaining"></p></article>`;
}
function setup() {
  return (
    '<article><h2>Backtest method</h2><div class="picks methods">' +
    methods
      .map((m, i) =>
        btn(
          m +
            "<small>" +
            [
              "Replay one synthetic monthly path.",
              "Refit lookback on the prior 12 months every quarter.",
              "Resample 100 paths and show the median ending run.",
            ][i] +
            "</small>",
          "cfg.method=" + i + ";draw()",
          "pick " + (cfg.method === i ? "active" : ""),
        ),
      )
      .join("") +
    '</div><div class="fields">' +
    field("Simulation length", "period", ["1 year", "3 years", "5 years"]) +
    '<label>Trading cost · basis points<input type="number" min="0" max="500" value="' +
    cfg.cost +
    '" oninput="cfg.cost=this.valueAsNumber;updateSummary()"></label></div></article>'
  );
}
function portfolio() {
  const base = weights[cfg.base];
  return (
    '<article><h2>Portfolio selection</h2><div class="fields">' +
    field("Starting portfolio", "base", presets) +
    "</div>" +
    (cfg.base
      ? '<div class="bar">' +
        Object.values(base)
          .map((v, i) => '<span style="width:' + v + "%;background:" + colors[i % colors.length] + '"></span>')
          .join("") +
        '</div><div class="pair">' +
        Object.entries(base)
          .map(([s, v], i) => "<span>" + dot(i) + esc(s) + " " + +v.toFixed(2) + "%</span>")
          .join("") +
        "</div><hr><p>Compare the blended portfolio with the original allocation.</p><small>Both start at the same value. The original allocation rebalances monthly.</small>"
      : "<p>Start entirely in cash. Test the strategy on its own against a flat cash balance.</p>") +
    "</article>"
  );
}
function metrics(path) {
  let peak = 0,
    dd = 0;
  for (let v of path) {
    peak = Math.max(peak, v);
    dd = Math.min(dd, v / peak - 1);
  }
  let ratio = path.at(-1) / path[0];
  return [pct(ratio - 1), pct(ratio ** (12 / (path.length - 1)) - 1), pct(dd), usd(path.at(-1))];
}
function simulate(c) {
  let seed = 871,
    rand = () => (seed = (seed * 16807) % 2147483647) / 2147483647,
    months = [12, 36, 60][c.period],
    freq = [1, 3, 6][c.frequency],
    fraction = share(c),
    weightsById = positionWeights(c);
  // Reserve 24 months for walk-forward scoring and the longest signal lookback.
  const source = Array.from({ length: 84 }, (_, t) => {
    let market = Math.sin(t * 0.37) * 0.018 + (rand() - 0.5) * 0.09;
    return assets.map(() => 0.005 + market + (rand() - 0.5) * 0.13);
  });
  const benchmark = Object.entries(weights[c.base]).map(([s, w]) => [
    assets.findIndex((a) => a.s === s),
    w / 100,
  ]);
  function trial() {
    const series = c.method === 2 ? source.map(() => source[Math.floor(rand() * 84)]) : source;
    const signal = (i, t, l) => {
      let rule = c.rules[assets[i].c];
      if (rule >= 2) return rule === 2;
      let r = 1;
      for (let j = t - l; j < t; j++) r *= 1 + series[j][i];
      return rule === 0 ? r > 1 : r < 1;
    };
    let path = [c.capital],
      ref = [c.capital],
      held = {},
      look = {},
      changes = 0;
    for (let t = 84 - months; t < 84; t++) {
      let b = sum(benchmark.map(([i, w]) => series[t][i] * w)),
        r = 0;
      for (let i of c.ids) {
        const weight = weightsById[i];
        if (!weight) continue;
        if (c.method === 1 && t % 3 === 0) {
          let best = -Infinity;
          for (let l of [1, 3, 6, 12]) {
            let score = 0;
            for (let j = t - 12; j < t; j++) if (signal(i, j, l)) score += series[j][i];
            if (score > best) {
              best = score;
              look[i] = l;
            }
          }
        }
        if (t % freq === 0) {
          let next = signal(i, t, look[i] || [1, 3, 6, 12][c.look]);
          if (next !== !!held[i]) {
            changes++;
            r -= weight * c.cost / 10000;
          }
          held[i] = next;
        }
        if (held[i]) r += weight * series[t][i];
      }
      path.push(path.at(-1) * (1 + b * (1 - fraction) + fraction * r));
      ref.push(ref.at(-1) * (1 + b));
    }
    return { path, ref, changes };
  }
  let runs = Array.from({ length: c.method === 2 ? 100 : 1 }, trial).sort(
    (a, b) => a.path.at(-1) - b.path.at(-1),
  );
  return {
    ...runs[Math.floor(runs.length / 2)],
    band: runs.length > 1 ? [runs[9].path.at(-1), runs[89].path.at(-1)] : null,
    assets, sectors,
    c: structuredClone(c),
    id: Date.now(),
  };
}
function run() {
  const error = allocationError(cfg);
  if (error) {
    go(3);
    return;
  }
  if (!(cfg.capital >= 1 && cfg.capital <= 1e9 && cfg.cost >= 0 && cfg.cost <= 500)) {
    $("message").textContent = "Enter capital between $1 and $1 billion and costs from 0 to 500 bps.";
    return;
  }
  cfg.name = cfg.name.trim() || "Untitled strategy";
  current = simulate(cfg);
  go("result");
}
function chart(r) {
  const vals = [...r.path, ...r.ref],
    low = Math.min(...vals) * 0.98,
    high = Math.max(...vals) * 1.02,
    y = (v) => 224 - ((v - low) * 200) / (high - low),
    x = (i) => 102 + (i * 744) / (r.path.length - 1);
  let svg = '<svg class="chart" viewBox="0 0 860 263" aria-label="Portfolio values in USD" role="img">';
  for (let j = 0; j <= 4; j++) {
    let v = low + ((high - low) * j) / 4;
    svg +=
      '<text text-anchor="end" x="94" y="' +
      (y(v) + 4) +
      '">' +
      usd(v) +
      '</text><path stroke="#d9dfd8" d="M102 ' +
      y(v) +
      'H846"/>';
  }
  for (let i = 0; i < r.path.length; i += (r.path.length - 1) / 4)
    svg += '<text text-anchor="middle" x="' + (x(i) - 8) + '" y="250">M' + i + "</text>";
  for (let arr of [r.ref, r.path])
    svg +=
      '<polyline fill="none" stroke-width="3" stroke="' +
      (arr === r.path ? "#145440" : "#ba813e") +
      '" points="' +
      arr.map((v, i) => x(i) + "," + y(v)).join(" ") +
      '"/>';
  return svg + "</svg>";
}
function result() {
  let r = current,
    c = r.c,
    base = c.base ? portfolioName(r) : "Cash",
    labels = ["Period return", "CAGR", "Max drawdown", "Ending value"],
    m = metrics(r.path),
    b = metrics(r.ref);
  return (
    '<div class="row" style="margin-bottom:16px"><div><h2>' +
    esc(c.name) +
    "</h2><small>Synthetic results · " +
    methods[c.method] +
    " · " +
    (r.path.length - 1) +
    " months · " +
    new Date(r.id).toLocaleString() +
    '</small></div><div class="pair">' +
    (r.assets ? btn("Edit setup", "edit()") : "") +
    (saved.some((a) => a.id === r.id)
      ? btn("View saved results", "go('library')", "primary")
      : btn("Save results", "saveRun()", "primary")) +
    '</div></div><div class="metrics">' +
    labels
      .map(
        (l, i) =>
          "<div><small>" +
          l +
          '</small><b class="' +
          (i === 2 ? "red" : "green") +
          '">' +
          m[i] +
          "</b><small>Baseline " +
          b[i] +
          "</small></div>",
      )
      .join("") +
    "</div>" +
    '<div class="grid"><article><div class="row"><h2>Portfolio growth</h2><div class="pair"><span>' +
    dot(0) +
    (c.base ? "Blended" : "Strategy") +
    "</span><span>" +
    dot(3) +
    base +
    '</span></div></div><div class="scroll">' +
    chart(r) +
    "</div><small>Months since start · " +
    r.changes +
    " position changes · " +
    c.cost +
    " bps per entry or exit</small>" +
    (r.band
      ? "<p>100 paths · 10th–90th percentile ending values " + r.band.map(usd).join(" – ") + "</p>"
      : "") +
    "</article>" +
    "<article><h2>Run details</h2><p>" +
    pct(share(c)) +
    " strategy · " + sizingMethods[c.sizing ?? 0] + " · " +
    usd(c.capital) +
    "</p><small>" +
    ["Monthly", "Quarterly", "Semiannual"][c.frequency] +
    " signals · " +
    (c.method === 1 ? "Adaptive" : [1, 3, 6, 12][c.look] + "M") +
    " lookback</small><hr>" +
    (r.sectors || [])
      .map((s, i) => {
        let a = c.ids.filter((j) => r.assets[j].c === i);
        return a.length
          ? "<p>" +
              dot(i) +
              "<b>" +
              a.map((j) => esc(r.assets[j].s)).join(", ") +
              "</b><br><small>" +
              ruleNames(i)[c.rules[i]] +
              "</small></p>"
          : "";
      })
      .join("") +
    "</article></div><article><small>Illustration only. Monthly target weights, costs on signal changes, zero cash yield. Walk-forward chooses the strongest prior signal lookback each quarter.</small></article>"
  );
}
function library() {
  return (
    '<article><div class="row"><h2>Saved results</h2>' +
    btn("← Return", current ? "go('result')" : "go(0)", "link") +
    '</div><p class="muted">Compare runs saved in this browser. Open a result to view its chart and original settings.</p><hr>' +
    (saved.length
      ? '<div class="scroll"><table><tr><th>Strategy</th><th>Method</th><th>Portfolio</th><th>Return</th><th>CAGR</th><th>Drawdown</th><th>Ending value</th><th></th></tr>' +
        saved
          .map(
            (r, i) =>
              "<tr><td><b>" +
              esc(r.c.name) +
              "</b><br><small>" +
              new Date(r.id).toLocaleString() +
              "</small></td><td>" +
              methods[r.c.method] +
              " · " +
              (r.path.length - 1) +
              "M</td><td>" +
              portfolioName(r) +
              "</td>" +
              metrics(r.path)
                .map((v) => "<td>" + v + "</td>")
                .join("") +
              "<td>" +
              btn("Open", "openRun(" + i + ")", "primary") +
              " " +
              btn("Delete", "removeRun(" + i + ")", "link") +
              "</td></tr>",
          )
          .join("") +
        "</table></div>"
      : "No saved runs yet. Run a test and select Save results.") +
    "</article>"
  );
}
function persist(next) {
  try {
    localStorage.setItem(key, JSON.stringify(next));
    saved = next;
    draw();
    return true;
  } catch {
    $("message").textContent = "Could not save. Check browser storage permissions or available space.";
  }
}
function saveRun() {
  if (persist([current, ...saved]))
    $("message").textContent = "Saved to this browser. Open Saved results to compare runs.";
}
function openRun(i) {
  current = saved[i];
  go("result");
}
function edit() {
  cfg = structuredClone(current.c);
  cfg.sizing ??= 0;
  cfg.allocations ??= [{}, {}, {}];
  const selected = new Set(cfg.ids.map(i => current.assets[i].s));
  cfg.ids = assets.flatMap((a, i) => selected.has(a.s) ? [i] : []);
  cfg.rules = sectors.map(s => current.c.rules[current.sectors.indexOf(s)] ?? 0);
  focusSector = -1;
  filterOnly = false;
  query = "";
  current = null;
  go(0);
}
function removeRun(i) {
  if (confirm("Delete this saved result?")) persist(saved.filter((_, j) => j !== i));
}
$("library").onclick = () => go("library");
$("new").onclick = () => fresh(true);
fresh();
