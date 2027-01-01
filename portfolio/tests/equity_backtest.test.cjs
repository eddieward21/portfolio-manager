const test = require("node:test");
const assert = require("node:assert/strict");
const vm = require("node:vm");
const fs = require("node:fs");

test("new backtests require explicit choices in order", async () => {
  const nodes = {"research-symbols":{textContent:'[{"s":"AAA","name":"A","sector":"Tech"}]'},
    "equity-backtest":{dataset:{user:1,end:"2008-12",returns:"/returns",start:"/start"}}, steps:{children:[]}};
  const fetch = async url => {
    if (url.startsWith("/start?")) return {ok:true,json:async()=>({start:"2007-12-31"})};
    const query = new URL(url, "https://example.test").searchParams;
    const symbol = query.get("symbol"), n = Number(query.get("months"));
    const [year,month] = query.get("end").split("-").map(Number);
    const dates = Array.from({length:n+1}, (_,i)=>new Date(Date.UTC(year,month+i-n,0)).toISOString().slice(0,10));
    const rate = symbol === "AAA" ? .01 : symbol === "SPY" ? -.01 : .002;
    return {ok:true, headers:{get:()=>"application/json"}, json:async()=>({
      dates,returns:Array(n).fill(rate),
      sessions:[dates[0],...dates.slice(1).flatMap(d=>[d.slice(0,8)+"01",d])],
      daily:Array(n).fill([0,rate]).flat()
    })};
  };
  const context = vm.createContext({fetch,setTimeout, URLSearchParams, document:{getElementById:id => nodes[id] ??= {}},
    localStorage:{getItem(){}, setItem(){}}, scrollTo(){}, structuredClone});
  const run = code => vm.runInContext(code, context);
  run(fs.readFileSync(__dirname + "/../static/portfolio/backtest_risk.js", "utf8"));
  run(fs.readFileSync(__dirname + "/../static/portfolio/equity_backtest.js", "utf8"));
  assert.match(nodes.screen.innerHTML, /<h2>Portfolio selection/);
  assert.doesNotMatch(nodes.screen.innerHTML, /NaN|undefined/);
  assert.equal(run("cfg.look === 1 && cfg.frequency === 0 && cfg.sizing === 0 && cfg.period === 1 && cfg.cost === 5"), true);
  assert.match(nodes.screen.innerHTML, /value="0" readonly/);
  assert.match(nodes.screen.innerHTML, /aria-pressed="true" onclick="selectSource\(-1\)".*No portfolio.*Current portfolio/s);
  assert.equal(run("go(1); page"), 1);
  run("go(0)");
  for (const kind of [3, 4, 5]) assert.equal(run(`selectSource(${kind}); cfg.capital`), 100000);
  assert.equal(run("selectSource(3,2); go(4); page"), 0);
  run("cfg.capital=null");
  assert.equal(run("ready(0)"), false);
  assert.equal(run("cfg.capital=100; selectSource(0); ready(0)"), false);
  run("selectSource(3,2)");
  for (const kind of [0, 1]) {
    run(`sources[${kind}].push({key:1,name:"Account",capital:"123.45",weights:{AAA:100}});selectSource(${kind})`);
    assert.match(nodes.screen.innerHTML, /value="123.45" readonly/);
    assert.equal(run("cfg.capital"), 123.45);
  }
  assert.equal(run("selectSource(3,2); cfg.capital"), 100);
  assert.equal(run("go(1); go(2); page"), 1);
  assert.match(nodes.screen.innerHTML, /Choose your universe/);
  assert.equal(run("toggle(0); go(2); page"), 2);
  assert.match(nodes.screen.innerHTML, /<h2>Capital allocation/);
  assert.equal(run("ready(2)"), true);
  assert.match(nodes.screen.innerHTML, /Additional strategy capital · USD.*?value="10000"/s);
  assert.doesNotMatch(nodes.screen.innerHTML, /Allocate to strategy/);
  assert.equal(nodes["starting-value"].textContent, "$10,100.00 combined starting value");
  run("cfg.capital=100000; cfg.sizing=2; cfg.allocations[2].AAA=1000; refreshAllocation()");
  assert.equal(nodes["starting-value"].textContent, "$110,000.00 combined starting value");
  assert.match(nodes["strategy-mix"].innerHTML, /AAA.*\$1,000.00.*Unallocated cash.*\$9,000.00/s);
  run("cfg.capital=100; cfg.sizing=0");
  assert.equal(run("cfg.strategyCapital=0; ready(2)"), false);
  assert.equal(run("cfg.strategyCapital=null; ready(2)"), false);
  assert.equal(run("cfg.strategyCapital=17.25; refreshAllocation(); ready(2)"), true);
  assert.equal(nodes["amount-0"].textContent, "$17.25");
  assert.equal(run("share(cfg)"), 17.25 / 117.25);
  assert.equal(run("cfg.strategyCapital=25; cfg.sizing=1; go(3); page"), 2);
  run("draw()");
  assert.doesNotMatch(nodes.screen.innerHTML, /Capital split|Strategy positions/);
  assert.match(nodes.screen.innerHTML, /Portfolio preview.*Test summary/s);
  assert.match(nodes["strategy-cost"].textContent, /\$100\.00 baseline · \$25\.00 strategy/);
  run("selectSource(3)");
  assert.match(nodes.screen.innerHTML, /VTI.*60\.0% \$60\.00/);
  assert.match(nodes.screen.innerHTML, /BND.*40\.0% \$40\.00/);
  run("cfg.strategyCapital=100; selectSource(5)");
  assert.match(nodes.screen.innerHTML, /Cash.*100\.0% \$100\.00/);
  assert.match(nodes["strategy-cost"].textContent, /\$100\.00 baseline · \$100\.00 strategy/);
  run("go(0)");
  assert.match(nodes.screen.innerHTML, /Starting portfolio · \$100\.00/);
  assert.doesNotMatch(run("preview()"), /strategy|\$0\.00/);
  run("go(1); go(2)");
  run("cfg.strategyCapital=25; selectSource(3,2)");
  for (const [, handler] of nodes.screen.innerHTML.matchAll(/oninput="([^"]*)"/g))
    assert.doesNotThrow(() => new vm.Script(handler));
  assert.equal(run("cfg.allocations[1].AAA=100; go(3); go(4); page"), 3);
  assert.match(nodes.screen.innerHTML, /<h2>Strategy builder/);
  run("Object.assign(cfg,{name:'A',rules:[0]})");
  assert.equal(run("budget(cfg)"), 25);
  assert.equal(run("go(0); selectSource(5); budget(cfg)"), 25);
  assert.equal(run("go(1); go(2); go(3); go(4); go(5); run(); page"), 5);
  assert.equal(run("share({base:0,funding:1})"), .25);
  assert.equal(run("share({base:0,share:1})"), 1);
  assert.equal(run("share({base:1,share:1})"), .25);
  await run("cfg.method=0; cfg.period=0; cfg.cost=0; run()");
  assert.equal(run("page"), "result");
  assert.equal(run("current.dates[0]"), "2007-12-31");
  assert.ok(Math.abs(run("current.path.at(-1)") - (100 + 25 * 1.01**12)) < 1e-8);
  run("globalThis.replay=async c => simulate(c,await loadHistory(c))");
  assert.equal(run("current.path[0]"), 125);
  assert.equal(run("current.original[0]"), 100);
  assert.equal(run("current.standalone[0]"), 25);
  assert.equal(run("chartLines(current,'normalized').every(l=>l.points[0]===125)"), true);
  assert.equal(run("chartLines(current,'return').every(l=>l.points[0]===0)"), true);
  const old = run("chartLines({c:{capital:16132.37,strategyCapital:10000},path:[26132.37],original:[26132.37],standalone:[26132.37]},'value')");
  assert.ok(Math.abs(old[1].points[0] - 16132.37) < 1e-8);
  assert.equal(old[2].points[0], 10000);
  assert.equal(run("current.path.every((v,i) => Math.abs(v - 100 - current.standalone[i]) < 1e-9)"), true);
  assert.equal(run("saveRun(); fresh(); openRun(0); edit(); go(4); page"), 0);
  assert.equal(run("cfg.allocations[1].AAA"), 100);
  assert.equal(run("budget(cfg)"), 25);
  run("selectSource(4); cfg.mix.VTI=99");
  assert.equal(run("ready(0)"), false);
  run("selectSource(3); cfg.method=2");
  for (const method of [0, 1, 2]) {
    context.currentRun = await run(`replay({...cfg,method:${method},rules:[2]})`);
    run("current=currentRun");
    assert.equal(run("current.path.every((v,i) => Math.abs(v - current.original[i] - current.standalone[i]) < 1e-9)"), true);
  }
  const normal = await run("replay(cfg)"), indexed = await run("replay({...cfg,indexFund:1})");
  assert.deepEqual(normal.path, indexed.path);
  assert.deepEqual(normal.original, indexed.original);
  assert.notDeepEqual(normal.ref, indexed.ref);
  run("sources[2].push({key:42,account_id:7,account_name:'IRA',session:'2008-01-31',status:'confirmed',weights:{Cash:100},capital:200})");
  run("go(0); selectSource(2); cfg.period=0; cfg.method=0; go(1); go(2); go(3); go(4); go(5)");
  await run("run()");
  assert.match(nodes.message.textContent, /2007-12-31/);
  run("sources[2].push({...sources[2][0],key:41,session:'2007-12-31',capital:75,status:'estimated'})");
  await run("run()");
  assert.equal(run("current.original[0]"), 75);
  assert.equal(run("current.path[0]"), 100);
  assert.match(nodes.screen.innerHTML, /Reconstructed/);
  assert.equal(run("saveRun(); fresh(); openRun(0); edit(); cfg.sourceKey"), 7);
  assert.equal(run("fresh(); cfg.ids.length"), 0);
  await run("go(1); toggle(0); go(2); go(3); Object.assign(cfg,{name:'Raw',rules:[2],method:0}); go(4); go(5); run()");
  assert.equal(run("current.path[0]"), 10000);
  assert.match(nodes.screen.innerHTML, /Strategy only/);
  assert.doesNotMatch(nodes.screen.innerHTML, /Reference |Combined|NaN|undefined/);
  assert.equal(run("current.ref"), null);
  assert.ok(Math.abs(run("current.path.at(-1)") - 10000 * 0.9995 * 1.01**36) < 1e-7);
  for (const method of [0, 1, 2]) {
    const raw = await run(`replay({...cfg,method:${method}})`);
    const compared = await run(`replay({...cfg,method:${method},indexFund:1})`);
    assert.deepEqual(raw.path, compared.path);
    assert.equal(compared.ref[0], 10000);
  }
  assert.equal(run("saveRun(); fresh(); openRun(0); edit(); cfg.capital"), 0);
  assert.equal(run("Object.keys(cfg.mix).length"), 0);
  assert.equal(run("selectSource(5); cfg.capital"), 100000);
  run("selectSource(noPortfolio); go(1); go(2); go(3); go(4); go(5); cfg.method=ROLLING; draw()");
  assert.match(nodes.screen.innerHTML, /Window length/);
  await run("run()");
  assert.match(nodes.screen.innerHTML, /36 × 1-month/);
  assert.ok(Math.abs(run("current.windows[1].strategy") - .01) < 1e-10);
  const reset = await run("replay({...cfg, reset:1, span:1, indexFund:1})");
  assert.equal(reset.windows.length, 34);
  assert.ok(Math.abs(reset.windows[1].strategy - (.9995 * 1.01**3 - 1)) < 1e-10);
  assert.ok(Math.abs(reset.windows[1].benchmark - (.99**3 - 1)) < 1e-10);
  const varied = run(`simulate({...cfg,reset:1,period:0,rules:[0],look:0,cost:0},
    {columns:new Map([["AAA",[.05,-.1,.2,...Array(10).fill(.03)]]]),warmup:1,dates:[],prior:[],groups:["Tech"],
      symbols:["AAA"],weightsById:{0:1},blocks:[-.1,.2,...Array(10).fill(.03)].map(v=>[
        {date:"first",moves:[0]},{date:"last",moves:[v]}])})`);
  assert.ok(Math.abs(varied.windows[0].strategy + .1) < 1e-10);
  assert.equal(varied.windows[1].strategy, 0);
  assert.ok(Math.abs(varied.windows[2].strategy - .03) < 1e-10);
  await run("edit(); go(1); go(2); go(3); go(4); go(5); cfg.method=STRESS; draw(); run()");
  assert.match(nodes.screen.innerHTML, /COVID-19 selloff/);
  assert.equal(run("current.dates[0]"), "2020-01-31");
  assert.equal(run("current.dates.at(-1)"), "2020-03-31");
  assert.equal(run("current.path.length"), 3);
  assert.equal(run("saveRun(); fresh(); openRun(0); edit(); cfg.method"), 4);
});
