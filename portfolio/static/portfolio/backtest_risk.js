// All user-entered limits are percentages. Portfolio weights are fractions.
const riskNames = ["Max drawdown", "Annualized volatility", "Daily loss", "Historical VaR", "Expected shortfall", "Largest sector"];
const actions = ["Monitor", "Block new entries", "Cap at 75%", "Cap at 50%", "Cap at 25%", "Move to cash", "Trim sector to limit"];
const caps = [1, 1, .75, .5, .25, 0];

function defaultRisk() {
  return {
    enabled:false, scope:0, target:0, confidence:0, cooldown:5, clear:5, recovery:0,
    ladder:[0,1,2,3,4,5],
    limits:[10,25,2,2,3,30].map((limit,i) => ({
      active:true, limit, days:[21,21,1,252,252,null][i],
      override:false, hard:[20,40,5,4,6,40][i], action:[5,3,1,3,4,6][i],
    })),
  };
}

function riskError(c) {
  const r = c.risk;
  if (!r.enabled) return "";
  if (c.kind === noPortfolio && (r.scope || r.target)) return "Choose strategy for both scopes.";
  if (!r.limits.some(x => x.active)) return "Enable at least one limit.";
  const days = n => Number.isInteger(n) && n >= 1 && n <= 252;
  if (!days(r.cooldown) || !days(r.clear)) return "Recovery periods must be 1–252 trading days.";
  for (const [i,x] of r.limits.entries()) {
    if (!x.active) continue;
    const max = i === 1 ? 1000 : 100;
    if (!(x.limit > 0 && x.limit <= max) || (x.override && !(x.hard >= x.limit && x.hard <= max)))
      return riskNames[i] + " needs a positive limit and any override must be at least that limit.";
    if (i < 2 && (!days(x.days) || x.days < 2)) return "Use windows of 2–252 trading days.";
  }
  if (r.ladder.some((v,i) => !Number.isInteger(v) || v < 0 || v > 5 || (i && v < r.ladder[i-1])))
    return "Actions must stay as restrictive or get stricter with each additional breach.";
  return "";
}

function riskSettings() {
  const r = cfg.risk;
  const check = (key,value) => `<input type="checkbox" ${value?"checked":""} onchange="cfg.risk.${key}=this.checked;draw()">`;
  const select = (key,list,value) => `<select onchange="cfg.risk.${key}=+this.value;draw()">${opts(list,value)}</select>`;
  const number = (key,value) => `<input type="number" min="0" step="any" value="${Number.isFinite(value)?value:""}"
    oninput="cfg.risk.${key}=this.valueAsNumber;refreshRisk()">`;
  const head = `<article class="risk-settings"><h2>Risk management</h2>
    <label>${check("enabled",r.enabled)} Apply daily risk limits</label>`;
  if (!r.enabled) return head + "<p>Daily risk metrics remain available without interventions.</p></article>";
  const scopes = cfg.kind === noPortfolio ? ["Strategy"] : ["Strategy","Baseline","Combined"];
  return head + `<p>Check each close and trade at the next close. Cash earns zero. Signals remain monthly or less frequent.</p>
    <div class="fields"><label>Measure ${select("scope",scopes,r.scope)}</label>
    <label>Apply actions to ${select("target",scopes,r.target)}</label>
    <label>One-day VaR and ES confidence ${select("confidence",["95%","99%"],r.confidence)}</label></div>
    <h3>Limits</h3><div class="scroll"><table><thead><tr><th>Measure</th><th>Limit %</th><th>Sessions</th><th>Override %</th><th>Override action</th></tr></thead>
    <tbody>${r.limits.map((x,i) => {
      const key = "limits["+i+"].";
      return `<tr><th><label>${check(key+"active",x.active)} ${riskNames[i]}</label></th>${x.active ?
        `<td>${number(key+"limit",x.limit)}</td><td>${i<2?number(key+"days",x.days):x.days??"Current"}</td>
        <td><label>${check(key+"override",x.override)} Enable</label> ${x.override?number(key+"hard",x.hard):""}</td>
        <td>${x.override?select(key+"action",actions.slice(0,i===5?7:6),x.action):"—"}</td>` : '<td colspan="4">Off</td>'}</tr>`;
    }).join("")}</tbody></table></div>
    <small>Drawdown and volatility wait for a full window. Tail estimates use current weights and 252 prior daily returns. Cash is excluded from sectors. Unknown holdings share an Unclassified bucket.</small>
    <h3>Simultaneous breaches</h3><div class="fields">${r.ladder.map((v,i) =>
      `<label>${i+1} active ${i?"limits":"limit"} ${select("ladder["+i+"]",actions.slice(0,6),v)}</label>`).join("")}</div>
    <p>The strongest action wins. Caps limit invested exposure per affected account. Exits remain available.</p>
    <h3>Recovery</h3><div class="fields"><label>Cooldown days ${number("cooldown",r.cooldown)}</label>
    <label>Consecutive clear days ${number("clear",r.clear)}</label>
    <label>Restore exposure ${select("recovery",["25 points every 5 sessions","Immediately after clearance"],r.recovery)}</label></div>
    <small>Both periods run from the last restriction. An unrestricted comparison continues during suspension to check recovery.</small>
    <p id="risk-error" role="alert">${riskError(cfg)}</p></article>`;
}

