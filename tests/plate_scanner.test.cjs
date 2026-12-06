const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');

const source = fs.readFileSync('app/templates/partials/plate_scanner.html', 'utf8');
const format = source.match(/const plateFormat = (.+);/)[1];
const start = source.indexOf('    function extractPlates(text)');
const end = source.indexOf('    function setBusy', start);
const extract = vm.runInNewContext(`const plateFormat = ${format}; ${source.slice(start, end)}; extractPlates`);
for (const [text, expected] of [
    ['GJ 06 RC 3740', 'GJ06RC3740'],
    ['GJO6RC3740', 'GJ06RC3740'],
    ['IND\nMH 12\nAB 1234', 'MH12AB1234'],
    ['22 BH 1234 AA', '22BH1234AA'],
    ['MH43B\nJ5790', 'MH43BJ5790'],
]) assert.ok(extract(text).includes(expected), `${text}: expected ${expected}`);
assert.equal(extract('No number plate found').length, 0);
assert.equal(extract('GJ06RC0000').length, 0);
assert.equal(extract('ZZ06RC1234').length, 0);
assert.equal(extract('MH43B').length, 0, 'A district and series alone is incomplete');
assert.equal(extract('MH43B15790').length, 0, 'Do not silently truncate a five-digit serial');
assert.equal(extract('GJ06RC3740\nGJ06RC3740').length, 1);
assert.deepEqual(Array.from(extract('AN355')), []);
assert.deepEqual(Array.from(extract('AN\n35\n5')), []);
assert.deepEqual(Array.from(extract('BACKGROUND MH43BJ5790 MORE TEXT')), []);
assert.ok(vm.runInNewContext(`${format}.test('AN355')`), 'The stricter OCR rules do not change manual entry');
console.log('Plate extraction, OCR correction, multi-line/BH plates, invalid plates, and duplicates passed.');
