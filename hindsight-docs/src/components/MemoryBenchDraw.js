/* eslint-disable */
// The artifact's chart script, copied as-is except for: unused helpers dropped; the cache
// diagram placed left of centre with boxes at least 290px wide, so its side labels and box
// text fit the blog column; and the cost-chart tick labels 3px lower, clear of the y ticks.
// mount() only records each draw; MemoryBenchCharts.tsx calls it with css() reading the
// figure's own CSS variables.
let box=null;
const css=n=>getComputedStyle(box).getPropertyValue(n).trim();
export const DRAWS={};
function mount(id,draw){DRAWS[id]=draw;}
export function drawInto(id,el,svg,W,H){box=el;DRAWS[id](svg,W,H);}

const f3=v=>"."+Math.round(v*1000).toString().padStart(3,"0");

const hs=[0,0,1,26,54,71,89,81,58,48,35,23,20,14,16,17,9,10,4,2,3,3,2,0,1,2,0,2,1,0,7],raw=[0,0,0,1,10,23,30,57,45,63,53,52,48,28,37,28,18,11,14,14,7,6,5,7,3,1,5,4,3,4,23];
mount("hist",(svg,W,H)=>{
 const L=40,R=12,T=46,B=34,n=31,bw=(W-L-R)/n,y=v=>H-B-(H-T-B)*v/100,mute=css("--mute"),rule=css("--rule");
 let o="";for(const t of [0,25,50,75,100])o+=`<line x1="${L}" x2="${W-R}" y1="${y(t)}" y2="${y(t)}" stroke="${rule}"/><text x="${L-6}" y="${y(t)+4}" fill="${mute}" text-anchor="end">${t}</text>`;
 const bar=(a,c,dx)=>a.map((v,i)=>v?`<rect x="${L+i*bw+dx}" y="${y(v)}" width="${bw/2-1}" height="${y(0)-y(v)}" fill="${c}"/>`:"").join("");
 o+=bar(raw,css("--raw"),bw/2)+bar(hs,css("--hs"),0);
 for(let s=0;s<=60;s+=10)o+=`<text x="${L+(s/2)*bw}" y="${H-12}" fill="${mute}" text-anchor="middle">${s===60?"60+ s":s+" s"}</text>`;
 const med=(v,c,lab,ly)=>`<line x1="${L+(v/2)*bw}" x2="${L+(v/2)*bw}" y1="${ly+4}" y2="${y(0)}" stroke="${c}" stroke-dasharray="3 3"/><text x="${L+(v/2)*bw+5}" y="${ly}" fill="${c}" style="font-weight:700">${lab}</text>`;
 o+=med(15.2,css("--hs"),"Hindsight, median 15.2 s",14)+med(22.8,css("--raw"),"Raw log, median 22.8 s",32);
 svg.innerHTML=o;});

const fmt={pct:v=>v.toFixed(1)+"%",s:v=>v.toFixed(1)+" s",usd:v=>"$"+(v<.01?v.toFixed(4):v.toFixed(3)),sc:v=>f3(v)};
function card(id,panels){mount(id,(svg,W,H)=>{
 const ink=css("--ink"),mute=css("--mute"),rule=css("--rule"),gap=28,pw=(W-gap*(panels.length-1))/panels.length,lw=118;
 let o="";panels.forEach((p,k)=>{const x0=k*(pw+gap),bx=x0+lw,bwMax=pw-lw-70,mx=Math.max(...p.rows.map(r=>r[1]));
  o+=`<text x="${x0}" y="16" fill="${ink}" style="font-weight:700">${p.t}</text><text x="${x0+pw}" y="16" fill="${mute}" text-anchor="end">${p.better}</text><line x1="${x0}" x2="${x0+pw}" y1="26" y2="26" stroke="${rule}"/>`;
  const rh=(H-36)/3.2;
  p.rows.forEach(([n,v,c],i)=>{const y=40+i*rh,w=Math.max(2,bwMax*v/mx),col=css(c);
   o+=`<text x="${x0}" y="${y+rh*.55}" fill="${ink}">${n}</text><rect x="${bx}" y="${y+rh*.18}" width="${w}" height="${rh*.6}" fill="${col}" rx="2"/><text x="${bx+w+6}" y="${y+rh*.55}" fill="${ink}" style="font-variant-numeric:tabular-nums;font-weight:700">${fmt[p.f](v)}</text>`;});});
 svg.innerHTML=o;});}
card("card-int",[
 {t:"Quality",better:"tests passed, higher is better",f:"pct",rows:[["Hindsight",71.3,"--hs"],["Raw log",70.3,"--raw"]]},
 {t:"Time",better:"median reply, lower is better",f:"s",rows:[["Hindsight",15.2,"--hs"],["Raw log",22.9,"--raw"]]},
 {t:"Cost",better:"per question, lower is better",f:"usd",rows:[["Hindsight",.0055,"--hs"],["Raw log",.0067,"--raw"]]}]);
