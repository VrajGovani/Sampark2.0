(() => {
    document.querySelectorAll('[data-parking-custom-toggle]').forEach(button => {
        const form = document.getElementById(button.getAttribute('aria-controls'));
        if (!form) return;
        function close() {
            form.hidden = true;
            button.setAttribute('aria-expanded', 'false');
            button.focus();
        }
        button.addEventListener('click', () => {
            form.hidden = !form.hidden;
            button.setAttribute('aria-expanded', String(!form.hidden));
            if (!form.hidden) form.querySelector('input[name="minutes"]').focus();
        });
        form.addEventListener('keydown', event => {
            if (event.key === 'Escape') { event.preventDefault(); close(); }
        });
    });
    const widgets = [...document.querySelectorAll('[data-parking-plate]')];
    if (!widgets.length) return;
    const states = new Map();
    function apply(widget, data) {
        const remaining = Date.parse(data.expires_at) - Date.parse(data.server_now);
        const deadline = data.active && remaining > 0 ? performance.now() + remaining : 0;
        states.set(widget, {deadline});
        const time = widget.querySelector('[data-parking-time]');
        if (deadline && time) {
            time.dateTime = data.expires_at;
            time.textContent = new Intl.DateTimeFormat(undefined, {month:'short', day:'numeric', hour:'numeric', minute:'2-digit'}).format(new Date(data.expires_at));
        }
        paint(widget);
    }
    function paint(widget) {
        const seconds = Math.max(0, Math.ceil(((states.get(widget)?.deadline || 0) - performance.now()) / 1000));
        const active = seconds > 0;
        widget.hidden = widget.dataset.parkingPublic === 'true' && !active;
        widget.querySelector('[data-parking-active]').hidden = !active;
        const inactive = widget.querySelector('[data-parking-inactive]');
        if (inactive) inactive.hidden = active;
        const countdown = widget.querySelector('[data-parking-countdown]');
        if (countdown) countdown.textContent = String(Math.floor(seconds / 60)).padStart(2,'0') + ':' + String(seconds % 60).padStart(2,'0');
    }
    let busy = false, lastSync = 0;
    async function sync() {
        if (busy || document.hidden) return;
        busy = true;
        try {
            const plates = [...new Set(widgets.map(widget => widget.dataset.parkingPlate))];
            await Promise.all(plates.map(async plate => {
                try {
                    const response = await fetch('/api/parking-status/' + encodeURIComponent(plate), {cache:'no-store'});
                    if (response.ok) {
                        const data = await response.json();
                        for (const widget of widgets) if (widget.dataset.parkingPlate === plate) apply(widget, data);
                    }
                } catch {}
            }));
            lastSync = performance.now();
        } finally { busy = false; }
    }
    widgets.forEach(widget => apply(widget, {active: Boolean(widget.dataset.parkingExpires), expires_at: widget.dataset.parkingExpires, server_now: widget.dataset.parkingNow}));
    let timer;
    function resume() {
        clearInterval(timer);
        sync();
        timer = setInterval(() => {
            if (document.hidden) return;
            widgets.forEach(paint);
            if (performance.now() - lastSync >= 30000) sync();
        }, 1000);
    }
    document.addEventListener('visibilitychange', () => { if (!document.hidden) { widgets.forEach(paint); sync(); } });
    window.addEventListener('pageshow', resume);
    window.addEventListener('pagehide', () => clearInterval(timer));
    resume();
})();
