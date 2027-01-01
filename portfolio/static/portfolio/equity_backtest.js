const $ = (id) => document.getElementById(id),
  sum = (a) => a.reduce((s, x) => s + x, 0),
  pct = (n) => (n * 100).toFixed(1) + "%",
  usd = (n) => n.toLocaleString("en-US", { style: "currency", currency: "USD", maximumFractionDigits: 0 });
const research = JSON.parse($("research-symbols").textContent);
const sectors = [...new Set(research.map(a => a.sector))];
const assets = research.map(a => ({ ...a, c: sectors.indexOf(a.sector) }));
const colors = ["var(--green)", "#41957b", "#6688b6", "#d3963f", "#8968a1", "#bb6856", "#908744", "#5096a6"];
const presets = ["No portfolio", "Equal-weight Research"];
const weights = [{}, Object.fromEntries(assets.map(a => [a.s, 100 / assets.length]))];
const portfolioName = r => r.assets ? esc(r.c.label || presets[r.c.base]) : "Archived sample";
const ROLLING = 3, STRESS = 4;
const spans = [1, 3, 6, 12];
const scenarios = [
  {name:"COVID-19 selloff · Feb–Mar 2020", end:"2020-03", months:2},
  {name:"COVID-19 recovery · Apr–Dec 2020", end:"2020-12", months:9},
  {name:"Rate hikes · Jan–Dec 2022", end:"2022-12", months:12},
  {name:"Regional banking stress · Mar–May 2023", end:"2023-05", months:3},
  {name:"Tariff volatility · Mar–Apr 2025", end:"2025-04", months:2},
  {name:"Financial crisis · Jan–Dec 2008", end:"2008-12", months:12},
];
const methods = ["Historical replay", "Walk-forward", "Monte Carlo", "Rolling window", "Stress test"],
  key = "equity-backtests-v1-" + $("equity-backtest").dataset.user,
  screens = ["Portfolio selection", "Universe selection", "Capital allocation", "Strategy builder", "Risk management", "Backtest method"];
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
  (n == null ? '<option value="" disabled selected>Choose…</option>' : "") + arr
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
const defaultCapital = 100_000;
const noPortfolio = -1; // Keep saved portfolio IDs stable.
function fresh() {
  cfg = {
    risk: defaultRisk(), name: "", ids: [], rules: sectors.map(() => null), allocations: [{}, {}, {}],
    end: $("equity-backtest").dataset.end, strategyCapital: 10_000, indexFund: 0, rebalance: 0,
    look: 1, frequency: 0, sizing: 0, period: 1, cost: 5, // 3 months, monthly, equal weight, 3 years, 5 bps
  };
  setSource(noPortfolio, 0);
  focusSector = -1;
  query = "";
  filterOnly = false;
  current = null;
  go(0);
}
function ready(step) {
  switch (step) {
    case 0: return cfg.kind === 2 ? !!cfg.sourceKey : cfg.kind != null && validCapital(cfg) && validMix();
    case 1: return cfg.ids.length > 0;
    case 2: return !allocationError(cfg);
    case 3: return !!cfg.name.trim() && cfg.look != null && cfg.frequency != null &&
      groups().every(i => cfg.rules[i] != null);
    case 4: return !riskError(cfg);
    case 5: return cfg.method != null && Number.isFinite(cfg.cost) &&
      (cfg.method === STRESS ? !!scenarios[cfg.event] : !!cfg.end && cfg.period != null) &&
      cfg.cost >= 0 && cfg.cost <= 500;
  }
}
function updateNavigation() {
  $("advance").disabled = !ready(page);
  const next = $("steps").children[page + 1];
  if (next) next.disabled = !ready(page);
}
function go(p) {
  if (typeof p === "number" && p > 0 &&
      (p > page + 1 || !screens.slice(0, p).every((_, i) => ready(i)))) return;
  if (p === "result") chartMode = "value";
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
        (i > page + 1 || (i > page && !ready(page)) ? "disabled" : "") +
        ' onclick="go(' +
        i +
        ')" class="' +
        (page === i ? "active" : page > i ? "done" : "") +
        '"><i>' +
        (page > i ? "✓" : i + 1) +
        "</i><span>" +
        esc(s) +
        "<small>" +
        ["Choose a baseline", "Choose stocks", "Size positions", "Set sector signals", "Set daily limits", "Configure the test"][i] +
        "</small></span></button>",
    )
    .join("");
  let side = page === 0
    ? '<div id="preview">' + preview() + '</div>'
    : page === 1 ? universeSummary()
    : preview() + '<h2>Test summary</h2><div id="strategy-mix"></div>';
  if (page >= 2)
    side +=
      "<hr><h3>" +
      (methods[cfg.method] || "Test settings") +
      '</h3><p id="starting-value"></p><small id="strategy-cost"></small>';
  side +=
    '<button id="advance" class="wide primary" ' +
    ' onclick="' +
    (page === screens.length - 1 ? "run()" : "go(" + (page + 1) + ")") +
    '">' +
    ["Choose stocks →", "Allocate capital →", "Build strategy →", "Set risk limits →", "Choose method →", "Run backtest →"][page] +
    "</button>";
  if (page) side += btn("← Back", "go(" + (page - 1) + ")", "link wide");
  $("screen").innerHTML =
    '<div class="grid"><div>' +
    [portfolio, universeUI, allocation, strategy, riskSettings, setup][page]() +
    "</div><article>" +
    side +
    "</article></div>";
  if (page === 2) refreshAllocation();
  else if (page >= 2) updateSummary();
  else updateNavigation();
  if (page === 1 && assets.length) table();
}
function universeSummary() {
  let gs = groups(),
    n = 0,
    parts = gs.map((c) => {
      let start = n;
      n += (picked().filter((a) => a.c === c).length * 100) / cfg.ids.length;
      return colors[c % colors.length] + " " + start + "% " + n + "%";
    });
  let side =
    "<h2>Your universe" +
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
  return side;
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
    '" maxlength="60" oninput="cfg.name=this.value;updateNavigation()"></label><div class="fields">' +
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
          ']=+this.value;updateNavigation()">' +
          opts(ruleNames(c), cfg.rules[c]) +
          "</select></div>",
      )
      .join("") +
    "<hr><small>Strength enters after positive cumulative returns over the lookback. Weakness enters after negative returns. Signals use prior months only. All exposures are long or cash.</small></article>"
  );
}
const budget = c => c.strategyCapital;
const validBudget = c => Number.isFinite(budget(c)) && budget(c) > 0;
const combinedCapital = c => c.capital + budget(c);
function share(c, total = combinedCapital(c)) {
  if (c.strategyCapital !== undefined) return budget(c) / total;
  // Older saved runs stored the selected percentage as an index.
  return [0.1, 0.25, 0.5, 1][c.funding ?? (c.base ? c.share : 3)];
}
function strategyMix(weights) {
  const rows = cfg.ids.filter(i => weights[i] > 0).map(i => [assets[i].s, weights[i]]);
  const count = rows.length;
  const cash = 1 - sum(Object.values(weights));
  if (cash > 1e-12) rows.push(["Unallocated cash", cash]);
  let end = 0;
  const stops = rows.map(([,w], i) => {
    const start = end;
    end += w * 100;
    return colors[i % colors.length] + " " + start + "% " + end + "%";
  });
  const lines = rows.map(([name,w], i) =>
    `<div class="row line"><span>${dot(i)}${esc(name)}</span><b>${money(w * budget(cfg))}</b></div>`);
  return `<small>Strategy allocation</small><div class="ring" style="background:conic-gradient(${stops})">
    <div><b>${count}</b><small>${count === 1 ? "stock" : "stocks"}</small></div></div>
    <div class="mix-list">${lines.join("")}</div>`;
}
function updateSummary(error = allocationError(cfg), weights = error ? {} : positionWeights(cfg)) {
  updateNavigation();
  $("strategy-mix").innerHTML = error ? "Check the strategy allocation." : strategyMix(weights);
  if (cfg.kind === 2 && cfg.capital == null) {
    $("starting-value").textContent = "Historical value determined at run time";
    $("strategy-cost").textContent = validBudget(cfg) ? money(budget(cfg)) + " strategy" : "";
    return;
  }
  $("starting-value").textContent = validBudget(cfg) ? money(combinedCapital(cfg)) + (cfg.kind === noPortfolio ? " strategy starting value" : " combined starting value") : "";
  $("strategy-cost").textContent = [
    cfg.kind === noPortfolio ? "" : money(cfg.capital) + " baseline",
    cfg.kind !== noPortfolio && validBudget(cfg) ? money(budget(cfg)) + " strategy (" + pct(share(cfg)) + ")" : "",
    Number.isFinite(cfg.cost) ? cfg.cost + " bps per trade" : "",
  ].filter(Boolean).join(" · ");
}
const sizingMethods = ["Equal Weight", "Custom Percentage", "Fixed Dollar Amount"];
const money = n => n.toLocaleString("en-US", {style: "currency", currency: "USD"});

