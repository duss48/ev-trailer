import { createRequire } from 'node:module';
import { spawn } from 'node:child_process';
import { once } from 'node:events';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const require = createRequire(import.meta.url);
const puppeteer = require('puppeteer-core');
const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const chrome = process.env.CHROME || '/usr/local/bin/google-chrome';
const port = 8765;
const failures = [];

function measureMapInPage() {
  const map = document.getElementById('map').getBoundingClientRect();
  const bar = document.getElementById('trip-filter').getBoundingClientRect();
  const viewH = window.innerHeight;
  return {
    viewH,
    mapH: Math.round(map.height),
    mapTop: Math.round(map.top),
    mapBottom: Math.round(map.bottom),
    barTop: Math.round(bar.top),
    ratio: Math.round((map.height / viewH) * 1000) / 1000
  };
}

function check(name, ok, detail) {
  if (ok) console.log('PASS', name);
  else {
    console.log('FAIL', name, detail || '');
    failures.push(name + (detail ? ': ' + detail : ''));
  }
}

const server = spawn('python3', ['-m', 'http.server', String(port), '--bind', '127.0.0.1'], { cwd: root, stdio: 'ignore' });
await new Promise((r) => setTimeout(r, 400));

const browser = await puppeteer.launch({
  executablePath: chrome,
  headless: 'new',
  args: ['--no-sandbox', '--disable-dev-shm-usage']
});

async function openPage(width, height) {
  const page = await browser.newPage();
  await page.setViewport({ width, height, deviceScaleFactor: 2, isMobile: width < 500, hasTouch: width < 500 });
  const context = browser.defaultBrowserContext();
  await context.overridePermissions(`http://127.0.0.1:${port}`, ['geolocation']);
  await page.setGeolocation({ latitude: 45.5017, longitude: -73.5673 });
  const errors = [];
  page.on('pageerror', (err) => errors.push(String(err)));
  await page.goto(`http://127.0.0.1:${port}/index.html`, { waitUntil: 'domcontentloaded', timeout: 60000 });
  await page.waitForFunction(() => window.__chargerMapTest && window.__chargerMapTest.ready, { timeout: 60000 });
  await page.evaluate(() => window.__chargerMapTest.ready);
  await page.waitForFunction(() => window.__chargerMapTest.map, { timeout: 60000 });
  return { page, errors };
}

