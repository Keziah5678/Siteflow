// Fabrique les images de la vidéo : OUT=dossier node render.js  (30 images/s, JPEG 1080×1920)
const { chromium } = require('playwright');
(async () => {
  const out = process.env.OUT || 'frames';
  const b = await chromium.launch();
  const p = await b.newPage({ viewport: { width: 1080, height: 1920 } });
  p.on('pageerror', (e) => console.log('ERR', e.message));
  await p.goto('file://' + __dirname + '/clipper.html');
  await p.evaluate(() => document.fonts.ready);
  const D = await p.evaluate(() => DURATION), FPS = 30, N = Math.round(D * FPS);
  for (let i = 0; i < N; i++) {
    await p.evaluate((t) => render(t), i / FPS);
    await p.screenshot({ path: `${out}/${String(i).padStart(5, '0')}.jpg`, type: 'jpeg', quality: 93 });
  }
  console.log('images', N);
  await b.close();
})();
