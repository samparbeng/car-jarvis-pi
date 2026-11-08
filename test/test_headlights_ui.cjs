// Node-only regression test of the actual dashboard lighting controller.
const fs=require('fs'),path=require('path'),vm=require('vm'),assert=require('assert');
const html=fs.readFileSync(path.join(__dirname,'../overlay/opt/car-jarvis/web/dash.html'),'utf8');
const code=html.slice(html.indexOf('let cx5View = "overhead",'),html.indexOf('\nlet drawnScene'));
const image={dataset:{},src:'/vendor/cx5-top-off-v1.svg',getAttribute(k){return this[k]}},status={textContent:''},hero={dataset:{}};
let reduced=false,timer=null;
const context=vm.createContext({$:id=>id==='cx5Vehicle'?image:status,document:{hidden:false,querySelector:()=>hero,querySelectorAll:()=>[],addEventListener:()=>{}},localStorage:{getItem:()=>null,setItem:()=>{}},matchMedia:()=>({matches:reduced}),clearTimeout:()=>{timer=null},setTimeout:(fn,delay)=>{timer={fn,delay};return 1}});
vm.runInContext(code+'\nglobalThis.testApi={renderObdHeadlights,setCx5View,updateCx5View};',context);
const api=context.testApi,h={on:true,verified:true,source:'obd',age_s:0};
const render=(headlights,extra={})=>api.renderObdHeadlights({status:'connected',age_s:0,headlights,...extra});
api.updateCx5View();assert(image.src.includes('top-off'));
render(h);const first=image.src;assert(first.includes('?on='));render(h);assert.equal(image.src,first);api.updateCx5View();assert.equal(image.src,first);
api.setCx5View('perspective');api.setCx5View('overhead');assert(image.src.includes('on-steady'));
render({...h,on:false});assert(image.src.includes('top-off'));
for(const signal of [null,{...h,on:'true'},{...h,on:1},{...h,verified:false},{...h,source:'preview'},{...h,age_s:null},{...h,age_s:6}]){render(signal);assert(image.src.includes('top-off'))}
render(h,{status:'disconnected'});assert(image.src.includes('top-off'));render(h,{age_s:6});assert(image.src.includes('top-off'));
reduced=true;render(h);assert(image.src.includes('on-steady'));reduced=false;render(null);render({...h,age_s:4});assert.equal(timer.delay,1000);timer.fn();assert(image.src.includes('top-off'));
assert(!html.includes('onclick="replayCx5Lights()"'));console.log('PASS: confirmed OBD only, strict signal checks, disconnect/staleness watchdog, no repeated animation, view changes, reduced motion and no manual replay.');