card("card-cl",[
 {t:"Quality",better:"mean reward, higher is better",f:"sc",rows:[["Hindsight",.515,"--hs"],["Hindsight, 1,024",.46,"--hs"],["Raw log",.333,"--raw"]]},
 {t:"Time",better:"per question, lower is better",f:"s",rows:[["Hindsight",32,"--hs"],["Raw log",26,"--raw"]]},
 {t:"Cost",better:"per question, lower is better",f:"usd",rows:[["Hindsight",.024,"--hs"],["Hindsight, 1,024",.017,"--hs"],["Raw log",.004,"--raw"]]}]);
card("card-tri",[
 {t:"Quality",better:"tickets right, higher is better",f:"pct",rows:[["Hindsight",91.8,"--hs"],["Raw log",92.0,"--raw"]]},
 {t:"Time",better:"median per ticket, lower is better",f:"s",rows:[["Hindsight",18.5,"--hs"],["Raw log",21.2,"--raw"]]},
 {t:"Cost",better:"per ticket, lower is better",f:"usd",rows:[["Hindsight",.0138,"--hs"],["Raw log",.0146,"--raw"]]}]);
mount("payback",(svg,W,H)=>{
 const L=56,R=96,T=30,B=40,N=20000,MEAS=600,M=150,ink=css("--ink"),mute=css("--mute"),rule=css("--rule"),soft=css("--soft");
 const x=q=>L+(W-L-R)*q/N,y=c=>H-B-(H-T-B)*c/M;
 let o=`<rect x="${x(0)}" y="${T}" width="${x(MEAS)-x(0)}" height="${H-B-T}" fill="${soft}"/>`;
 for(const t of [0,50,100,150])o+=`<line x1="${L}" x2="${W-R}" y1="${y(t)}" y2="${y(t)}" stroke="${rule}"/><text x="${L-6}" y="${y(t)+4}" fill="${mute}" text-anchor="end">$${t}</text>`;
 for(const q of [0,5000,10000,15000,20000])o+=`<text x="${x(q)}" y="${H-14}" fill="${mute}" text-anchor="middle">${q?q/1000+"k":"0"} questions</text>`;
 [["Hindsight",css("--hs"),11,.0055],["Raw log",css("--raw"),0,.0067]].forEach(([n,c,a,b])=>{
  o+=`<line x1="${x(0)}" y1="${y(a)}" x2="${x(MEAS)}" y2="${y(a+MEAS*b)}" stroke="${c}" stroke-width="3"/>`;
  o+=`<line x1="${x(MEAS)}" y1="${y(a+MEAS*b)}" x2="${x(N)}" y2="${y(a+N*b)}" stroke="${c}" stroke-width="2" stroke-dasharray="6 5"/>`;
  o+=`<text x="${x(N)+6}" y="${y(a+N*b)+(n==="Raw log"?-2:14)}" fill="${c}" style="font-weight:700">${n} $${Math.round(a+N*b)}</text>`;});
 const qx=11/(.0067-.0055);o+=`<circle cx="${x(qx)}" cy="${y(.0067*qx)}" r="4" fill="${ink}"/><text x="${x(qx)}" y="${y(.0067*qx)+20}" fill="${ink}" text-anchor="middle">even at ~9k</text>`;
 o+=`<text x="${x(MEAS)+6}" y="${T+14}" fill="${ink}" style="font-weight:700">measured: 600 questions</text><text x="${x(N)}" y="${T+14}" fill="${mute}" text-anchor="end">dashed: projected at the measured cost per question</text>`;
 svg.innerHTML=o;});

