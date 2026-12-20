(() => {
    const panel = document.getElementById('internet-call-panel');
    if (!panel) return;
    const el = key => document.getElementById('internet-call-' + key);
    let call=null, stream=null, pc=null, polling=false, actionBusy=false, negotiating=false;
    let generation=0, ownsCall=false, accepting=false, setupTimer, routeTimer, sendingRoutes=false;
    let configPromise, nextPollAt=0, connectingAt=0, wakePending=false;
    const pendingCandidates=[];
    let audioContext, ringtone;
    const dismissed=new Set(), appliedCandidates=new Set(), ringingTones=new Set();
    function soundReady() {
        try {
            audioContext ||= new (window.AudioContext || window.webkitAudioContext)();
            return audioContext.resume().catch(()=>{});
        } catch { return Promise.resolve(); }
    }
    function stopRinging() {
        const wasRinging=Boolean(ringtone);
        clearInterval(ringtone); ringtone=null; el('sound').hidden=true;
        ringingTones.forEach(tone=>{try{tone.stop();}catch{}});ringingTones.clear();
        if(wasRinging){
            navigator.vibrate?.(0);
            if(call&&navigator.serviceWorker?.getRegistration){
                const tag='connectra-call-'+call.id;
                navigator.serviceWorker.getRegistration().then(reg=>reg?.getNotifications({tag})).then(rows=>rows?.forEach(row=>row.close())).catch(()=>{});
            }
        }
    }
    function ringPulse() {
        if(!audioContext||audioContext.state!=='running')return false;
        for(const offset of [0,.65,1.3]){
            const now=audioContext.currentTime+offset;
            const gain=audioContext.createGain();
            gain.gain.setValueAtTime(0,now);gain.gain.linearRampToValueAtTime(.24,now+.025);
            gain.gain.setValueAtTime(.24,now+.4);gain.gain.linearRampToValueAtTime(0,now+.5);
            gain.connect(audioContext.destination);
            for(const frequency of [660,880]){
                const oscillator=audioContext.createOscillator();
                ringingTones.add(oscillator);oscillator.onended=()=>ringingTones.delete(oscillator);
                oscillator.frequency.value=frequency;oscillator.connect(gain);oscillator.start(now);oscillator.stop(now+.52);
            }
        }
        return true;
    }
    function ring() {
        if (ringtone || accepting) return;
        const tone=()=>{
            if(!call?.incoming||call.state!=='ringing'||accepting)return;
            el('sound').hidden=ringPulse();
            navigator.vibrate?.([350,150,350]);
        };
        const ready=soundReady();
        el('sound').hidden=audioContext?.state==='running';
        void ready.then(tone);ringtone=setInterval(tone,3200);
    }
    document.addEventListener('pointerdown',()=>{if(!audioContext)soundReady();},{once:true});
    async function api(path,body) {
        const response=await fetch('/api/calls'+path,body===undefined?{cache:'no-store'}:{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)});
        const data=await response.json();
        if(response.status===401||response.status===403)ended('Sign in again to use audio calling.');
        if(!response.ok)throw new Error(typeof data.detail==='string'?data.detail:'Call unavailable.');
        return data;
    }
    function configuration() {
        return configPromise ||= api('/config').catch(error=>{configPromise=null;throw error;});
    }
    function cleanup() {
        generation++; stopRinging();clearTimeout(setupTimer);clearTimeout(routeTimer);
        if(pc){pc.onconnectionstatechange=null;pc.onicecandidate=null;pc.close();pc=null;}
        if(stream){stream.getTracks().forEach(t=>t.stop());stream=null;}
        el('audio').srcObject=null;negotiating=false;ownsCall=false;accepting=false;
        appliedCandidates.clear();pendingCandidates.length=0;sendingRoutes=false;connectingAt=0;
        el('accept').hidden=el('mute').hidden=el('play').hidden=true;
        el('mute').textContent='Mute';
    }
    function ended(message) {
        cleanup();if(call)dismissed.add(call.id);call=null;
        panel.hidden=false;el('status').textContent=message;el('end').hidden=true;el('close').hidden=false;
    }
    async function stop(message='Call ended.') {
        const row=call;ended(message);
        if(row)try{await api('/'+row.id,{action:row.incoming&&row.state==='ringing'?'decline':'end'});}catch{
            if(row.incoming&&row.state==='ringing')try{await api('/'+row.id,{action:'end'});}catch{}
        }
    }
    async function media() {
        if(stream)return;
        if(!window.isSecureContext||!navigator.mediaDevices?.getUserMedia||!window.RTCPeerConnection)throw new Error('Audio calls need a supported browser and HTTPS.');
        const token=generation;
        const result=await navigator.mediaDevices.getUserMedia({audio:{echoCancellation:true,noiseSuppression:true},video:false});
        if(token!==generation){result.getTracks().forEach(t=>t.stop());throw new Error('Call cancelled.');}
        stream=result;
    }
    function show(row) {
        if(call?.id===row.id&&call.state==='accepted'&&row.state==='ringing')return false;
        call=row;panel.hidden=false;el('peer').textContent=row.peer+' · '+row.vehicle;
        el('close').hidden=true;el('end').hidden=false;
        el('end').textContent=row.incoming&&row.state==='ringing'?'Decline':'End call';
        el('accept').hidden=!(row.incoming&&row.state==='ringing')||accepting;
        if(row.state==='ringing'){
            if(!accepting)el('status').textContent=row.incoming?'Incoming audio call':'Waiting for the owner to accept…';
            if(row.incoming){ring();void configuration().catch(()=>{});}
        }else stopRinging();
        return true;
    }
    function connectionProgress() {
        if(!call||call.state!=='accepted'||!ownsCall||accepting||['connected','disconnected'].includes(pc?.connectionState))return;
        const elapsed=connectingAt?Math.floor((Date.now()-connectingAt)/1000):0;
        el('status').textContent=(elapsed>=5?'Still connecting — keep this page open':
            call.incoming?'Call accepted · connecting your audio…':'Owner accepted · connecting your audio…')+
            (elapsed>=5?' · '+elapsed+'s':'');
    }
    function beginConnection() {
        if(connectingAt)return;
        connectingAt=Date.now();connectionProgress();
        const token=generation;
        setupTimer=setTimeout(()=>{if(token===generation&&pc?.connectionState!=='connected')stop('Audio could not connect. Please try another network.');},60000);
    }
    async function flushCandidates() {
        if(sendingRoutes||!pendingCandidates.length||!ownsCall||call?.state!=='accepted')return;
        sendingRoutes=true;const token=generation,id=call.id;
        try{
            while(pendingCandidates.length&&token===generation){
                const batch=pendingCandidates.splice(0,16);
                try{await api('/'+id,{action:'candidates',candidates:batch});}
                catch{
                    if(token===generation){pendingCandidates.unshift(...batch);routeTimer=setTimeout(flushCandidates,500);}
                    break;
                }
            }
        }finally{if(token===generation)sendingRoutes=false;}
    }
    async function preparePeer() {
        if(pc)return pc;
        const token=generation,config=await configuration();if(token!==generation)return null;
        const peer=new RTCPeerConnection({iceServers:config.iceServers,iceCandidatePoolSize:1});pc=peer;
        stream.getTracks().forEach(t=>peer.addTrack(t,stream));
        peer.onicecandidate=event=>{
            if(!event.candidate||token!==generation)return;
            pendingCandidates.push(JSON.stringify(event.candidate.toJSON()));
            clearTimeout(routeTimer);routeTimer=setTimeout(flushCandidates,40);
        };
        peer.ontrack=event=>{
            if(token!==generation)return;
            el('audio').srcObject=event.streams[0]||new MediaStream([event.track]);
            el('audio').play().catch(()=>el('play').hidden=false);
        };
        peer.onconnectionstatechange=()=>{
            if(token!==generation)return;
            if(peer.connectionState==='connected'){clearTimeout(setupTimer);el('status').textContent='Connected · private audio';}
            if(peer.connectionState==='disconnected')el('status').textContent='Connection interrupted. Reconnecting…';
            if(peer.connectionState==='failed')stop('Could not connect. Try another network or send a message.');
        };
        return peer;
    }
    async function negotiate(row) {
        if(negotiating||!stream||!ownsCall||row.state!=='accepted')return;
        negotiating=true;const token=generation;
        try{
            beginConnection();
            const peer=await preparePeer();if(token!==generation||!peer)return;
            el('mute').hidden=false;void flushCandidates();
            if(!row.incoming&&!peer.localDescription){
                await peer.setLocalDescription(await peer.createOffer());
                if(token===generation)await api('/'+row.id,{action:'offer',sdp:peer.localDescription.sdp});
            }
            if(row.incoming&&row.offer&&!peer.remoteDescription){
                await peer.setRemoteDescription({type:'offer',sdp:row.offer});
                await peer.setLocalDescription(await peer.createAnswer());
                if(token===generation)await api('/'+row.id,{action:'answer',sdp:peer.localDescription.sdp});
            }
            if(!row.incoming&&row.answer&&!peer.remoteDescription)await peer.setRemoteDescription({type:'answer',sdp:row.answer});
            if(token===generation&&peer.remoteDescription){
                for(const entry of row.candidates||[]){
                    if(appliedCandidates.has(entry.id))continue;
                    await peer.addIceCandidate(entry.candidate).catch(()=>{});appliedCandidates.add(entry.id);
                }
            }
            void flushCandidates();
        }catch(error){if(token===generation)await stop(error.message);}
        finally{if(token===generation)negotiating=false;}
    }
    async function poll(force=false) {
        if(polling){if(force)wakePending=true;return;}
        if(document.hidden&&!call&&!force)return;
        polling=true;
        const delay=call?.state==='accepted'&&ownsCall?(pc?.connectionState==='connected'?3000:300):call?(call.incoming?1500:500):4500;
        nextPollAt=Date.now()+delay;
        try{
            const row=(await api('/current'+(call&&ownsCall?'?active='+call.id:''))).call;
            if(!row){if(call&&!actionBusy)ended('Call ended.');return;}
            if(!['ringing','accepted'].includes(row.state)){if(call?.id===row.id)ended(row.state==='declined'?'Call declined.':'Call ended or timed out.');return;}
            if(dismissed.has(row.id)||!show(row))return;
            if(row.state==='accepted'){
                if(accepting)return;
                if(!ownsCall){el('status').textContent='Call active in another tab. Keep that page open.';return;}
                if(stream)void negotiate(row);
            }
        }catch{}finally{polling=false;if(wakePending){wakePending=false;void poll(true);}}
    }
    document.querySelectorAll('[data-internet-call]').forEach(button=>button.addEventListener('click',async()=>{
        if(call||actionBusy)return;
        actionBusy=true;ownsCall=true;button.disabled=true;panel.hidden=false;
        el('status').textContent='Allow microphone access to start your call…';el('end').hidden=false;el('close').hidden=true;soundReady();
        const token=generation;
        try{
            void configuration().catch(()=>{});
            await media();if(token!==generation)return;
            el('status').textContent='Starting your private audio call…';
            const peer=await preparePeer();if(token!==generation||!peer)return;
            await peer.setLocalDescription(await peer.createOffer());if(token!==generation)return;
            const row=await api('',{vehicle_id:Number(button.dataset.internetCall),offer:peer.localDescription.sdp});
            if(token!==generation){await api('/'+row.id,{action:'end'});return;}show(row);nextPollAt=0;
        }catch(error){if(token===generation)ended(error.name==='NotAllowedError'?'Microphone access is needed for audio calls.':error.message);}
        finally{actionBusy=false;button.disabled=false;}
    }));
    el('accept').addEventListener('click',async()=>{
        if(actionBusy||!call||call.state!=='ringing')return;
        actionBusy=true;accepting=true;ownsCall=true;stopRinging();soundReady();
        el('accept').disabled=true;el('status').textContent='Accepting call…';
        const id=call.id,token=generation;
        try{
            const row=await api('/'+id,{action:'accept'});if(token!==generation)return;
            show(row);el('status').textContent='Allow microphone access to join the call…';
            await media();if(token!==generation)return;
            accepting=false;nextPollAt=0;void negotiate(call);void poll();
        }catch(error){if(token===generation)await stop(error.name==='NotAllowedError'?'Microphone access is needed to join the call.':error.message);}
        finally{actionBusy=false;accepting=false;el('accept').disabled=false;}
    });
    el('end').addEventListener('click',()=>stop());el('close').addEventListener('click',()=>panel.hidden=true);
    el('mute').addEventListener('click',()=>{if(stream){const enabled=!stream.getAudioTracks()[0].enabled;stream.getAudioTracks().forEach(t=>t.enabled=enabled);el('mute').textContent=enabled?'Mute':'Unmute';}});
    el('sound').addEventListener('click',async()=>{await soundReady();stopRinging();if(call?.incoming&&call.state==='ringing')ring();});
    el('play').addEventListener('click',()=>el('audio').play().then(()=>el('play').hidden=true).catch(()=>{}));
    const testRing=document.getElementById('test-call-ringtone');
    testRing?.addEventListener('click',async()=>{
        if(call)return;
        testRing.disabled=true;
        try{
            await soundReady();
            const status=document.getElementById('call-ringtone-status');
            if(status)status.textContent=ringPulse()?'Playing ringtone. Adjust your device’s media volume if needed.':'Your browser blocked sound. Check the site’s sound permission and try again.';
        }finally{setTimeout(()=>testRing.disabled=false,1900);}
    });
    navigator.serviceWorker?.addEventListener('message',event=>{
        if(['connectra-incoming-call','connectra-call-update'].includes(event.data?.type))void poll(true);
    });
    window.addEventListener('pagehide',()=>{
        const row=ownsCall?call:null;cleanup();
        if(row)fetch('/api/calls/'+row.id,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({action:'end'}),keepalive:true}).catch(()=>{});
    });
    document.addEventListener('visibilitychange',()=>{if(!document.hidden)poll();});
    setInterval(()=>{connectionProgress();if(Date.now()>=nextPollAt)void poll();},250);poll();
})();