function positionWeights(c) {
  const divisor = c.sizing === 2 ? budget(c) : 100;
  return Object.fromEntries(c.ids.map(i => {
    const amount = c.allocations?.[c.sizing]?.[assets[i].s] ?? 0;
    return [i, c.sizing ? amount / divisor : 1 / c.ids.length];
  }));
}
function validCapital(c) {
  if (c.kind === noPortfolio) return c.capital === 0;
  return Number.isFinite(c.capital) && c.capital > 0 &&
    (c.kind < 3 || (c.capital >= 1 && c.capital <= 1e9));
}
function allocationError(c) {
  if (c.kind !== 2 && !validCapital(c)) return "Check portfolio value in Portfolio selection.";
  if (!validBudget(c)) return "Enter strategy capital above zero.";
  if (c.sizing == null) return "Complete the allocation settings.";
  if (c.sizing && c.ids.some(i => c.allocations[c.sizing][assets[i].s] == null))
    return "Enter each allocation, including zero for stocks held in cash.";
  const w = Object.values(positionWeights(c));
  if (w.some(x => !Number.isFinite(x) || x < 0) || sum(w) > 1 + 1e-12)
    return "Enter nonnegative amounts within the strategy budget in Capital allocation.";
  return "";
}
function refreshAllocation() {
  const error = allocationError(cfg), w = error ? {} : positionWeights(cfg);
  updateSummary(error, w);
  $("message").textContent = error;
  $("remaining").textContent = error ? "" : "Unallocated cash · " + money(budget(cfg) * Math.max(0, 1 - sum(Object.values(w))));
  if (cfg.sizing == null) return;
  for (const i of cfg.ids)
    $("amount-" + i).textContent = error ? "—" : money(w[i] * budget(cfg));
}
function allocation() {
  const dollar = cfg.sizing === 2;
  const inputs = cfg.sizing == null ? "" : cfg.ids.map(i => {
    const symbol = assets[i].s;
    const value = cfg.allocations[cfg.sizing][symbol] ?? "";
    return `<tr><th>${esc(symbol)}</th><td>` + (cfg.sizing
      ? `<input type="number" aria-label="${esc(symbol)} ${dollar ? 'USD' : '%'}" min="0" step="0.01"
           value="${esc(value)}" oninput="cfg.allocations[cfg.sizing][assets[${i}].s]=this.value ? this.valueAsNumber : null;refreshAllocation()">`
      : pct(1 / cfg.ids.length)) + `</td><td id="amount-${i}"></td></tr>`;
  }).join("");
  return `<article><h2>Capital allocation</h2><div class="fields">` +
    `<label>${cfg.kind === noPortfolio ? "Strategy" : "Additional strategy"} capital · USD<input type="number" min="0.01" step="0.01"
      value="${cfg.strategyCapital ?? ""}" required
      oninput="cfg.strategyCapital=this.value ? this.valueAsNumber : null;refreshAllocation()"></label>` +
    field("Allocation method", "sizing", sizingMethods) +
    `</div><div class="scroll"><table>
    <tr><th>Stock</th><th>${dollar ? 'USD' : '% of strategy'}</th><th>Initial allocation</th></tr>
    ${inputs}</table></div><p id="remaining"></p></article>`;
}
function setup() {
  cfg.event ??= 0;
  cfg.span ??= 0;
  cfg.reset ??= 0;
  const periodFields = cfg.method === STRESS
    ? field("Historical event", "event", scenarios.map(s => s.name))
    : `<label>End month (completed)<input type="month" max="${$("equity-backtest").dataset.end}" value="${esc(cfg.end)}"
      onchange="cfg.end=this.value;updateSummary()"></label>` +
      field("History length", "period", ["1 year", "3 years", "5 years"]);
  return (
    '<article><h2>Backtest method</h2>' +
    (cfg.risk.enabled ? '<p>Daily risk limits enabled · orders execute at the following close.</p>' : '') +
    '<div class="picks methods">' +
    methods
      .map((m, i) =>
        btn(
          m +
            "<small>" +
            [
              "Replay observed month-end returns.",
              "Refit lookback on the prior 12 months every quarter.",
              "Bootstrap 100 paths from observed months.",
              "Compare returns over windows that advance one month at a time.",
              "Replay a historical shock using month-end prices. Intramonth losses are excluded.",
            ][i] +
            "</small>",
          "cfg.method=" + i + ";draw()",
          "pick " + (cfg.method === i ? "active" : ""),
        ),
      )
      .join("") +
    '</div><div class="fields">' +
    periodFields +
    (cfg.method === ROLLING ?
      field("Window length", "span", ["1 month", "3 months", "6 months", "12 months"]) +
      field("Positions", "reset", ["Carry forward", "Restart each window"]) : "") +
    '<label>Trading cost · basis points<input type="number" min="0" max="500" value="' +
    (cfg.cost ?? "") +
    '" oninput="cfg.cost=this.value ? this.valueAsNumber : null;updateSummary()"></label></div></article>'
  );
}
const cards = [
  ["No portfolio", "Backtest the strategy alone", "", "M3 18L9 12L13 16L21 6M15 6H21V12"],
  ["Current portfolio", "Replay today’s holdings", "Account scope", "M3 8L12 3L21 8V10H3ZM5 12V18M10 12V18M14 12V18M19 12V18M3 21H21"],
  ["Paper portfolio", "Use simulated positions", "Paper account", "M5 3H15L20 8V21H5ZM14 3V9H20M8 17L11 13L14 15L17 11"],
  ["Historical portfolio", "Use holdings at the test start", "Account", "M3 5H21V21H3ZM3 10H21M8 3V7M16 3V7M8 15H12"],
  ["Model portfolio", "Use a preset allocation", "Portfolio model", "M3 19V12H7V19ZM10 19V5H14V19ZM17 19V9H21V19Z"],
  ["Saved or custom", "Load or edit a mix", "Saved allocation", "M5 3H19V21L12 16L5 21Z"],
  ["Cash only", "Keep a cash baseline", "Cash balance", "M2 5H22V19H2ZM9 12A3 3 0 1 0 15 12A3 3 0 1 0 9 12M6 12H6.1M18 12H18.1"]];
