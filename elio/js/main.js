/* =========================================================
   ELIO — orchestration
   · hero collant piloté par le scroll (rAF + lissage)
   · titres en fondu synchronisés sur la progression
   · apparitions au scroll, menu, FAQ, formulaire
   ========================================================= */
(function () {
  "use strict";

  var root = document.documentElement;
  root.classList.remove("no-js");

  var mqReduce = window.matchMedia("(prefers-reduced-motion: reduce)");
  var reduced = mqReduce.matches;
  if (mqReduce.addEventListener) mqReduce.addEventListener("change", function (e) { reduced = e.matches; });

  function clamp(v, a, b) { return v < a ? a : v > b ? b : v; }
  function smooth(a, b, v) { var t = clamp((v - a) / (b - a), 0, 1); return t * t * (3 - 2 * t); }

  /* ---------------- HERO ---------------- */
  var hero = document.getElementById("hero");
  var canvas = document.getElementById("heroCanvas");
  var scrollHint = hero && hero.querySelector(".hero__scroll");
  var renderer = null;
  var isSmall = window.innerWidth < 720;

  function initRenderer() {
    var src = hero.getAttribute("data-hero-source");
    var fCount = parseInt(hero.getAttribute("data-frames-count"), 10) || 0;
    if (src === "frames" && fCount > 0 && window.ElioFrames) {
      renderer = window.ElioFrames(canvas, {
        path: hero.getAttribute("data-frames-path"),
        count: fCount,
        pad: parseInt(hero.getAttribute("data-frames-pad"), 10) || 0
      });
    } else if (src === "3d") {
      // Scène 3D (module js/scene3d.js). Repli sur le décor 2D si WebGL
      // est indisponible ou si le module ne se charge pas.
      var use3D = function (create) {
        if (renderer) return;
        try {
          renderer = create({ container: hero.querySelector(".hero__sticky"), small: isSmall });
          canvas.style.display = "none";
        } catch (err) { renderer = null; use2D(); return; }
        sizeCanvas(true); needsDraw = true;
      };
      if (window.ElioScene3D) use3D(window.ElioScene3D);
      else {
        window.addEventListener("elio:3d", function (e) { use3D(e.detail); });
        setTimeout(function () { if (!renderer) use2D(); }, 8000);
      }
    } else {
      use2D();
    }
  }

  function use2D() {
    if (renderer || !window.ElioScene) return;
    canvas.style.display = "";
    renderer = window.ElioScene(canvas, { particles: isSmall ? 360 : 680 });
    sizeCanvas(true); needsDraw = true;
  }

  // Scènes (titres)
  var scenes = Array.prototype.map.call(document.querySelectorAll(".scene"), function (el, i) {
    return {
      el: el,
      start: parseFloat(el.getAttribute("data-start")),
      end: parseFloat(el.getAttribute("data-end")),
      kind: el.classList.contains("scene--left") ? "left" : el.classList.contains("scene--right") ? "right" : el.classList.contains("scene--bottom") ? "bottom" : "center",
      first: i === 0,
      o: -1, live: false, inter: false
    };
  });
  var FADE = 0.05;

  function updateScenes(p) {
    for (var i = 0; i < scenes.length; i++) {
      var s = scenes[i];
      var fin = s.start <= 0 ? 1 : smooth(s.start, s.start + FADE, p);
      var fout = s.end >= 1 ? 1 : 1 - smooth(s.end - FADE, s.end, p);
      var o = fin * fout;
      if (Math.abs(o - s.o) < 0.002 && !(o === 0 && s.live)) continue;
      s.o = o;
      var el = s.el;
      var live = o > 0.002;
      if (live !== s.live) { el.classList.toggle("is-live", live); s.live = live; }
      var inter = o > 0.6;
      if (inter !== s.inter) { el.classList.toggle("is-interactive", inter); s.inter = inter; }
      if (!live) { el.style.opacity = "0"; continue; }
      el.style.opacity = o.toFixed(3);
      if (reduced) { el.style.transform = ""; continue; }
      var a = 1 - fin, b = 1 - fout, tf;
      if (s.kind === "center") {
        // entrée : légère montée ; sortie : le titre grandit et s'efface
        tf = "translate3d(0," + (a * 28).toFixed(1) + "px,0) scale(" + (1 + b * 0.14 - a * 0.04).toFixed(4) + ")";
      } else if (s.kind === "left") {
        tf = "translate3d(" + (-a * 40 - b * 24).toFixed(1) + "px," + (b * -16).toFixed(1) + "px,0)";
      } else if (s.kind === "right") {
        tf = "translate3d(" + (a * 40 + b * 24).toFixed(1) + "px," + (b * -16).toFixed(1) + "px,0)";
      } else {
        tf = "translate3d(0," + (a * 40 - b * 30).toFixed(1) + "px,0)";
      }
      el.style.transform = tf;
    }
  }

  // Dimensionnement du canvas, avec qualité adaptative
  var dprCap = window.innerWidth < 720 ? 1.5 : 1.75;
  var vw = 0, vh = 0, dpr = 1;
  function sizeCanvas(force) {
    var r = hero.querySelector(".hero__sticky").getBoundingClientRect();
    var w = Math.round(r.width), h = Math.round(r.height);
    var d = Math.min(window.devicePixelRatio || 1, dprCap);
    if (!force && w === vw && h === vh && d === dpr) return;
    vw = w; vh = h; dpr = d;
    if (renderer) renderer.resize(w, h, d);
  }

  var target = 0, current = 0, lastT = 0, heroVisible = true, needsDraw = true;
  var slowFrames = 0, sampled = 0;

  function readProgress() {
    var r = hero.getBoundingClientRect();
    var total = r.height - window.innerHeight;
    heroVisible = r.bottom > 0 && r.top < window.innerHeight;
    return total > 0 ? clamp(-r.top / total, 0, 1) : 0;
  }

  function frame(now) {
    requestAnimationFrame(frame);
    var dt = lastT ? Math.min((now - lastT) / 1000, 0.1) : 1 / 60;
    lastT = now;

    target = readProgress();
    var prev = current;
    if (reduced) current = target;
    else {
      current += (target - current) * (1 - Math.exp(-dt * 6.5));
      if (Math.abs(target - current) < 0.0002) current = target;
    }
    var moved = Math.abs(current - prev) > 1e-5;

    if (heroVisible) {
      updateScenes(current);
      if (scrollHint) scrollHint.style.opacity = (1 - smooth(0.005, 0.05, current)).toFixed(3);
      // Le décor procédural vit en continu (scintillement) sauf en mouvement réduit
      var animate = renderer && renderer.animated && !reduced;
      if (renderer && (animate || moved || needsDraw || !renderer.animated)) {
        renderer.render(current, reduced ? 0 : now / 1000);
        needsDraw = false;
      }
      // qualité adaptative : si on tient mal 60 fps, on baisse la résolution
      if (renderer && renderer.animated && !renderer.selfAdaptive && sampled < 240) {
        sampled++;
        if (dt > 0.024) slowFrames++;
        if (sampled === 240 && slowFrames > 90 && dprCap > 1) { dprCap = 1; sizeCanvas(true); needsDraw = true; }
      }
    }
  }

  if (hero && canvas) {
    initRenderer();
    sizeCanvas(true);
    var rt;
    window.addEventListener("resize", function () {
      clearTimeout(rt);
      rt = setTimeout(function () { sizeCanvas(false); needsDraw = true; }, 80);
    });
    current = target = readProgress();
    requestAnimationFrame(frame);
  }

  /* ---------------- APPARITIONS ---------------- */
  var reveals = document.querySelectorAll(".reveal");
  // décalage en cascade entre éléments frères
  Array.prototype.forEach.call(reveals, function (el) {
    var parent = el.parentElement, idx = 0;
    for (var c = parent.firstElementChild; c && c !== el; c = c.nextElementSibling) if (c.classList.contains("reveal")) idx++;
    if (idx) el.style.setProperty("--d", Math.min(idx * 0.09, 0.45) + "s");
  });
  if ("IntersectionObserver" in window) {
    var io = new IntersectionObserver(function (entries) {
      entries.forEach(function (en) {
        if (en.isIntersecting) { en.target.classList.add("is-in"); io.unobserve(en.target); }
      });
    }, { rootMargin: "0px 0px -8% 0px", threshold: 0.12 });
    Array.prototype.forEach.call(reveals, function (el) { io.observe(el); });
  } else {
    Array.prototype.forEach.call(reveals, function (el) { el.classList.add("is-in"); });
  }

  /* ---------------- BARRE FIXE ---------------- */
  var bar = document.getElementById("bar");
  var contact = document.getElementById("contact");
  if (bar && contact && "IntersectionObserver" in window) {
    new IntersectionObserver(function (entries) {
      bar.classList.toggle("is-hidden", entries[0].isIntersecting);
    }, { threshold: 0.25 }).observe(contact);
  }

  /* ---------------- MENU ---------------- */
  var toggle = document.getElementById("menuToggle");
  var menu = document.getElementById("menu");
  function setMenu(open) {
    document.body.classList.toggle("menu-open", open);
    toggle.setAttribute("aria-expanded", String(open));
    toggle.setAttribute("aria-label", open ? "Fermer le menu" : "Ouvrir le menu");
    menu.setAttribute("aria-hidden", String(!open));
    if (open) { var first = menu.querySelector("a"); if (first) first.focus({ preventScroll: true }); }
  }
  if (toggle && menu) {
    toggle.addEventListener("click", function () { setMenu(!document.body.classList.contains("menu-open")); });
    menu.addEventListener("click", function (e) { if (e.target.closest("[data-close]")) setMenu(false); });
    document.addEventListener("keydown", function (e) {
      if (e.key === "Escape" && document.body.classList.contains("menu-open")) { setMenu(false); toggle.focus(); }
    });
  }

  /* ---------------- FAQ (accordéon animé) ---------------- */
  var qas = document.querySelectorAll(".qa");
  function animateQa(d, open) {
    var body = d.querySelector(".qa__a");
    if (reduced || !body.animate) { d.open = open; return; }
    if (d._anim) d._anim.cancel();
    if (open) {
      d.open = true;
      var h = body.scrollHeight;
      d._anim = body.animate([{ height: "0px", opacity: 0 }, { height: h + "px", opacity: 1 }], { duration: 520, easing: "cubic-bezier(.16,1,.3,1)" });
    } else {
      var h2 = body.offsetHeight;
      d._anim = body.animate([{ height: h2 + "px", opacity: 1 }, { height: "0px", opacity: 0 }], { duration: 380, easing: "cubic-bezier(.22,.61,.36,1)" });
      d._anim.onfinish = function () { d.open = false; d._anim = null; };
    }
  }
  Array.prototype.forEach.call(qas, function (d) {
    d.querySelector("summary").addEventListener("click", function (e) {
      e.preventDefault();
      var willOpen = !d.open;
      if (willOpen) Array.prototype.forEach.call(qas, function (o) { if (o !== d && o.open) animateQa(o, false); });
      animateQa(d, willOpen);
    });
  });

  /* ---------------- FORMULAIRE ---------------- */
  var form = document.getElementById("contactForm");
  var status = document.getElementById("formStatus");
  function setStatus(msg, kind) {
    status.textContent = msg;
    status.className = "form__status" + (kind ? " is-" + kind : "");
  }
  if (form) {
    form.addEventListener("input", function (e) {
      var f = e.target.closest(".field");
      if (f && e.target.checkValidity()) f.classList.remove("is-invalid");
    });
    form.addEventListener("submit", function (e) {
      e.preventDefault();
      var ok = true, firstBad = null;
      Array.prototype.forEach.call(form.querySelectorAll(".field__input"), function (inp) {
        var valid = inp.value.trim() !== "" && inp.checkValidity();
        inp.closest(".field").classList.toggle("is-invalid", !valid);
        if (!valid && !firstBad) firstBad = inp;
        ok = ok && valid;
      });
      if (!ok) {
        setStatus("Vérifie les champs en rouge : prénom, compte TikTok (@toncompte) et e-mail.", "err");
        firstBad.focus();
        return;
      }
      var tk = form.elements.tiktok;
      tk.value = "@" + tk.value.trim().replace(/^@+/, "");

      var btn = form.querySelector("button[type=submit]");
      btn.disabled = true;
      setStatus("Envoi en cours…");

      var data = new FormData(form);
      var endpoint = form.getAttribute("data-endpoint");
      var req = endpoint
        ? fetch(endpoint, { method: "POST", body: data, headers: { Accept: "application/json" } })
        : fetch("/", { method: "POST", headers: { "Content-Type": "application/x-www-form-urlencoded" }, body: new URLSearchParams(data).toString() });

      req.then(function (res) {
        if (!res.ok) throw new Error(res.status);
        var name = form.elements.prenom.value.trim();
        form.reset();
        setStatus("Merci " + name + " ! Ta demande est bien reçue : nous regardons ton compte et nous revenons vers toi par e-mail.", "ok");
      }).catch(function () {
        setStatus("L'envoi n'a pas abouti. Réessaie dans un instant.", "err");
      }).then(function () { btn.disabled = false; });
    });
  }

  var y = document.getElementById("year");
  if (y) y.textContent = String(new Date().getFullYear());
})();