function refreshRisk() {
  $("risk-error").textContent = riskError(cfg);
  updateNavigation();
}

function drawdown(values) {
  let peak = values[0], loss = 0;
  for (const v of values) {
    peak = Math.max(peak,v);
    loss = Math.max(loss,1-v/peak);
  }
  return loss;
}

function volatility(returns) {
  const mean = sum(returns)/returns.length;
  return Math.sqrt(252 * sum(returns.map(v => (v-mean)**2))/(returns.length-1));
}

function sectorWeights(weights, groups) {
  const totals = new Map();
  weights.forEach((w,i) => totals.set(groups[i],(totals.get(groups[i]) || 0)+w));
  return totals;
}

function riskMeasures(r, values, weights, history, groups) {
  const [dd,vol,,varLimit,es] = r.limits;
  const recent = vol.active ? values.slice(-vol.days-1) : [];
  const moves = recent.slice(1).map((v,i) => v/recent[i]-1);
  let tail = [];
  if ((varLimit.active || es.active) && history.length >= 252) {
    const losses = new Float64Array(252);
    weights.forEach((weight,i) => {
      if (weight) for (let j=0; j<252; j++) losses[j] -= weight * history[j][i];
    });
    tail = losses.sort().slice(r.confidence ? -3 : -13);
  }
  return [
    dd.active && values.length > dd.days ? drawdown(values.slice(-dd.days-1)) : null,
    vol.active && moves.length === vol.days ? volatility(moves) : null,
    values.length > 1 ? Math.max(0,1-values.at(-1)/values.at(-2)) : null,
    tail.length ? Math.max(0,tail[0]) : null,
    tail.length ? Math.max(0,sum(tail)/tail.length) : null,
    Math.max(0,...sectorWeights(weights,groups).values()),
  ];
}

function assess(r, measures) {
  const hits = [];
  let action = 0, trim = false;
  r.limits.forEach((x,i) => {
    const v = measures[i];
    if (!x.active || v == null || v + 1e-12 < x.limit/100) return;
    hits.push(i);
    if (x.override && v + 1e-12 >= x.hard/100) {
      if (x.action === 6) trim = true;
      else action = Math.max(action,x.action);
    }
  });
  return {hits, trim, action:Math.max(action,r.ladder[hits.length-1] ?? 0)};
}

function updatePolicy(state,r,decision,shadow) {
  if (decision.action || decision.trim) {
    state.action = Math.max(state.action,decision.action);
    state.trim ||= decision.trim;
    state.age = state.clear = 0;
  } else if (state.action || state.trim) {
    state.age++;
    state.clear = decision.hits.length || shadow.hits.length ? 0 : state.clear+1;
    if (state.age >= r.cooldown && state.clear >= r.clear) {
      state.action = r.recovery || state.action <= 2 ? 0 : state.action-1;
      state.trim = false;
      state.age = r.cooldown-5;
    }
  }
}

function dailyBook(capital,weights) {
  return {value:capital, positions:weights.map(w=>capital*w)};
}

