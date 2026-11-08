/* Offline dashboard experience. No sound, navigation or vehicle commands are issued automatically. */
(() => {
  "use strict";
  const el=id=>document.getElementById(id), finite=v=>typeof v==="number"&&Number.isFinite(v), now=()=>Date.now()/1000;
  const escape=v=>String(v??"").replace(/[&<>"']/g,c=>({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
  let car={}, navigation={}, carReceived=0, navReceived=0, stoppedSince=null, effectiveLayout="unknown", motion={state:"unknown",source:"No fresh speed"};
  let historyData=null, historyTrip=null, historyPoints=[], replayIndex=0, arrival=null, historyBusy=false, lastHistoryAt=0, prefsBusy=false;
  let dismissedArrival=0;
  try { dismissedArrival=Number(localStorage.getItem("jarvisArrivalDismissed"))||0; } catch(e) {}

  function deriveMotion(c,n,t,receivedCar,receivedNav) {
    const speeds=[];
    if(c.status==="connected"&&finite(c.age_s)&&c.age_s>=0&&finite(c.data?.speed_kmh)&&c.data.speed_kmh>=0&&t-receivedCar+c.age_s<5&&t>=receivedCar-2) speeds.push({value:c.data.speed_kmh,source:"OBD"});
    const fix=n.gps?.fix;
    if(fix&&fix.speed_valid!==false&&finite(fix.time)&&finite(fix.speed)&&fix.speed>=0&&t-fix.time<5&&t-fix.time>=-2&&t-receivedNav<5) speeds.push({value:fix.speed*3.6,source:"GPS"});
    if(!speeds.length)return {state:"unknown",source:"No fresh speed"};
    const fastest=speeds.reduce((a,b)=>a.value>=b.value?a:b);
    const obd=speeds.find(s=>s.source==="OBD"),gps=speeds.find(s=>s.source==="GPS");
    if(obd?.value>0||gps?.value>3)return {state:"moving",source:fastest.source,speed_kmh:fastest.value};
    if(obd?.value===0||!obd&&gps?.value===0)return {state:"stopped",source:obd?"OBD":"GPS",speed_kmh:0};
    return {state:"unknown",source:"Low or uncertain GPS speed"};
  }

  function refreshLayout() {
    motion=deriveMotion(car,navigation,now(),carReceived,navReceived);
    if(motion.state==="stopped") { if(stoppedSince===null)stoppedSince=now(); } else stoppedSince=null;
    const stopped=motion.state==="stopped"&&now()-stoppedSince>=10;
    const mode=prefs.layout||"auto";
    if(motion.state==="moving"||mode==="drive")effectiveLayout="drive";
    else if(mode==="park"||stopped)effectiveLayout="park";
    else if(motion.state==="unknown"&&effectiveLayout==="drive")effectiveLayout="drive";
    else if(effectiveLayout!=="drive")effectiveLayout="unknown";
    document.body.dataset.layout=effectiveLayout;
    const state=motion.state==="unknown"?"Speed unknown":motion.state==="moving"?"Moving":stopped?"Stationary":"Stopped · confirming";
    el("layoutPill").textContent=(mode==="auto"?"Auto":mode==="drive"?"Drive layout":"Park layout")+" · "+state;
    el("layoutPill").title=motion.source+". Layout state does not indicate transmission gear.";
    el("layoutPill").className="pill "+(motion.state==="unknown"?"":"ok");
    moving=motion.state==="moving";
    if(effectiveLayout==="drive") {
      closeCx5Intro();
      if(["search","youtube","history"].includes(document.body.dataset.screen))location.hash="home";
    }
    const trip=navigation.trip;
    el("drivePromptText").textContent=trip?.dest?.name?"Heading to "+trip.dest.name:motion.state==="unknown"?"Speed data is unavailable. Voice and navigation remain accessible.":"Navigation and voice, within reach.";
    const parkOption=document.querySelector('[data-experience="layout"] option[value="park"]');if(parkOption)parkOption.disabled=motion.state==="moving";
    if(typeof renderYtNow==="function")renderYtNow();
    if(el("watchHelp")&&motion.state==="unknown")el("watchHelp").textContent="Video needs fresh speed data confirming that the vehicle is stationary.";
    if(watchingId&&!canWatch())closeWatch();
    renderArrival();
  }

  function apply() {
    document.body.dataset.homeFocus=prefs.homeFocus||"vehicle";
    document.body.dataset.density=prefs.density||"comfortable";
    document.querySelectorAll("[data-experience]").forEach(s=>{const defaults={layout:"auto",homeFocus:"vehicle",appearance:"manual",density:"comfortable",history:"on"};s.value=prefs[s.dataset.experience]||defaults[s.dataset.experience]});
    refreshLayout();
  }

  async function setPreference(key,value) {
    if(prefsBusy)return;
    const allowed={layout:["auto","drive","park"],homeFocus:["vehicle","music","map"],appearance:["manual","auto"],density:["comfortable","compact"],history:["on","off"]};
    if(!allowed[key]?.includes(value))return;
    const changes={[key]:value};if(key==="homeFocus")changes.home=value==="map"?"map":"art";
    const previous={};Object.keys(changes).forEach(k=>previous[k]=prefs[k]);
    prefsBusy=true;document.querySelectorAll("[data-experience]").forEach(s=>s.disabled=true);
    Object.assign(prefs,changes);applyPrefs();
    try {
      const response=await post("/api/prefs",changes),data=await response.json();
      if(!response.ok||data.error)throw new Error(data.error||"Settings could not be saved");
      try{localStorage.setItem("dashPrefs",JSON.stringify(prefs))}catch(e){}
      el("experienceSave").textContent="Saved on the Pi.";
      if(key==="history")refreshHistory();
    }catch(e){Object.assign(prefs,previous);applyPrefs();el("experienceSave").textContent="Not saved: "+e.message}
    finally{prefsBusy=false;document.querySelectorAll("[data-experience]").forEach(s=>s.disabled=false);refreshLayout()}
  }

  const distance=km=>finite(km)?(imperial?km/1.609344:km).toFixed(1)+(imperial?" mi":" km"):"–";
  const temperature=c=>finite(c)?Math.round(imperial?c*9/5+32:c)+(imperial?"°F":"°C"):"–";
  const shortTime=t=>new Date(t*1000).toLocaleTimeString([],{hour:"numeric",minute:"2-digit"});
  function metric(label,value){return `<div><small>${escape(label)}</small><b>${escape(value)}</b></div>`}
  function chart(points,key,label,convert,suffix) {
    const values=points.map(p=>finite(p[key])?convert(p[key]):null),valid=values.filter(finite);
    if(!valid.length)return `<div class="card"><div class="label">${escape(label)}</div><p class="help">No readings recorded yet.</p></div>`;
    let min=Math.min(...valid),max=Math.max(...valid);if(max===min){min-=1;max+=1}
    let d="",open=false;values.forEach((v,i)=>{if(v===null){open=false;return}const x=8+i/Math.max(1,values.length-1)*284,y=105-(v-min)/(max-min)*80;d+=(open?" L":" M")+x.toFixed(2)+" "+y.toFixed(2);open=true});
    return `<div class="card"><div class="label">${escape(label)}</div><svg viewBox="0 0 300 130" role="img" aria-label="${escape(label)} recorded trend"><path d="M8 105H292" stroke="var(--line)"/><path d="${d}" fill="none" stroke="var(--accent)" stroke-width="2"/><text x="8" y="14">${max.toFixed(1)}${suffix}</text><text x="8" y="124">${min.toFixed(1)}${suffix}</text><text x="292" y="124" text-anchor="end">${escape(shortTime(points[points.length-1].time))}</text></svg></div>`;
  }

  let routePositions=[];
  function renderRoute() {
    const valid=historyPoints.filter(p=>finite(p.lat)&&finite(p.lon));
    routePositions=historyPoints.map(()=>null);
    if(!valid.length){el("historyRoute").innerHTML='<div class="empty">No GPS trace was captured for this period. Existing trip totals can still be reviewed.</div>';return}
    const meanLat=valid.reduce((s,p)=>s+p.lat,0)/valid.length,c=Math.max(.05,Math.cos(meanLat*Math.PI/180));
    const xs=valid.map(p=>p.lon*c),ys=valid.map(p=>p.lat),minX=Math.min(...xs),maxX=Math.max(...xs),minY=Math.min(...ys),maxY=Math.max(...ys);
    const span=Math.max(maxX-minX,maxY-minY,.0002);let d="",open=false;
    historyPoints.forEach((p,i)=>{if(!finite(p.lat)||!finite(p.lon)){open=false;return}const x=200+(p.lon*c-(minX+maxX)/2)/span*320,y=120-(p.lat-(minY+maxY)/2)/span*190;routePositions[i]={x,y};d+=(open?" L":" M")+x.toFixed(2)+" "+y.toFixed(2);open=true});
    el("historyRoute").innerHTML=`<svg viewBox="0 0 400 240" role="img" aria-label="Recorded GPS route trace"><path d="${d}" fill="none" stroke="var(--accent)" stroke-width="3" stroke-linecap="round"/><circle id="replayMarker" r="6" fill="var(--bad)" stroke="var(--text)" stroke-width="2"/></svg><div class="help">Local GPS trace · schematic, without a road basemap.</div>`;
  }

  function replay(index) {
    replayIndex=Math.max(0,Math.min(historyPoints.length-1,Number(index)||0));
    const p=historyPoints[replayIndex],position=routePositions[replayIndex],marker=el("replayMarker");
    if(marker){marker.style.display=position?"":"none";if(position){marker.setAttribute("cx",position.x);marker.setAttribute("cy",position.y)}}
    el("historyReplayReadout").textContent=p?shortTime(p.time)+" · "+(finite(p.speed_kmh)?Math.round(imperial?p.speed_kmh/1.609344:p.speed_kmh)+(imperial?" mph":" km/h"):"Speed unavailable")+" · "+(finite(p.rpm)?Math.round(p.rpm)+" RPM":"RPM unavailable")+" · Coolant "+temperature(p.coolant_c):"No samples captured yet.";
  }

  function selectTrip(id) {historyTrip=id;refreshHistory()}
  function renderHistory() {
    const data=historyData;if(!data)return;
    el("historyStatus").textContent=(data.enabled?"Capturing locally":"Capture paused")+" · "+data.sample_count.toLocaleString()+" samples · Up to "+data.retention_days+" days retained";
    const list=el("historyTrips");list.replaceChildren();
    const add=(text,id)=>{const b=document.createElement("button");b.type="button";b.textContent=text;b.classList.toggle("on",historyTrip===id);b.onclick=()=>selectTrip(id);list.appendChild(b)};
    add("Last 24 hours",null);
    (data.trips||[]).forEach(t=>add(new Date(t.start*1000).toLocaleDateString()+" · "+shortTime(t.start)+" · "+distance(t.distance_km),t.id));
    if(!data.trips?.length){const p=document.createElement("p");p.className="help";p.textContent="Completed trips appear after the OBD service saves them.";list.appendChild(p)}
    const t=data.trip,points=data.points||[];historyPoints=points;
    el("historySelected").textContent=t?"Trip · "+new Date(t.start*1000).toLocaleString():"Last 24 hours";
    const fuel=t&&t.fuel_l>0?(imperial?t.fuel_l/3.785411784:t.fuel_l).toFixed(2)+(imperial?" gal":" L"):"–";
    el("historySummary").innerHTML=t?metric("Distance",distance(t.distance_km))+metric("Duration",((t.end-t.start)/60).toFixed(0)+" min")+metric("Estimated fuel",fuel)+metric("Peak coolant",temperature(t.max_coolant_c)):metric("Recorded samples",String(points.length))+metric("Latest coolant",temperature(points.at(-1)?.coolant_c))+metric("Latest voltage",finite(points.at(-1)?.battery_v)?points.at(-1).battery_v.toFixed(1)+" V":"–")+metric("Completed trips",String(data.trips.length));
    renderRoute();
    el("historyReplay").max=Math.max(0,points.length-1);el("historyReplay").disabled=!points.length;el("historyReplay").value=Math.max(0,points.length-1);replay(points.length-1);
    el("historyCharts").innerHTML=chart(points,"coolant_c","Coolant",v=>imperial?v*9/5+32:v,imperial?"°F":"°C")+chart(points,"battery_v","Voltage",v=>v," V")+chart(points,"rpm","Engine RPM",v=>v," RPM");
    el("historyEvents").innerHTML=(data.events||[]).slice(0,25).map(e=>{
      const detail=e.kind==="coolant"?temperature(e.detail.coolant_c):e.kind==="voltage"?e.detail.battery_v+" V":e.kind==="service"&&finite(e.detail.odometer_km)?"Recorded odometer: "+distance(e.detail.odometer_km):e.kind==="codes"?"Codes reflect a user-requested scan; no automatic clearing.":e.kind==="arrival"?"Navigation arrival recorded":"";
      return `<div class="historyEvent" data-kind="${escape(e.kind)}"><time>${escape(new Date(e.time*1000).toLocaleString())}</time><div>${escape(e.title)}${detail?"<p>"+escape(detail)+"</p>":""}</div></div>`
    }).join("")||'<p class="help">Health and service events will appear here as real data arrives.</p>';
  }

  async function refreshHistory() {
    if(historyBusy)return;historyBusy=true;
    try{
      const response=await fetch("/api/history"+(historyTrip!==null?"?trip="+encodeURIComponent(historyTrip):""),{cache:"no-store"});
      const data=await response.json();if(!response.ok||data.error)throw new Error(data.error||"History unavailable");
      historyData=data;lastHistoryAt=now();arrival=data.arrival;renderHistory();renderArrival();
    }catch(e){el("historyStatus").textContent="History unavailable: "+e.message+(lastHistoryAt?" · Displaying the last loaded data":"");}
    finally{historyBusy=false}
  }

  function renderArrival() {
    const show=arrival&&arrival.id>dismissedArrival&&now()-arrival.time<900&&now()>=arrival.time-2&&motion.state==="stopped"&&stoppedSince!==null&&now()-stoppedSince>=10&&effectiveLayout!=="drive";
    el("arrivalCard").hidden=!show;if(!show)return;
    el("arrivalTitle").textContent=arrival.title;
    const candidates=[car.trip,...(historyData?.trips||[])].filter(Boolean);
    const t=candidates.find(t=>finite(t.start)&&arrival.time>=t.start&&(!t.end||arrival.time<=t.end+120));
    el("arrivalSummary").textContent=t?distance(t.distance_km)+" · "+(finite(t.minutes)?Math.round(t.minutes):Math.round((t.end-t.start)/60))+" min" : "Your navigation arrival has been recorded.";
    el("arrivalNotes").textContent=(historyData?.arrival_notes||[]).join(" · ")||"Parking location is saved with the arrival when GPS is available.";
  }
  function dismissArrival(){if(arrival){dismissedArrival=arrival.id;try{localStorage.setItem("jarvisArrivalDismissed",String(dismissedArrival))}catch(e){}}renderArrival()}

  function capabilities(c) {
    const keys=Object.keys(c.data||{}).filter(k=>c.data[k]!=null);
    const pids=c.supported_pids||[];
    el("vehicleCapabilities").textContent=keys.length?"Readings received: "+keys.join(", ")+(pids.length?". Supported standard PIDs: "+pids.join(", "):"")+". Mazda-specific doors, TPMS and actual lighting states remain unverified.":"No live vehicle readings yet. Connect the Vgate adapter with the car on to discover supported standard readings. Mazda-specific signals remain unverified.";
  }
  function canWatch(){return motion.state==="stopped"&&stoppedSince!==null&&now()-stoppedSince>=10&&effectiveLayout!=="drive"}
  window.JarvisExperience={car:c=>{car=c;carReceived=now();capabilities(c);refreshLayout()},nav:n=>{navigation=n;navReceived=now();refreshLayout()},apply,refreshHistory,dismissArrival,deriveMotion,canWatch,setPreference};
  document.querySelectorAll("[data-experience]").forEach(s=>s.addEventListener("change",()=>setPreference(s.dataset.experience,s.value)));
  el("historyReplay").addEventListener("input",e=>replay(e.target.value));
  addEventListener("hashchange",()=>{refreshLayout();if(location.hash==="#history")refreshHistory()});
  matchMedia("(prefers-color-scheme: dark)").addEventListener("change",()=>{if(prefs.appearance==="auto")applyPrefs()});
  apply();refreshHistory();setInterval(refreshLayout,1000);setInterval(()=>{if(!document.hidden)refreshHistory()},30000);
})();
