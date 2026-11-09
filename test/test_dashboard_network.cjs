// Exercise the production request coordinator without browser or network dependencies.
const fs=require('fs'),path=require('path'),vm=require('vm'),assert=require('assert');
const code=fs.readFileSync(path.join(__dirname,'../overlay/opt/car-jarvis/web/vendor/dashboard-network-v1.js'),'utf8');
const watchdog=setTimeout(()=>{console.error('Request coordinator test did not finish');process.exit(1)},5000);
const elements=Object.fromEntries(['piConnectionBanner','piConnectionText','piConnectionRetry','dashboardNotice','dashboardNoticeText','dashboardNoticeClose'].map(id=>[id,{hidden:true,textContent:'',onclick:null}]));
const timers=new Map();let nextTimer=0,healthy=true,commandCalls=0,readCalls=0,releaseCommand=null,releaseRead=null,bodySignal=null,reconnected=0;
const events=new EventTarget(),documentEvents=new EventTarget();
const doc={hidden:false,readyState:'complete',getElementById:id=>elements[id],addEventListener:(...a)=>documentEvents.addEventListener(...a)};
async function fakeFetch(input,options={}){
 const url=new URL(input,'http://car-jarvis.local'),method=options.method||'GET';
 if(url.pathname==='/api/health')return new Response(JSON.stringify(healthy?{ok:true}:{error:'down'}),{status:healthy?200:503});
 if(url.pathname==='/api/command'){commandCalls++;return new Promise(resolve=>releaseCommand=()=>resolve(new Response('{"ok":true}')))}
 if(url.pathname==='/api/read'){readCalls++;return new Promise(resolve=>releaseRead=()=>resolve(new Response('{"count":1}')))}
 if(url.pathname==='/api/fail')return new Response('{"error":"Rejected <text>"}',{status:400});
 if(url.pathname==='/api/body-stall'){bodySignal=options.signal;return {ok:true,status:200,statusText:'OK',headers:new Headers(),url:url.href,arrayBuffer:()=>new Promise((resolve,reject)=>options.signal.addEventListener('abort',()=>reject(Error('aborted')),{once:true}))}}
 return new Response('{"ok":true}')
}
const win={fetch:fakeFetch,addEventListener:(...a)=>events.addEventListener(...a),dispatchEvent:e=>events.dispatchEvent(e)};
events.addEventListener('jarvis:connected',()=>reconnected++);
const context=vm.createContext({window:win,document:doc,location:new URL('http://car-jarvis.local/dash'),navigator:{onLine:true},URL,Headers,Response,AbortController,TextDecoder,Date,Event,performance,console,setTimeout:(fn,ms)=>{const id=++nextTimer;timers.set(id,{fn,ms});return id},clearTimeout:id=>timers.delete(id),setInterval:()=>0});
vm.runInContext(code,context);
const flush=async()=>{for(let i=0;i<12;i++)await new Promise(resolve=>setImmediate(resolve))};
(async()=>{
 await flush();assert.equal(win.JarvisNetwork.state().connected,true);assert(elements.piConnectionBanner.hidden);
 const a=win.fetch('/api/read'),b=win.fetch('/api/read');assert.equal(readCalls,1);releaseRead();assert.deepEqual(await(await a).json(),{count:1});assert.deepEqual(await(await b).json(),{count:1});
 const action1=win.fetch('/api/command',{method:'POST',body:'{"text":"next"}'}),action2=win.fetch('/api/command',{method:'POST',body:'{"text":"next"}'});assert.equal(commandCalls,1);releaseCommand();await action1;await action2;
 healthy=false;await win.JarvisNetwork.checkNow();assert.equal(win.JarvisNetwork.state().connected,false);assert(!elements.piConnectionBanner.hidden);assert([...timers.values()].some(t=>t.ms===1000));await win.JarvisNetwork.checkNow();assert([...timers.values()].some(t=>t.ms===2000));
 healthy=true;await win.JarvisNetwork.checkNow();assert.equal(reconnected,1);assert.equal(commandCalls,1,'Recovery must not replay the action');assert(elements.piConnectionBanner.hidden);
 const failed=await win.fetch('/api/fail',{method:'POST',body:'{}'}).catch(e=>e);assert.equal(failed.status,400);assert.equal(elements.dashboardNoticeText.textContent,'Rejected <text>');assert(!elements.dashboardNotice.hidden);
 const stalled=win.fetch('/api/body-stall').catch(e=>e);await flush();assert(bodySignal&&!bodySignal.aborted);const timeout=[...timers.values()].filter(t=>t.ms===12000).at(-1);assert(timeout);timeout.fn();await stalled;assert(bodySignal.aborted,'Timeout must cover the response body as well as headers');await flush();
 const before=win.JarvisNetwork.state().failures;doc.hidden=true;await win.JarvisNetwork.checkNow();assert.equal(win.JarvisNetwork.state().failures,before);
 console.log('PASS: shared in-flight reads/actions, independent responses, LAN recovery/backoff, no action replay, visible safe errors, body timeout and hidden-tab pause.');
})().then(()=>clearTimeout(watchdog)).catch(e=>{clearTimeout(watchdog);console.error(e);process.exitCode=1});
