import assert from 'node:assert/strict';
import {readdir, readFile} from 'node:fs/promises';
import test from 'node:test';

const source = path => readFile(new URL('../myai/web/' + path, import.meta.url), 'utf8');

test('package and board modules load from the same addresses as the offline copies', async () => {
  const worker = await source('sw.js');
  const pages = ['app.js', 'js/settings.js', 'js/myaiPackages.js', 'js/myaiExtensions.js',
    'js/myaiChatHome.js', 'js/myaiProjectPlace.js', 'js/myaiProjectBoard.js', 'js/myaiTabs.js',
    'js/myaiPhoneBar.js', 'js/sessions.js', 'js/documentLibrary.js', 'js/calendar.js', 'js/search-chat.js'];
  const imports = (await Promise.all(pages.map(source))).join('\n');
  for (const name of ['myaiPackages', 'myaiExtensions', 'myaiChatHome', 'myaiProjectPlace', 'myaiProjectBoard']) {
    const file = name + '.js';
    const addresses = text => [...new Set([...text.matchAll(/['"]([^'"]+\.js(?:\?v=[\w.-]+)?)['"]/g)]
      .map(match => match[1].split('/').at(-1)).filter(path => path.split('?')[0] === file))];
    const cached = addresses(worker);
    assert.equal(cached.length, 1, file);
    assert.deepEqual(addresses(imports), cached, file);
  }
});

// Unter zwei Adressen lädt der Browser ein Modul zweimal, jedes mit eigenem Stand: Der Dokumenteditor fing so den
// Klick auf „Wiederherstellen“ in der leeren zweiten Kopie ab.
test('every module has one address in the whole web app', async () => {
  const files = ['app.js', 'index.html', 'sw.js',
    ...(await readdir(new URL('../myai/web/js/', import.meta.url))).filter(name => name.endsWith('.js')).map(name => 'js/' + name)];
  const addresses = new Map();
  for (const file of files) {
    for (const [, path, version = ''] of (await source(file)).matchAll(/['"]((?:\.\/|\/static\/)[^'"?\s]+\.js)(\?v=[\w.-]+)?['"]/g)) {
      const module = new URL(path.replace(/^\/static\//, '/'), 'http://web/' + file).pathname;
      addresses.set(module, (addresses.get(module) || new Set()).add(version));
    }
  }
  assert(addresses.size > 50, 'the modules are found');
  assert.deepEqual([...addresses].filter(([, versions]) => versions.size > 1).map(([module, versions]) => [module, ...versions]), []);
});