mount("split",(svg,W,H)=>{
 const ink=css("--ink"),mute=css("--mute"),rule=css("--rule"),bg=css("--bg"),L=96,R=16,T=34,M=28,x=v=>L+(W-L-R)*v/28;
 const rows=[["Hindsight","--hs",16.3,2.6,1.08,.77,"2.6 model calls · 1.5 recalls (0.73 s each)"],["Raw log","--raw",25.1,6.6,.26,1.03,"6.6 model calls · 7.2 searches (0.3 s in all)"]];
 let o="";for(const t of [0,5,10,15,20,25])o+=`<line x1="${x(t)}" x2="${x(t)}" y1="${T-6}" y2="${H-24}" stroke="${rule}"/><text x="${x(t)}" y="${H-8}" fill="${mute}" text-anchor="middle">${t} s</text>`;
 rows.forEach(([n,c,mo,k,me,re,lab],i)=>{const col=css(c),y=T+i*(M+38),per=mo/k;let cx=0;
  o+=`<text x="0" y="${y+M*.68}" fill="${ink}" style="font-weight:700">${n}</text>`;
  if(n==="Hindsight"){o+=`<rect x="${x(0)}" y="${y}" width="${x(me)-x(0)}" height="${M}" fill="${col}" opacity=".35"/>`;cx=me;}
  for(let j=0;j<k;j++){const w=Math.min(per,mo-j*per);o+=`<rect x="${x(cx)}" y="${y}" width="${x(cx+w)-x(cx)-1.5}" height="${M}" fill="${col}"/>`;cx+=w;
   if(n!=="Hindsight"&&j<k-1){o+=`<rect x="${x(cx)-1.5}" y="${y-3}" width="3" height="${M+6}" fill="${ink}"/>`;}}
  if(n!=="Hindsight")cx+=me;
  o+=`<rect x="${x(cx)}" y="${y}" width="${x(cx+re)-x(cx)}" height="${M}" fill="${css("--st")}"/>`;cx+=re;
  o+=`<text x="${x(cx)+8}" y="${y+M*.68}" fill="${ink}" style="font-weight:700">${(mo+me+re).toFixed(1)} s</text><text x="${x(0)}" y="${y+M+15}" fill="${mute}">${lab}</text>`;});
 const ly=12;const lx=[L,L+150,L+330,L+470];o+=`<rect x="${lx[0]}" y="${ly-9}" width="6" height="12" fill="${css("--hs")}"/><rect x="${lx[0]+6}" y="${ly-9}" width="6" height="12" fill="${css("--raw")}"/><text x="${lx[0]+18}" y="${ly+1}" fill="${mute}">model call</text>`;
 o+=`<rect x="${lx[1]}" y="${ly-9}" width="12" height="12" fill="${css("--hs")}" opacity=".35"/><text x="${lx[1]+18}" y="${ly+1}" fill="${mute}">Hindsight recall</text>`;
 o+=`<rect x="${lx[2]+4}" y="${ly-10}" width="3" height="14" fill="${ink}"/><text x="${lx[2]+18}" y="${ly+1}" fill="${mute}">log search</text>`;
 o+=`<rect x="${lx[3]}" y="${ly-9}" width="12" height="12" fill="${css("--st")}"/><text x="${lx[3]+18}" y="${ly+1}" fill="${mute}">other</text>`;
 svg.innerHTML=o;});
mount("cache",(svg,W,H)=>{
 const ink=css("--ink"),mute=css("--mute"),rule=css("--rule"),hc=css("--hs"),rc=css("--raw"),soft=css("--soft");
 const cx=W*.45,bw=Math.min(340,Math.max(290,W*.36)),x0=cx-bw/2,big="font:800 17px 'Red Hat Display',sans-serif";
 const box=(y,h,t,sub,c,f)=>`<rect x="${x0}" y="${y}" width="${bw}" height="${h}" rx="8" fill="${f}" stroke="${c}" stroke-width="2"/><text x="${cx}" y="${y+h/2-2}" fill="${ink}" text-anchor="middle" style="${big}">${t}</text><text x="${cx}" y="${y+h/2+18}" fill="${mute}" text-anchor="middle">${sub}</text>`;
 const A=(x1,y1,x2,y2,c,d)=>{const a=Math.atan2(y2-y1,x2-x1),hx=x2-10*Math.cos(a),hy=y2-10*Math.sin(a);return `<line x1="${x1}" y1="${y1}" x2="${hx}" y2="${hy}" stroke="${c}" stroke-width="2.5" ${d?'stroke-dasharray="7 6"':''}/><path d="M${x2},${y2} L${hx-6*Math.sin(a)},${hy+6*Math.cos(a)} L${hx+6*Math.sin(a)},${hy-6*Math.cos(a)} Z" fill="${c}"/>`;};
 const yA=10,yM=160,yL=320,h=64,g1=(yA+h+yM)/2,g2=(yM+h+yL)/2;
 let o=box(yA,h,"Agent","the main model answers",rule,soft);
 o+=box(yM,h,"Learned memory","the cache: facts, lessons, pages",hc,`color-mix(in srgb,${hc} 16%,${soft})`);
 o+=box(yL,h,"Raw log","every event, kept as is: the source of truth",rc,`color-mix(in srgb,${rc} 14%,${soft})`);
 // write path (left)
 const lx=x0-60;
 o+=A(lx-120,yL+h/2,x0,yL+h/2,mute)+`<text x="${lx-120}" y="${yL+h/2-10}" fill="${ink}" style="font-weight:700">New event</text>`;
 o+=A(x0+24,yL,x0+24,yM+h,hc);
 o+=`<text x="${x0+12}" y="${g2-4}" fill="${hc}" text-anchor="end" style="font-weight:800">Pay once, at write</text><text x="${x0+12}" y="${g2+14}" fill="${mute}" text-anchor="end">a small model learns: $0.0054 a ticket</text>`;
 // read with cache
 o+=A(cx-40,yM,cx-40,yA+h,hc);
 o+=`<text x="${cx-52}" y="${g1-4}" fill="${hc}" text-anchor="end" style="font-weight:800">Read with the cache</text><text x="${cx-52}" y="${g1+14}" fill="${mute}" text-anchor="end">2.6 memory calls, 133k tokens to the main model</text>`;
 // read without cache (right, dashed, bypass)
 const rx=x0+bw+40;
 o+=`<path d="M${x0+bw},${yL+h/2} H${rx} V${yA+h/2+10}" fill="none" stroke="${rc}" stroke-width="2.5" stroke-dasharray="7 6"/>`+A(rx,yA+h/2,x0+bw,yA+h/2,rc,1);
 o+=`<text x="${rx+14}" y="${(yA+yL)/2+h/2-8}" fill="${rc}" style="font-weight:800">Read without a cache</text><text x="${rx+14}" y="${(yA+yL)/2+h/2+10}" fill="${mute}">the agent searches the log itself:</text><text x="${rx+14}" y="${(yA+yL)/2+h/2+28}" fill="${mute}">12.4 searches, 497k tokens, on every ticket</text>`;
 svg.innerHTML=o;});