const indexes = ["Starting portfolio only", "S&P 500 · SPY", "Nasdaq-100 · QQQ", "US total market · VTI", "Global equities · VT", "Treasury bills · BIL"];
const intervals = ["Monthly", "Quarterly", "Annually", "Buy and hold"];
const basket = ["VTI", "VXUS", "BND", "GLD", "Cash"];
const sources = [
  ...JSON.parse($("backtest-sources")?.textContent || "[[],[],[]]"),
  [{name:"Classic 60/40", weights:{VTI:60,BND:40}},
   {name:"Three-fund portfolio", weights:{VTI:60,VXUS:20,BND:20}},
   {name:presets[1], weights:weights[1]}],
  [{name:"Custom weights", weights:{VTI:50,VXUS:15,BND:25,GLD:5,Cash:5}}],
  [{name:"Cash only", weights:{Cash:100}}],
];
function choices(i) {
  if (i === noPortfolio) return [];
  if (i === 2) {
    const accounts = new Map(sources[2].map(s => [s.account_id, {key:s.account_id, name:s.account_name}]));
    return [...accounts.values()];
  }
  return i === 4 ? sources[i].concat(saved.filter(r => r.c.kind === 4).map(r =>
    ({name:r.c.name, weights:r.c.mix}))) : sources[i];
}
function selectSource(kind, index = 0) {
  setSource(kind, index);
  draw();
}
function setSource(kind, index) {
  if (cfg.kind >= 3) cfg.manualCapital = cfg.capital;
  if (kind === noPortfolio) {
    cfg.risk.scope = cfg.risk.target = 0;
    cfg.sectorMap = {};
    Object.assign(cfg, {kind, capital:0, mix:{}, label:"No portfolio", base:0, sourceKey:null});
    return;
  }
  const item = choices(kind)[index];
  if (kind === 2) {
    Object.assign(cfg, {kind, index, sourceKey:item?.key, base:1, mix:null, capital:null, label:item?.name});
    return;
  }
  cfg.capital = kind >= 3 ? cfg.manualCapital ?? defaultCapital : item ? Number(item.capital) : null;
  Object.assign(cfg, {kind, index, sourceKey:item?.key, base:kind === 5 ? 0 : 1,
    sectorMap:item?.sectors, mix:item && {...item.weights}, label:item?.name});
}
function validMix() {
  if (cfg.kind === noPortfolio) return true;
  const values = Object.values(cfg.mix || {});
  return values.every(v => Number.isFinite(v) && v >= 0) && Math.abs(sum(values)-100) < 1e-7;
}
function preview() {
  if (cfg.kind === noPortfolio) return `<h2>No portfolio</h2><p>Baseline · $0.00</p>
    <small>Only strategy capital is invested.</small>${cfg.indexFund ? "<hr>Benchmark · " + indexes[cfg.indexFund] : ""}<hr>`;
  if (cfg.kind == null) return "<h2>Portfolio preview</h2><p>Choose a starting portfolio.</p>";
  if (cfg.kind === 2 && cfg.sourceKey) return `<h2>Historical portfolio</h2><h3>${esc(cfg.label)}</h3>
    <p>Use the closing holdings and balance at the start of the Step 6 window. Later trades and deposits are excluded.</p>`;
  if (!cfg.mix) return `<p>${cfg.kind===0 ? "No complete USD valuation available for today." : "No complete USD holdings available for this source."}</p>`;
  if (!validMix()) return "<p>Enter nonnegative weights totaling 100%.</p>";
  const rows = Object.entries(cfg.mix).filter(([,w]) => w).sort((a,b) => b[1]-a[1]);
  const valued = validCapital(cfg);
  const stops = [];
  let end = 0;
  const lines = rows.map(([s,w],i) => {
    stops.push(colors[i%colors.length]+" "+end+"% "+(end+=w)+"%");
    return `<div class="row line"><span>${dot(i%colors.length)}${esc(s)}</span><b>${pct(w/100)} ${valued?money(w*cfg.capital/100):""}</b></div>`;
  }).join("");
  return `<h2>Portfolio preview</h2><div class="ring" style="background:conic-gradient(${stops})">
    <div><b>${rows.length}</b><small>Holdings</small></div></div><h3>${esc(cfg.label)}</h3>
    <small>Starting portfolio · ${valued ? money(cfg.capital) : "—"}</small>
    <div class="mix-list">${lines}</div><hr>Benchmark · ${indexes[cfg.indexFund]}<hr>`;
}
function changeWeight(symbol, input) {
  cfg.mix[symbol] = input.value === "" ? null : input.valueAsNumber;
  refreshPreview();
}
function refreshPreview() {
  $("preview").innerHTML = preview();
  updateNavigation();
}
function portfolio() {
  const k = cfg.kind, items = k == null ? [] : choices(k);
  const cardList = cards.map(([title,desc,,path],i) =>
    `<button class="pick" aria-pressed="${k===i-1}" onclick="selectSource(${i-1})">
    <svg width="23" height="23" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7"><path d="${path}"/></svg>
    ${title}<small>${desc}</small></button>`).join("");
  const settings = !items.length ? "" : `<div class="fields">
    <label>${cards[k+1][2]}<select onchange="selectSource(${k},+this.value)">${opts(items.map(x=>x.name),cfg.index)}</select></label>
    ${k===5?"":field("Portfolio rebalancing","rebalance",intervals)}</div>`;
  const custom = k!==4 ? "" : '<div class="fields">'+basket.map(s=>
    `<label>${s} %<input type="number" min="0" max="100" step="any" value="${esc(cfg.mix[s]??"")}" oninput="changeWeight('${s}',this)"></label>`).join("")+"</div>";
  const notes = ["Using today's holdings can introduce hindsight bias.","Simulated account holdings only.",
    "The run requires a dated starting close. Reconstructed holdings are labelled in results.",
    "Target weights apply to the capital outside the strategy.","Save a run to reuse its custom weights.","Unused capital earns zero interest."];
  const raw = k === noPortfolio;
  const locked = k != null && k < 3;
  return `<article><h2>Portfolio selection</h2>
    <div class="fields"><label>Portfolio value · USD
      <input type="number" step="any" value="${cfg.capital ?? ""}" ${locked ? "readonly" : 'required min="1" max="1000000000"'}
        oninput="cfg.capital=this.value ? this.valueAsNumber : null;refreshPreview()">
      <small>${raw ? "Enter strategy capital in Step 3." : k===2 ? "Loaded at the start of the test window." : locked ? "Set by the selected account valuation." : "Enter $1 to $1,000,000,000."}</small>
    </label></div><p>Choose a baseline for the capital outside your strategy.</p>
    <div class="portfolio-cards">${cardList}</div>${settings}${custom}
    ${k==null || raw?"":'<p class="portfolio-note">'+notes[k]+'</p>'}</article>
    <article><h2>Performance benchmark</h2><p>Uses the same adjusted month-end prices. This does not change positions.</p>
    ${field("Compare with","indexFund",raw ? ["No benchmark", ...indexes.slice(1)] : indexes)}</article>`;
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
const windowMonths = c => c.method === STRESS ? scenarios[c.event].months : [12, 36, 60][c.period];
const endMonth = c => c.method === STRESS ? scenarios[c.event].end : c.end;
const benchmark = c => c.indexFund ? indexes[c.indexFund].split(" · ")[1] : null;
async function resolveBaseline(c) {
  const query = new URLSearchParams({end:endMonth(c), months:windowMonths(c)});
  const response = await fetch($("equity-backtest").dataset.start + "?" + query);
  const data = await response.json();
  if (!response.ok) throw new Error(data.error);
  const matches = sources[2].filter(s => s.account_id === c.sourceKey &&
    s.session === data.start && ["confirmed", "estimated"].includes(s.status));
  const snapshot = matches.find(s => s.status === "confirmed") || matches[0];
  if (!snapshot) throw new Error("No confirmed or reconstructed closing holdings for " +
    c.label + " on " + data.start + ". Change the period or select Current portfolio.");
  Object.assign(c, {capital:Number(snapshot.capital), sectorMap:snapshot.sectors, mix:snapshot.weights, session:data.start,
    label:snapshot.account_name + " · " + data.start + " · " +
      (snapshot.status === "estimated" ? "Reconstructed" : "Confirmed")});
}
async function loadHistory(c) {
  const length = windowMonths(c), weights = positionWeights(c);
  const symbols = new Set(Object.keys(c.mix).filter(s => c.mix[s] && s !== "Cash"));
  if (benchmark(c)) symbols.add(benchmark(c));
  const signals = new Set();
  for (const i of c.ids) {
    if (!weights[i]) continue;
    symbols.add(assets[i].s);
    if (c.rules[assets[i].c] < 2) signals.add(assets[i].s);
  }
  const warmup = signals.size ? (c.method === 1 ? 24 : [1,3,6,12][c.look]) : 0;
  const columns = new Map(), pending = [...symbols];
  const dailyColumns = new Map();
  const strict = c.risk.enabled && (c.risk.limits[3].active || c.risk.limits[4].active);
  let priorCount = 252;
  let dates, sessions;
  async function worker() {
    while (pending.length) {
      const symbol = pending.shift();
      const months = length + (signals.has(symbol) ? warmup : 0);
      const query = new URLSearchParams({symbol, months, end:endMonth(c)});
      query.set("daily",strict ? "252" : "optional");
      query.set("period",length);
      const response = await fetch($("equity-backtest").dataset.returns + "?" + query);
      if (!response.headers.get("content-type")?.includes("application/json"))
        throw new Error("Check your session and retry.");
      const data = await response.json();
      if (!response.ok) throw new Error(data.error);
      {
        const start = data.sessions.indexOf(data.dates.at(-length-1));
        const days = data.sessions.slice(start);
        if (start < (strict ? 252 : 0) || data.daily.length !== data.sessions.length-1 ||
            data.daily.some(v=>!Number.isFinite(v) || v<=-1) || (sessions && sessions.join()!==days.join()))
          throw new Error("Incomplete daily history for " + symbol);
        sessions = days;
        priorCount = Math.min(priorCount,start);
        dailyColumns.set(symbol,data.daily);
      }
      const closes = data.dates.slice(-length - 1);
      if (data.returns.length !== months || closes.length !== length + 1 ||
          data.returns.some(x => !Number.isFinite(x)) || (dates && dates.join() !== closes.join()))
        throw new Error("Incomplete or misaligned prices for " + symbol);
      dates = closes;
      columns.set(symbol, data.returns);
    }
  }
  try {
    await Promise.all([worker(), worker(), worker()]);
  } catch (error) {
    pending.length = 0;
    throw error;
  }

  const names = [...symbols];
  const groups = names.map(s=>assets.find(a=>a.s===s)?.sector || c.sectorMap?.[s] || "Unclassified");
  // Align to the shortest contiguous prehistory, including signals with longer lookbacks.
  const count = priorCount + sessions.length - 1;
  const aligned = names.map(s=>dailyColumns.get(s).slice(-count));
  const row = i => aligned.map(column=>column[i]);
  const prior = Array.from({length:priorCount},(_,i)=>row(i));
  const blocks = dates.slice(1).map(()=>[]);
  let month = 0;
  sessions.slice(1).forEach((date,i)=>{
    blocks[month].push({date,moves:row(i+priorCount)});
    if (date===dates[month+1]) month++;
  });
  if (month!==length) throw new Error("Daily sessions do not match month ends.");
  return {columns, dates, warmup, blocks, symbols:names, prior, groups, weightsById:weights};
}
function simulate(c, data) {
  const {columns, dates, warmup} = data;
  let seed = 871;
  const rand = () => (seed = (seed * 16807) % 2147483647) / 2147483647;
  const months = windowMonths(c), freq = [1,3,6][c.frequency];
  const weightsById = data.weightsById;
  function trial(offset = 0, duration = months, record = c.method !== 2, replay = null) {
    // Resample whole months together. Never draw from before the requested sample.
    const order = replay || Array.from({length: duration + warmup}, (_, t) =>
      c.method === 2 ? Math.floor(rand() * months) : offset + t - warmup);
    // Columns end on the same date but may have different lookback lengths.
    const move = (symbol,t) => symbol === "Cash" ? 0 : columns.get(symbol).at(order[t] - months);
    const stock = (i,t) => move(assets[i].s,t);
    const signal = (i, t, l) => {
      let rule = c.rules[assets[i].c];
      if (rule >= 2) return rule === 2;
      let r = 1;
      for (let j = t - l; j < t; j++) r *= 1 + stock(i,j);
      return rule === 0 ? r > 1 : r < 1;
    };
    const held = {}, look = {};
    const signals = [];
    for (let t = warmup; t < duration + warmup; t++) {
      for (let i of c.ids) {
        const weight = weightsById[i];
        if (!weight) continue;
        if (c.method === 1 && c.rules[assets[i].c] < 2 && (t - warmup) % 3 === 0) {
          let best = -Infinity;
          for (let l of [1, 3, 6, 12]) {
            let score = 0;
            for (let j = t - 12; j < t; j++) if (signal(i, j, l)) score += stock(i,j);
            if (score > best) {
              best = score;
              look[i] = l;
            }
          }
        }
        if ((t - warmup) % freq === 0) {
          held[i] = signal(i,t,look[i] || spans[c.look]);
        }
      }
      signals.push({...held});
    }
    const run = dailyTrial(c,data,order,signals,record);
    return c.method === 2 && !record ? {path:run.path,order} : run;
  }
  return c.method === 2 ? dailyBootstrap(trial).then(results) : results([trial()]);

  function results(runs) {
    runs.sort((a,b)=>a.path.at(-1)-b.path.at(-1));
    const median = runs[Math.floor(runs.length / 2)];
    const main = median.order ? trial(0,months,true,median.order) : median;
    let windows;
    if (c.method === ROLLING) {
      const width = spans[c.span];
      windows = Array.from({length:months - width + 1}, (_, i) => {
        const sample = c.reset ? trial(i, width, false) : main;
        const start = c.reset ? 0 : i;
        const gain = path => path ? path[start + width] / path[start] - 1 : null;
        return {strategy:gain(sample.standalone || sample.path), combined:gain(sample.path),
          baseline:gain(sample.original), benchmark:gain(sample.ref)};
      });
    }
    return {
      ...main, windows,
      band: runs.length > 1 ? [runs[9].path.at(-1), runs[89].path.at(-1)] : null,
      assets, sectors, dates,
      c: structuredClone(c),
      id: Date.now(),
    };
  }
}
async function run() {
  if (page !== screens.length - 1 || !screens.every((_, i) => ready(i))) return;
  cfg.name = cfg.name.trim();
  const config = structuredClone(cfg), screen = $("equity-backtest");
  screen.inert = true;
  $("message").textContent = "Loading daily prices and calculating risk…";
  try {
    if (config.kind === 2) await resolveBaseline(config);
    const data = await loadHistory(config);
    if (config.kind === 2 && data.dates[0] !== config.session)
      throw new Error("Closing holdings do not match the return window.");
    current = await simulate(config, data);
    go("result");
  } catch (error) {
    $("message").textContent = error.message;
  } finally {
    screen.inert = false;
  }
}
const dataLabel = r => !r.dates ? "Legacy synthetic" :
  (r.c.method === 2 ? "Bootstrap sample " : "Historical prices ") + esc(r.dates[0]) + " – " + esc(r.dates.at(-1));
let chartMode = "value";
function chartLines(r, mode) {
  const total = r.path[0], c = r.c;
  const lines = [];
  function add(label, color, values, start = values[0]) {
    if (!start) return;
    const scale = (mode === "normalized" ? total : start) / values[0];
    const points = values.map(v => mode === "return" ? v / values[0] - 1 : v * scale);
    lines.push({label, color, points});
  }
  add(c.kind === noPortfolio ? "Strategy only" : "Combined", 0, r.path);
  if (r.original && r.standalone) {
    // Earlier saved runs stored both components at the combined scale.
    const strategy = r.funded ? r.standalone[0] : total * share(c, total);
    add(portfolioName(r), 3, r.original, r.funded ? r.original[0] : total - strategy);
    add("Strategy only", 4, r.standalone, strategy);
  }
  if (r.ref && (c.indexFund || !r.original)) add(c.indexFund ? indexes[c.indexFund] : "Reference", 2, r.ref);
  return lines;
}
const markerColors = {Monitor:"#be850d", Restrict:"#de6e19", Liquidate:"#b33131", Recovery:"#168054"};

function dailyLines(run,mode) {
  const rows = run.dailyHistory;
  if (!rows?.length) return chartLines(run,mode);
  return chartLines({...run,
    path:rows.map(d=>(d.combined || d.strategy).value),
    original:run.original && rows.map(d=>d.baseline.value),
    standalone:run.standalone && rows.map(d=>d.strategy.value),
    ref:run.ref && rows.map(d=>d.benchmark),
  },mode);
}

function tooltipContent(point,scope,risk) {
  const v = point[scope];
  const confidence = risk.confidence ? 99 : 95;
  const percent = n => n==null ? "Insufficient history" : pct(n);
  const row = (name,value) => `<div class="row"><span>${esc(name)}</span><b>${esc(value)}</b></div>`;
  const [dd,vol] = risk.limits;
  return `<b>${esc(point.date)} · ${scope}</b>` +
    row("Value",money(v.value)) + row("Return",pct(v.gain)) +
    row("Drawdown",pct(v.dd)) + row("Max drawdown",pct(v.worst)) +
    row("Rolling DD · "+(dd.days||21)+"d",percent(v.rolling==null?null:-v.rolling)) +
    row("Volatility · "+(vol.days||21)+"d",percent(v.vol)) +
    row("Sharpe · since start",v.sharpe==null?"—":v.sharpe.toFixed(2)) +
    row("VaR · "+confidence+"%",percent(v.varLoss)) + row("ES · "+confidence+"%",percent(v.es)) +
    "<h3>Sector exposure</h3>" + v.sectors.map(([name,w])=>row(name,pct(w))).join("") +
    (risk.enabled ? "<h3>Policy · "+["Strategy","Baseline","Combined"][risk.scope]+"</h3>" +
      (point.hits.map(i=>riskNames[i]).join(", ") || "No breaches") +
      "<br>" + (point.action || point.hits.length ? actions[point.action] : "Normal") +
      (point.trim?" · Trim sector":"") + (point.marker==="Recovery"?" · Recovery":"") : "");
}

function inspectDay(svg,index) {
  const rows = current.dailyHistory;
  const i = Math.max(0,Math.min(rows.length-1,index));
  svg.dataset.index = i;
  const x = 102+744*i/(rows.length-1);
  const cursor = $("day-cursor");
  cursor.setAttribute("x1",x);
  cursor.setAttribute("x2",x);
  cursor.setAttribute("visibility","visible");
  const tip = $("day-tip");
  const scope = $("day-scope")?.value || "strategy";
  tip.innerHTML = tooltipContent(rows[i],scope,current.c.risk);
  tip.hidden = false;
  const pos = new DOMPoint(x,24).matrixTransform(svg.getScreenCTM());
  const left = pos.x+tip.offsetWidth+20 < innerWidth ? pos.x+14 : pos.x-tip.offsetWidth-14;
  tip.style.left = Math.max(6,left)+"px";
  tip.style.top = Math.max(6,Math.min(pos.y,innerHeight-tip.offsetHeight-6))+"px";
}

function inspectPointer(event) {
  const svg = event.currentTarget;
  const pt = new DOMPoint(event.clientX,event.clientY).matrixTransform(svg.getScreenCTM().inverse());
  inspectDay(svg,Math.round((pt.x-102)/744*(current.dailyHistory.length-1)));
}

function inspectKey(event) {
  const svg = event.currentTarget, i = Number(svg.dataset.index || 0);
  const next = {ArrowLeft:i-1,ArrowRight:i+1,Home:0,End:current.dailyHistory.length-1}[event.key];
  if (event.key==="Escape") hideDay();
  if (next!==undefined) {
    event.preventDefault();
    inspectDay(svg,next);
  }
}

function hideDay() {
  $("day-tip").hidden = true;
  $("day-cursor").setAttribute("visibility","hidden");
}

function chart(r, lines) {
  const rows = r.dailyHistory;
  const last = lines[0].points.length-1;
  const vals = lines.flatMap(line => line.points);
  const min = Math.min(...vals), max = Math.max(...vals);
  const padding = (max - min || Math.abs(max) || 1) * .05;
  const low = min - padding, high = max + padding,
    y = (v) => 224 - ((v - low) * 200) / (high - low),
    x = (i) => 102 + (i * 744) / last;
  const inspect = rows ? `tabindex="0" onpointermove="inspectPointer(event)"
    onpointerdown="inspectPointer(event)" onpointerleave="if(event.pointerType==='mouse') hideDay()"
    onkeydown="inspectKey(event)" onfocus="inspectDay(this,Number(this.dataset.index||0))" onblur="hideDay()"` : "";
  let svg = `<svg class="chart" viewBox="0 0 860 263" aria-label="Backtest performance" role="img" ${inspect}>`;
  for (let j = 0; j <= 4; j++) {
    let v = low + ((high - low) * j) / 4;
    svg +=
      '<text text-anchor="end" x="94" y="' +
      (y(v) + 4) +
      '">' +
      (chartMode === "return" ? pct(v) : usd(v)) +
      '</text><path stroke="var(--line)" d="M102 ' +
      y(v) +
      'H846"/>';
  }
  for (const i of new Set([0,1,2,3,4].map(n=>Math.round(last*n/4)))) {
    const label = rows ? rows[i].date : "M"+i;
    svg += `<text text-anchor="${i===last?"end":"middle"}" x="${x(i)}" y="250">${esc(label)}</text>`;
  }
  for (const {points, color} of lines)
    svg +=
      '<polyline fill="none" stroke-width="3" stroke="' +
      colors[color] +
      '" points="' +
      points.map((v, i) => x(i) + "," + y(v)).join(" ") +
      '"/>';
  if (rows) {
    rows.forEach((d,i)=>{
      if (d.marker) svg += `<circle cx="${x(i)}" cy="${y(lines[0].points[i])}" r="4"
        fill="${markerColors[d.marker]}" stroke="white"/>`;
    });
    svg += '<line id="day-cursor" y1="24" y2="224" stroke="#65847b" stroke-dasharray="4 3" visibility="hidden"/>';
  }
  return svg + "</svg>";
}
function rollingReport(r) {
  const width = spans[r.c.span], rows = r.windows;
  const gains = rows.map(w => w.strategy).sort((a,b) => a-b);
  const n = gains.length, mid = Math.floor(n/2);
  const median = (gains[mid] + gains[n - 1 - mid]) / 2;
  const stats = [["Mean",sum(gains)/n], ["Median",median], ["Profitable",gains.filter(x => x > 0).length/n],
    ["Worst",gains[0]], ["Best",gains.at(-1)]];
  const keys = Object.keys(rows[0]).filter(k => rows[0][k] != null && (k !== "combined" || r.original));
  return `<article class="rolling"><h2>Strategy returns · ${n} × ${width}-month window${n===1?"":"s"}</h2>
    <p>${r.c.reset ? "Restart with the same capital and baseline weights. Entry costs apply, with no forced sale at the end." :
      "Positions carry forward from the full replay."} Windows advance monthly and may overlap.</p>
    <div class="row">${stats.map(([label,v]) => `<div><small>${label}</small><b>${pct(v)}</b></div>`).join("")}</div>
    <details><summary>Window returns</summary><div class="scroll"><table>
    <tr><th>From close</th><th>To close</th>${keys.map(k=>`<th>${k[0].toUpperCase()+k.slice(1)}</th>`).join("")}</tr>
    ${rows.map((w,i)=>`<tr><td>${esc(r.dates[i])}</td><td>${esc(r.dates[i+width])}</td>
      ${keys.map(k=>`<td>${pct(w[k])}</td>`).join("")}</tr>`).join("")}</table></div></details>
    </article><h3>Full-period continuous replay</h3>`;
}
function methodLabel(c) {
  if (c.method === STRESS) return "Stress test · " + scenarios[c.event].name;
  if (c.method === ROLLING) return "Rolling · " + spans[c.span] + "M · " + (c.reset ? "Restart" : "Continuous");
  return methods[c.method];
}
function result() {
  let r = current,
    c = r.c,
    lines = dailyLines(r, chartMode),
    labels = ["Period return", "CAGR", "Ending value", "Risk breaches"],
    m = metrics(r.path),
    reference = chartLines(r, "value").find(line => line.color === (c.indexFund || !r.original ? 2 : 3)),
    b = reference && metrics(reference.points);
  const report = r.riskReport;
  const cards = [m[0],m[1],m[3],report?.breachCount ?? (r.dailyHistory ? "Off" : "—")];
  const notes = [0,1,3].map(i=>b ? reference.label+" · "+b[i] : "");
  notes.push(report?.breachDays!=null ? report.breachDays+" days in breach" : "");
  return (
    '<div class="row" style="margin-bottom:16px"><div><h2>' +
    esc(c.name) +
    "</h2><small>" + dataLabel(r) + " · " +
    methodLabel(c) +
    " · " +
    (r.path.length - 1) +
    " months · " +
    new Date(r.id).toLocaleString() +
    '</small></div><div class="pair">' +
    (r.assets ? btn("Edit setup", "edit()") : "") +
    (saved.some((a) => a.id === r.id)
      ? btn("View saved results", "go('library')", "primary")
      : btn("Save results", "saveRun()", "primary")) +
    "</div></div>" + (r.windows ? rollingReport(r) : "") +
    (c.method === STRESS ? "<p>CAGR annualizes the event return.</p>" : "") +
    '<div class="metrics">' +
    labels
      .map(
        (l, i) =>
          "<div><small>" +
          l +
          '</small><b class="' +
          (i === 3 && report?.breachCount ? "red" : "green") +
          '">' +
          cards[i] +
          "</b>" + (notes[i] ? "<small>" + notes[i] + "</small>" : "") + "</div>",
      )
      .join("") +
    "</div>" +
    `<div class="grid"><article><div class="row"><h2>Portfolio growth</h2>
    ${r.dailyHistory && r.original ? '<label>Inspect <select id="day-scope"><option value="combined">Combined</option><option value="baseline">Baseline</option><option value="strategy">Strategy</option></select></label>' : ""}
    <label>Chart view<select onchange="chartMode=this.value;draw()">
    ${[["value","Allocated value ($)"],["return","Cumulative return (%)"],["normalized","Normalized value ($)"]]
      .map(([key,name]) => `<option value="${key}" ${key===chartMode?"selected":""}>${name}</option>`).join("")}
    </select></label></div>
    <div class="row">${lines.map(l => `<span>${dot(l.color)}${l.label}</span>`).join("")}</div>
    <div class="scroll">${chart(r, lines)}</div>
    ${r.dailyHistory ? '<div id="day-tip" role="status" hidden></div><small>Hover, tap or use arrow keys to inspect a close. Values use allocated dollars.</small><br>' : ""}
    ${r.dailyHistory && report ? Object.entries(markerColors).map(([name,color])=>'<small><span class="dot" style="background:'+color+'"></span> '+name+' &nbsp;</small>').join("")+"<br>" : ""}
    <small>${chartMode === "normalized" ? "Equal starting capital. " : ""}${r.dailyHistory ? "Daily closes" : "Months since start"} · ` +
    r.changes +
    (r.dailyHistory ? " position adjustments · " : " position changes · ") +
    c.cost +
    " bps per entry or exit</small>" +
    (r.band
      ? "<p>100 paths · 10th–90th percentile ending values " + r.band.map(usd).join(" – ") + "</p>"
      : "") +
    "</article>" +
    "<article><h2>Run details</h2><p>" +
    pct(share(c, r.path[0])) +
    " strategy · " + sizingMethods[c.sizing ?? 0] + " · " +
    money(r.path[0]) + " starting value" +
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
    "</article></div>" + riskReportHTML(r) + "<article><small>Hypothetical monthly performance. " +
    (c.kind === noPortfolio ? "" : r.path[0] > c.capital ? "Baseline and strategy grow independently. " : "Strategy funding resets monthly. ") +
    (r.dailyHistory ? "Costs on traded value, zero cash yield. " : "Costs on signal changes, zero cash yield. ") +
    (c.method === 1 ? "Walk-forward chooses the strongest prior signal lookback each quarter." : "") + "</small></article>"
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
              dataLabel(r) + "<br>" + new Date(r.id).toLocaleString() +
              "</small></td><td>" +
              methodLabel(r.c) +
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
  cfg.risk ??= defaultRisk();
  delete cfg.risk.ladder;
  cfg.end ??= $("equity-backtest").dataset.end;
  if (cfg.kind == null) Object.assign(cfg, {kind:cfg.base?3:5, index:cfg.base?2:0,
    label:presets[cfg.base], mix:weights[cfg.base] || {}, indexFund:0, rebalance:0});
  if (cfg.kind === 5) cfg.mix = {Cash:100};
  if (cfg.strategyCapital === undefined) cfg.strategyCapital = cfg.capital * share(cfg);
  cfg.sizing ??= 0;
  cfg.allocations ??= [{}, {}, {}];
  const selected = new Set(cfg.ids.map(i => current.assets[i].s));
  cfg.ids = assets.flatMap((a, i) => selected.has(a.s) ? [i] : []);
  cfg.rules = sectors.map(s => current.c.rules[current.sectors.indexOf(s)] ?? null);
  focusSector = -1;
  filterOnly = false;
  query = "";
  current = null;
  if (cfg.kind !== noPortfolio && cfg.kind < 3) {
    const key = cfg.kind === 2 && !cfg.session
      ? sources[2].find(s => s.key === cfg.sourceKey)?.account_id : cfg.sourceKey;
    const index = choices(cfg.kind).findIndex(item => item.key === key);
    if (index >= 0) setSource(cfg.kind, index);
    else Object.assign(cfg, {kind:null, mix:null, capital:cfg.manualCapital ?? defaultCapital});
  }
  go(0);
}
function removeRun(i) {
  if (confirm("Delete this saved result?")) persist(saved.filter((_, j) => j !== i));
}
$("library").onclick = () => go("library");
$("new").onclick = () => fresh();
fresh();
