/* LAN-only request coordination. Read retries never replay an action. */
(()=>{
'use strict';
const nativeFetch=window.fetch.bind(window),pending=new Map();
let connected=null,lastReply=0,healthBusy=false,healthTimer=null,failures=0,noticeTimer=null,noticeSticky=false;
const $=id=>document.getElementById(id);
function notice(message,sticky=false){const box=$('dashboardNotice');if(!box)return;noticeSticky=sticky;box.hidden=false;$('dashboardNoticeText').textContent=message;clearTimeout(noticeTimer);if(!sticky)noticeTimer=setTimeout(()=>box.hidden=true,12000)}
function drawConnection(){const box=$('piConnectionBanner');if(!box)return;box.hidden=connected!==false;const ago=lastReply?Math.max(0,Math.round((Date.now()-lastReply)/1000)):null;$('piConnectionText').textContent=(navigator.onLine===false?'Network unavailable.':'Reconnecting to the Pi…')+(ago===null?'':` Last reply ${ago}s ago.`)}
function timeoutFor(path,method){if(path==='/api/health')return 3000;if(path==='/api/command')return 190000;if(path.startsWith('/api/youtube/'))return 90000;if(method!=='GET')return 90000;if(path==='/api/search'||path==='/api/status')return 20000;return 12000}
async function fetchLocal(input,options={}){
 let url;try{url=new URL(input,location.href)}catch(e){return nativeFetch(input,options)}
 if(typeof input!=='string'||url.origin!==location.origin||!url.pathname.startsWith('/api/'))return nativeFetch(input,options);
 const method=(options.method||'GET').toUpperCase(),share=!options.signal,key=method+' '+url.href+' '+(typeof options.body==='string'?options.body:'');
 let job=share?pending.get(key):null;
 if(!job){
  job=(async()=>{
   const controller=new AbortController(),startedAt=performance.now();let expired=false;
   const abort=()=>controller.abort();if(options.signal?.aborted)abort();else options.signal?.addEventListener('abort',abort,{once:true});
   const timer=setTimeout(()=>{expired=true;controller.abort()},timeoutFor(url.pathname,method));
   try{
    const response=await nativeFetch(input,{...options,signal:controller.signal});
    const bytes=await response.arrayBuffer();
    if(method!=='GET'&&!response.ok){let message='Pi rejected the request';try{const data=JSON.parse(new TextDecoder().decode(bytes));if(typeof data.error==='string')message=data.error.slice(0,240)}catch(e){}const error=new Error(message);error.status=response.status;notice(message+(response.status>=500?' Check the result before retrying.':''),response.status>=500);throw error}
    return {bytes,status:response.status,statusText:response.statusText,headers:new Headers(response.headers),url:response.url,startedAt,elapsedMs:Math.max(0,performance.now()-startedAt)};
   }catch(e){
    if(!e.status&&!options.signal?.aborted){if(method!=='GET')notice(expired?'The Pi did not confirm the action in time. Check its state before trying again.':'The Pi did not confirm the action. Check the connection before trying again.',true);if(url.pathname!=='/api/health')checkNow();}
    throw e;
   }finally{clearTimeout(timer);options.signal?.removeEventListener('abort',abort)}
  })();
  if(share){pending.set(key,job);job.finally(()=>{if(pending.get(key)===job)pending.delete(key)}).catch(()=>{})}
 }
 const result=await job;
 const response=new Response([204,205,304].includes(result.status)?null:result.bytes,{status:result.status,statusText:result.statusText,headers:result.headers});
 Object.defineProperties(response,{url:{value:result.url},jarvisStartedAt:{value:result.startedAt},jarvisElapsedMs:{value:result.elapsedMs}});return response;
}
window.fetch=fetchLocal;
async function checkNow(){
 if(healthBusy||document.hidden)return;healthBusy=true;clearTimeout(healthTimer);const previous=connected;
 try{const response=await fetchLocal('/api/health',{cache:'no-store'}),data=await response.json();if(!response.ok||data.ok!==true)throw Error('Health unavailable');connected=true;lastReply=Date.now();failures=0;if(previous===false){if(!noticeSticky)notice('Connected to the Pi. Controls are ready.');window.dispatchEvent(new Event('jarvis:connected'))}}
 catch(e){connected=false;failures++;if(previous!==false)window.dispatchEvent(new Event('jarvis:disconnected'))}
 finally{healthBusy=false;drawConnection();if(!document.hidden)healthTimer=setTimeout(checkNow,connected?5000:Math.min(15000,1000*2**Math.min(failures-1,4)))}
}
function start(){const retry=$('piConnectionRetry');if(retry)retry.onclick=checkNow;const close=$('dashboardNoticeClose');if(close)close.onclick=()=>{noticeSticky=false;$('dashboardNotice').hidden=true};checkNow();setInterval(drawConnection,1000)}
window.JarvisNetwork={checkNow,notice,state:()=>({connected,lastReply,failures,pending:pending.size})};
document.addEventListener('visibilitychange',()=>{clearTimeout(healthTimer);if(!document.hidden)checkNow()});window.addEventListener('online',checkNow);window.addEventListener('offline',checkNow);
if(document.readyState==='loading')document.addEventListener('DOMContentLoaded',start,{once:true});else start();
})();