mount("trade",(svg,W,H)=>{
 const ink=css("--ink"),mute=css("--mute"),rule=css("--rule"),hc=css("--hs"),rc=css("--raw"),bg=css("--bg");
 const panels=[
  {t:"Interactive · DolphinBench",y0:62,y1:75,yt:[62,66,70,74],yf:v=>v+"%",x1:.008,xt:[0,.002,.004,.006,.008],
   pts:[["Raw log",.0067,70.3,"22.9 s","raw",10,-4,"start"],["Hindsight",.0055,71.3,"15.2 s","hs",-10,-24,"end"],["1,024 tokens",.0037,64.8,"15.6 s","alt",10,2,"start"],["8,192 tokens",.0071,71.8,"16.3 s","alt",4,-34,"middle"]]},
  {t:"Deep work · CL Bench",y0:.3,y1:.56,yt:[.3,.4,.5],yf:v=>v.toFixed(2).slice(1),x1:.03,xt:[0,.01,.02,.03],
   pts:[["Raw log",.004,.333,"26 s","raw",10,2,"start"],["Hindsight",.024,.515,"32 s","hs",-10,-24,"end"],["1,024-token cap",.017,.46,"","alt",10,-10,"start"]]},
  {t:"Background · TriageBench",y0:86,y1:94,yt:[86,88,90,92,94],yf:v=>v+"%",x1:.02,xt:[0,.005,.01,.015],
   pts:[["Raw log",.0146,92.0,"21.2 s","raw",10,-24,"start"],["Hindsight",.0138,91.8,"18.5 s","hs",-10,-24,"end"],["Hindsight, no pause",.0134,88.6,"19.3 s","hollow",-10,2,"end"]]}];
 const gap=34,pw=(W-gap*2)/3,L=46,R=10,T=34,B=44;let o="";
 panels.forEach((p,k)=>{const x0=k*(pw+gap),X=v=>x0+L+(pw-L-R)*v/p.x1,Y=v=>H-B-(H-T-B)*(v-p.y0)/(p.y1-p.y0);
  o+=`<text x="${x0}" y="14" fill="${ink}" style="font-weight:700">${p.t}</text>`;
  p.yt.forEach(t=>o+=`<line x1="${x0+L}" x2="${x0+pw-R}" y1="${Y(t)}" y2="${Y(t)}" stroke="${rule}"/><text x="${x0+L-6}" y="${Y(t)+4}" fill="${mute}" text-anchor="end">${p.yf(t)}</text>`);
  p.xt.forEach(t=>o+=`<text x="${X(t)}" y="${H-B+19}" fill="${mute}" text-anchor="middle">$${t?String(+t.toFixed(3)):0}</text>`);
  o+=`<text x="${x0+L}" y="${H-8}" fill="${mute}">cost per ${k==2?"ticket":"question"} →</text><text x="${x0+L+4}" y="${T+8}" fill="${mute}" style="font-size:12px">↖ better</text>`;
  const A=p.pts[0],Bp=p.pts[1],ax=X(A[1]),ay=Y(A[2]),bx=X(Bp[1]),by=Y(Bp[2]),ang=Math.atan2(by-ay,bx-ax),hx=bx-11*Math.cos(ang),hy=by-11*Math.sin(ang);
  o+=`<line x1="${ax}" y1="${ay}" x2="${hx}" y2="${hy}" stroke="${mute}" stroke-width="1.5" stroke-dasharray="4 3"/><path d="M${hx+4*Math.cos(ang)},${hy+4*Math.sin(ang)} L${hx-5*Math.sin(ang)},${hy+5*Math.cos(ang)} L${hx+5*Math.sin(ang)},${hy-5*Math.cos(ang)} Z" fill="${mute}"/>`;
  p.pts.forEach(([n,x,y,t,kind,dx,dy,an])=>{const c=kind==="raw"?rc:hc,cx=X(x),cy=Y(y),dim=kind==="alt"||kind==="hollow";
   o+=kind==="hollow"?`<circle cx="${cx}" cy="${cy}" r="6" fill="${bg}" stroke="${c}" stroke-width="2.5"/>`:`<circle cx="${cx}" cy="${cy}" r="${kind==="alt"?5:7}" fill="${c}" ${kind==="alt"?'opacity=".55"':''} stroke="${bg}" stroke-width="2"/>`;
   o+=`<text x="${cx+dx}" y="${cy+dy+8}" fill="${dim?mute:c}" text-anchor="${an}" style="font-weight:${dim?500:800}">${n}</text>`+(t?`<text x="${cx+dx}" y="${cy+dy+22}" fill="${mute}" text-anchor="${an}" style="font-size:12px">${t}</text>`:"");});});
 svg.innerHTML=o;});

