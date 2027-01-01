const test = require("node:test");
const assert = require("node:assert/strict");
const vm = require("node:vm");
const fs = require("node:fs");

function fixture() {
  const nodes = {
    "research-symbols":{textContent:'[{"s":"AAA","sector":"Tech","name":"A"}]'},
    "equity-backtest":{dataset:{user:1,end:"2020-03",returns:"/returns"}}, steps:{children:[]}
  };
  const fetch = async url => {
    const q = new URL(url,"https://example.test").searchParams;
    const n = Number(q.get("months"));
    const dates = Array.from({length:n+1},(_,i)=>new Date(Date.UTC(2020,3-n+i,0)).toISOString().slice(0,10));
    const prior = Array.from({length:+q.get("daily")},(_,i)=>"prior"+i);
    return {ok:true,headers:{get:()=>"application/json"},json:async()=>({
      dates, returns:Array(n).fill(.01),sessions:[...prior,...dates],
      daily:[...prior.map(()=>0),...Array(n).fill(.01)]
    })};
  };
  const context = vm.createContext({fetch,setTimeout, URLSearchParams,structuredClone,scrollTo(){},
    localStorage:{getItem(){},setItem(){}},document:{getElementById:id=>nodes[id]??={}}});
  const run = code=>vm.runInContext(code,context);
  for (const file of ["backtest_risk","equity_backtest"])
    run(fs.readFileSync(__dirname+"/../static/portfolio/"+file+".js","utf8"));
  run(`go(1);toggle(0);go(2);go(3);Object.assign(cfg,{name:"Risk",period:0,method:0,rules:[2],cost:0});go(4)`);
  return run;
}

test("risk step validates windows and individual overrides before step six",()=>{
  const run = fixture();
  assert.equal(run("cfg.risk.enabled"),false);
  assert.match(run("cfg.risk.enabled=true; riskSettings()"), /Expected shortfall/);
  assert.equal(run("cfg.risk.limits[0].days=1;go(5);page"),4);
  assert.doesNotMatch(run("riskSettings()"), /Simultaneous breaches/);
  assert.equal(run("Object.assign(cfg.risk.limits[0],{days:21,hard:1});ready(4)"),false);
  assert.equal(run("cfg.risk.limits[0].hard=20;go(5);page"),5);
});

test("risk measures use the full window, current weights and the adverse tail",()=>{
  const run = fixture();
  run(`const r=defaultRisk(); r.limits[0].days=r.limits[1].days=2;
    const hist=Array.from({length:252},(_,i)=>[-i/1000,0]);
    const measure=values=>riskMeasures(r,values,[.5,.25],hist,["Tech","Tech"])`);
  assert.equal(run("measure([100,80])[0]"),null);
  const [dd,vol,loss,v,e,sector] = run("measure([100,80,88])");
  assert.ok(Math.abs(dd-.2)<1e-9 && Math.abs(vol-Math.sqrt(.045*252))<1e-9);
  assert.equal(loss,0);
  assert.equal(v,.239/2);
  assert.ok(Math.abs(e-.245/2)<1e-9);
  assert.equal(sector,.75);
  assert.equal(run("r.confidence=1;measure([100,90])[3]"),.249/2);
});

test("ordinary breaches only report, individual overrides control exposure",()=>{
  const run = fixture();
  run(`const r=defaultRisk(), ordinary=assess(r,[.10,.25,.02,.02,.03,.30])`);
  assert.equal(run("r.limits.every(x=>x.override)"),true);
  assert.equal(run("ordinary.hits.length"),6);
  assert.equal(run("ordinary.action"),0);
  assert.equal(run("ordinary.trim"),false);
  assert.equal(run("assess(r,[.2,0,0,0,0,0]).action"),5);
  assert.equal(run("assess(r,[0,.4,.05,.04,.06,0]).action"),4);
  assert.equal(run("r.limits[0].override=false;assess(r,[.25,0,0,0,0,0]).action"),0);
});

test("next-close liquidation absorbs the intervening loss and leaves baseline intact",()=>{
  const run = fixture();
  const result = run(`cfg.risk.enabled=true;cfg.capital=100;cfg.risk.limits.forEach((x,i)=>x.active=i===2);
    cfg.risk.limits[2].action=5;
    dailyTrial(cfg,{blocks:[[0,-.1,-.1,.25].map((v,i)=>({moves:[v],date:"D"+i}))],
    symbols:["AAA"],groups:["Tech"],prior:[],warmup:0,dates:["start"],weightsById:{0:1}},[0],[{0:true}])`);
  assert.equal(result.original[1],100);
  assert.equal(result.standalone[1],8100);
  assert.equal(result.riskReport.uncontrolled.end,10225);
  assert.equal(result.riskReport.events[0].date,"D1");
  assert.equal(result.riskReport.events[0].execution,"D2");
});

test("caps are absolute, exits remain available and recovery waits for shadow clearance",()=>{
  const run = fixture();
  run(`const r=defaultRisk(), book=dailyBook(100,[.6,.2]),state={action:3,trim:false,age:0,clear:0};
    const clear={action:0,trim:false,hits:[]};
    const tick=hits=>updatePolicy(state,r,clear,{hits})`);
  assert.ok(Math.abs(run("sum(constrained(book,null,state,['A','B'],r))")-.5)<1e-12);
  assert.equal(run("state.action=1;sum(constrained(book,[0,.8],state,['A','B'],r))"),.2);
  assert.equal(run("updatePolicy(state,r,assess(r,[.2,0,0,0,0,0]),clear);for(let i=0;i<6;i++)tick([2]);state.action"),5);
  assert.equal(run("for(let i=0;i<5;i++)tick([]);state.action"),4);
  assert.equal(run("for(let i=0;i<5;i++)tick([]);state.action"),3);
});

