const assert=require('node:assert/strict'),fs=require('node:fs'),vm=require('node:vm'),path=require('node:path'),{test}=require('node:test');
const source=fs.readFileSync(path.join(__dirname,'../app/static/js/internet-call.js'),'utf8');
async function page(initial,options={}){
 const elements={},handlers={},posts=[],intervals=[];
 const element=id=>elements[id]||=( {hidden:false,disabled:false,textContent:'',handlers:{},addEventListener(name,fn){this.handlers[name]=fn;},play(){return Promise.resolve();}} );
 let pendingPoll=false,resolvePoll,microphones=0,clock=10000,closedNotifications=0;
 const oscillators=[],gains=[],vibrations=[];
 const row={id:'call1',state:initial,incoming:true,peer:'Caller',vehicle:'DL01AB1234',candidates:[]};
 const context={Date:{now:()=>clock},document:{hidden:Boolean(options.hidden),getElementById:element,querySelectorAll:()=>[],addEventListener(){}},window:{isSecureContext:true,RTCPeerConnection:function(){},AudioContext:function(){
  this.state=options.sound?'running':'suspended';this.currentTime=0;this.resume=()=>Promise.resolve();
  this.createGain=()=>{const gain={connect(){},gain:{setValueAtTime(value){gains.push(value);},linearRampToValueAtTime(value){gains.push(value);}}};return gain;};
  this.createOscillator=()=>{const oscillator={frequency:{value:0},connect(){},start(){},stops:[],stop(at){this.stops.push(at);}};oscillators.push(oscillator);return oscillator;};
 },addEventListener(name,fn){handlers[name]=fn;}},navigator:{
  vibrate(pattern){vibrations.push(pattern);},
  serviceWorker:{
   addEventListener(name,fn){handlers['worker:'+name]=fn;},
   async getRegistration(){return {async getNotifications(){return [{close(){closedNotifications++;}}];}};},
  },
  mediaDevices:{getUserMedia(){microphones++;return new Promise(()=>{});}},
 },setInterval(fn,ms){intervals.push({fn,ms});return intervals.length;},clearInterval(){},setTimeout(){},clearTimeout(){},MediaStream:function(){},fetch:async(url,options)=>{
  if(options?.method==='POST'){const body=JSON.parse(options.body);posts.push(body);return {ok:true,status:200,json:async()=>({...row,state:'accepted'})};}
  if(url.endsWith('/config'))return {ok:true,status:200,json:async()=>({iceServers:[]})};
  if(pendingPoll)return new Promise(resolve=>resolvePoll=()=>resolve({ok:true,status:200,json:async()=>({call:row})}));
  return {ok:true,status:200,json:async()=>({call:row})};
 }};
 vm.runInNewContext(source,context);await new Promise(r=>setImmediate(r));
 return{elements,posts,handlers,intervals,oscillators,gains,vibrations,advance(ms){clock+=ms;},blockPoll(){pendingPoll=true;},resolvePoll(){pendingPoll=false;resolvePoll?.();},get microphones(){return microphones;},get closedNotifications(){return closedNotifications;}};
}
test('Accept is handled while a background poll is pending and confirms before microphone permission',async()=>{
 const p=await page('ringing');p.blockPoll();p.advance(2000);p.intervals.find(x=>x.ms===250).fn();
 p.elements['internet-call-accept'].handlers.click();await new Promise(r=>setImmediate(r));
 assert.equal(p.posts[0]?.action,'accept');assert.equal(p.microphones,1);
 assert.match(p.elements['internet-call-status'].textContent,/microphone/);
 p.resolvePoll();
});
test('closing a different tab does not end the ongoing call',async()=>{
 const p=await page('accepted');p.handlers.pagehide();
 assert.equal(p.posts.length,0);
});
test('the louder three-pulse ringtone stops immediately on Accept and closes the system alert',async()=>{
 const p=await page('ringing',{sound:true});
 assert.equal(p.oscillators.length,6);assert.ok(p.gains.includes(.24));
 assert.equal(p.elements['internet-call-sound'].hidden,true);
 p.elements['internet-call-accept'].handlers.click();await new Promise(r=>setImmediate(r));
 assert.ok(p.oscillators.every(oscillator=>oscillator.stops.includes(undefined)));
 assert.equal(p.vibrations.at(-1),0);assert.equal(p.closedNotifications,1);
 assert.equal(p.posts[0].action,'accept');
});
test('a push wakes call checking in a background tab without opening the microphone',async()=>{
 const p=await page('ringing',{hidden:true});assert.equal(p.elements['internet-call-peer'],undefined);
 p.handlers['worker:message']({data:{type:'connectra-incoming-call',callId:'call1'}});
 await new Promise(r=>setImmediate(r));
 assert.equal(p.elements['internet-call-accept'].hidden,false);assert.equal(p.microphones,0);
});