mount("clstage",(svg,W,H)=>{
 const ink=css("--ink"),mute=css("--mute"),rule=css("--rule"),hc=css("--hs"),rc=css("--raw");
 const gap=60,pw=(W-gap)/2,L=48,R=110,T=34,B=36;let o="";
 const panels=[
  {t:"Score",lo:0,hi:.8,ticks:[0,.2,.4,.6,.8],tf:v=>v?v.toFixed(1).slice(1):"0",
   s:[["Hindsight",hc,[.581,.449],[[.55,.52],[.74,.50],[.52,.47],[.42,.26],[.68,.50]]],["Raw log",rc,[.451,.215],[[.44,.21],[.45,.31],[.49,.15],[.40,.23],[.47,.17]]]],f:v=>v.toFixed(3).slice(1)},
  {t:"Queries to the task database per correct answer",lo:0,hi:5,ticks:[0,1,2,3,4,5],tf:v=>v,
   s:[["Raw log",rc,[3.92,4.23],[]],["Hindsight",hc,[2.39,1.78],[]]],f:v=>v.toFixed(1)}];
 panels.forEach((p,k)=>{const x0=k*(pw+gap),xa=x0+L+76,xb=x0+pw-R,y=v=>H-B-(H-T-B)*(v-p.lo)/(p.hi-p.lo);
  o+=`<text x="${x0}" y="14" fill="${ink}" style="font-weight:700">${p.t}</text>`;
  p.ticks.forEach(t=>o+=`<line x1="${x0+L}" x2="${x0+pw-R+20}" y1="${y(t)}" y2="${y(t)}" stroke="${rule}"/><text x="${x0+L-6}" y="${y(t)+4}" fill="${mute}" text-anchor="end">${p.tf(t)}</text>`);
  o+=`<text x="${xa}" y="${H-12}" fill="${mute}" text-anchor="middle">before the change</text><text x="${xb}" y="${H-12}" fill="${mute}" text-anchor="middle">after</text>`;
  p.s.forEach(([n,c,m,runs])=>{runs.forEach(r=>o+=`<line x1="${xa}" y1="${y(r[0])}" x2="${xb}" y2="${y(r[1])}" stroke="${c}" stroke-opacity=".25" stroke-width="1.2"/>`);
   o+=`<line x1="${xa}" y1="${y(m[0])}" x2="${xb}" y2="${y(m[1])}" stroke="${c}" stroke-width="3.5"/><circle cx="${xa}" cy="${y(m[0])}" r="5" fill="${c}"/><circle cx="${xb}" cy="${y(m[1])}" r="5" fill="${c}"/>`;
   o+=`<text x="${xa-10}" y="${y(m[0])+4}" fill="${c}" text-anchor="end" style="font-weight:700">${p.f(m[0])}</text><text x="${xb+10}" y="${y(m[1])+4}" fill="${c}" style="font-weight:800">${n} ${p.f(m[1])}</text>`;});});
 svg.innerHTML=o;});
