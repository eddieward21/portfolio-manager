(() => {
  const $ = id => document.getElementById(id);
  const markets = {
    "Equity":[["ES","E-mini S&P 500",50,.25,[6052,6081,6118,6142,6189]],["NQ","E-mini Nasdaq-100",20,.25,[21780,21862,21975,22140,22210]]],
    "Fixed Income":[["ZN","10-Year Treasury Note",1000,1/64,[111.5,111.25,111.125,110.875,110.5]]],
    "Commodities":[["CL","WTI Crude Oil",1000,.01,[73.81,73.15,72.43,72.05,71.84]],["GC","Gold",100,.1,[2685,2702,2728,2742,2756]]],
    "FX":[["6E","Euro FX",125000,.00005,[1.0462,1.0491,1.0502,1.0538,1.0564]]],
    "Volatility":[["VX","VIX",1000,.05,[16.45,17.55,18.25,18.6,18.95]]]
  };
  const usd = n => n.toLocaleString("en-US",{style:"currency",currency:"USD",maximumFractionDigits:3});
  let group, months;
  function filter(name){
    group=markets[name];
    for(const b of $("tabs").children) b.setAttribute("aria-pressed",b.textContent===name);
    $("market").replaceChildren(...group.map(([root,label],i)=>new Option(root+" · "+label,i)));
    load();
  }
  function load(){
    const root=group[$("market").value][0];
    months=({CL:[2,3,4,5,6],GC:[2,4,6,8,12],VX:[1,2,3,4,5]})[root] || [3,6,9,12,15];
    $("month").replaceChildren(...months.map((m,i)=>new Option(new Date(2027,m-1,1).toLocaleString("en-US",{month:"long",year:"numeric"}),i)));
    draw(0);
  }
  function draw(i){
    $("month").value=i;
    const [root,label,mult,tick,p]=group[$("market").value];
    const codes=months.map(m=>root+"FGHJKMNQUVXZ"[(m-1)%12]+(m>12?"28":"27"));
    const price=n=>n.toLocaleString("en-US",{minimumFractionDigits:2,maximumFractionDigits:5});
    const change=["+0.48%","+0.39%","+0.27%","−0.06%","+0.12%"];
    const day=j=>'<span class="'+(j===3?"loss":"gain")+'">'+change[j]+'</span>';
    $("stats").innerHTML=[[codes[i]+" last",price(p[i])],["Day change",day(i)],["Contract value",usd(p[i]*mult)],["Tick size",tick],["Tick value",usd(tick*mult)]]
      .map(([k,v])=>'<div><dt>'+k+'</dt><dd>'+v+'</dd></div>').join("");
    if ($("chain").dataset.root !== root) {
      $("chain").dataset.root = root;
      $("chain").innerHTML=codes.map((c,j)=>`<tr><td><button data-index="${j}">${c}</button></td><td>${price(p[j])}</td><td>${day(j)}</td><td>${["128,440","62,105","19,208","4,803","1,526"][j]}</td></tr>`).join("");
    }
    for (const button of $("chain").querySelectorAll("button")) {
      button.setAttribute("aria-pressed", Number(button.dataset.index) === i);
    }
    $("caption").textContent=label+" · Last price by delivery month";
    $("slope").textContent=p[4]>p[0]?"Upward sloping":"Downward sloping";
    const hi=Math.max(...p), range=hi-Math.min(...p);
    const x=j=>102+462*(months[j]-months[0])/(months[4]-months[0]), y=j=>24+174*(hi-p[j])/range;
    const points=p.map((_,j)=>x(j)+","+y(j)).join(" ");
    $("chart").innerHTML=p.map((_,j)=>`<path d="M84 ${24+j*43.5}h512" stroke="var(--line)"/><text x="76" y="${29+j*43.5}" text-anchor="end">${price(hi-range*j/4)}</text>`).join("")+
      `<polygon points="102,216 ${points} 564,216" fill="var(--green)" opacity=".06"/><polyline points="${points}" fill="none" stroke="var(--green)" stroke-width="3"/>`+
      p.map((_,j)=>`<circle cx="${x(j)}" cy="${y(j)}" r="${i===j?8:5}" fill="var(--green)" stroke="white" stroke-width="2"/><text text-anchor="middle" x="${x(j)}" y="242" font-weight="${i===j?700:400}">${$("month").options[j].text.slice(0,3)} ’${codes[j].slice(-2)}</text>`).join("");
  }
  for(const name of Object.keys(markets)){
    const b=document.createElement("button"); b.textContent=name; b.onclick=()=>filter(name); $("tabs").append(b);
  }
  $("chain").onclick = e => {
    const button = e.target.closest("button");
    if (button) draw(Number(button.dataset.index));
  };
  $("market").onchange=load;
  $("month").onchange=()=>draw(+$("month").value);
  filter("Equity");
})();