test("daily mode supports all methods, rolling restarts and saved results",async()=>{
  const run=fixture();
  run("cfg.risk.enabled=true;cfg.risk.limits[5].override=false;go(5)");
  for (const method of [0,1,2,3,4]) {
    await run(`cfg.method=${method};cfg.rules=[0];cfg.reset=1;draw();run()`);
    assert.equal(run("page"),"result",run('$("message").textContent'));
    assert.match(run("result()"),/Daily risk results/);
    assert.equal(run("current.path.at(-1)"),run("current.riskReport.uncontrolled.end"));
    if (method===3) assert.equal(run("current.windows.length"),12);
    run("current.c.risk.ladder=[0,1,2,3,4,5];saveRun();fresh();openRun(0);edit();go(1);go(2);go(3);go(4);go(5)");
    assert.equal(run("cfg.risk.ladder"),undefined);
    assert.equal(run("cfg.risk.limits[5].override"),false);
    assert.equal(run("saved[0].c.risk.ladder.length"),6);
    assert.equal(run("cfg.risk.enabled"),true);
  }
});

test("sector overrides trim only concentrated sectors and use funded combined weights",()=>{
  const run = fixture();
  run(`const r=defaultRisk(), strategyBook=dailyBook(100,[.5,.3,.2]), base=dailyBook(300,[0,0,0]);
    const decision=assess(r,[null,null,0,0,0,.8])`);
  assert.equal(run("decision.trim"),true);
  assert.equal(run("sectorWeights(fractions(measured([strategyBook,base],2)),['A','A','B']).get('A')"),.2);
  const [a,b,c] = run("constrained(strategyBook,null,decision,['A','A','B'],r)");
  assert.ok(Math.abs(a+b-.3)<1e-12);
  assert.equal(c,.2);
  const combined = run("assess(r,[.11,.40,.02,0,0,.8])");
  assert.equal(combined.action,3);
  assert.equal(combined.trim,true);
});

test("daily observations retain the drawdown at each close, warming up only with prior data",()=>{
  const run = fixture();
  run(`const settings=defaultRisk();
    settings.limits[1].days=2;
    const observe=performanceTracker(settings,["Tech"]);
    const sample=(v,n)=>observe(dailyBook(v,[.75]),Array.from({length:n},()=>[-.04]));
    const initial=sample(100,250), falling=sample(80,251), recovered=sample(104,252)`);
  assert.equal(run("initial.sharpe"),null);
  assert.equal(run("falling.vol"),null);
  assert.equal(run("falling.varLoss"),null);
  assert.ok(Math.abs(run("falling.dd")+.2)<1e-10);
  assert.equal(run("recovered.dd"),0);
  assert.equal(run("recovered.worst"),run("falling.dd"));
  assert.equal(run("recovered.varLoss"),.03);
  assert.ok(Math.abs(run("recovered.es")-.03)<1e-10);
  assert.ok(Math.abs(run("recovered.sharpe")-Math.sqrt(252)*.05/Math.sqrt(.125))<1e-9);
  assert.match(run('tooltipContent({strategy:recovered,date:"D2"},"strategy",settings)'),/75.0%/);
});

test("breach counts track separate episodes and sectors reflect fills rather than orders",()=>{
  const run=fixture();
  const result = run(`cfg.risk.enabled=true; cfg.capital=10000; cfg.risk.limits[2].override=false;
    cfg.risk.limits.forEach((x,i)=>x.active=i===2);
    dailyTrial(cfg,{blocks:[[0,-.1,-.1,.1,-.1].map((v,i)=>({moves:[v],date:"D"+i}))],
      symbols:["AAA"],groups:["Tech"],prior:[],warmup:0,dates:["start"],weightsById:{0:1}},[0],[{0:true}])`);
  assert.equal(result.riskReport.breachCount,2);
  assert.equal(result.riskReport.breachDays,3);
  assert.equal(result.dailyHistory[0].strategy.sectors[0][0],"Cash");
  assert.equal(result.dailyHistory[1].combined.sectors[0][1],.5);
  assert.equal(result.dailyHistory[1].strategy.sectors[0][0],"Tech");
  assert.equal(result.dailyHistory.at(-1).combined.value,result.path.at(-1));
  assert.equal(result.dailyHistory.at(-1).marker,"Monitor");
});

test("daily result inspection, saved runs and previous month-only results",async()=>{
  const run = fixture();
  await run("go(5);run()");
  assert.match(run("result()"),/Risk breaches/);
  assert.match(run("result()"),/day-cursor/);
  assert.equal(run("current.dailyHistory.length"),13);
  assert.equal(run("dailyLines(current,'value')[0].points.at(-1)"),run("current.path.at(-1)"));
  run(`globalThis.DOMPoint=class {matrixTransform(){return {x:100,y:50}}};
    globalThis.innerWidth=900;globalThis.innerHeight=600;
    $("day-tip").style={};$("day-cursor").setAttribute=()=>{};
    const svg={dataset:{},getScreenCTM:()=>({})};
    inspectKey({currentTarget:svg,key:"End",preventDefault(){}})`);
  assert.equal(run("svg.dataset.index"),12);
  assert.match(run('$("day-tip").innerHTML'),/2020-03-31/);
  assert.match(run('$("day-tip").innerHTML'),/Insufficient history/);
  assert.equal(run("saveRun();fresh();openRun(0);current.dailyHistory.length"),13);
  assert.doesNotMatch(run("delete current.dailyHistory;result()"),/day-cursor|NaN|undefined/);
});
