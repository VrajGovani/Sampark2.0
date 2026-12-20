const assert=require('node:assert/strict'),fs=require('node:fs'),vm=require('node:vm'),path=require('node:path'),{test}=require('node:test');
const source=fs.readFileSync(path.join(__dirname,'../app/static/js/internet-call.js'),'utf8');
async function page(initial){
 const elements={},handlers={},posts=[],intervals=[];
 const element=id=>elements[id]||=( {hidden:false,disabled:false,textContent:'',handlers:{},addEventListener(name,fn){this.handlers[name]=fn;},play(){return Promise.resolve();}} );
 let pendingPoll=false,resolvePoll,microphones=0;
 const row={id:'call1',state:initial,incoming:true,peer:'Caller',vehicle:'DL01AB1234',candidates:[]};
 const context={document:{hidden:false,getElementById:element,querySelectorAll:()=>[],addEventListener(){}},window:{isSecureContext:true,RTCPeerConnection:function(){},AudioContext:function(){this.resume=()=>Promise.resolve();},addEventListener(name,fn){handlers[name]=fn;}},navigator:{mediaDevices:{getUserMedia(){microphones++;return new Promise(()=>{});}}},setInterval(fn,ms){intervals.push({fn,ms});return intervals.length;},clearInterval(){},setTimeout(){},clearTimeout(){},MediaStream:function(){},fetch:async(url,options)=>{
  if(options?.method==='POST'){const body=JSON.parse(options.body);posts.push(body);return {ok:true,status:200,json:async()=>({...row,state:'accepted'})};}
  if(url.endsWith('/config'))return {ok:true,status:200,json:async()=>({iceServers:[]})};
  if(pendingPoll)return new Promise(resolve=>resolvePoll=()=>resolve({ok:true,status:200,json:async()=>({call:row})}));
  return {ok:true,status:200,json:async()=>({call:row})};
 }};
 vm.runInNewContext(source,context);await new Promise(r=>setImmediate(r));
 return{elements,posts,handlers,intervals,blockPoll(){pendingPoll=true;},resolvePoll(){resolvePoll?.();},get microphones(){return microphones;}};
}
test('Accept is handled while a background poll is pending and confirms before microphone permission',async()=>{
 const p=await page('ringing');p.blockPoll();await new Promise(r=>setTimeout(r,1550));p.intervals.find(x=>x.ms===250).fn();
 p.elements['internet-call-accept'].handlers.click();await new Promise(r=>setImmediate(r));
 assert.equal(p.posts[0]?.action,'accept');assert.equal(p.microphones,1);
 assert.match(p.elements['internet-call-status'].textContent,/microphone/);
 p.resolvePoll();
});
test('closing a different tab does not end the ongoing call',async()=>{
 const p=await page('accepted');p.handlers.pagehide();
 assert.equal(p.posts.length,0);
});