mount("tricost",(svg,W,H)=>{
 const ink=css("--ink"),mute=css("--mute"),rule=css("--rule"),hc=css("--hs"),rc=css("--raw");
 const lab=["1–100","101–200","201–300","301–400","401–500"],srv=.0054;
 const raw=[.0084,.0126,.0153,.0174,.0193],hsa=[.0071,.0087,.0084,.0091,.0086],accR=[90,93,91,93,93],accH=[89,89,92,94,95];
 const gap=50,pw1=(W-gap)*.58,pw2=W-gap-pw1,L=52,T=34,B=36;let o="";
 {const x0=0,M=.025,y=v=>H-B-(H-T-B)*v/M,g=(pw1-L)/5,bw=g*.32;
  o+=`<text x="${x0}" y="14" fill="${ink}" style="font-weight:700">Cost per ticket</text>`;
  [0,.005,.01,.015,.02,.025].forEach(t=>o+=`<line x1="${L}" x2="${pw1}" y1="${y(t)}" y2="${y(t)}" stroke="${rule}"/><text x="${L-6}" y="${y(t)+4}" fill="${mute}" text-anchor="end">$${t?String(+t.toFixed(3)):0}</text>`);
  lab.forEach((l,i)=>{const xc=L+g*(i+.5),xr=xc-bw-2,xh=xc+2;
   o+=`<rect x="${xr}" y="${y(raw[i])}" width="${bw}" height="${y(0)-y(raw[i])}" fill="${rc}"/>`;
   o+=`<rect x="${xh}" y="${y(hsa[i])}" width="${bw}" height="${y(0)-y(hsa[i])}" fill="${hc}"/><rect x="${xh}" y="${y(hsa[i]+srv)}" width="${bw}" height="${y(hsa[i])-y(hsa[i]+srv)}" fill="${hc}" opacity=".45"/>`;
   o+=`<text x="${xc}" y="${H-12}" fill="${mute}" text-anchor="middle">${l}</text>`;});
  const xe=L+g*4.5;o+=`<text x="${xe-bw/2-2}" y="${y(raw[4])-6}" fill="${rc}" text-anchor="middle" style="font-weight:700">$${raw[4].toFixed(3)}</text><text x="${xe+bw/2+2}" y="${y(hsa[4]+srv)-6}" fill="${hc}" text-anchor="middle" style="font-weight:700">$${(hsa[4]+srv).toFixed(3)}</text>`;
  o+=`<rect x="${L+6}" y="${T+2}" width="10" height="10" fill="${rc}"/><text x="${L+22}" y="${T+11}" fill="${ink}">Raw log</text><rect x="${L+92}" y="${T+2}" width="10" height="10" fill="${hc}"/><text x="${L+108}" y="${T+11}" fill="${ink}">Hindsight agent</text><rect x="${L+228}" y="${T+2}" width="10" height="10" fill="${hc}" opacity=".45"/><text x="${L+244}" y="${T+11}" fill="${ink}">Hindsight server</text>`;}
 {const x0=pw1+gap,M0=85,M1=100,y=v=>H-B-(H-T-B)*(v-M0)/(M1-M0),x=i=>x0+L+(pw2-L-130)*i/4;
  o+=`<text x="${x0}" y="14" fill="${ink}" style="font-weight:700">Tickets right</text>`;
  [85,90,95,100].forEach(t=>o+=`<line x1="${x0+L}" x2="${x0+pw2-130}" y1="${y(t)}" y2="${y(t)}" stroke="${rule}"/><text x="${x0+L-6}" y="${y(t)+4}" fill="${mute}" text-anchor="end">${t}%</text>`);
  [0,2,4].forEach(i=>o+=`<text x="${x(i)}" y="${H-12}" fill="${mute}" text-anchor="middle">${lab[i]}</text>`);
  [["Hindsight",hc,accH,-4],["Raw log",rc,accR,14]].forEach(([n,c,v,dy])=>{o+=`<polyline points="${v.map((d,i)=>x(i)+","+y(d)).join(" ")}" fill="none" stroke="${c}" stroke-width="3"/>`;v.forEach((d,i)=>o+=`<circle cx="${x(i)}" cy="${y(d)}" r="3.5" fill="${c}"/>`);o+=`<text x="${x(4)+8}" y="${y(v[4])+dy}" fill="${c}" style="font-weight:700">${n} ${v[4]}%</text>`;});}
 svg.innerHTML=o;});
mount("radar",(svg,W,H)=>{
 const ink=css("--ink"),rule=css("--rule");
 const dims=["Time budget","Volume","Model strength","Repetition","Cost of a|wrong memory"];
 const F=[["Interactive","--f2",[1,4,3,4,4]],["Deep work","--f1",[5,1,5,2,2]],["Background","--f3",[5,5,1,5,4]]];
 const cx=W/2,cy=H/2-6,rad=Math.min(W,H)/2-92,ang=i=>-Math.PI/2+i*2*Math.PI/5,px=(i,v)=>cx+Math.cos(ang(i))*rad*v/5,py=(i,v)=>cy+Math.sin(ang(i))*rad*v/5;
 let o="";[1,2,3,4,5].forEach(l=>o+=`<polygon points="${dims.map((d,i)=>px(i,l)+","+py(i,l)).join(" ")}" fill="none" stroke="${rule}"/>`);
 dims.forEach((d,i)=>{o+=`<line x1="${cx}" y1="${cy}" x2="${px(i,5)}" y2="${py(i,5)}" stroke="${rule}"/>`;const c=Math.cos(ang(i)),an=Math.abs(c)<.2?"middle":c>0?"start":"end";
  d.split("|").forEach((ln,k)=>o+=`<text x="${px(i,5.8)}" y="${py(i,5.8)+4+k*15-(i===0?6:0)}" fill="${ink}" text-anchor="${an}" style="font-weight:600;font-size:12.5px">${ln}</text>`);});
 F.forEach(([n,v,vals])=>{const c=css(v);o+=`<polygon points="${vals.map((x,i)=>px(i,x)+","+py(i,x)).join(" ")}" fill="${c}" fill-opacity=".1" stroke="${c}" stroke-width="2.2"/>`;vals.forEach((x,i)=>o+=`<circle cx="${px(i,x)}" cy="${py(i,x)}" r="3.5" fill="${c}"/>`);});
 F.forEach(([n,v],k)=>{const c=css(v),lx=W/2-150+k*105;o+=`<rect x="${lx}" y="${H-16}" width="12" height="12" rx="2" fill="${c}" fill-opacity=".35" stroke="${c}" stroke-width="2"/><text x="${lx+18}" y="${H-6}" fill="${ink}" style="font-size:12.5px">${n}</text>`;});
 svg.innerHTML=o;});

