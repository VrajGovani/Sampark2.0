const fs = require('node:fs');
const path = require('node:path');
const esbuild = require('esbuild');

const source = path.dirname(require.resolve('lucide/package.json'));
const destination = path.join(__dirname, '../app/static/js');
const templates = path.join(__dirname, '../app/templates');
// Jinja renders these names from arrays or conditionals rather than literal attributes.
const names = new Set(['user-round', 'mail', 'shield-check', 'bell', 'database', 'inbox', 'send', 'eye', 'eye-off', 'check-check', 'key-round']);
for (const file of fs.readdirSync(templates, {recursive: true})) {
    if (!file.endsWith('.html')) continue;
    const html = fs.readFileSync(path.join(templates, file), 'utf8');
    for (const [, name] of html.matchAll(/data-lucide="([a-z0-9-]+)"/g)) names.add(name);
}
const exportsUsed = [...names].sort().map(name => name.replace(/(^|-)([a-z0-9])/g, (_, separator, letter) => letter.toUpperCase()));
esbuild.buildSync({
    stdin: {
        contents: `import {createIcons, ${exportsUsed.join(', ')}} from 'lucide'; window.lucide = {createIcons: () => createIcons({icons:{${exportsUsed.join(', ')}}})};`,
        resolveDir: __dirname
    },
    bundle: true,
    minify: true,
    outfile: path.join(destination, 'lucide-0.468.0.min.js')
});
fs.copyFileSync(path.join(source, 'LICENSE'), path.join(destination, 'lucide-LICENSE.txt'));
