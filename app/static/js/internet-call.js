(() => {
    const panel = document.getElementById('internet-call-panel');
    if (!panel) return;
    const el = name => document.getElementById('internet-call-' + name);
    let call = null, stream = null, pc = null, busy = false, negotiating = false, generation = 0;
    const dismissed = new Set();
    async function api(path, body) {
        const response = await fetch('/api/calls' + path, body === undefined ? {cache:'no-store'} : {method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)});
        const data = await response.json();
        if (response.status === 401 || response.status === 403) ended('Sign in again to use audio calling.');
        if (!response.ok) throw new Error(typeof data.detail === 'string' ? data.detail : 'Call unavailable.');
        return data;
    }
    function cleanup() {
        generation++;
        if (pc) { pc.onconnectionstatechange = null; pc.close(); pc = null; }
        if (stream) { stream.getTracks().forEach(track => track.stop()); stream = null; }
        el('audio').srcObject = null; negotiating = false;
        el('accept').hidden = el('mute').hidden = el('play').hidden = true;
        el('mute').textContent = 'Mute';
    }
    function ended(message) {
        cleanup(); if (call) dismissed.add(call.id); call = null;
        panel.hidden = false; el('status').textContent = message;
        el('end').hidden = true; el('close').hidden = false;
    }
    async function media() {
        if (stream) return;
        if (!window.isSecureContext || !navigator.mediaDevices?.getUserMedia || !window.RTCPeerConnection) throw new Error('Audio calls need a supported browser and HTTPS.');
        const token = generation;
        const result = await navigator.mediaDevices.getUserMedia({audio:true,video:false});
        if (token !== generation) { result.getTracks().forEach(t => t.stop()); throw new Error('Call cancelled.'); }
        stream = result;
    }
    function show(row) {
        call = row; panel.hidden = false;
        el('peer').textContent = row.peer + ' · ' + row.vehicle;
        el('close').hidden = true; el('end').hidden = false;
        el('end').textContent = row.incoming && row.state === 'ringing' ? 'Decline' : 'End call';
        el('accept').hidden = !(row.incoming && row.state === 'ringing');
        if (row.state === 'ringing') el('status').textContent = row.incoming ? 'Incoming audio call request' : 'Waiting for the owner to accept…';
    }
    async function gather() {
        if (pc.iceGatheringState === 'complete') return;
        const peer = pc;
        await new Promise((resolve,reject) => {
            const timeout = setTimeout(() => { peer.removeEventListener('icegatheringstatechange', change); reject(new Error('Could not prepare audio. Try another network.')); }, 15000);
            function change() { if (peer.iceGatheringState === 'complete') { clearTimeout(timeout); peer.removeEventListener('icegatheringstatechange', change); resolve(); } }
            peer.addEventListener('icegatheringstatechange', change); change();
        });
    }
    async function negotiate(row) {
        if (negotiating || !stream || row.state !== 'accepted') return;
        negotiating = true; const token = generation;
        try {
            if (!pc) {
                const config = await api('/config');
                if (token !== generation) return;
                pc = new RTCPeerConnection({iceServers:config.iceServers});
                stream.getTracks().forEach(track => pc.addTrack(track, stream));
                pc.ontrack = event => { el('audio').srcObject = event.streams[0]; el('audio').play().catch(() => el('play').hidden = false); };
                pc.onconnectionstatechange = () => {
                    if (pc?.connectionState === 'connected') el('status').textContent = 'Connected · private audio';
                    if (pc?.connectionState === 'failed') stop('Could not connect. Try another network or send a message.');
                };
                el('status').textContent = 'Connecting audio…'; el('mute').hidden = false;
            }
            if (!row.incoming && !pc.localDescription) {
                await pc.setLocalDescription(await pc.createOffer()); await gather();
                if (token === generation && call?.id === row.id) await api('/'+row.id, {action:'offer',sdp:pc.localDescription.sdp});
            }
            if (row.incoming && row.offer && !pc.remoteDescription) {
                await pc.setRemoteDescription({type:'offer',sdp:row.offer});
                await pc.setLocalDescription(await pc.createAnswer()); await gather();
                if (token === generation && call?.id === row.id) await api('/'+row.id, {action:'answer',sdp:pc.localDescription.sdp});
            }
            if (!row.incoming && row.answer && !pc.remoteDescription) await pc.setRemoteDescription({type:'answer',sdp:row.answer});
        } catch (error) { if (token === generation) await stop(error.message); }
        finally { negotiating = false; }
    }
    async function stop(message='Call ended.') {
        const row = call; ended(message);
        if (row) try { await api('/'+row.id,{action:row.incoming && row.state==='ringing' ? 'decline':'end'}); } catch {}
    }
    async function poll() {
        if (busy || (document.hidden && !call)) return;
        busy = true;
        try {
            const row = (await api('/current' + (call && stream ? '?active='+call.id : ''))).call;
            if (!row) { if (call) ended('Call ended.'); return; }
            if (!['ringing','accepted'].includes(row.state)) { if (call?.id === row.id) ended(row.state==='declined'?'Call declined.':'Call ended or timed out.'); return; }
            if (dismissed.has(row.id)) return;
            show(row);
            if (row.state === 'accepted') {
                if (!stream) { el('status').textContent = 'Call active in another tab. Keep that page open.'; return; }
                await negotiate(row);
            }
        } catch {} finally { busy = false; }
    }
    document.querySelectorAll('[data-internet-call]').forEach(button => button.addEventListener('click', async () => {
        if (call || busy) return;
        busy = true; button.disabled = true; panel.hidden = false; el('status').textContent = 'Preparing your microphone…';
        const token = generation;
        el('end').hidden = false; el('close').hidden = true;
        try {
            await media();
            const row = await api('',{vehicle_id:Number(button.dataset.internetCall)});
            if (token !== generation) { await api('/'+row.id,{action:'end'}); return; }
            show(row);
        }
        catch (error) { ended(error.message || 'Microphone access was not granted.'); }
        finally { busy = false; button.disabled = false; }
    }));
    el('accept').addEventListener('click', async () => {
        if (busy || !call) return;
        busy = true; el('accept').disabled = true; const id = call.id, token = generation;
        try { await media(); if (call?.id===id) { const row = await api('/'+id,{action:'accept'}); if(token===generation)show(row); } }
        catch (error) { await stop(error.message || 'Microphone unavailable.'); }
        finally { busy = false; el('accept').disabled = false; }
    });
    el('end').addEventListener('click', () => stop());
    el('close').addEventListener('click', () => panel.hidden = true);
    el('mute').addEventListener('click', () => { if (stream) { const enabled = !stream.getAudioTracks()[0].enabled; stream.getAudioTracks().forEach(t=>t.enabled=enabled); el('mute').textContent=enabled?'Mute':'Unmute'; } });
    el('play').addEventListener('click', () => el('audio').play().then(()=>el('play').hidden=true).catch(()=>{}));
    window.addEventListener('pagehide', () => { const row=call; cleanup(); if(row)fetch('/api/calls/'+row.id,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({action:'end'}),keepalive:true}).catch(()=>{}); });
    document.addEventListener('visibilitychange', () => { if (!document.hidden) poll(); });
    let idle = 0;
    setInterval(() => { if (call || ++idle >= 3) { idle=0; poll(); } }, 2000); poll();
})();
