const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
class Field {
    constructor(value = '') { this.value = value; this.handlers = {}; this.selectionStart = this.selectionEnd = value.length; }
    addEventListener(name, fn) { (this.handlers[name] ||= []).push(fn); }
    setCustomValidity(message) { this.error = message; }
    setSelectionRange(start, end) { this.selectionStart = start; this.selectionEnd = end; }
    reportValidity() { return !this.error; }
    dispatchEvent(event) { for (const handler of this.handlers[event.type] || []) handler(event); }
    paste(text) { this.dispatchEvent({type:'paste',clipboardData:{getData:()=>text}, preventDefault(){}}); }
}
const plate = new Field(), phone = new Field(), password = new Field(), confirmation = new Field(), login = new Field(), email = new Field();
vm.runInNewContext(fs.readFileSync('app/static/js/form-validation.js', 'utf8'), {
    Event: class { constructor(type) { this.type = type; } },
    TextEncoder,
    document: {
        querySelectorAll: selector => selector.includes('search-plate') ? [plate] : selector === 'input[type="tel"]' ? [phone] : selector === 'input[type="email"]' ? [email] : selector === 'input[type="password"]' ? [password, confirmation] : [],
        getElementById: id => ({'new-password':password,'confirm-password':confirmation,'login-phone':login}[id]),
    },
});
plate.paste('gj 01 ab 1234');
assert.equal(plate.value, 'GJ01AB1234', 'Formatted pasted plates must remain complete');
assert.match(plate.value, new RegExp('^' + plate.pattern + '$'));
plate.setSelectionRange(0, plate.value.length);
plate.paste('GJ01AB123456789');
assert.equal(plate.value, 'GJ01AB1234', 'Overlong pastes must not silently become another plate');
assert.ok(plate.error);
plate.setSelectionRange(0, plate.value.length);
plate.paste('22 BH 1234 AA');
assert.equal(plate.value, '22BH1234AA');
assert.match(plate.value, new RegExp('^' + plate.pattern + '$'));
assert.ok(!new RegExp('^' + plate.pattern + '$').test('MH12AB0000'));
phone.paste('+91 98765 43210');
assert.equal(phone.value, '9876543210');
phone.paste('123');
assert.equal(phone.value, '9876543210');
assert.ok(phone.error);
password.value = 'Example123'; confirmation.value = 'Different123';
confirmation.dispatchEvent({type:'input'}); assert.ok(confirmation.error);
confirmation.value = password.value;
confirmation.dispatchEvent({type:'input'}); assert.equal(confirmation.error, '');
console.log('Formatted plate paste, length limits, BH plates, phone paste, and password confirmation passed.');
login.paste('+91 98765 43210');
assert.equal(login.value, '9876543210');
login.setSelectionRange(0, login.value.length);
login.paste('123456789012345');
assert.equal(login.value, '9876543210'); assert.ok(login.error);
login.paste('person@example.com');
assert.equal(login.value, 'person@example.com');
assert.match(login.value, new RegExp('^' + login.pattern + '$'));
assert.equal(email.maxLength, 120);
password.value = '🔑'.repeat(20); password.dispatchEvent({type:'input'});
assert.ok(password.error, 'Oversized multibyte passwords should fail before submission');
console.log('Sign-in phone/email limits and multibyte password limits passed.');
