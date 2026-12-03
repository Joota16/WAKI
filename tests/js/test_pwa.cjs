const { test } = require('node:test');
const assert = require('node:assert/strict');
const { readFileSync } = require('node:fs');
const vm = require('node:vm');
const source = readFileSync(`${__dirname}/../../app/static/js/site/pwa.js`, 'utf8')
  .replace('export function initPWA', 'function initPWA');

function setup({ secure = true, standalone = false, ios = false, stored = new Map(),
  blockedStorage = false, getInstalledRelatedApps } = {}) {
  const events = new Map();
  const nodes = new Map();
  const on = (name, handler) => events.set(name, handler);
  for (const id of ['pwa-install-button', 'pwa-install-dialog', 'pwa-open-safari',
    'pwa-ios-steps', 'pwa-browser-steps', 'pwa-https-required']) {
    nodes.set(id, { hidden: true, open: false, addEventListener: on,
      showModal() { this.open = true; }, close() { this.open = false; } });
  }
  const display = { matches: standalone, addEventListener: on };
  const storage = {
    getItem(key) { if (blockedStorage) throw Error('blocked'); return stored.get(key) ?? null; },
    setItem(key, value) { if (blockedStorage) throw Error('blocked'); stored.set(key, value); },
    removeItem(key) { if (blockedStorage) throw Error('blocked'); stored.delete(key); },
  };
  vm.runInNewContext(source + '\ninitPWA();', {
    window: { isSecureContext: secure, matchMedia: () => display, addEventListener: on },
    navigator: { userAgent: ios ? 'iPhone Safari' : 'Chrome', platform: '',
      maxTouchPoints: 0, getInstalledRelatedApps },
    localStorage: storage, location: { origin: 'https://waki.example' }, URL,
    document: { getElementById: id => nodes.get(id), querySelector: () => ({
      href: 'https://waki.example/static/manifest-bf4be11c95.webmanifest',
    }) },
  });
  return { nodes, stored, display, emit: (name, event = {}) => events.get(name)?.(event),
    button: nodes.get('pwa-install-button'), dialog: nodes.get('pwa-install-dialog') };
}

for (const secure of [true, false]) {
  test(`Visible sin evento de instalación (secure=${secure}); clic ofrece instrucciones`, async () => {
    const page = setup({ secure });
    assert.equal(page.button.hidden, false);
    await page.emit('click');
    assert.equal(page.dialog.open, true);
    assert.equal(page.nodes.get('pwa-browser-steps').hidden, false);
    assert.equal(page.nodes.get('pwa-ios-steps').hidden, true);
    assert.equal(page.nodes.get('pwa-https-required').hidden, secure);
  });
}

test('Cancelar el aviso no oculta el botón; el siguiente clic abre instrucciones', async () => {
  const page = setup();
  let prompts = 0;
  page.emit('beforeinstallprompt', { preventDefault() {}, async prompt() { prompts++; },
    userChoice: Promise.resolve({ outcome: 'dismissed' }) });
  await page.emit('click');
  assert.equal(prompts, 1);
  assert.equal(page.button.hidden, false);
  assert.equal(page.button.disabled, false);
  await page.emit('click');
  assert.equal(page.dialog.open, true);
  assert.equal(prompts, 1);
});

test('Solo la instalación confirmada oculta el botón y se recuerda al recargar', async () => {
  const page = setup();
  page.emit('beforeinstallprompt', { preventDefault() {}, async prompt() {},
    userChoice: Promise.resolve({ outcome: 'accepted' }) });
  await page.emit('click');
  assert.equal(page.button.hidden, false);
  page.emit('appinstalled');
  assert.equal(page.button.hidden, true);
  assert.equal(setup({ stored: page.stored }).button.hidden, true);
});

test('Abrir como aplicación oculta el acceso y guarda la instalación', () => {
  const page = setup({ standalone: true });
  assert.equal(page.button.hidden, true);
  assert.equal(setup({ stored: page.stored }).button.hidden, true);
});

test('Si vuelve a ser instalable, descarta la instalación recordada', () => {
  const page = setup({ stored: new Map([['waki:pwa-installed', '1']]) });
  assert.equal(page.button.hidden, true);
  page.emit('beforeinstallprompt', { preventDefault() {}, prompt() {} });
  assert.equal(page.button.hidden, false);
  assert.equal(page.stored.has('waki:pwa-installed'), false);
});

test('El modo privado no impide instalar ni ocultar el botón en la sesión', async () => {
  const page = setup({ blockedStorage: true });
  await page.emit('click');
  assert.equal(page.dialog.open, true);
  page.emit('appinstalled');
  assert.equal(page.button.hidden, true);
  assert.equal(page.dialog.open, false);
});

test('iPhone conserva las instrucciones para Agregar a Inicio', async () => {
  const page = setup({ ios: true });
  assert.equal(page.button.hidden, false);
  await page.emit('click');
  assert.equal(page.nodes.get('pwa-ios-steps').hidden, false);
  assert.equal(page.nodes.get('pwa-browser-steps').hidden, true);
  assert.equal(page.nodes.get('pwa-open-safari').hidden, true);
});

test('Detecta WAKI previamente instalado cuando el navegador informa su manifiesto', async () => {
  const page = setup({ getInstalledRelatedApps: async () => [{ platform: 'webapp',
    url: 'https://waki.example/static/manifest-bf4be11c95.webmanifest' }] });
  await new Promise(setImmediate);
  assert.equal(page.button.hidden, true);
  assert.equal(page.stored.get('waki:pwa-installed'), '1');
});

test('Una consulta pendiente no sobrescribe una nueva señal de que se puede instalar', async () => {
  let finish;
  const page = setup({ getInstalledRelatedApps: () => new Promise(resolve => { finish = resolve; }) });
  page.emit('beforeinstallprompt', { preventDefault() {}, prompt() {} });
  finish([{ platform: 'webapp', id: 'https://waki.example/' }]);
  await new Promise(setImmediate);
  assert.equal(page.button.hidden, false);
});

test('Las pestañas abiertas reciben la instalación y el cambio de modo cierra instrucciones', async () => {
  const stored = new Map();
  const page = setup({ stored });
  await page.emit('click');
  stored.set('waki:pwa-installed', '1');
  page.emit('storage', { key: 'waki:pwa-installed' });
  assert.equal(page.button.hidden, true);
  assert.equal(page.dialog.open, false);
});

test('Un fallo del aviso nativo deja instrucciones utilizables y el botón visible', async () => {
  const page = setup();
  page.emit('beforeinstallprompt', { preventDefault() {}, async prompt() { throw Error('unavailable'); } });
  await page.emit('click');
  assert.equal(page.dialog.open, true);
  assert.equal(page.button.hidden, false);
  assert.equal(page.button.disabled, false);
});
