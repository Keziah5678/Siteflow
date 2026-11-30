/* =========================================================
   ELIO — lecteur de séquence d'images piloté par le scroll
   Remplace le décor procédural par ta propre vidéo,
   découpée en images avec ffmpeg (voir scripts/extract-frames.sh).

   Activation dans index.html, sur <section id="hero"> :
     data-hero-source="frames"
     data-frames-path="frames/frame_{i}.webp"   ({i} = numéro, à partir de 1)
     data-frames-count="180"                    (nombre d'images extraites)
     data-frames-pad="4"                        (0001, 0002…)

   Chargement « du grossier au fin » : une image sur 16, puis sur 8, 4, 2, 1.
   La scène est donc utilisable tout de suite et s'affine pendant le chargement.
   ========================================================= */
(function () {
  "use strict";

  function ElioFrames(canvas, opts) {
    var ctx = canvas.getContext("2d", { alpha: false });
    var count = Math.max(1, opts.count | 0);
    var pad = opts.pad | 0;
    var path = opts.path;
    var imgs = new Array(count);
    var loaded = new Uint8Array(count);
    var W = 1, H = 1, DPR = 1;
    var lastDrawn = -1, dirty = true;
    var onFirst = opts.onFirstFrame || function () {};

    function url(i) {
      var n = String(i + 1);
      while (n.length < pad) n = "0" + n;
      return path.replace("{i}", n);
    }

    // ordre de chargement : 0, puis pas de 16, 8, 4, 2, 1
    var order = [], seen = new Uint8Array(count);
    [16, 8, 4, 2, 1].forEach(function (step) {
      for (var i = 0; i < count; i += step) if (!seen[i]) { seen[i] = 1; order.push(i); }
    });
    if (!seen[count - 1]) order.push(count - 1);

    var cursor = 0, inflight = 0, MAX = 6;
    function pump() {
      while (inflight < MAX && cursor < order.length) load(order[cursor++]);
    }
    function load(i) {
      inflight++;
      var im = new Image();
      im.decoding = "async";
      im.onload = function () {
        var done = function () {
          imgs[i] = im; loaded[i] = 1; inflight--; dirty = true;
          if (i === 0) onFirst();
          pump();
        };
        if (im.decode) im.decode().then(done, done); else done();
      };
      im.onerror = function () { inflight--; pump(); };
      im.src = url(i);
    }
    pump();

    function nearest(i) {
      if (loaded[i]) return i;
      for (var d = 1; d < count; d++) {
        if (i - d >= 0 && loaded[i - d]) return i - d;
        if (i + d < count && loaded[i + d]) return i + d;
      }
      return -1;
    }

    function resize(w, h, dpr) {
      W = w; H = h; DPR = dpr;
      canvas.width = Math.round(W * DPR); canvas.height = Math.round(H * DPR);
      dirty = true;
    }

    function render(p) {
      var target = Math.round(Math.min(1, Math.max(0, p)) * (count - 1));
      var i = nearest(target);
      if (i < 0) { ctx.setTransform(1, 0, 0, 1, 0, 0); ctx.fillStyle = "#07070a"; ctx.fillRect(0, 0, canvas.width, canvas.height); return; }
      if (i === lastDrawn && !dirty) return;
      var im = imgs[i];
      // object-fit: cover
      var cw = canvas.width, ch = canvas.height;
      var s = Math.max(cw / im.naturalWidth, ch / im.naturalHeight);
      var dw = im.naturalWidth * s, dh = im.naturalHeight * s;
      ctx.setTransform(1, 0, 0, 1, 0, 0);
      ctx.drawImage(im, (cw - dw) / 2, (ch - dh) / 2, dw, dh);
      lastDrawn = i; dirty = false;
    }

    return { resize: resize, render: render, animated: false };
  }

  window.ElioFrames = ElioFrames;
})();
