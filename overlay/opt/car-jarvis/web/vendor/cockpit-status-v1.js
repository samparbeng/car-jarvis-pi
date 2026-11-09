/* Display-only cockpit status. No vehicle, audio or navigation commands. */
(()=>{'use strict';
const $=id=>document.getElementById(id),finite=v=>typeof v==='number'&&Number.isFinite(v),now=()=>Date.now()/1000;
let car={},status={},navigation={},carAt=0,statusAt=0,navAt=0;
const fresh=(age,received,limit)=>finite(age)&&age>=0&&received>0&&now()>=received-2&&age+Math.max(0,now()-received)<limit;
const dialog=document.createElement('dialog');dialog.id='vehicleStatusDialog';dialog.setAttribute('aria-labelledby','vehicleStatusTitle');
dialog.innerHTML='<div class="vehicleStatusHead"><div><div class="label">CX-5 / SYSTEM CHECK</div><h2 id="vehicleStatusTitle">Vehicle status</h2></div><button id="vehicleStatusClose" type="button">Close ✕</button></div><p class="help">Live connections and readings. This panel does not confirm that the vehicle is safe to drive.</p><div class="vehicleStatusGrid">'+['obd','engine','temperature','voltage','microphone','audio'].map(k=>'<article class="card" id="ready-'+k+'"><div class="label"></div><strong></strong><p></p></article>').join('')+'</div><p class="help">Doors, indicators, brakes and tyre pressures remain unavailable until a verified Mazda decoder supplies them.</p>';
document.body.append(dialog);
const icons={obd:'M7 4h10v5H7z M5 9h14v10H5z M9 13v2m6-2v2',engine:'M4 9h3l3-3h7v3h3v10H7v-3H4z M11 3h5 M2 10v5',temperature:'M10 5a2 2 0 0 1 4 0v9a4 4 0 1 1-4 0z M12 8v9 M17 6h3m-3 4h3',voltage:'M3 7h16v12H3z M19 11h2v4h-2 M10 9l-3 5h4l-1 3 5-6h-4l1-2',microphone:'M9 5a3 3 0 0 1 6 0v7a3 3 0 0 1-6 0z M6 11v1a6 6 0 0 0 12 0v-1 M12 18v4m-3 0h6',audio:'M3 9h4l5-4v14l-5-4H3z M16 8a6 6 0 0 1 0 8m3-11a10 10 0 0 1 0 14'};
Object.entries(icons).forEach(([key,path])=>{const badge=document.createElement('div');badge.className='statusTileTop';badge.innerHTML='<svg viewBox="0 0 24 24" aria-hidden="true"><path d="'+path+'"/></svg><span class="statusIndicator" aria-hidden="true"></span>';$('ready-'+key).prepend(badge)});
const hero=document.createElement('aside');hero.className='statusVehicleHero';hero.innerHTML='<div class="statusBrand"><img src="/vendor/mazda-chrome-v1.png" alt="Mazda"><span>CRAFTED TO CONNECT</span></div><div class="statusVehicleArt"><img src="/vendor/cx5-white-v1.png" alt="White Mazda CX-5"></div><div class="statusModel"><small>YOUR VEHICLE</small><b>MAZDA CX-5</b><span>2019 / SKYACTIV-G 2.5</span></div><div class="statusLiveLabel"><i></i><span id="statusLiveText">Waiting for telemetry</span></div>';
const deck=document.createElement('div');deck.className='statusDeck';const grid=dialog.querySelector('.vehicleStatusGrid');grid.before(deck);deck.append(hero,grid);

$('vehicleStatusClose').onclick=()=>dialog.close();
$('vehicleStatusOpen').onclick=()=>{if(document.body.dataset.layout!=='drive'){render();dialog.showModal()}};
const prompt=$('drivePrompt');const guidance=document.createElement('div');guidance.className='driveGuidance';guidance.innerHTML='<div id="driveDistance"></div><div id="driveInstruction"></div><div id="driveProgress"></div><div class="driveConnections" id="driveConnections"></div>';prompt.prepend(guidance);
const turnMark=document.createElement('div');turnMark.className='driveTurnMark';turnMark.innerHTML='<svg viewBox="0 0 64 64" aria-hidden="true"><path d="M32 53V11m-17 17 17-17 17 17"/></svg><span>NAVIGATION</span>';guidance.prepend(turnMark);

function tile(key,label,value,note,state='unknown'){const box=$('ready-'+key);box.dataset.state=state;box.querySelector('.label').textContent=label;box.querySelector('strong').textContent=value;box.querySelector('p').textContent=note;}
function render(){
 const linked=window.JarvisNetwork?.state().connected===true;
 const live=linked&&car.status==='connected'&&fresh(car.age_s,carAt,5),d=live?car.data||{}:{};
 const sys=linked&&fresh(0,statusAt,15),mic=status.listen||{},micLive=sys&&finite(mic.updated)&&now()-mic.updated>=-2&&now()-mic.updated<15;
 tile('obd','OBD / Vgate',live?'Connected':'No fresh readings',live?'Live vehicle telemetry':car.status==='searching'?'Searching for the adapter':'Check the adapter and ignition',live?'ok':'unknown');
 const rpm=finite(d.rpm)&&d.rpm>=0?d.rpm:null;
 tile('engine','Engine',rpm===null?'Unavailable':rpm>0?'Running':'0 RPM',rpm===null?'No fresh engine-speed reading':Math.round(rpm).toLocaleString()+' RPM',rpm===null?'unknown':'ok');
 const c=finite(d.coolant_c)?d.coolant_c:null,unit=car.units==='imperial';
 tile('temperature','Coolant',c===null?'Unavailable':Math.round(unit?c*9/5+32:c)+(unit?'°F':'°C'),c===null?'No fresh coolant reading':c>=110?'High temperature — stop safely':c>=104?'Temperature elevated':c<75?'Warming up':'Within display’s normal range',c===null?'unknown':c>=110?'bad':c>=104?'warn':'ok');
 const v=finite(d.battery_v)&&d.battery_v>=0?d.battery_v:null;
 tile('voltage','Electrical voltage',v===null?'Unavailable':v.toFixed(1)+' V',v===null?'No fresh voltage reading':v<11.8?'Low measured voltage':v>=13.2?'Charging voltage observed':'Measured at adapter; not a battery health test',v===null?'unknown':v<11.8?'warn':'ok');
 const micOk=micLive&&mic.mic==='ok';
 tile('microphone','Jarvis microphone',micOk?'Input open':'Unavailable',micOk?(status.settings?.MIC_DEVICE||'Configured microphone')+' · '+(mic.state||'listening status unknown'):'No fresh confirmation from the listener',micOk?'ok':'unknown');
 const o=sys?status.output:null,audio=!!o?.device,audible=audio&&!o.muted&&finite(o.volume)&&o.volume>0;
 const name=audio?(o.output==='Bluetooth'&&status.bluetooth?.name?'Bluetooth · '+status.bluetooth.name:o.output||'Selected output'):'Selected output is not connected';
 tile('audio','Reply audio',!sys?'Unavailable':!audio?'Waiting for output':o.muted||o.volume===0?'Muted':'Output selected',!sys?'No fresh output status':name+(audio?' · '+(o.muted?'muted':o.volume+'%'):''),audible?'ok':'unknown');
 $('driveConnections').textContent=(live?'OBD live':'OBD unavailable')+' · '+(micOk?'Mic open':'Mic unavailable')+' · '+(audible?'Audio selected':'Audio unavailable / muted');
 const trip=linked&&fresh(0,navAt,10)?navigation.trip:null;
 $('statusLiveText').textContent=live?'Live vehicle telemetry':'Waiting for telemetry';hero.dataset.live=String(live);
 turnMark.querySelector('svg').style.transform='rotate('+(trip&&!trip.rerouting?(TURN[trip.step?.type]||0):0)+'deg)';turnMark.dataset.active=String(!!trip);
 $('driveDistance').textContent=trip?(trip.rerouting?'Rerouting…':finite(trip.to_step_m)?fmtDist(trip.to_step_m):'Navigation'):'';
 $('driveInstruction').textContent=trip?.step?.text||'Navigation within reach';
 $('driveProgress').textContent=trip?[finite(trip.remaining_s)?fmtTime(trip.remaining_s):'',finite(trip.remaining_m)?fmtDist(trip.remaining_m):'',finite(trip.eta)?'ETA '+timeStr(new Date(trip.eta*1000)):''].filter(Boolean).join(' · '):'Choose a destination or ask Jarvis for directions.';
 const driving=document.body.dataset.layout==='drive';$('vehicleStatusOpen').hidden=driving;if(driving&&dialog.open)dialog.close();
}
window.JarvisCockpit={car:s=>{car=s;carAt=now();render()},status:s=>{status=s;statusAt=now();render()},nav:s=>{navigation=s;navAt=now();render()}};
new MutationObserver(render).observe(document.body,{attributes:true,attributeFilter:['data-layout']});
addEventListener('jarvis:disconnected',render);setInterval(()=>{if(!document.hidden)render()},1000);render();
})();
