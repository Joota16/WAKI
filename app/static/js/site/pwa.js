/** El acceso a la instalación permanece visible hasta confirmar que WAKI está instalado. */
export function initPWA() {
  const button = document.getElementById('pwa-install-button');
  const instructions = document.getElementById('pwa-install-dialog');
  if (!button || !instructions) return;

  const standalone = window.matchMedia('(display-mode: standalone), (display-mode: minimal-ui), (display-mode: window-controls-overlay)');
  const ios = /iPad|iPhone|iPod/.test(navigator.userAgent)
    || (navigator.platform === 'MacIntel' && navigator.maxTouchPoints > 1);
  const safari = /Safari/.test(navigator.userAgent) && !/CriOS|FxiOS|EdgiOS|OPiOS/.test(navigator.userAgent);
  const installationKey = 'waki:pwa-installed';
  let deferred = null, prompting = false, installed = false, revision = 0;
  try { installed = localStorage.getItem(installationKey) === '1'; } catch { /* Almacenamiento opcional. */ }

  function isStandalone() { return standalone.matches || navigator.standalone === true; }
  function rememberInstallation(value) {
    installed = value;
    revision += 1;
    try {
      if (value) localStorage.setItem(installationKey, '1');
      else localStorage.removeItem(installationKey);
    } catch { /* Sigue funcionando si el navegador bloquea el almacenamiento. */ }
  }
  function update() {
    if (isStandalone() && !installed) rememberInstallation(true);
    button.hidden = installed || isStandalone();
    button.disabled = prompting;
    if ((installed || isStandalone()) && instructions.open) instructions.close();
  }

  function showInstructions() {
    document.getElementById('pwa-open-safari').hidden = !ios || safari;
    document.getElementById('pwa-ios-steps').hidden = !ios;
    document.getElementById('pwa-browser-steps').hidden = ios;
    document.getElementById('pwa-https-required').hidden = window.isSecureContext;
    if (!instructions.open) instructions.showModal();
  }

  async function checkInstallation() {
    if (!window.isSecureContext || typeof navigator.getInstalledRelatedApps !== 'function') return;
    const checkedRevision = revision;
    try {
      const apps = await navigator.getInstalledRelatedApps();
      const manifest = document.querySelector('link[rel="manifest"]')?.href;
      const found = apps.some(app => app.platform === 'webapp' && (
        (app.id && new URL(app.id, location.origin).href === new URL('/', location.origin).href)
        || (app.url && manifest && new URL(app.url, location.origin).href === manifest)
      ));
      // Una respuesta vacía también puede significar que la plataforma no admite esta consulta.
      if (found && checkedRevision === revision) {
        rememberInstallation(true);
        update();
      }
    } catch { /* Sin detección automática, conserva el acceso a las instrucciones. */ }
  }

  window.addEventListener('beforeinstallprompt', event => {
    if (isStandalone() || typeof event.prompt !== 'function') return;
    event.preventDefault();
    // Si vuelve a ser instalable, puede haberse desinstalado desde la última visita.
    rememberInstallation(false);
    deferred = event;
    update();
  });
  window.addEventListener('appinstalled', () => {
    rememberInstallation(true);
    deferred = null;
    update();
  });
  standalone.addEventListener('change', update);
  window.addEventListener('focus', checkInstallation);
  window.addEventListener('storage', event => {
    if (event.key === installationKey || event.key === null) {
      try { installed = localStorage.getItem(installationKey) === '1'; } catch { return; }
      revision += 1;
      update();
    }
  });

  button.addEventListener('click', async () => {
    if (prompting || installed || isStandalone()) return;
    if (!deferred) {
      showInstructions();
      return;
    }
    const event = deferred;
    deferred = null;
    prompting = true;
    update();
    try {
      await event.prompt();
      await event.userChoice;
    } catch {
      showInstructions();
    } finally {
      prompting = false;
      update();
    }
  });
  update();
  checkInstallation();
}