function mark(book,moves) {
  book.positions.forEach((amount,i) => {
    const gain = amount*moves[i];
    book.value += gain;
    book.positions[i] += gain;
  });
}

function fractions(book) {
  return book.positions.map(v => book.value ? v/book.value : 0);
}

// Size at the execution close. Reserve fees before spending available cash.
function fill(book,weights,fee,sellOnly=false) {
  if (!weights || !book.value) return 0;
  const amounts = weights.map((w,i) => sellOnly ? Math.min(book.positions[i],w*book.value) : w*book.value);
  const turnover = sum(amounts.map((v,i)=>Math.abs(v-book.positions[i])));
  const changes = amounts.filter((v,i)=>Math.abs(v-book.positions[i])>1e-7).length;
  book.value -= turnover*fee;
  const scale = Math.min(1,book.value/(sum(amounts)||1));
  book.positions = amounts.map(v => v*scale);
  return changes;
}

function measured(books,scope) {
  if (scope < 2) return books[scope];
  const [a,b] = books;
  return {value:a.value+b.value, positions:a.positions.map((v,i)=>v+b.positions[i])};
}

function constrained(book,desired,state,groups,r) {
  const held = fractions(book);
  let target = desired || held;
  if (state.action === 1) target = target.map((w,i)=>Math.min(w,held[i]));
  if (state.trim) {
    const totals = sectorWeights(target,groups);
    target = target.map((w,i)=>w*Math.min(1,r.limits[5].limit/100/(totals.get(groups[i])||1)));
  }
  const total = sum(target), cap = caps[state.action];
  if (total > cap) target = target.map(w=>w*cap/total);
  return target.some((w,i)=>Math.abs(w-held[i])>1e-9) ? target : null;
}

function performance(values) {
  const returns = values.slice(1).map((v,i)=>v/values[i]-1);
  const vol = volatility(returns);
  return {end:values.at(-1), dd:drawdown(values), vol,
    sharpe:vol ? 252*sum(returns)/returns.length/vol : null};
}

async function dailyBootstrap(trial) {
  const runs = [];
  for (let i=0;i<100;i++) {
    if (i%4===0) {
      $("message").textContent = "Checking daily limits · " + i + " of 100 paths";
      await new Promise(resolve=>setTimeout(resolve,0));
    }
    runs.push(trial());
  }
  return runs;
}

// One accumulator per funded series. Only information available at this close is used.
function performanceTracker(r,groups) {
  const values = [];
  let peak = 0, worst = 0, mean = 0, m2 = 0;
  const settings = {...r, limits:r.limits.map((x,i)=>({...x,active:true,
    days:i<2 && (!Number.isInteger(x.days) || x.days<2 || x.days>252) ? 21 : x.days}))};
  return (book,history) => {
    const n = values.length, value = book.value;
    if (n) {
      const move = value/values[n-1]-1;
      const delta = move-mean;
      mean += delta/n;
      m2 += delta*(move-mean);
    }
    values.push(value);
    peak = Math.max(peak,value);
    const dd = value/peak-1;
    worst = Math.min(worst,dd);
    const weights = fractions(book);
    const [rolling,vol,,varLoss,es] = riskMeasures(settings,values,weights,history,groups);
    const sectors = [...sectorWeights(weights,groups)].filter(([,w])=>w>0);
    const cash = 1-sum(weights);
    if (cash>1e-9) sectors.push(["Cash",cash]);
    sectors.sort((a,b)=>b[1]-a[1]);
    return {value, gain:value/values[0]-1, dd, worst, rolling, vol, varLoss, es, sectors,
      sharpe:n>1 && m2>0 ? mean*Math.sqrt(252*(n-1)/m2) : null};
  };
}