mount("proj",(svg,W,H)=>{
 const ink=css("--ink"),mute=css("--mute"),rule=css("--rule"),rc=css("--raw"),hc=css("--hs"),N=3650000,M=220,gap=40,R=28,L=50,T=66,B=34;
 const w1=W*.24,pw=(W-w1-gap*2)/2;
 const cum=(c,halve,m)=>{let t=0;for(let yr=0;yr<3;yr++){const a=Math.min(Math.max(m-12*yr,0),12);t+=c*N*a/12*(halve?Math.pow(.5,yr):1);}return t/1000;};
 let o="";
 {const hr=[["Raw log",rc,27.9*10000/3600],["Hindsight",hc,21.8*10000/3600]],y=v=>H-B-(H-T-B)*v/100,bw=w1*.26;
  o+=`<text x="0" y="16" fill="${ink}" style="font-weight:700">Agent time per day</text><text x="0" y="38" fill="${mute}">${Math.round(hr[0][2]-hr[1][2])} hours more with the raw log</text>`;
  for(const v of [0,25,50,75,100])o+=`<line x1="${L-14}" x2="${w1}" y1="${y(v)}" y2="${y(v)}" stroke="${rule}"/><text x="${L-20}" y="${y(v)+4}" fill="${mute}" text-anchor="end">${v} h</text>`;
  hr.forEach(([n,c,v],i)=>{const bx=L+i*(bw+w1*.14);o+=`<rect x="${bx}" y="${y(v)}" width="${bw}" height="${y(0)-y(v)}" fill="${c}" rx="2"/><text x="${bx+bw/2}" y="${y(v)-6}" fill="${c}" text-anchor="middle" style="font-weight:700">${Math.round(v)} h</text><text x="${bx+bw/2}" y="${H-12}" fill="${mute}" text-anchor="middle">${n}</text>`;});}
 [["Cost, at today's prices",false],["Cost, if model prices halve every year",true]].forEach(([title,h],k)=>{
  const x0=w1+gap+k*(pw+gap),x=m=>x0+L+(pw-L-R)*m/36,y=v=>H-B-(H-T-B)*v/M;
  o+=`<text x="${x0}" y="16" fill="${ink}" style="font-weight:700">${title}</text>`;
  for(const v of [0,50,100,150,200])o+=`<line x1="${x0+L}" x2="${x(36)}" y1="${y(v)}" y2="${y(v)}" stroke="${rule}"/><text x="${x0+L-6}" y="${y(v)+4}" fill="${mute}" text-anchor="end">$${v}k</text>`;
  for(const m of [0,12,24,36])o+=`<text x="${x(m)}" y="${H-12}" fill="${mute}" text-anchor="middle">${m?("year "+m/12):"today"}</text>`;
  const R1=[],H1=[];for(let m=0;m<=36;m++){R1.push([x(m),y(cum(.0184,h,m))]);H1.push([x(m),y(cum(.0140,h,m))]);}
  o+=`<polygon points="${R1.map(q=>q.join(",")).join(" ")} ${H1.slice().reverse().map(q=>q.join(",")).join(" ")}" fill="${rc}" opacity=".13"/>`;
  [[R1,rc],[H1,hc]].forEach(([P,c])=>o+=`<polyline fill="none" stroke="${c}" stroke-width="3" points="${P.map(q=>q.join(",")).join(" ")}"/>`);
  const r=cum(.0184,h,36),hs=cum(.0140,h,36);
  o+=`<text x="${x0}" y="38" style="font-weight:700"><tspan fill="${rc}">Raw log $${Math.round(r)}k</tspan><tspan fill="${mute}" style="font-weight:400">  ·  </tspan><tspan fill="${hc}">Hindsight $${Math.round(hs)}k</tspan><tspan fill="${mute}" style="font-weight:400">  ·  difference $${Math.round(r-hs)}k</tspan></text>`;});
 svg.innerHTML=o;});


