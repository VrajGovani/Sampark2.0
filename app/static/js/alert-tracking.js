(() => {
    const confirmed = new Set(), pending = new Map(), latest = new Map();
    const clock = new Intl.DateTimeFormat(undefined, {dateStyle: 'short', timeStyle: 'short'});
    const validId = id => Number.isInteger(Number(id)) && Number(id) > 0 && Number(id) <= 2147483647;
    const text = (element, value) => { if (element && element.textContent !== value) element.textContent = value; };

    function render(state) {
        if (!state || !validId(state.id) || !Array.isArray(state.timeline)) return;
        const order = ['sent', 'seen', 'responded', 'resolved'];
        if (order.indexOf(state.status) < order.indexOf(latest.get(Number(state.id)))) return;
        latest.set(Number(state.id), state.status);
        document.querySelectorAll(`[data-alert-timeline="${Number(state.id)}"]`).forEach(root => {
            text(root.querySelector('[data-progress-label]'), state.label);
            for (const step of state.timeline) {
                if (!['sent', 'seen', 'responded', 'resolved'].includes(step.key)) continue;
                const item = root.querySelector(`[data-step="${step.key}"]`);
                if (!item) continue;
                item.dataset.complete = String(Boolean(step.complete));
                item.dataset.skipped = String(Boolean(step.skipped));
                if (state.status === step.key) item.setAttribute('aria-current', 'step');
                else item.removeAttribute('aria-current');
                const time = item.querySelector('[data-step-time]'), note = item.querySelector('[data-step-note]');
                const date = step.at ? new Date(step.at) : null;
                const hasTime = date && !Number.isNaN(date.getTime());
                time.hidden = !hasTime;
                note.hidden = Boolean(hasTime);
                if (hasTime) { time.dateTime = step.at; text(time, clock.format(date)); }
                else { time.removeAttribute('datetime'); text(note, step.skipped ? 'No reply sent' : step.complete ? 'Time unavailable' : 'Waiting'); }
            }
        });
        document.querySelectorAll(`[data-alert-watch="${Number(state.id)}"]`).forEach(card => {
            const badge = card.querySelector('[data-alert-status-label]');
            if (badge) { text(badge, state.label); badge.dataset.status = state.status; }
            const replyBox = card.querySelector('[data-alert-reply-box]');
            if (replyBox) { replyBox.hidden = !state.owner_response; text(replyBox.querySelector('[data-alert-reply]'), state.owner_response || ''); }
            const actions = card.querySelector('[data-alert-actions]');
            if (actions) actions.hidden = Boolean(state.is_resolved);
        });
    }

    function mount(container, state) {
        if (!container || !state || !validId(state.id)) return;
        if (!container.querySelector('[data-alert-timeline]')) {
            const root = document.createElement('div');
            root.className = 'alert-progress'; root.dataset.alertTimeline = String(state.id);
            root.innerHTML = '<p class="alert-progress-caption">Alert progress <span data-progress-label></span></p><ol class="alert-progress-steps" aria-label="Alert progress"></ol>';
            const list = root.querySelector('ol');
            for (const [index, key] of ['sent', 'seen', 'responded', 'resolved'].entries()) {
                const item = document.createElement('li'); item.dataset.step = key;
                item.innerHTML = '<span class="alert-progress-number" aria-hidden="true"></span><strong></strong><time data-step-time hidden></time><span data-step-note></span>';
                item.querySelector('.alert-progress-number').textContent = String(index + 1);
                item.querySelector('strong').textContent = key[0].toUpperCase() + key.slice(1);
                list.append(item);
            }
            root.append(list); container.append(root);
        }
        render(state);
    }

    function visible(element) {
        if (document.hidden) return false;
        const rect = element.getBoundingClientRect();
        if (!rect.width || !rect.height || rect.bottom <= 0 || rect.top >= innerHeight || rect.right <= 0 || rect.left >= innerWidth) return false;
        if (Math.min(innerHeight, rect.bottom) - Math.max(0, rect.top) < Math.min(rect.height, innerHeight) / 2) return false;
        const x = (Math.max(0, rect.left) + Math.min(innerWidth, rect.right)) / 2;
        const y = (Math.max(0, rect.top) + Math.min(innerHeight, rect.bottom)) / 2;
        return element.contains(document.elementFromPoint(x, y));
    }

    async function markSeen(id) {
        if (!validId(id) || document.hidden || confirmed.has(String(id))) return;
        id = String(Number(id));
        if (pending.has(id)) return pending.get(id);
        const request = (async () => {
            try {
                const response = await fetch(`/api/alert/${id}/seen`, {method: 'POST', headers: {'Content-Type': 'application/json'}, body: '{}', credentials: 'same-origin', cache: 'no-store'});
                if (response.ok) { confirmed.add(id); render(await response.json()); }
                else if ([401, 403, 404].includes(response.status)) confirmed.add(id);
            } catch {} finally { pending.delete(id); }
        })();
        pending.set(id, request);
        return request;
    }

    function scan() {
        document.querySelectorAll('[data-alert-seen]').forEach(element => {
            if (visible(element)) markSeen(element.dataset.alertSeen);
        });
    }

    let busy = false, signedOut = false;
    async function refresh() {
        if (busy || signedOut || document.hidden) return;
        const ids = [...document.querySelectorAll('[data-alert-watch]')]
            .filter(card => card.querySelector('[data-alert-status-label]')?.dataset.status !== 'resolved')
            .map(card => card.dataset.alertWatch).filter(validId).slice(0, 20);
        if (!ids.length) return;
        busy = true;
        try {
            const response = await fetch('/api/alerts/status?ids=' + encodeURIComponent(ids.join(',')), {cache: 'no-store'});
            if (response.status === 401) { signedOut = true; return; }
            if (response.ok) for (const state of (await response.json()).alerts) render(state);
        } catch {} finally { busy = false; }
    }

    window.ConnectraAlerts = {render, mount, scan, markSeen};
    document.querySelectorAll('[data-step-time][datetime]').forEach(time => {
        const date = new Date(time.dateTime);
        if (!Number.isNaN(date.getTime())) time.textContent = clock.format(date);
    });
    if ('IntersectionObserver' in window) {
        const observer = new IntersectionObserver(entries => {
            for (const entry of entries) if (entry.isIntersecting && visible(entry.target)) markSeen(entry.target.dataset.alertSeen);
        }, {threshold: [0, 0.5]});
        document.querySelectorAll('[data-alert-seen]').forEach(element => observer.observe(element));
    } else window.addEventListener('scroll', scan, {passive: true});
    let timer;
    const resume = () => { clearInterval(timer); scan(); refresh(); timer = setInterval(() => { scan(); refresh(); }, 7000); };
    window.addEventListener('pageshow', resume);
    window.addEventListener('pagehide', () => clearInterval(timer));
    document.addEventListener('visibilitychange', () => { if (!document.hidden) { scan(); refresh(); } });
    scan(); refresh();
})();
