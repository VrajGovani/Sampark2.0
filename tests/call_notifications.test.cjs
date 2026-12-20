const assert=require('node:assert/strict'),fs=require('node:fs'),vm=require('node:vm'),path=require('node:path'),{test}=require('node:test');
const source=fs.readFileSync(path.join(__dirname,'../app/static/pwa/service-worker.js'),'utf8');
const callId='a'.repeat(32);
function worker(windows=[]){
 const handlers={},shown=[],opened=[],requests=[];
 const self={location:{origin:'https://connectra.example'},addEventListener(type,fn){handlers[type]=fn;},
  registration:{async showNotification(title,options){shown.push({title,options});}},
  clients:{async matchAll(){return windows;},async openWindow(url){opened.push(url);}}};
 vm.runInNewContext(source,{self,URL,Date,Number,fetch:async(url,options)=>{requests.push({url,options});return {ok:true};}});
 return {shown,opened,requests,async push(payload){let work;handlers.push({data:{json:()=>payload},waitUntil(promise){work=promise;}});await work;},
  async click(data,action=''){let work,closed=false;handlers.notificationclick({action,notification:{data,close(){closed=true;}},waitUntil(promise){work=promise;}});await work;assert.equal(closed,true);}};
}
test('incoming push displays a persistent call alert with sound and vibration and wakes the app',async()=>{
 const messages=[],w=worker([{postMessage(message){messages.push(message);}}]);
 await w.push({kind:'call',call_id:callId,expires_at:Date.now()+40000});
 const {title,options}=w.shown[0];
 assert.equal(title,'Incoming Connectra call');assert.equal(options.silent,false);assert.equal(options.requireInteraction,true);
 assert.equal(options.renotify,true);assert.ok(options.vibrate.length>0);
 assert.equal(options.data.url,'/dashboard?call='+callId);
 assert.equal(messages[0].type,'connectra-incoming-call');
});
test('delayed push becomes a silent missed-call notification',async()=>{
 const w=worker();await w.push({kind:'call',call_id:callId,expires_at:Date.now()-1000});
 assert.equal(w.shown[0].title,'Missed Connectra call');assert.equal(w.shown[0].options.silent,true);
 assert.equal(w.shown[0].options.data.url,'/dashboard');assert.equal(w.shown[0].options.actions,undefined);
});
test('notification URLs and call IDs cannot navigate outside Connectra',async()=>{
 const w=worker();await w.push({kind:'call',call_id:'../../untrusted',url:'https://evil.example'});
 assert.equal(w.shown[0].options.data.url,'/dashboard');
 await w.click({url:'https://evil.example'});assert.equal(w.opened[0],'https://connectra.example/dashboard');
});
test('opening a call focuses the existing page without reloading its audio session',async()=>{
 let focused=false,navigated=false;const messages=[];
 const w=worker([{focused:true,postMessage(message){messages.push(message);},async focus(){focused=true;},async navigate(){navigated=true;}}]);
 await w.click({callId,url:'/dashboard?call='+callId});
 assert.equal(focused,true);assert.equal(navigated,false);assert.equal(w.opened.length,0);
 assert.equal(messages[0].callId,callId);assert.equal(w.requests.length,0);
});
test('a call notification opens the dashboard when the app is closed',async()=>{
 const w=worker();await w.click({callId});
 assert.equal(w.opened[0],'https://connectra.example/dashboard?call='+callId);
 assert.equal(w.requests.length,0);
});
test('Decline sends an authenticated same-origin JSON action and updates open pages',async()=>{
 const messages=[],w=worker([{postMessage(message){messages.push(message);}}]);
 await w.click({callId},'decline-call');
 assert.equal(w.requests[0].url,'/api/calls/'+callId);
 assert.equal(w.requests[0].options.method,'POST');
 assert.equal(JSON.parse(w.requests[0].options.body).action,'decline');
 assert.equal(messages[0].type,'connectra-call-update');assert.equal(w.opened.length,0);
});
