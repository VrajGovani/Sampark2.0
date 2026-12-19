const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const {test} = require('node:test');

const source = fs.readFileSync(path.join(__dirname, '../app/static/js/alert-tracking.js'), 'utf8');

function page({hidden = true, top = 50, covered = false} = {}) {
    const requests = [];
    const marker = {
        dataset: {alertSeen: '9'},
        getBoundingClientRect: () => ({top, bottom: top + 80, left: 10, right: 300, width: 290, height: 80}),
        contains: target => target === marker,
    };
    const document = {
        hidden,
        querySelectorAll(selector) { return selector === '[data-alert-seen]' ? [marker] : []; },
        elementFromPoint() { return covered ? null : marker; },
        addEventListener() {},
    };
    const window = {addEventListener() {}};
    vm.runInNewContext(source, {
        window, document, Intl, innerHeight: 800, innerWidth: 390, clearInterval() {}, setInterval() {},
        async fetch(url, options) {
            requests.push({url, options});
            return {ok: true, async json() { return {id: 9, status: 'seen', label: 'Seen', timeline: []}; }};
        },
    });
    return {api: window.ConnectraAlerts, document, requests};
}

test('background tabs never create seen receipts', async () => {
    const p = page();
    await p.api.markSeen(9);
    p.api.scan();
    assert.equal(p.requests.length, 0);
});

test('offscreen and covered alert details do not create seen receipts', () => {
    for (const options of [{top: 900}, {top: -79}, {covered: true}]) {
        const p = page({hidden: false, ...options});
        p.api.scan();
        assert.equal(p.requests.length, 0);
    }
});

test('a visible receipt uses JSON and is deduplicated across polling', async () => {
    const p = page();
    p.document.hidden = false;
    await Promise.all([p.api.markSeen(9), p.api.markSeen(9)]);
    await p.api.markSeen(9);
    p.api.scan();
    assert.equal(p.requests.length, 1);
    assert.equal(p.requests[0].url, '/api/alert/9/seen');
    assert.equal(p.requests[0].options.method, 'POST');
    assert.equal(p.requests[0].options.headers['Content-Type'], 'application/json');
});

test('invalid alert IDs cannot generate receipt requests', async () => {
    const p = page();
    p.document.hidden = false;
    for (const id of ['../account', -1, 0, 2147483648, 'unknown']) await p.api.markSeen(id);
    assert.equal(p.requests.length, 0);
});
