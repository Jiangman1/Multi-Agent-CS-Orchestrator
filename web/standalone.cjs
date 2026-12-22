// Bundle local, fictional fixtures for offline review without any network or npm dependencies.
const fs = require('node:fs'),
  path = require('node:path');
const read = (name) => fs.readFileSync(path.join(__dirname, name), 'utf8');
const photos = Array.from(
  { length: 9 },
  (_, i) =>
    'data:image/webp;base64,' +
    fs.readFileSync(path.join(__dirname, 'assets', `photo${i}.webp`)).toString('base64'),
);
let html = read('index.html');
html = html.replace(
  /<link[^>]*href="(src\/[^"]+\.css)"[^>]*>/g,
  (_, file) => '<style>' + read(file) + '</style>',
);
const blocks = [];
html = html.replace(/<script\b[^>]*src="([^"]+)"[^>]*><\/script>/g, (_, file) => {
  blocks.push(read(file));
  return '';
});
if (blocks.length !== 4) throw Error('Expected four local scripts');
const script = blocks
  .join('\n')
  .replaceAll('assets/photo${i}.webp', '${embedded[i]}')
  .replaceAll('assets/photo8.webp', '${embedded[8]}');
html = html.replace(
  '</body>',
  () =>
    `<!-- ${read('assets/lucide-LICENSE')} -->\n<script>\n'use strict';\nconst embedded=${JSON.stringify(photos)};\n${script}\n</script></body>`,
);
fs.writeFileSync(path.join(__dirname, 'yunqiao.html'), html);
