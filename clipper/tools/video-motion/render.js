// Images de la vidéo : OUT=dossier node render.js  (30 images/s, JPEG 1080×1920)
// Aperçu de quelques instants : TIMES=1,5.2,9 OUT=dossier node render.js
const { chromium } = require('playwright');
(async () => {
  const out = process.env.OUT || 'frames';
  const b = await chromium.launch();
  const p = await b.newPage({ viewport: { width: 1080, height: 1920 } });
  p.on('pageerror', (e) => console.log('ERR', e.message));
  p.on('console', (m) => m.type() === 'error' && console.log('CONSOLE', m.text()));
  await p.goto('file://' + __dirname + '/video.html?t=0');
  await p.evaluate(() => document.fonts.ready);
  await p.waitForTimeout(300);
  const D = await p.evaluate(() => DURATION), FPS = 30;
  const times = process.env.TIMES ? process.env.TIMES.split(',').map(Number) : Array.from({ length: Math.round(D * FPS) }, (_, i) => i / FPS);
  for (let i = 0; i < times.length; i++) {
    await p.evaluate((t) => render(t), times[i]);
    await p.screenshot({ path: `${out}/${String(i).padStart(5, '0')}.jpg`, type: 'jpeg', quality: 92 });
  }
  console.log('images', times.length);
  await b.close();
})();
