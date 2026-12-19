const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const {test} = require('node:test');

const template = fs.readFileSync(path.join(__dirname, '../app/templates/base.html'), 'utf8');
const script = template.match(/<script>\s*(\(\(\) => \{\s*const header = document\.querySelector\('\.site-header'\);[\s\S]*?)<\/script>/)[1];

function navigation() {
    const element = () => ({
        handlers: {}, attributes: {}, dataset: {},
        addEventListener(name, callback) { (this.handlers[name] ??= []).push(callback); },
        fire(name, event = {}) { for (const callback of this.handlers[name] || []) callback(event); },
        setAttribute(name, value) { this.attributes[name] = value; },
        getAttribute(name) { return this.attributes[name] ?? null; },
    });
    const header = element(), toggle = element(), menu = element(), link = element(), main = element();
    const document = element(), window = element(), media = element();
    const classes = new Set();
    menu.classList = {toggle(name, value) { value ? classes.add(name) : classes.delete(name); }};
    media.matches = true;
    header.contains = target => [header, toggle, menu, link].includes(target);
    document.querySelector = () => header;
    document.getElementById = id => id === 'mobile-nav-toggle' ? toggle : menu;
    document.activeElement = main;
    toggle.focus = () => { document.activeElement = toggle; };
    window.matchMedia = () => media;
    vm.runInNewContext(script, {document, window, queueMicrotask});
    const open = () => toggle.getAttribute('aria-expanded') === 'true';
    return {header, toggle, menu, link, main, document, window, media, open};
}

test('a touch-induced blur keeps links visible until their click can happen', async () => {
    const page = navigation();
    page.toggle.focus();
    page.toggle.fire('click');
    assert.equal(page.open(), true);
    // Phones can briefly focus BODY between touchend and the synthesized click.
    page.document.activeElement = page.main;
    page.header.fire('focusout', {relatedTarget: null});
    await new Promise(resolve => queueMicrotask(resolve));
    assert.equal(page.open(), true, 'the menu must not disappear before the link receives its click');
    page.document.fire('click', {target: page.link});
    assert.equal(page.open(), true, 'native link activation must not be interrupted');
});

test('keyboard focus outside closes the menu while focus inside preserves it', () => {
    const page = navigation();
    page.toggle.fire('click');
    page.header.fire('focusout', {relatedTarget: page.link});
    assert.equal(page.open(), true);
    page.header.fire('focusout', {relatedTarget: page.main});
    assert.equal(page.open(), false);
});

test('Escape closes the menu and restores focus; an outside tap closes it too', () => {
    const page = navigation();
    page.toggle.fire('click');
    page.document.fire('keydown', {key: 'Escape'});
    assert.equal(page.open(), false);
    assert.equal(page.document.activeElement, page.toggle);
    page.toggle.fire('click');
    page.document.fire('click', {target: page.main});
    assert.equal(page.open(), false);
});

test('browser history restoration and viewport changes reset the menu', () => {
    const page = navigation();
    page.toggle.fire('click');
    page.window.fire('pageshow');
    assert.equal(page.open(), false);
    page.toggle.fire('click');
    page.media.fire('change');
    assert.equal(page.open(), false);
});