function dailyTrial(c,data,order,signals,record=true) {
  const {blocks,symbols,groups,prior,warmup,weightsById} = data;
  const r = c.risk, fee = c.cost/10000;
  const base = symbols.map(s => (c.mix[s]||0)/100);
  const empty = symbols.map(()=>0);
  const makeBooks = () => [dailyBook(budget(c),empty),dailyBook(c.capital,base)];
  const actual = makeBooks(), shadow = makeBooks();
  const total = combinedCapital(c), path = [total], ref = [total];
  const original = [c.capital], standalone = [budget(c)];
  const benchmarkIndex = symbols.indexOf(benchmark(c));
  const history = prior.slice();
  if (c.method === ROLLING) {
    for (let j=0;j<order[warmup];j++) history.push(...blocks[j].map(d=>d.moves));
  }
  history.splice(0,Math.max(0,history.length-252));
  const state = {action:0,trim:false,age:0,clear:0};
  const events = [], daily = [total], free = [total], values = [], unrestricted = [];
  const counts = riskNames.map(()=>0), peaks = riskNames.map(()=>null);
  let changes = 0, indexValue = total, last = "", pending = [], normal = [];
  let restoring = false;
  let day = 0, previous = data.dates[c.method===2 ? 0 : order[warmup]];
  const dailyHistory = [];
  const track = [0,1,2].map(()=>performanceTracker(r,groups));
  let previousHits = [], breachCount = 0, breachDays = 0;
  function snapshot(hits,marker) {
    if (!record) return;
    const point = {date:c.method===2 && !day ? "Day 0" : previous, benchmark:indexValue,
      strategy:track[0](actual[0],history), hits, marker, action:state.action, trim:state.trim};
    if (c.capital) {
      point.baseline = track[1](actual[1],history);
      point.combined = track[2](measured(actual,2),history);
    }
    dailyHistory.push(point);
  }
  const strategy = empty.slice();
  const affected = i => r.target === 2 || r.target === i;

  function decide(month,execution) {
    const signalDay = month !== null && month%[1,3,6][c.frequency]===0;
    if (signalDay) {
      for (const i of c.ids) {
        if (weightsById[i]) strategy[symbols.indexOf(assets[i].s)] = signals[month][i] ? weightsById[i] : 0;
      }
    }
    normal = [signalDay ? strategy.slice() : null,
      month && month%[1,3,12,Infinity][c.rebalance]===0 ? base : null];
    if (!r.enabled) {
      pending = normal;
      snapshot([],null);
      return;
    }
    function observe(books,series) {
      const book = measured(books,r.scope);
      series.push(book.value);
      const measures = riskMeasures(r,series,fractions(book),history,groups);
      // Screen new sector concentrations before submitting a scheduled order.
      if (normal.some(Boolean)) {
        const proposed = books.map((b,i)=>normal[i]?dailyBook(b.value,normal[i]):b);
        const weights = fractions(measured(proposed,r.scope));
        measures[5] = Math.max(measures[5],...sectorWeights(weights,groups).values());
      }
      return measures;
    }
    const measures = observe(actual,values);
    const decision = assess(r,measures);
    const restricted = state.action || state.trim;
    let comparison = decision;
    if (restricted) comparison = assess(r,observe(shadow,unrestricted));
    else unrestricted.push(measured(shadow,r.scope).value);
    decision.hits.forEach(i=>counts[i]++);
    measures.forEach((v,i)=>{
      if (v!==null && r.limits[i].active) peaks[i] = Math.max(peaks[i]??0,v);
    });
    const newHits = decision.hits.filter(i=>!previousHits.includes(i));
    breachCount += newHits.length;
    if (decision.hits.length) breachDays++;
    previousHits = decision.hits;
    if (!execution) {
      snapshot(decision.hits,newHits.length ? "Monitor" : null);
      return;
    }
    const before = state.action, wasTrim = state.trim;
    updatePolicy(state,r,decision,comparison);
    restoring = state.action < before || (wasTrim && !state.trim);
    pending = actual.map((book,i)=>{
      if (!affected(i)) return normal[i];
      const desired = normal[i] || (restoring ? fractions(shadow[i]) : null);
      return constrained(book,desired,state,groups,r);
    });
    const key = [state.action,state.trim,...decision.hits].join(",");
    if (key !== last && (restricted || decision.hits.length || last && last!=="0,false")) {
      const exposure = sum(actual.map((b,i)=>affected(i)?sum(b.positions):0));
      const target = sum(actual.map((b,i)=>affected(i)?(pending[i]?sum(pending[i])*b.value:sum(b.positions)):0));
      events.push({date:previous,execution,hits:decision.hits,action:state.action,trim:state.trim,exposure,target});
    }
    const changed = before!==state.action || wasTrim!==state.trim;
    const marker = restoring ? "Recovery" : changed || newHits.length
      ? state.action===5 ? "Liquidate" : state.action || state.trim ? "Restrict" : "Monitor"
      : null;
    snapshot(decision.hits,marker);
    last = key;
  }

  for (let m=0;m<signals.length;m++) {
    const block = blocks[order[m+warmup]];
    for (let j=0;j<block.length;j++) {
      const {moves,date} = block[j];
      const session = c.method===2 ? "Day "+(day+1) : date;
      decide(j===0?m:null,session);
      actual.forEach((book,i)=>{
        mark(book,moves);
        mark(shadow[i],moves);
        const sellOnly = affected(i) && (state.action===1 || (!normal[i] && !restoring));
        changes += fill(book,pending[i],fee,sellOnly);
        fill(shadow[i],normal[i],fee);
      });
      if (benchmarkIndex>=0) indexValue *= 1+moves[benchmarkIndex];
      history.push(moves);
      if (history.length>252) history.shift();
      daily.push(actual[0].value+actual[1].value);
      free.push(shadow[0].value+shadow[1].value);
      previous = session;
      day++;
    }
    path.push(daily.at(-1));
    standalone.push(actual[0].value);
    original.push(actual[1].value);
    ref.push(indexValue);
  }
  decide(null,null);
  const riskReport = r.enabled && {breachCount,breachDays,events,counts,peaks,controlled:performance(daily),uncontrolled:performance(free),
    unknown:symbols.filter((s,i)=>groups[i]==="Unclassified" && (base[i] || c.ids.some(k=>weightsById[k] && assets[k].s===s)))};
  return {path,dailyHistory,changes,ref:c.indexFund?ref:null,riskReport,
    ...(c.capital ? {original,standalone,funded:true} : {})};
}