mount("improve",(svg,W,H)=>{
 const ink=css("--ink"),mute=css("--mute"),rule=css("--rule"),soft=css("--soft"),hs=css("--hs"),raw=css("--raw");
 const LW=86,gap=22,bh=62,bw=(W-LW-gap*3)/4;
 const rows=[["Raw log",raw,[[0,"Every message","as it arrived","fixed once written"],[1,"Search","full-text, BM25","with search tooling"],[3,"Main model","reads search results","with new models"]]],
             ["Hindsight",hs,[[0,"Every message","kept as the source","fixed once written"],[1,"Writing model","extracts, merges","with learned models"],[2,"Ranking","hs-decide-1-flash","with learned models"],[3,"Main model","reads a short recall","with new models"]]]];
 let o="";
 rows.forEach(([n,c,boxes],r)=>{const y=30+r*(bh+82);let prev=null;
  o+=`<text x="0" y="${y+bh/2+5}" fill="${c}" style="font-weight:700">${n}</text>`;
  boxes.forEach(([col,a,b,lab])=>{const bx=LW+col*(bw+gap),fixed=col===0;
   if(prev!==null){const px=LW+prev*(bw+gap)+bw;o+=`<line x1="${px+3}" x2="${bx-6}" y1="${y+bh/2}" y2="${y+bh/2}" stroke="${mute}" stroke-width="1.5"/><path d="M${bx-6},${y+bh/2-4} L${bx},${y+bh/2} L${bx-6},${y+bh/2+4}" fill="${mute}"/>`;}
   prev=col;
   o+=fixed?`<rect x="${bx}" y="${y}" width="${bw}" height="${bh}" rx="6" fill="${soft}" stroke="${rule}" stroke-width="1.5" stroke-dasharray="4 3"/>`
     :`<rect x="${bx}" y="${y}" width="${bw}" height="${bh}" rx="6" fill="${c}" opacity=".16"/><rect x="${bx}" y="${y}" width="${bw}" height="${bh}" rx="6" fill="none" stroke="${c}" stroke-width="1.5"/>`;
   o+=`<text x="${bx+bw/2}" y="${y+26}" fill="${ink}" text-anchor="middle" style="font-weight:700">${a}</text><text x="${bx+bw/2}" y="${y+45}" fill="${mute}" text-anchor="middle">${b}</text>`;
   o+=fixed?`<text x="${bx+bw/2}" y="${y+bh+17}" fill="${mute}" text-anchor="middle">${lab}</text>`:`<text x="${bx+bw/2}" y="${y+bh+17}" fill="${c}" text-anchor="middle" style="font-weight:700">improves</text><text x="${bx+bw/2}" y="${y+bh+33}" fill="${c}" text-anchor="middle">${lab}</text>`;});});
 svg.innerHTML=o;});

mount("payrw",(svg,W,H)=>{
 const ink=css("--ink"),mute=css("--mute"),rule=css("--rule"),hc=css("--hs"),rc=css("--raw");
 const L=110,R=90,T=34,M=.025,x=v=>L+(W-L-R)*v/M;
 const groups=[["Average ticket",[["Hindsight",hc,.0046,.0092],["Raw log",rc,0,.0146]]],["Tickets 401–500",[["Hindsight",hc,.0046,.0094],["Raw log",rc,0,.0193]]]];
 let o="";[0,.005,.01,.015,.02,.025].forEach(t=>o+=`<line x1="${x(t)}" x2="${x(t)}" y1="${T-8}" y2="${H-26}" stroke="${rule}"/><text x="${x(t)}" y="${H-10}" fill="${mute}" text-anchor="middle">$${t?String(+t.toFixed(3)):0}</text>`);
 o+=`<rect x="${L}" y="6" width="12" height="12" fill="${hc}" opacity=".45"/><text x="${L+18}" y="16" fill="${ink}">paid at write, by a small model</text><rect x="${L+240}" y="6" width="12" height="12" fill="${hc}"/><rect x="${L+252}" y="6" width="12" height="12" fill="${rc}"/><text x="${L+270}" y="16" fill="${ink}">paid at read, mostly by the main model</text>`;
 let y=T;const bh=20;
 groups.forEach(([g,rows])=>{o+=`<text x="${L}" y="${y+10}" fill="${ink}" style="font-weight:700">${g}</text>`;y+=18;
  rows.forEach(([n,c,w,r])=>{o+=`<text x="${L-10}" y="${y+bh*.72}" fill="${mute}" text-anchor="end">${n}</text>`;
   if(w)o+=`<rect x="${x(0)}" y="${y}" width="${x(w)-x(0)}" height="${bh}" fill="${c}" opacity=".45"/>`;
   o+=`<rect x="${x(w)}" y="${y}" width="${x(w+r)-x(w)}" height="${bh}" fill="${c}"/><text x="${x(w+r)+8}" y="${y+bh*.72}" fill="${c}" style="font-weight:700">$${(w+r).toFixed(4)}</text>`;
   y+=bh+8;});
  y+=18;});
 svg.innerHTML=o;});

