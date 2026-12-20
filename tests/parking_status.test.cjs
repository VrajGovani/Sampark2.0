const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const path = require('node:path');
const {test} = require('node:test');
const source = fs.readFileSync(path.join(__dirname, '../app/static/js/parking-status.js'), 'utf8');

async function page() {
    let clock = 0, tick, payload = {active:true, server_now:'2030-01-01T00:00:00Z', expires_at:'2030-01-01T00:05:00Z'};
    const elements = Object.fromEntries(['active','inactive','countdown','time'].map(key => [key, {hidden:false,textContent:''}]));
    const widget = {dataset:{parkingPlate:'DL01AB1234',parkingPublic:'true',parkingExpires:payload.expires_at,parkingNow:payload.server_now}, querySelector:selector=>elements[selector.match(/data-parking-(\w+)/)[1]]};
    const document = {hidden:false,querySelectorAll:selector=>selector==='[data-parking-plate]'?[widget]:[],addEventListener(){}};
    vm.runInNewContext(source, {document,window:{addEventListener(){}},performance:{now:()=>clock},Intl,Date,
        setInterval(fn){tick=fn;},clearInterval(){},async fetch(){return{ok:true,async json(){return payload;}};}});
    await new Promise(resolve=>setImmediate(resolve));
    return {widget,elements,document,advance(ms){clock+=ms;tick();},setPayload(value){payload=value;}};
}
test('countdown uses server time rather than the device calendar', async()=>{
    const p=await page();
    assert.equal(p.elements.countdown.textContent,'05:00');
    p.advance(1000);
    assert.equal(p.elements.countdown.textContent,'04:59');
});
test('custom-time button reveals the input and Escape closes it',()=>{
    const handlers={}, formHandlers={}; let inputFocused=false,buttonFocused=false;
    const form={hidden:true,querySelector:()=>({focus(){inputFocused=true;}}),addEventListener(name,fn){formHandlers[name]=fn;}};
    const button={attributes:{'aria-expanded':'false'},getAttribute:()=> 'custom-form',setAttribute(name,value){this.attributes[name]=value;},focus(){buttonFocused=true;},addEventListener(name,fn){handlers[name]=fn;}};
    vm.runInNewContext(source,{document:{querySelectorAll:selector=>selector==='[data-parking-custom-toggle]'?[button]:[],getElementById:()=>form}});
    assert.equal(form.hidden,true);
    handlers.click();
    assert.equal(form.hidden,false);
    assert.equal(button.attributes['aria-expanded'],'true');
    assert.equal(inputFocused,true);
    formHandlers.keydown({key:'Escape',preventDefault(){}});
    assert.equal(form.hidden,true);
    assert.equal(button.attributes['aria-expanded'],'false');
    assert.equal(buttonFocused,true);
    handlers.click();handlers.click();
    assert.equal(form.hidden,true);
});
test('an expired public status disappears without waiting for another request', async()=>{
    const p=await page();
    p.setPayload({active:false,expires_at:null,server_now:'2030-01-01T00:05:01Z'});
    p.advance(300001);
    assert.equal(p.widget.hidden,true);
    await new Promise(resolve=>setImmediate(resolve));
    assert.equal(p.widget.hidden,true);
});
test('background tabs do no polling and owner clear is reflected on resync', async()=>{
    const p=await page();
    p.setPayload({active:false,expires_at:null,server_now:'2030-01-01T00:00:31Z'});
    p.document.hidden=true;p.advance(31000);
    assert.equal(p.widget.hidden,false);
    p.document.hidden=false;p.advance(1000);
    await new Promise(resolve=>setImmediate(resolve));
    assert.equal(p.widget.hidden,true);
});