try {
  const icon = fs.readFileSync(path.join(root, 'apple-touch-icon.png'));
  const width = icon.readUInt32BE(16);
  const height = icon.readUInt32BE(20);
  check('icon is 180x180', width === 180 && height === 180, `${width}x${height}`);
  check('icon is much smaller than 374 KB', icon.length < 80 * 1024, `${icon.length} bytes`);

  const manifest = JSON.parse(fs.readFileSync(path.join(root, 'manifest.json'), 'utf8'));
  check('manifest display is browser', manifest.display === 'browser', manifest.display);
  check('manifest icon is 180', manifest.icons?.[0]?.sizes === '180x180');

  const sw = fs.readFileSync(path.join(root, 'sw.js'), 'utf8');
  for (const needle of ['index.html', 'stations-na.json', 'apple-touch-icon.png', 'manifest.json', 'stale-while-revalidate', 'cache-first']) {
    check('service worker lists ' + needle, sw.includes(needle));
  }
  const html = fs.readFileSync(path.join(root, 'index.html'), 'utf8');
  check('no apple-mobile-web-app-capable', !html.includes('apple-mobile-web-app-capable'));
  check('service worker cache is v4', /const CACHE = 'ev-trailer-v4'/.test(sw));
  check('activate deletes other caches', sw.includes('caches.delete') && sw.includes('key !== CACHE'));
  check('dark theme-color uses a media attribute', html.includes('name="theme-color" media="(prefers-color-scheme: dark)"') && html.includes('content="#0f1419"'));
  check('light theme-color unchanged', html.includes('name="theme-color" content="#1a2332"'));
  check('dark tiles are a filter on the tile pane only', html.includes('.leaflet-tile-pane{filter:invert(1) hue-rotate(180deg)') && !html.includes('.leaflet-marker-pane{filter') && !html.includes('.leaflet-control{filter') && !html.includes('#map{filter'));
  check('light tiles stay OpenStreetMap', html.includes("L.tileLayer('https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png'"));
  check('map height stays 75vh and 75dvh', html.includes('height:75vh;height:75dvh'));
  check('reduced motion is honoured', html.includes('prefers-reduced-motion'));
  check('viewport-fit cover', html.includes('viewport-fit=cover'));
  check('safe area insets', html.includes('safe-area-inset-top') && html.includes('safe-area-inset-bottom') && html.includes('safe-area-inset-left') && html.includes('safe-area-inset-right'));
  check('apple touch icon points at 180 png', html.includes('apple-touch-icon.png'));
  check('green cluster colour kept', html.includes('#1f9d55') && html.includes('marker-cluster-trailer'));

  const desktop = await openPage(1280, 800);
  check('desktop page has no script errors', desktop.errors.length === 0, desktop.errors.join(' | '));
  const data = await desktop.page.evaluate(() => {
    const t = window.__chargerMapTest;
    const stations = t.STATIONS;
    const trailer = stations.filter((s) => s.trailerFriendly);
    const plugs = stations.filter((s) => s.plugs && s.plugs.length);
    const numeric = stations.filter((s) => /^\d+$/.test(String(s.network || '')));
    const nacs = stations.filter((s) => (s.plugs || []).includes('NACS')).length;
    const ccs = stations.filter((s) => (s.plugs || []).includes('CCS')).length;
    const unknownPlugLine = stations.filter((s) => t.chargerLine(s).includes('Plug type: Unknown')).length;
    const sample = stations.find((s) => (s.plugs || []).includes('NACS') && (s.plugs || []).includes('CCS')) || stations.find((s) => s.plugs);
    return {
      total: stations.length,
      trailer: trailer.length,
      plugs: plugs.length,
      numeric: numeric.length,
      nacs, ccs,
      unknownPlugLine,
      sampleLine: sample ? t.chargerLine(sample) : '',
      networks: [...new Set(stations.slice(0, 50).map((s) => s.network))].slice(0, 8)
    };
  });
  check('station count', data.total === 17014, String(data.total));
  check('trailer count at least 194', data.trailer >= 194, String(data.trailer));
  check('trailer count is 260', data.trailer === 260, String(data.trailer));
  check('plugs populated', data.plugs >= 17000, String(data.plugs));
  check('NACS coverage', data.nacs >= 5000, String(data.nacs));
  check('CCS coverage', data.ccs >= 12000, String(data.ccs));
  check('no numeric networks', data.numeric === 0, String(data.numeric));
  check('no Plug type Unknown', data.unknownPlugLine === 0, data.sampleLine);

  const logic = await desktop.page.evaluate(() => {
    const t = window.__chargerMapTest;
    const prev = [{ id: 'ocm-1', lat: 45, lon: -73, name: 'Trailer Supercharger', network: 'Tesla Supercharger', trailerFriendly: true, trailerFriendlySource: 'supercharge.info', plugs: ['NACS'] }];
    const same = [{ id: 'ocm-1', lat: 45, lon: -73, name: 'Trailer Supercharger', network: '23' }];
    const byId = t.applyTrailerPreservation(same, prev);
    const near = [{ id: 'ocm-999', lat: 45.0004, lon: -73, name: 'Trailer Supercharger', network: 'Tesla' }];
    const byNear = t.applyTrailerPreservation(near, prev);
    const far = [{ id: 'ocm-far', lat: 48, lon: -70, name: 'Far charger', network: 'flo' }];
    const byFar = t.applyTrailerPreservation(far, prev);
    const poi = t.stationFromOcmPoi({
      ID: 5, OperatorID: 23, StatusTypeID: 50, UsageTypeID: 1, _country: 'CA',
      AddressInfo: { Title: 'Test', AddressLine1: '1 Main', Town: 'Montreal', StateOrProvince: 'QC', Latitude: 45.5, Longitude: -73.5 },
      Connections: [{ PowerKW: 150, CurrentTypeID: 30, LevelID: 3, ConnectionTypeID: 27, Quantity: 8 }, { PowerKW: 50, CurrentTypeID: 30, LevelID: 3, ConnectionTypeID: 2, Quantity: 1 }]
    }, { 23: 'Tesla (Tesla-only charging)' });
    const unknownOp = t.humanNetworkName('99999');
    t.settings.towing = true;
    t.settings.towRangeKm = 100;
    t.settings.batteryPct = 90;
    t.settings.usableKwh = 75;
    t.settings.reservePct = 10;
    t.settings.consTrailer = 35;
    t.settings.winterLossPct = 0;
    t.settings.elevationLossPct = 0;
    t.updateActiveRange();
    const mild = t.rangeModel();
    t.settings.winterLossPct = 20;
    t.updateActiveRange();
    const cold = t.rangeModel();
    t.settings.winterLossPct = 0;
    t.settings.elevationLossPct = 18;
    t.updateActiveRange();
    const hills = t.rangeModel();
    const label = document.getElementById('active-range').textContent;
    const settingsLabel = document.getElementById('active-range-settings').textContent;
    t.settings.winterLossPct = 0;
    t.settings.elevationLossPct = 0;
    const first = t.planningRange(true);
    const later = t.planningRange(false);
    const arrivalEmpty = t.arrivalPctAtKm(mild.toEmptyKm);
    t.settings.towing = false;
    t.updateActiveRange();
    const nine = t.googleLegs({ lat: 1, lon: 2, label: 'Start' }, { lat: 3, lon: 4, label: 'End' }, Array.from({ length: 9 }, (_, i) => ({ station: { lat: 10 + i, lon: 20, name: 'Stop ' + (i + 1) } })));
    const ten = t.googleLegs({ lat: 1, lon: 2, label: 'Start' }, { lat: 3, lon: 4, label: 'End' }, Array.from({ length: 10 }, (_, i) => ({ station: { lat: 10 + i, lon: 20, name: 'Stop ' + (i + 1) } })));
    const apple = t.appleMapsHref(45.5, -73.5);
    const older = { id: 't1', stationId: 'ocm-1', stall: '3', fit: 'no', note: 'Did not fit in stall 3', date: '2026-11-29', updatedAt: '2026-11-29T00:00:00Z', trailerLength: 20 };
    const newer = { id: 't1', stationId: 'ocm-1', stall: '3', fit: 'fit', note: 'I fit in stall 3', date: '2026-11-30', updatedAt: '2026-11-30T00:00:00Z', trailerLength: 20 };
    const extra = { id: 't2', stationId: 'ocm-2', stall: '1', fit: 'fit', note: 'I fit in stall 1', date: '2026-11-30', updatedAt: '2026-11-30T01:00:00Z' };
    const merged = t.mergeConfirmations([newer], [older, extra]);
    return {
      byId: same[0].trailerFriendly === true && byId.matchedById === 1,
      byNear: near[0].trailerFriendly === true,
      byFar: far[0].trailerFriendly !== true && far.some((s) => s.id === 'ocm-1' && s.trailerFriendly),
      poiNetwork: poi && poi.network,
      poiPlugs: poi && poi.plugs,
      poiPorts: poi && poi.ports,
      unknownOp,
      mildHop: Math.round(mild.hopKm),
      coldHop: Math.round(cold.hopKm),
      hillsHop: Math.round(hills.hopKm),
      label, settingsLabel,
      sameStop: Math.round(first.stopByKm) === Math.round(t.rangeModel.call ? mild.stopByKm : -1) || Math.round(first.hopKm) === Math.round(mild.hopKm),
      laterHop: Math.round(later.hopKm),
      arrivalEmpty,
      nine: nine.length,
      nineWaypoints: Math.max(...nine.map((l) => l.waypoints)),
      ten: ten.length,
      tenWaypoints: Math.max(...ten.map((l) => l.waypoints)),
      apple,
      mergedNote: (merged.find((r) => r.id === 't1') || {}).note,
      mergedCount: merged.length
    };
  });
  check('refresh keeps trailer tag by id', logic.byId);
  check('refresh keeps trailer tag by close coordinates', logic.byNear);
  check('far charger does not steal a trailer tag and the tag is kept', logic.byFar);
  check('operator id becomes a network name', logic.poiNetwork === 'Tesla (Tesla-only charging)', logic.poiNetwork);
  check('plugs from connections', JSON.stringify(logic.poiPlugs) === JSON.stringify(['NACS', 'CHAdeMO']), JSON.stringify(logic.poiPlugs));
  check('stall count from quantity', logic.poiPorts === 9, String(logic.poiPorts));
  check('unknown operator id is not numeric', logic.unknownOp === 'Unknown', logic.unknownOp);
  check('towing stop-by starts at 100 km', logic.mildHop === 100, String(logic.mildHop));
  check('freezing preset cuts the 100 km hop', logic.coldHop === 80, String(logic.coldHop));
  check('mountainous terrain cuts the hop', logic.hillsHop === 82, String(logic.hillsHop));
  check('live label matches the model', logic.label === 'Active stop-by range: 82 km' && logic.settingsLabel === logic.label, logic.label);
  check('plan trip uses the same range model', logic.sameStop && logic.laterHop === 100, JSON.stringify({ later: logic.laterHop, same: logic.sameStop }));
  check('arrival uses the shared model', Math.abs(logic.arrivalEmpty) < 0.2, String(logic.arrivalEmpty));
  check('nine stops stay in one Google leg', logic.nine === 1 && logic.nineWaypoints === 9, JSON.stringify(logic));
  check('ten stops split into legs under the cap', logic.ten === 2 && logic.tenWaypoints <= 9, JSON.stringify({ ten: logic.ten, w: logic.tenWaypoints }));
  check('apple maps link', logic.apple === 'https://maps.apple.com/?daddr=45.5,-73.5&dirflg=d', logic.apple);
  check('stall merge keeps newer and adds the other', logic.mergedNote === 'I fit in stall 3' && logic.mergedCount === 2, JSON.stringify(logic.mergedNote));

  const roundTrip = await desktop.page.evaluate(async () => {
    const t = window.__chargerMapTest;
    const first = [{ id: 'round-1', stationId: 'ocm-10', stall: '3', fit: 'fit', note: 'I fit in stall 3', date: '2026-11-30', updatedAt: '2026-11-30T12:00:00Z', trailerLength: 22 }];
    await t.importStallRecords(first);
    const older = [{ id: 'round-1', stationId: 'ocm-10', stall: '3', fit: 'no', note: 'Did not fit in stall 3', date: '2026-11-01', updatedAt: '2026-11-01T12:00:00Z' }];
    const extra = [{ id: 'round-2', stationId: 'ocm-11', stall: '4', fit: 'tight', note: 'Tight fit in stall 4', date: '2026-11-30', updatedAt: '2026-11-30T13:00:00Z', trailerLength: 18 }];
    await t.importStallRecords(older.concat(extra));
    const exported = await t.stallExportObject();
    const rows = exported.confirmations.filter((r) => r.id === 'round-1' || r.id === 'round-2');
    return {
      kind: exported.kind,
      kept: (rows.find((r) => r.id === 'round-1') || {}).note,
      added: (rows.find((r) => r.id === 'round-2') || {}).note,
      count: rows.length
    };
  });
  check('stall export import round trip', roundTrip.kind === 'ev-trailer-stall-reports' && roundTrip.kept === 'I fit in stall 3' && roundTrip.added === 'Tight fit in stall 4' && roundTrip.count === 2, JSON.stringify(roundTrip));

  const share = await desktop.page.evaluate(async () => {
    const t = window.__chargerMapTest;
    let opened = '';
    let copied = '';
    window.open = (url) => { opened = url; return null; };
    const original = navigator.share;
    Object.defineProperty(navigator, 'share', { configurable: true, value: undefined });
    if (navigator.clipboard) {
      navigator.clipboard.writeText = async (text) => { copied = text; };
    }
    await t.shareToTesla(45.1, -73.2, 'Test charger');
    if (original) Object.defineProperty(navigator, 'share', { configurable: true, value: original });
    return { opened, copied };
  });
  check('tesla fallback copies coordinates and opens maps', share.opened.includes('45.1,-73.2') && share.copied.includes('45.1, -73.2'), JSON.stringify(share));

  const swResult = await desktop.page.evaluate(async () => {
    const reg = await navigator.serviceWorker.ready;
    const names = await caches.keys();
    let keys = [];
    if (names.length) {
      const cache = await caches.open(names[0]);
      keys = (await cache.keys()).map((req) => req.url);
    }
    return { active: !!(reg && reg.active), names, keys };
  });
  check('service worker active', swResult.active, JSON.stringify(swResult.names));
  check('offline cache has the page', swResult.keys.some((u) => u.includes('index.html')));
  check('offline cache has stations', swResult.keys.some((u) => u.includes('stations-na.json')));
  check('offline cache has the icon', swResult.keys.some((u) => u.includes('apple-touch-icon.png')));

  await desktop.page.evaluate(() => window.__chargerMapTest.syncOffline(true));
  const offlineOn = await desktop.page.$eval('#offline-badge', (el) => el.classList.contains('show') && el.textContent);
  check('offline badge shows', /Offline/.test(offlineOn), offlineOn);
  await desktop.page.evaluate(() => window.__chargerMapTest.syncOffline(false));

  const features = await desktop.page.evaluate(() => ({
    street: !!document.getElementById('sv-panel'),
    form: !!document.getElementById('charger-form'),
    cluster: !!document.querySelector('style') && document.documentElement.innerHTML.includes('marker-cluster-trailer')
  }));
  check('street view panel still present', features.street);
  check('my charger form still present', features.form);
  const desktopMap = await desktop.page.evaluate(measureMapInPage);
  check('desktop map is three quarters of the screen', desktopMap.ratio >= 0.73 && desktopMap.ratio <= 0.77 && desktopMap.mapBottom <= desktopMap.barTop + 2, JSON.stringify(desktopMap));

  await desktop.page.close();

  const phone = await openPage(390, 844);
  check('phone page has no script errors', phone.errors.length === 0, phone.errors.join(' | '));
  const layout = await phone.page.evaluate(measureMapInPage);
  check('phone map is three quarters of the screen', layout.ratio >= 0.73 && layout.ratio <= 0.77 && layout.mapBottom <= layout.barTop + 2, JSON.stringify(layout));
  const controls = await phone.page.evaluate(() => {
    document.getElementById('trip-filter').scrollIntoView({ block: 'start' });
    const viewH = window.innerHeight;
    const viewW = window.innerWidth;
    const box = (id) => {
      const el = document.getElementById(id);
      const node = el.closest('.swatch') || el;
      const r = node.getBoundingClientRect();
      return { id, top: Math.round(r.top), bottom: Math.round(r.bottom), left: Math.round(r.left), right: Math.round(r.right), h: Math.round(r.height) };
    };
    const items = ['btn-route', 'active-range', 'f-blue', 'f-yellow', 'f-green', 'btn-settings'].map((id) => box(id));
    const clipped = items.filter((r) => r.h < 20 || r.top < -1 || r.bottom > viewH + 1 || r.left < -1 || r.right > viewW + 1);
    return { viewH, viewW, items, clipped, rangeText: document.getElementById('active-range').textContent };
  });
  check('phone controls are usable without clipping', controls.clipped.length === 0, JSON.stringify(controls));
  check('phone shows the active stop-by range', /Active stop-by range: \d+ km/.test(controls.rangeText), controls.rangeText);

  const winterLive = await phone.page.evaluate(() => {
    const t = window.__chargerMapTest;
    t.settings.towing = true;
    t.settings.towRangeKm = 100;
    t.settings.winterLossPct = 0;
    t.settings.elevationLossPct = 0;
    document.getElementById('set-towing').checked = true;
    document.getElementById('quick-towing').checked = true;
    t.updateActiveRange();
    const before = document.getElementById('active-range').textContent;
    const slider = document.getElementById('set-winter');
    slider.value = '45';
    slider.dispatchEvent(new Event('input', { bubbles: true }));
    const after = document.getElementById('active-range').textContent;
    return { before, after };
  });
  check('winter slider updates the live range', winterLive.before === 'Active stop-by range: 100 km' && winterLive.after === 'Active stop-by range: 55 km', JSON.stringify(winterLive));

  async function schemeSnapshot(value) {
    await phone.page.emulateMediaFeatures([{ name: 'prefers-color-scheme', value }]);
    await phone.page.waitForFunction((dark) => {
      let url = '';
      const map = window.__chargerMapTest.map;
      map.eachLayer((layer) => { if (layer._url) url = layer._url; });
      const pane = document.querySelector('.leaflet-tile-pane');
      const filter = pane ? getComputedStyle(pane).filter : '';
      const marker = document.querySelector('.leaflet-marker-pane');
      const markerFilter = marker ? getComputedStyle(marker).filter : 'none';
      return url.includes('tile.openstreetmap.org') && filter.includes('invert') === dark && markerFilter === 'none';
    }, { timeout: 8000 }, value === 'dark');
    return phone.page.evaluate(() => {
      const probe = document.createElement('div');
      probe.className = 'badge';
      document.body.appendChild(probe);
      const shadow = getComputedStyle(probe).boxShadow;
      probe.remove();
      let url = '';
      let attr = '';
      window.__chargerMapTest.map.eachLayer((layer) => {
        if (layer._url) url = layer._url;
        if (layer.options && layer.options.attribution) attr = layer.options.attribution;
      });
      const pane = document.querySelector('.leaflet-tile-pane');
      const mapBox = document.getElementById('map').getBoundingClientRect();
      return {
        url,
        attr,
        filter: pane ? getComputedStyle(pane).filter : '',
        border: getComputedStyle(document.documentElement).getPropertyValue('--border').trim(),
        shadow,
        ratio: Math.round((mapBox.height / window.innerHeight) * 1000) / 1000
      };
    });
  }
  const darkSnap = await schemeSnapshot('dark');
  check('dark scheme keeps OpenStreetMap tiles', darkSnap.url.includes('tile.openstreetmap.org') && !darkSnap.url.includes('cartocdn'), darkSnap.url);
  check('dark tile pane is inverted', darkSnap.filter.includes('invert'), darkSnap.filter);
  check('dark attribution stays OpenStreetMap', darkSnap.attr === '&copy; OpenStreetMap · Open Charge Map · OSRM', darkSnap.attr);
  check('dark control border meets the night palette', darkSnap.border.toLowerCase() === '#8aa0b8', darkSnap.border);
  check('dark pin outline adds a light ring', darkSnap.shadow.includes('244, 247, 251') || darkSnap.shadow.includes('#f4f7fb'), darkSnap.shadow);
  check('dark scheme keeps the map at three quarters', darkSnap.ratio >= 0.73 && darkSnap.ratio <= 0.77, JSON.stringify(darkSnap));
  const lightSnap = await schemeSnapshot('light');
  check('light scheme keeps OpenStreetMap tiles', lightSnap.url.includes('tile.openstreetmap.org') && !lightSnap.url.includes('cartocdn'), lightSnap.url);
  check('light tile pane is not filtered', lightSnap.filter === 'none', lightSnap.filter);
  check('light attribution stays the original line', lightSnap.attr === '&copy; OpenStreetMap · Open Charge Map · OSRM', lightSnap.attr);
  check('light border colour is unchanged', lightSnap.border.toLowerCase() === '#3a4a5f', lightSnap.border);
  check('light pin shadow has no night ring', !lightSnap.shadow.includes('244, 247, 251'), lightSnap.shadow);
  await phone.page.close();
} finally {
  await browser.close();
  server.kill();
  await once(server, 'exit').catch(() => {});
}

if (failures.length) {
  console.log('\n' + failures.length + ' failed');
  process.exit(1);
}
console.log('\nAll checks passed');
