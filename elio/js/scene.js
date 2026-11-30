/* =========================================================
   ELIO — décor procédural du hero (Canvas 2D)
   Une ville nocturne au bord de l'eau, au pied des montagnes.
   Le scroll fait évoluer la scène :
     0.00  nuit profonde, quelques lumières
     0.20  les fenêtres s'allument par milliers (l'audience)
     0.40  la poussière d'or se rassemble en anneau (l'offre)
     0.60  l'anneau se dissout, l'aube monte derrière les crêtes
     0.80  le soleil se lève, rayons et reflets dorés
   API : const s = ElioScene(canvas, { particles }); s.resize(w, h, dpr); s.render(p, t);
   ========================================================= */
(function () {
  "use strict";

  // ---------- utilitaires ----------
  function rng(seed) {
    return function () {
      seed |= 0; seed = (seed + 0x6d2b79f5) | 0;
      var t = Math.imul(seed ^ (seed >>> 15), 1 | seed);
      t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t;
      return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
    };
  }
  function clamp(v, a, b) { return v < a ? a : v > b ? b : v; }
  function lerp(a, b, t) { return a + (b - a) * t; }
  function smooth(a, b, v) { var t = clamp((v - a) / (b - a), 0, 1); return t * t * (3 - 2 * t); }
  function easeInOut(t) { return t < 0.5 ? 4 * t * t * t : 1 - Math.pow(-2 * t + 2, 3) / 2; }
  function hex(h) { return [parseInt(h.slice(1, 3), 16), parseInt(h.slice(3, 5), 16), parseInt(h.slice(5, 7), 16)]; }
  function mix(c1, c2, t) { return [lerp(c1[0], c2[0], t), lerp(c1[1], c2[1], t), lerp(c1[2], c2[2], t)]; }
  function rgb(c, a) {
    return "rgba(" + (c[0] | 0) + "," + (c[1] | 0) + "," + (c[2] | 0) + "," + (a == null ? 1 : a) + ")";
  }
  // interpolation d'une palette par clés de progression
  function keyed(keys, p) {
    for (var i = 0; i < keys.length - 1; i++) {
      var a = keys[i], b = keys[i + 1];
      if (p <= b.at) return mix(a.c, b.c, smooth(a.at, b.at, p));
    }
    return keys[keys.length - 1].c;
  }

  // Palettes du ciel (haut / milieu / horizon) au fil du scroll
  var SKY_TOP = [
    { at: 0, c: hex("#040409") }, { at: 0.4, c: hex("#05050b") },
    { at: 0.72, c: hex("#0b0910") }, { at: 1, c: hex("#17110f") }
  ];
  var SKY_MID = [
    { at: 0, c: hex("#090a12") }, { at: 0.4, c: hex("#0b0a12") },
    { at: 0.72, c: hex("#2a1a10") }, { at: 1, c: hex("#5a3816") }
  ];
  var SKY_HOR = [
    { at: 0, c: hex("#1d150f") }, { at: 0.4, c: hex("#231710") },
    { at: 0.72, c: hex("#7a4a18") }, { at: 1, c: hex("#e0a24a") }
  ];
  var GOLD = hex("#f0c27a");

  function ElioScene(canvas, opts) {
    opts = opts || {};
    var ctx = canvas.getContext("2d", { alpha: false });
    var W = 1, H = 1, DPR = 1, MIN = 1;
    var R = rng(1842);

    // ---------- données générées une fois ----------
    var STAR_N = 240;
    var stars = [];
    for (var i = 0; i < STAR_N; i++) {
      stars.push({ x: R(), y: Math.pow(R(), 1.35) * 0.62, r: R() * R() * 1.4 + 0.3, ph: R() * 6.28, sp: 0.6 + R() * 2.2 });
    }

    function ridge(seed, n, amp, base, rough) {
      var r = rng(seed), pts = new Float32Array(n + 1);
      var o1 = r() * 10, o2 = r() * 10, o3 = r() * 10;
      for (var k = 0; k <= n; k++) {
        var x = k / n;
        var v = Math.sin(x * 5.1 + o1) * 0.5 + Math.sin(x * 11.3 + o2) * 0.28 + Math.sin(x * 23.7 + o3) * 0.12 * rough + (r() - 0.5) * 0.06 * rough;
        // une vallée au centre pour laisser passer le soleil
        var valley = 1 - 0.55 * Math.exp(-Math.pow((x - 0.5) / 0.13, 2));
        pts[k] = base + amp * (0.55 + 0.45 * v) * valley;
      }
      return pts;
    }
    var farRidge = ridge(7, 180, 0.2, 0.04, 1);
    var midRidge = ridge(19, 140, 0.11, 0.015, 1.4);

    // Tours de la ville (normalisées)
    var towers = [];
    (function () {
      var r = rng(2026), x = 0.06;
      while (x < 0.94) {
        var w = 0.012 + r() * 0.03;
        var centerBoost = Math.exp(-Math.pow((x - 0.5) / 0.22, 2));
        var h = 0.025 + r() * 0.07 + centerBoost * r() * 0.12;
        towers.push({ x: x, w: w, h: h, spire: r() < 0.18, seed: (r() * 1e9) | 0 });
        x += w + (r() < 0.3 ? r() * 0.012 : 0.002);
      }
    })();
    var win = { n: 0, x: null, y: null, th: null, ph: null };

    // Particules d'or
    var PN = opts.particles || 640;
    var parts = [];
    for (var j = 0; j < PN; j++) {
      parts.push({
        bx: R(), by: R(), sp: 0.15 + R() * 0.6, sz: R() < 0.12 ? 1.6 + R() * 2.4 : 0.6 + R() * 1.1,
        ph: R() * 6.28, a: R() * Math.PI * 2, rr: 0.86 + R() * 0.28, lag: R() * 0.35, th: R()
      });
    }

    // Sprites pré-rendus
    var glowSprite = document.createElement("canvas");
    (function () {
      var s = 64; glowSprite.width = glowSprite.height = s;
      var g = glowSprite.getContext("2d");
      var gr = g.createRadialGradient(s / 2, s / 2, 0, s / 2, s / 2, s / 2);
      gr.addColorStop(0, "rgba(255,232,180,1)");
      gr.addColorStop(0.25, "rgba(240,194,122,.55)");
      gr.addColorStop(1, "rgba(240,194,122,0)");
      g.fillStyle = gr; g.fillRect(0, 0, s, s);
    })();
    var vignette = document.createElement("canvas");

    // ---------- géométrie dépendant de la taille ----------
    function horizon() { return H * (W < 720 ? 0.64 : 0.66); }

    function resize(w, h, dpr) {
      W = Math.max(1, w); H = Math.max(1, h); DPR = dpr; MIN = Math.min(W, H);
      canvas.width = Math.round(W * DPR); canvas.height = Math.round(H * DPR);

      // fenêtres : grille dans chaque tour
      var hY = horizon(), cityW = W, list = [];
      var cw = W < 720 ? 5 : 7, ch = W < 720 ? 7 : 9;
      for (var t = 0; t < towers.length; t++) {
        var T = towers[t], r = rng(T.seed);
        var tx = T.x * cityW, tw = T.w * cityW, th = T.h * H;
        for (var yy = hY - th + 6; yy < hY - 4; yy += ch) {
          for (var xx = tx + 3; xx < tx + tw - 3; xx += cw) {
            if (r() < 0.82) list.push(xx, yy, Math.pow(r(), 0.9), r() * 6.28);
          }
        }
      }
      var n = Math.min(list.length / 4, 2600);
      win.n = n; win.x = new Float32Array(n); win.y = new Float32Array(n); win.th = new Float32Array(n); win.ph = new Float32Array(n);
      for (var q = 0; q < n; q++) { win.x[q] = list[q * 4]; win.y[q] = list[q * 4 + 1]; win.th[q] = list[q * 4 + 2]; win.ph[q] = list[q * 4 + 3]; }

      city.key = "";
      // vignette
      vignette.width = Math.max(1, Math.round(W / 2)); vignette.height = Math.max(1, Math.round(H / 2));
      var v = vignette.getContext("2d"), vw = vignette.width, vh = vignette.height;
      var vg = v.createRadialGradient(vw / 2, vh * 0.55, Math.min(vw, vh) * 0.25, vw / 2, vh * 0.55, Math.max(vw, vh) * 0.8);
      vg.addColorStop(0, "rgba(0,0,0,0)"); vg.addColorStop(0.6, "rgba(0,0,0,.25)"); vg.addColorStop(1, "rgba(0,0,0,.82)");
      v.clearRect(0, 0, vw, vh); v.fillStyle = vg; v.fillRect(0, 0, vw, vh);
    }

    // ---------- caméra ----------
    var cam = { s: 1, dy: 0, px: 0, py: 0 };
    function applyCam(f) {
      var s = 1 + (cam.s - 1) * f;
      ctx.setTransform(DPR * s, 0, 0, DPR * s, DPR * (cam.px - cam.px * s), DPR * (cam.py - cam.py * s + cam.dy * f));
    }

    function drawRidge(pts, hY, scaleH, fill, rim, rimA, shift) {
      var n = pts.length - 1, span = W * 1.3, x0 = -W * 0.15 + shift;
      ctx.beginPath();
      ctx.moveTo(x0, hY + 2);
      for (var k = 0; k <= n; k++) ctx.lineTo(x0 + (k / n) * span, hY - pts[k] * scaleH);
      ctx.lineTo(x0 + span, hY + 2);
      ctx.closePath();
      ctx.fillStyle = fill; ctx.fill();
      if (rimA > 0.01) {
        ctx.beginPath();
        for (var m = 0; m <= n; m++) {
          var xx = x0 + (m / n) * span, yy = hY - pts[m] * scaleH;
          if (m === 0) ctx.moveTo(xx, yy); else ctx.lineTo(xx, yy);
        }
        ctx.strokeStyle = rgb(rim, rimA); ctx.lineWidth = 1.2; ctx.stroke();
      }
    }

    // ---------- cache de la ville ----------
    var city = { c: document.createElement("canvas"), key: "", top: 0, h: 1 };
    function drawCity(hY, lvl, dawn, mobile) {
      var maxH = 0;
      for (var i = 0; i < towers.length; i++) maxH = Math.max(maxH, towers[i].h);
      city.top = Math.floor(hY - maxH * H - H * 0.04);
      city.h = Math.ceil(hY + 3 - city.top);
      var cw = Math.round(W * DPR), chh = Math.round(city.h * DPR);
      if (city.c.width !== cw || city.c.height !== chh) { city.c.width = cw; city.c.height = chh; }
      var g = city.c.getContext("2d");
      g.setTransform(DPR, 0, 0, DPR, 0, -city.top * DPR);
      g.clearRect(0, city.top, W, city.h);
      g.globalCompositeOperation = "source-over"; g.globalAlpha = 1;
      g.fillStyle = rgb(mix(hex("#050508"), hex("#0d0a09"), dawn));
      for (var tt = 0; tt < towers.length; tt++) {
        var T = towers[tt], tx = T.x * W, tw = T.w * W, th = T.h * H;
        g.fillRect(tx, hY - th, tw, th + 2);
        if (T.spire) g.fillRect(tx + tw / 2 - 1, hY - th - H * 0.03, 2, H * 0.03);
      }
      var ww = mobile ? 2 : 2.4, wh = mobile ? 3 : 3.6;
      var cols = ["#e9a548", "#f3b860", "#ffe9c2"];
      var dim = 0.55 + 0.45 * (1 - dawn * 0.6);
      for (var c = 0; c < 3; c++) {
        g.fillStyle = cols[c];
        for (var q = 0; q < win.n; q++) {
          if ((q % 7 === 0 ? 2 : q % 3 === 0 ? 1 : 0) !== c) continue;
          var thq = win.th[q];
          if (thq > lvl) continue;
          var on = Math.min(1, (lvl - thq) * 12);
          g.globalAlpha = on * dim * (0.6 + 0.4 * ((win.ph[q] * 10) % 1));
          g.fillRect(win.x[q], win.y[q], ww, wh);
        }
      }
      g.globalAlpha = 1;
    }

    // ---------- rendu ----------
    function render(p, t) {
      p = clamp(p, 0, 1);
      var hY = horizon();
      var e = easeInOut(p);
      var lights = smooth(0.12, 0.42, p);            // fenêtres allumées
      var ring = smooth(0.36, 0.47, p) * (1 - smooth(0.56, 0.68, p)); // anneau de l'offre
      var dawn = smooth(0.55, 1, p);                 // aube
      var rise = easeInOut(smooth(0.6, 1, p));       // lever du soleil
      var mobile = W < 720;

      cam.s = 1 + 0.1 * e;
      cam.dy = H * 0.05 * e;
      cam.px = W * 0.5; cam.py = hY;

      // ciel
      ctx.setTransform(DPR, 0, 0, DPR, 0, 0);
      ctx.globalCompositeOperation = "source-over";
      ctx.globalAlpha = 1;
      var top = keyed(SKY_TOP, p), mid = keyed(SKY_MID, p), hor = keyed(SKY_HOR, p);
      var sky = ctx.createLinearGradient(0, 0, 0, hY + cam.dy);
      sky.addColorStop(0, rgb(top)); sky.addColorStop(0.58, rgb(mid)); sky.addColorStop(1, rgb(hor));
      ctx.fillStyle = sky; ctx.fillRect(0, 0, W, H);

      // étoiles
      var starA = 1 - smooth(0.62, 0.95, p);
      if (starA > 0.01) {
        ctx.fillStyle = "#fff6e6";
        for (var i = 0; i < STAR_N; i++) {
          var S = stars[i];
          var a = starA * (0.35 + 0.65 * (0.5 + 0.5 * Math.sin(t * S.sp + S.ph))) * (1 - S.y * 0.9);
          if (a < 0.03) continue;
          ctx.globalAlpha = a;
          var sy = S.y * hY + cam.dy * 0.15;
          ctx.fillRect(S.x * W, sy, S.r, S.r);
        }
        ctx.globalAlpha = 1;
      }

      // soleil + halo (derrière les montagnes)
      var sunX = W * 0.5;
      var sunY = hY + MIN * 0.1 - rise * (MIN * 0.1 + H * 0.12);
      ctx.globalCompositeOperation = "lighter";
      applyCam(0.35);
      // lueur d'horizon (présente dès le début, s'intensifie)
      var hg = 0.38 + 0.4 * smooth(0.2, 0.75, p) + 0.25 * dawn;
      ctx.save();
      ctx.translate(sunX, hY); ctx.scale(1, 0.32);
      var hgr = ctx.createRadialGradient(0, 0, 0, 0, 0, W * 0.75);
      hgr.addColorStop(0, rgb(GOLD, 0.42 * hg)); hgr.addColorStop(0.35, rgb([200, 120, 50], 0.16 * hg)); hgr.addColorStop(1, "rgba(0,0,0,0)");
      ctx.fillStyle = hgr; ctx.fillRect(-W * 0.75, -W * 0.75, W * 1.5, W * 1.5);
      ctx.restore();

      if (dawn > 0.01) {
        var sr = MIN * (0.06 + 0.02 * rise);
        var halo = ctx.createRadialGradient(sunX, sunY, 0, sunX, sunY, MIN * (0.55 + 0.5 * rise));
        halo.addColorStop(0, rgb([255, 236, 196], 0.7 * dawn));
        halo.addColorStop(0.08, rgb([255, 205, 130], 0.4 * dawn));
        halo.addColorStop(0.3, rgb([220, 140, 60], 0.18 * dawn));
        halo.addColorStop(1, "rgba(0,0,0,0)");
        var hr = MIN * (0.55 + 0.5 * rise);
        ctx.fillStyle = halo; ctx.fillRect(Math.max(-W * 0.1, sunX - hr), Math.max(-H * 0.1, sunY - hr), Math.min(W * 1.2, hr * 2), Math.min(hY + H * 0.1, hr * 2));
        ctx.beginPath(); ctx.arc(sunX, sunY, sr, 0, 6.2832);
        ctx.fillStyle = rgb([255, 228, 180], 0.55 * dawn); ctx.fill();

        // rayons
        var rays = smooth(0.66, 0.96, p);
        if (rays > 0.01) {
          var L = Math.max(W, H) * 1.3;
          var rg = ctx.createRadialGradient(sunX, sunY, sr, sunX, sunY, L);
          rg.addColorStop(0, rgb(GOLD, 0.12 * rays)); rg.addColorStop(0.5, rgb(GOLD, 0.035 * rays)); rg.addColorStop(1, "rgba(0,0,0,0)");
          ctx.fillStyle = rg;
          ctx.beginPath();
          var RN = 18;
          for (var k = 0; k < RN; k++) {
            var ang = -Math.PI + (k / (RN - 1)) * Math.PI + Math.sin(t * 0.07 + k * 1.7) * 0.05;
            var wdt = 0.012 + 0.02 * (0.5 + 0.5 * Math.sin(k * 2.3 + t * 0.21));
            ctx.moveTo(sunX, sunY);
            ctx.lineTo(sunX + Math.cos(ang - wdt) * L, sunY + Math.sin(ang - wdt) * L);
            ctx.lineTo(sunX + Math.cos(ang + wdt) * L, sunY + Math.sin(ang + wdt) * L);
            ctx.closePath();
          }
          ctx.fill();
        }
      }
      ctx.globalCompositeOperation = "source-over";

      // montagnes lointaines
      applyCam(0.4);
      var farC = mix(hex("#0c0c13"), hex("#2a1c13"), dawn * 0.7);
      drawRidge(farRidge, hY, H, rgb(farC), GOLD, 0.08 + 0.55 * dawn, 0);
      applyCam(0.6);
      var midC = mix(hex("#08080d"), hex("#160f0b"), dawn * 0.7);
      drawRidge(midRidge, hY, H, rgb(midC), GOLD, 0.05 + 0.3 * dawn, -W * 0.04);

      // ville (mise en cache : redessinée seulement quand l'éclairage change)
      applyCam(0.8);
      var wn = win.n, base = 0.2;
      var lvl = base + (1 - base) * lights;
      var key = Math.round(lvl * 120) + "_" + Math.round(dawn * 24);
      if (key !== city.key) { drawCity(hY, lvl, dawn, mobile); city.key = key; }
      ctx.drawImage(city.c, 0, city.top, W, city.h);
      // scintillement sur un échantillon de fenêtres
      ctx.globalCompositeOperation = "lighter";
      ctx.fillStyle = "#ffe2a8";
      var ww = mobile ? 2 : 2.4, wh = mobile ? 3 : 3.6;
      for (var q = 0; q < wn; q += 11) {
        if (win.th[q] > lvl) continue;
        var fl = Math.sin(t * 1.3 + win.ph[q] * 7);
        if (fl < 0.2) continue;
        ctx.globalAlpha = (fl - 0.2) * 0.7;
        ctx.fillRect(win.x[q], win.y[q], ww, wh);
      }
      ctx.globalAlpha = 1;
      // halo diffus de la ville
      ctx.save();
      ctx.translate(W * 0.5, hY - H * 0.04); ctx.scale(1, 0.25);
      var cg = ctx.createRadialGradient(0, 0, 0, 0, 0, W * 0.5);
      cg.addColorStop(0, rgb([240, 170, 80], 0.2 * lights)); cg.addColorStop(1, "rgba(0,0,0,0)");
      ctx.fillStyle = cg; ctx.fillRect(-W * 0.5, -W * 0.5, W, W);
      ctx.restore();
      ctx.globalCompositeOperation = "source-over";

      // eau
      applyCam(1);
      var water = ctx.createLinearGradient(0, hY, 0, hY + H * 0.45);
      water.addColorStop(0, rgb(mix(hor, [8, 8, 12], 0.55)));
      water.addColorStop(0.3, rgb(mix(hor, [6, 6, 9], 0.85)));
      water.addColorStop(1, "#040406");
      ctx.fillStyle = water; ctx.fillRect(-W * 0.1, hY, W * 1.2, H * 0.5);
      // ligne d'horizon dorée
      ctx.fillStyle = rgb(GOLD, 0.18 + 0.4 * dawn + 0.15 * lights);
      ctx.fillRect(-W, hY, W * 3, 1);

      // reflets
      ctx.globalCompositeOperation = "lighter";
      var refl = Math.max(lights * 0.55, dawn);
      var RL = mobile ? 34 : 54;
      for (var r2 = 0; r2 < RL; r2++) {
        var f = r2 / RL;
        var ry = hY + 3 + Math.pow(f, 1.6) * H * 0.4;
        var shimmer = 0.55 + 0.45 * Math.sin(t * 1.6 + r2 * 1.9);
        var rw = (W * 0.05 + f * W * 0.18) * (0.4 + 0.6 * dawn + 0.3 * lights) * shimmer;
        var off = Math.sin(t * 0.8 + r2 * 0.7) * W * 0.01 * f;
        ctx.globalAlpha = refl * (1 - f) * 0.55;
        ctx.fillStyle = r2 % 2 ? "#f0c27a" : "#ffdca0";
        ctx.fillRect(sunX - rw / 2 + off, ry, rw, 1 + f * 2);
      }
      // reflets épars des fenêtres
      if (lights > 0.02) {
        for (var z = 0; z < wn; z += 9) {
          if (win.th[z] > lvl) continue;
          var dd = hY - win.y[z];
          ctx.globalAlpha = 0.18 * lights * (0.5 + 0.5 * Math.sin(t * 2 + win.ph[z] * 5));
          ctx.fillStyle = "#e9a548";
          ctx.fillRect(win.x[z] - 2, hY + dd * 0.9 + 4, 6, 1);
        }
      }
      ctx.globalAlpha = 1;

      // poussière d'or → anneau de l'offre
      ctx.setTransform(DPR, 0, 0, DPR, 0, 0);
      var dens = 0.22 + 0.78 * smooth(0.14, 0.42, p);
      var ringCX = mobile ? W * 0.5 : W * 0.38, ringCY = mobile ? H * 0.47 : H * 0.44;
      var ringR = MIN * (mobile ? 0.26 : 0.2);
      var spin = t * 0.12;
      var lift = dawn * 0.25;
      for (var pi = 0; pi < PN; pi++) {
        var P = parts[pi];
        if (P.th > dens) continue;
        var fy = (P.by - t * P.sp * 0.012 - lift * P.sp) % 1; if (fy < 0) fy += 1;
        var fx = P.bx + Math.sin(t * 0.25 + P.ph) * 0.012;
        var x = fx * W, y = fy * H;
        if (ring > 0.001) {
          var k2 = easeInOut(clamp((ring - P.lag * 0.6) / (1 - P.lag * 0.6), 0, 1));
          var an = P.a + spin * (0.6 + P.sp * 0.6);
          var rr = ringR * P.rr * (1 + 0.03 * Math.sin(t * 1.3 + P.ph));
          x = lerp(x, ringCX + Math.cos(an) * rr, k2);
          y = lerp(y, ringCY + Math.sin(an) * rr * 0.92, k2);
        }
        var tw2 = 0.5 + 0.5 * Math.sin(t * 1.7 + P.ph * 3);
        var alpha = (0.25 + 0.75 * tw2) * (0.35 + 0.65 * Math.max(ring, dens * 0.6));
        var size = P.sz * (1 + ring * 0.6);
        if (size > 1.5) {
          ctx.globalAlpha = alpha * 0.9;
          var gs = size * 7;
          ctx.drawImage(glowSprite, x - gs / 2, y - gs / 2, gs, gs);
        } else {
          ctx.globalAlpha = alpha;
          ctx.fillStyle = "#f5d08e";
          ctx.fillRect(x, y, size, size);
        }
      }
      // cœur lumineux de l'anneau
      if (ring > 0.01) {
        ctx.globalAlpha = ring * 0.55;
        var rcg = ctx.createRadialGradient(ringCX, ringCY, ringR * 0.6, ringCX, ringCY, ringR * 1.35);
        rcg.addColorStop(0, "rgba(0,0,0,0)"); rcg.addColorStop(0.55, "rgba(240,194,122,.22)"); rcg.addColorStop(1, "rgba(0,0,0,0)");
        ctx.fillStyle = rcg; ctx.fillRect(ringCX - ringR * 1.5, ringCY - ringR * 1.5, ringR * 3, ringR * 3);
        ctx.globalAlpha = ring * 0.6;
        ctx.strokeStyle = "rgba(240,194,122,.45)"; ctx.lineWidth = 1;
        ctx.beginPath(); ctx.ellipse(ringCX, ringCY, ringR, ringR * 0.92, 0, 0, 6.2832); ctx.stroke();
      }
      ctx.globalAlpha = 1;
      ctx.globalCompositeOperation = "source-over";

      // vignette
      ctx.drawImage(vignette, 0, 0, W, H);
    }

    return { resize: resize, render: render, animated: true };
  }

  window.ElioScene = ElioScene;
})();