function riskReportHTML(run) {
  const report = run.riskReport;
  if (!report) return "";
  const {controlled,uncontrolled,counts,peaks,events,unknown} = report;
  const row = (name,p) => `<tr><th>${name}</th><td>${usd(p.end)}</td><td>${pct(-p.dd)}</td>
    <td>${pct(p.vol)}</td><td>${p.sharpe==null?"—":p.sharpe.toFixed(2)}</td></tr>`;
  return `<article class="risk-settings"><h2>Daily risk results</h2>
    <p>Measured on ${["strategy","baseline","combined portfolio"][run.c.risk.scope]} · Actions applied to ${["strategy","baseline","both accounts"][run.c.risk.target]} · ${run.c.risk.confidence?99:95}% confidence</p>
    <p>Same daily path and signals, with trades at the following close. The chart uses daily closes.</p>
    <div class="scroll"><table><tr><th>Run</th><th>Ending value</th><th>Daily max drawdown</th><th>Annual volatility</th><th>Sharpe · 0% cash</th></tr>
    ${row("With controls",controlled)}${row("Without controls",uncontrolled)}</table></div>
    <h3>Limit checks</h3><div class="scroll"><table><tr><th>Measure</th><th>Limit</th><th>Highest</th><th>Breached closes</th></tr>
    ${run.c.risk.limits.map((x,i)=>x.active?`<tr><th>${riskNames[i]}</th><td>${x.limit}%</td><td>${peaks[i]===null?"Warming up":pct(peaks[i])}</td><td>${counts[i]}</td></tr>`:"").join("")}</table></div>
    ${unknown.length?"<p>Unclassified · "+esc(unknown.join(", "))+"</p>":""}
    <details><summary>Risk state changes · ${events.length}</summary><div class="scroll"><table>
    <tr><th>Decision</th><th>Next close</th><th>Breaches</th><th>Policy</th><th>Invested</th><th>Target</th></tr>
    ${events.map(e=>`<tr><td>${esc(e.date)}</td><td>${esc(e.execution)}</td><td>${e.hits.map(i=>riskNames[i]).join(", ")||"Clear"}</td>
    <td>${e.action || e.hits.length?actions[e.action]:"Normal"}${e.trim?" + sector trim":""}</td>
    <td>${usd(e.exposure)}</td><td>${usd(e.target)}</td></tr>`).join("")}</table></div></details></article>`;
}
