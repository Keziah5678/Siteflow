/* =========================================================
   ELIO — scène 3D du hero (WebGL · Three.js r160, embarqué dans vendor/)

   Une ville au bord d'une baie, la nuit, au pied des montagnes.
   La caméra vole le long d'un trajet piloté par le scroll :
     0.00  plan large sur la baie : la skyline, quelques lumières
     0.30  au ras de l'eau : des milliers de fenêtres s'allument (l'audience)
     0.51  en altitude : la poussière d'or se rassemble en anneau (l'offre)
     0.71  on entre dans l'avenue, entre les tours (on gère le reste)
     1.00  on s'élève au-dessus de la ville : le soleil se lève derrière les crêtes

   Détails : reflets réels sur l'eau, fenêtres procédurales (shader),
   couronnes dorées des tours, éclairage public, trafic, balises
   aviation, bateaux, brume atmosphérique, bloom, vignette et grain.

   API (utilisée par main.js) :
     const s = ElioScene3D({ container, small });
     s.resize(w, h, dpr); s.render(progress, timeSeconds);
   Si WebGL est indisponible, create() lève une erreur et main.js
   revient au décor 2D (scene.js).
   ========================================================= */
import * as THREE from "three";
import { Water } from "three/addons/objects/Water.js";
import { EffectComposer } from "three/addons/postprocessing/EffectComposer.js";
import { RenderPass } from "three/addons/postprocessing/RenderPass.js";
import { UnrealBloomPass } from "three/addons/postprocessing/UnrealBloomPass.js";
import { OutputPass } from "three/addons/postprocessing/OutputPass.js";
import { ShaderPass } from "three/addons/postprocessing/ShaderPass.js";

// ---------- utilitaires ----------
function rng(seed) {
  return function () {
    seed |= 0; seed = (seed + 0x6d2b79f5) | 0;
    let t = Math.imul(seed ^ (seed >>> 15), 1 | seed);
    t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t;
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };
}
const clamp = (v, a, b) => (v < a ? a : v > b ? b : v);
const lerp = (a, b, t) => a + (b - a) * t;
const smooth = (a, b, v) => { const t = clamp((v - a) / (b - a), 0, 1); return t * t * (3 - 2 * t); };

// bruit de valeur 2D + fbm (relief des montagnes)
function makeNoise(seed) {
  const r = rng(seed), P = new Float32Array(512 * 512);
  for (let i = 0; i < P.length; i++) P[i] = r();
  const at = (x, y) => P[(((y & 511) << 9) | (x & 511))];
  return function (x, y) {
    const xi = Math.floor(x), yi = Math.floor(y), xf = x - xi, yf = y - yi;
    const u = xf * xf * (3 - 2 * xf), v = yf * yf * (3 - 2 * yf);
    return lerp(lerp(at(xi, yi), at(xi + 1, yi), u), lerp(at(xi, yi + 1), at(xi + 1, yi + 1), u), v);
  };
}

const GLSL_HASH = /* glsl */`
  float hash12(vec2 p){ vec3 p3 = fract(vec3(p.xyx) * .1031); p3 += dot(p3, p3.yzx + 33.33); return fract((p3.x + p3.y) * p3.z); }
  float hash13(vec3 p3){ p3 = fract(p3 * .1031); p3 += dot(p3, p3.zyx + 31.32); return fract((p3.x + p3.y) * p3.z); }
`;

function create(opts) {
  opts = opts || {};
  const small = !!opts.small;
  const reducedMQ = window.matchMedia("(prefers-reduced-motion: reduce)");

  // ---------- rendu ----------
  const canvas = document.createElement("canvas");
  canvas.className = "hero__canvas hero__canvas--3d";
  canvas.setAttribute("aria-hidden", "true");
  const renderer = new THREE.WebGLRenderer({ canvas, antialias: false, powerPreference: "high-performance", stencil: false });
  if (!renderer.capabilities.isWebGL2) { renderer.dispose(); throw new Error("WebGL2 indisponible"); }
  renderer.toneMapping = THREE.ACESFilmicToneMapping;
  renderer.toneMappingExposure = 1.0;
  opts.container.insertBefore(canvas, opts.container.querySelector(".hero__shade"));

  const scene = new THREE.Scene();
  const camera = new THREE.PerspectiveCamera(48, 16 / 9, 0.5, 9000);
  const fog = new THREE.FogExp2(0x0b0a10, 0.00045);
  scene.fog = fog;

  // ---------- palettes ----------
  const C = (h) => new THREE.Color(h);
  const PAL = {
    zenN: C("#020309"), zenD: C("#0a0d1c"),
    horN: C("#14111a"), horD: C("#c9843c"),
    glow: C("#7a4a22"), sun: C("#ffd49a"),
    fogN: C("#0c0b11"), fogD: C("#3e2818"),
  };
  const tmpC = new THREE.Color(), tmpC2 = new THREE.Color();

  // ---------- ciel (shader) ----------
  const skyU = {
    uSunDir: { value: new THREE.Vector3(0, -0.1, -1).normalize() },
    uDawn: { value: 0 }, uStars: { value: 1 }, uTime: { value: 0 }, uCity: { value: 0.3 },
    uZenN: { value: PAL.zenN }, uZenD: { value: PAL.zenD }, uHorN: { value: PAL.horN }, uHorD: { value: PAL.horD },
    uGlow: { value: PAL.glow }, uSun: { value: PAL.sun },
  };
  const sky = new THREE.Mesh(
    new THREE.SphereGeometry(5000, 48, 24),
    new THREE.ShaderMaterial({
      uniforms: skyU, side: THREE.BackSide, depthWrite: false, fog: false,
      vertexShader: /* glsl */`
        varying vec3 vDir;
        void main(){ vDir = position; vec4 p = projectionMatrix * modelViewMatrix * vec4(position, 1.0); gl_Position = p.xyww; }`,
      fragmentShader: /* glsl */`
        uniform vec3 uSunDir, uZenN, uZenD, uHorN, uHorD, uGlow, uSun;
        uniform float uDawn, uStars, uTime, uCity;
        varying vec3 vDir;
        ${GLSL_HASH}
        void main(){
          vec3 d = normalize(vDir);
          float h = d.y;
          vec3 zen = mix(uZenN, uZenD, uDawn);
          vec3 hor = mix(uHorN, uHorD, uDawn);
          vec3 col = mix(hor, zen, pow(clamp(h, 0.0, 1.0), 0.42));
          // bande chaude vers le soleil (et la lueur de la ville la nuit)
          vec2 dz = normalize(d.xz + 1e-5), sz = normalize(uSunDir.xz + 1e-5);
          float az = max(dot(dz, sz), 0.0);
          col += uGlow * pow(az, 3.0) * exp(-max(h, 0.0) * 7.0) * (uCity + 1.1 * uDawn);
          // soleil : halo large, halo serré, disque
          float s = max(dot(d, uSunDir), 0.0);
          col += uSun * (pow(s, 10.0) * 0.3 + pow(s, 160.0) * 1.6) * uDawn;
          col += uSun * smoothstep(0.99955, 0.9998, s) * 14.0 * uDawn;
          // sous l'horizon
          col = mix(col, hor * 0.35, smoothstep(0.0, -0.1, h));
          // étoiles
          if (uStars > 0.01 && h > 0.0) {
            vec3 p = d * 260.0; vec3 c = floor(p); float r = hash13(c);
            if (r > 0.982) {
              vec3 o = vec3(hash13(c + 1.3), hash13(c + 2.1), hash13(c + 3.7));
              float dd = length(p - (c + 0.25 + o * 0.5));
              float tw = 0.55 + 0.45 * sin(uTime * (1.0 + r * 3.0) + r * 80.0);
              col += vec3(1.0, 0.94, 0.84) * smoothstep(0.22, 0.0, dd) * (r - 0.982) * 140.0 * tw * uStars * smoothstep(0.0, 0.2, h);
            }
          }
          gl_FragColor = vec4(col, 1.0);
        }`,
    })
  );
  sky.frustumCulled = false; sky.renderOrder = -1;
  scene.add(sky);

  // ---------- lumières (montagnes, sol, eau) ----------
  const hemi = new THREE.HemisphereLight(0x1a1c2c, 0x050406, 0.4);
  const sunLight = new THREE.DirectionalLight(0xffc98a, 0);
  scene.add(hemi, sunLight, sunLight.target);

  // ---------- eau (reflets réels) ----------
  const waterNormals = (() => {
    const N = 256, data = new Uint8Array(N * N * 4), r = rng(77), waves = [];
    for (let i = 0; i < 34; i++) {
      let kx = Math.round((r() * 2 - 1) * 14), ky = Math.round((r() * 2 - 1) * 14);
      if (!kx && !ky) kx = 3;
      const k = Math.hypot(kx, ky);
      waves.push([kx, ky, 1 / Math.pow(k, 1.25), r() * Math.PI * 2]);
    }
    for (let y = 0; y < N; y++) for (let x = 0; x < N; x++) {
      let dx = 0, dy = 0;
      for (const [kx, ky, a, ph] of waves) {
        const th = (2 * Math.PI * (kx * x + ky * y)) / N + ph, c = Math.cos(th) * a;
        dx += c * kx; dy += c * ky;
      }
      const nx = -dx * 0.35, ny = -dy * 0.35, nz = 1, l = Math.hypot(nx, ny, nz), o = (y * N + x) * 4;
      data[o] = ((nx / l) * 0.5 + 0.5) * 255; data[o + 1] = ((ny / l) * 0.5 + 0.5) * 255; data[o + 2] = ((nz / l) * 0.5 + 0.5) * 255; data[o + 3] = 255;
    }
    const t = new THREE.DataTexture(data, N, N);
    t.wrapS = t.wrapT = THREE.RepeatWrapping;
    t.magFilter = THREE.LinearFilter; t.minFilter = THREE.LinearMipmapLinearFilter; t.generateMipmaps = true;
    t.needsUpdate = true;
    return t;
  })();
  const water = new Water(new THREE.PlaneGeometry(12000, 12000), {
    textureWidth: small ? 256 : 512, textureHeight: small ? 256 : 512,
    waterNormals, sunDirection: new THREE.Vector3(0, 0.1, -1), sunColor: 0x000000,
    waterColor: 0x01050a, distortionScale: 3.2, fog: true,
  });
  // sans le gris constant d'origine : une eau vraiment noire la nuit
  // + vagues allongées parallèles au quai → les lumières s'étirent en traînées verticales
  water.material.fragmentShader = water.material.fragmentShader
    .replace("vec3( 0.1 ) + reflectionSample * 0.9", "reflectionSample * 0.95")
    .replace("getNoise( worldPosition.xz * size )", "getNoise( worldPosition.xz * vec2( size * 0.22, size * 1.6 ) )")
    .replace("vec2 distortion = surfaceNormal.xz * ( 0.001 + 1.0 / distance ) * distortionScale;",
             "vec2 distortion = vec2( surfaceNormal.x * 0.15, surfaceNormal.z ) * ( 0.001 + 1.0 / distance ) * distortionScale;");
  water.material.uniforms.size.value = 3.0;
  water.rotation.x = -Math.PI / 2;
  scene.add(water);

  // ---------- terre, quai, montagnes ----------
  const land = new THREE.Mesh(new THREE.PlaneGeometry(9000, 3200), new THREE.MeshLambertMaterial({ color: 0x060608 }));
  land.rotation.x = -Math.PI / 2; land.position.set(0, 0.35, -120 - 1600);
  scene.add(land);
  const quay = new THREE.Mesh(new THREE.BoxGeometry(2400, 2.4, 6), new THREE.MeshLambertMaterial({ color: 0x0d0c0e }));
  quay.position.set(0, 1.2, -121);
  scene.add(quay);

  const noise = makeNoise(3);
  function fbm(x, y) { let s = 0, a = 0.5, f = 1; for (let o = 0; o < 6; o++) { s += a * (1 - Math.abs(noise(x * f, y * f) * 2 - 1)); a *= 0.5; f *= 2.03; } return s; }
  function mountains(zFront, depth, height, seed, color) {
    const g = new THREE.PlaneGeometry(10000, depth, small ? 220 : 380, small ? 36 : 60);
    g.rotateX(-Math.PI / 2);
    const pos = g.attributes.position;
    for (let i = 0; i < pos.count; i++) {
      const x = pos.getX(i), z = pos.getZ(i);
      const t = clamp((depth / 2 - z) / depth, 0, 1); // 0 = devant, 1 = fond
      const valley = 1 - 0.55 * Math.exp(-Math.pow(x / 650, 2));
      const h = Math.pow(fbm(x * 0.0011 + seed, z * 0.0016 + seed), 2.2) * height * Math.pow(t, 0.7) * valley * smooth(0, 0.12, t);
      pos.setY(i, h);
    }
    g.computeVertexNormals();
    const m = new THREE.Mesh(g, new THREE.MeshLambertMaterial({ color }));
    m.position.z = zFront - depth / 2;
    scene.add(m);
    return m;
  }
  mountains(-1500, 1300, 620, 11.3, 0x0e0c11);
  mountains(-2600, 1600, 980, 47.9, 0x100d12);

  // ---------- ville ----------
  const R = rng(1842);
  const towers = []; // {x,z,w,d,y0,h}
  const COLS = 19, ROWS = 14, PITCH = 46, X0 = -414, Z0 = -160;
  const landmark = { x: -92, z: -436 };
  for (let i = 0; i < COLS; i++) for (let j = 0; j < ROWS; j++) {
    if (i === 9) continue; // grande avenue
    const cx = X0 + i * PITCH, cz = Z0 - j * PITCH;
    if (Math.abs(cx - landmark.x) < 10 && Math.abs(cz - landmark.z) < 10) continue;
    const dC = Math.hypot(cx * 0.9, cz + 430);
    const core = Math.exp(-(dC * dC) / (2 * 230 * 230));
    const split = R();
    const lots = split < 0.3 ? [[0, 0, 1, 1]] : split < 0.65 ? [[-0.25, 0, 0.5, 1], [0.25, 0, 0.5, 1]] : [[-0.25, -0.25, 0.5, 0.5], [0.25, -0.25, 0.5, 0.5], [-0.25, 0.25, 0.5, 0.5], [0.25, 0.25, 0.5, 0.5]];
    for (const [ox, oz, sx, sz] of lots) {
      if (lots.length === 4 && R() < 0.15) continue; // petites places
      const w = 34 * sx - 2 - R() * 3, d = 34 * sz - 2 - R() * 3;
      let h = 10 + Math.pow(R(), 2) * 34 + core * Math.pow(R(), 0.8) * 190 * (lots.length === 4 ? 0.7 : 1);
      if (j === 0) h = Math.min(h, 46 + R() * 20);
      const x = cx + ox * 34, z = cz + oz * 34;
      if (h > 75 && R() < 0.55) {
        const hb = h * (0.35 + R() * 0.25);
        towers.push({ x, z, w, d, y0: 0, h: hb });
        const k = 0.55 + R() * 0.2;
        towers.push({ x: x + (R() - 0.5) * w * 0.2, z: z + (R() - 0.5) * d * 0.2, w: w * k, d: d * k, y0: hb, h: h - hb });
      } else towers.push({ x, z, w, d, y0: 0, h });
    }
  }
  // tour emblématique
  towers.push({ x: landmark.x, z: landmark.z, w: 30, d: 30, y0: 0, h: 120 });
  towers.push({ x: landmark.x, z: landmark.z, w: 20, d: 20, y0: 120, h: 150 });
  towers.push({ x: landmark.x, z: landmark.z, w: 12, d: 12, y0: 270, h: 26 });

  const N = towers.length;
  const boxG = new THREE.BoxGeometry(1, 1, 1); boxG.translate(0, 0.5, 0);
  const aSeed = new Float32Array(N), aLit = new Float32Array(N), aTop = new Float32Array(N);
  const bMat = new THREE.ShaderMaterial({
    fog: true,
    uniforms: THREE.UniformsUtils.merge([THREE.UniformsLib.fog, {
      uLights: { value: 0.3 }, uTime: { value: 0 }, uDawn: { value: 0 },
      uSunDir: { value: new THREE.Vector3() }, uSunCol: { value: new THREE.Color(0) },
      uAmb: { value: new THREE.Color(0) }, uHor: { value: new THREE.Color(0) },
    }]),
    vertexShader: /* glsl */`
      attribute float aSeed; attribute float aLit; attribute float aTop;
      varying vec3 vWP; varying vec3 vN; varying float vSeed; varying float vLit; varying float vTop;
      #include <fog_pars_vertex>
      void main(){
        vec4 wp = modelMatrix * instanceMatrix * vec4(position, 1.0);
        vWP = wp.xyz;
        vN = normalize(mat3(modelMatrix) * mat3(instanceMatrix) * normal);
        vSeed = aSeed; vLit = aLit; vTop = aTop;
        vec4 mvPosition = viewMatrix * wp;
        gl_Position = projectionMatrix * mvPosition;
        #include <fog_vertex>
      }`,
    fragmentShader: /* glsl */`
      uniform float uLights, uTime, uDawn;
      uniform vec3 uSunDir, uSunCol, uAmb, uHor;
      varying vec3 vWP; varying vec3 vN; varying float vSeed; varying float vLit; varying float vTop;
      #include <fog_pars_fragment>
      ${GLSL_HASH}
      void main(){
        vec3 n = normalize(vN);
        vec3 V = normalize(cameraPosition - vWP);
        float diff = max(dot(n, uSunDir), 0.0);
        float bS = hash12(vec2(vSeed * 91.7, 3.1));
        vec3 wall = vec3(0.016, 0.015, 0.019) * (0.6 + 0.9 * bS);
        float fresW = pow(1.0 - max(dot(n, V), 0.0), 4.0);
        vec3 col = wall * (uAmb * 6.0 + uSunCol * diff * 1.6) + uHor * 0.05 * fresW;
        if (abs(n.y) < 0.5) {
          vec2 tg = vec2(-n.z, n.x);
          float u = dot(vWP.xz, tg);
          float curtain = step(0.55, bS);                // mur-rideau vitré ou fenêtres percées
          float cw = mix(1.5, 2.3, hash12(vec2(vSeed * 13.3, 7.7)));
          vec2 g = vec2(u / cw, vWP.y / 3.2);
          vec2 cell = floor(g), f = fract(g);
          vec2 lo = mix(vec2(0.2, 0.26), vec2(0.05, 0.12), curtain);
          float win = step(lo.x, f.x) * step(f.x, 1.0 - lo.x) * step(lo.y, f.y) * step(f.y, 0.86);
          float r = hash12(cell + vSeed * 57.3 + n.xz * 11.0);
          // les étages s'allument par grappes (bureaux, appartements)
          float cluster = hash12(floor(cell / vec2(4.0, 2.0)) + vSeed * 31.7);
          float on = step(r * 0.6 + cluster * 0.4, vLit * uLights) * step(5.0, vWP.y);
          float hue = hash12(cell * 1.31 + vSeed * 9.1);
          vec3 warm = hue < 0.78 ? mix(vec3(1.0, 0.52, 0.18), vec3(1.0, 0.8, 0.52), hue / 0.78) : vec3(0.78, 0.85, 1.0) * 0.8;
          float flick = 0.94 + 0.06 * sin(uTime * (1.0 + hue * 2.0) + r * 70.0);
          float inner = 0.55 + 0.45 * smoothstep(lo.y, 0.86, f.y);   // plafond éclairé, bas plus sombre
          float fres = pow(1.0 - max(dot(n, V), 0.0), 3.0);
          vec3 glass = vec3(0.005, 0.006, 0.009) + uHor * (0.08 + 0.25 * fres) + uSunCol * pow(max(dot(reflect(-V, n), uSunDir), 0.0), 60.0) * 0.8;
          vec3 detail = mix(glass, warm * (0.35 + 0.85 * hue * hue) * inner * flick, on);
          detail = mix(col, detail, win);
          // de loin : moyenne des fenêtres pour éviter le moiré
          float fw = max(fwidth(g.x), fwidth(g.y));
          vec3 avg = mix(col, mix(glass, warm * 0.6, vLit * uLights * 0.5), 0.3 + 0.4 * curtain);
          col = mix(detail, avg, smoothstep(0.35, 0.8, fw));
          // commerces éclairés au pied des tours
          col += vec3(1.0, 0.5, 0.18) * 0.22 * exp(-vWP.y / 3.0) * uLights;
          // couronne dorée des grandes tours
          float crown = smoothstep(vTop - 3.2, vTop - 2.4, vWP.y) * step(vWP.y, vTop - 0.6) * step(80.0, vTop);
          col += vec3(1.0, 0.72, 0.32) * 1.15 * crown * (0.4 + 0.6 * uLights);
        } else {
          col = wall * 0.7 * (uAmb * 6.0 + uSunCol * diff);
        }
        gl_FragColor = vec4(col, 1.0);
        #include <fog_fragment>
      }`,
  });
  const city = new THREE.InstancedMesh(boxG, bMat, N);
  const m4 = new THREE.Matrix4(), q = new THREE.Quaternion(), vS = new THREE.Vector3(), vP = new THREE.Vector3();
  towers.forEach((t, i) => {
    vP.set(t.x, t.y0, t.z); vS.set(t.w, t.h, t.d);
    m4.compose(vP, q, vS); city.setMatrixAt(i, m4);
    aSeed[i] = R(); aLit[i] = 0.2 + R() * 0.5; aTop[i] = t.y0 + t.h;
  });
  aLit[N - 1] = aLit[N - 2] = aLit[N - 3] = 0.8;
  boxG.setAttribute("aSeed", new THREE.InstancedBufferAttribute(aSeed, 1));
  boxG.setAttribute("aLit", new THREE.InstancedBufferAttribute(aLit, 1));
  boxG.setAttribute("aTop", new THREE.InstancedBufferAttribute(aTop, 1));
  city.instanceMatrix.needsUpdate = true;
  city.frustumCulled = false;
  scene.add(city);

  // flèche dorée de la tour emblématique
  const spire = new THREE.Mesh(new THREE.CylinderGeometry(0.4, 2.2, 46, 8), new THREE.MeshBasicMaterial({ color: new THREE.Color(1.0, 0.68, 0.3).multiplyScalar(2.2) }));
  spire.position.set(landmark.x, 296 + 23, landmark.z);
  scene.add(spire);

  // ---------- points lumineux : éclairage public, quai, balises, bateaux ----------
  const lightsU = {
    uTime: { value: 0 }, uPR: { value: 1 }, uScale: { value: 500 }, uLights: { value: 0.3 },
    uFog: { value: fog.density }, uDawn: { value: 0 },
  };
  const pointsVS = (body) => /* glsl */`
    uniform float uTime, uPR, uScale, uLights, uFog, uDawn;
    varying vec3 vColor; varying float vA;
    ${body}
  `;
  const pointsFS = /* glsl */`
    varying vec3 vColor; varying float vA;
    void main(){
      float d = length(gl_PointCoord - 0.5);
      float a = smoothstep(0.5, 0.0, d), core = smoothstep(0.16, 0.0, d);
      gl_FragColor = vec4(vColor * (a * a * 0.7 + core * 1.6) * vA, 1.0);
    }`;
  function pointsMaterial(vs, uniforms) {
    return new THREE.ShaderMaterial({
      uniforms: uniforms || lightsU, vertexShader: vs, fragmentShader: pointsFS,
      transparent: true, depthWrite: false, blending: THREE.AdditiveBlending,
    });
  }
  const finishPoint = /* glsl */`
      vec4 mv = modelViewMatrix * vec4(pos, 1.0);
      gl_Position = projectionMatrix * mv;
      float dist = -mv.z;
      float sz = aSize * uPR * uScale / dist;
      gl_PointSize = clamp(sz, 1.0, 46.0 * uPR);
      vA *= clamp(sz / 2.0, 0.18, 1.0) * exp(-pow(uFog * dist, 2.0));
  `;

  // éclairage public + quai + balises + bateaux dans un seul nuage de points
  const pts = [], cols = [], sizes = [], kinds = [], phases = [];
  const addP = (x, y, z, c, s, k) => { pts.push(x, y, z); cols.push(c.r, c.g, c.b); sizes.push(s); kinds.push(k); phases.push(R()); };
  const sodium = new THREE.Color(1.0, 0.62, 0.26).multiplyScalar(1.5);
  const white = new THREE.Color(1.0, 0.9, 0.75).multiplyScalar(1.8);
  const red = new THREE.Color(1.0, 0.1, 0.06).multiplyScalar(3.0);
  for (let k = 0; k <= COLS; k++) { const x = X0 - 23 + k * PITCH; for (let z = -140; z > -790; z -= 11) addP(x + (k % 2 ? 1.5 : -1.5), 5, z, sodium, 1.5, 0); }
  for (let k = 0; k <= ROWS; k++) { const z = Z0 + 23 - k * PITCH; for (let x = -440; x < 440; x += 11) addP(x, 5, z + 1.5, sodium, 1.5, 0); }
  for (let x = -1100; x < 1100; x += 7) addP(x, 4.2, -118.5, white, 1.7, 0);
  towers.forEach((t) => { if (t.y0 + t.h > 110) addP(t.x, t.y0 + t.h + 1.2, t.z, red, 2.4, 1); });
  addP(landmark.x, 296 + 47, landmark.z, red, 3, 1);
  const boats = [[-260, 140, 9], [120, 260, -6], [380, 60, 4], [-480, 420, 7], [40, 600, -8], [600, 330, 5]];
  boats.forEach(([x, z, sp]) => { addP(x, 2.5, z, white, 2.2, 2 + sp * 0.01); addP(x + 3, 2.2, z, sodium, 1.8, 2 + sp * 0.01); });
  const lpGeo = new THREE.BufferGeometry();
  lpGeo.setAttribute("position", new THREE.Float32BufferAttribute(pts, 3));
  lpGeo.setAttribute("aColor", new THREE.Float32BufferAttribute(cols, 3));
  lpGeo.setAttribute("aSize", new THREE.Float32BufferAttribute(sizes, 1));
  lpGeo.setAttribute("aKind", new THREE.Float32BufferAttribute(kinds, 1));
  lpGeo.setAttribute("aPhase", new THREE.Float32BufferAttribute(phases, 1));
  const lamps = new THREE.Points(lpGeo, pointsMaterial(pointsVS(/* glsl */`
    attribute vec3 aColor; attribute float aSize; attribute float aKind; attribute float aPhase;
    void main(){
      vec3 pos = position;
      vColor = aColor; vA = 1.0;
      if (aKind > 0.5 && aKind < 1.5) vA = step(0.62, fract(uTime * 0.55 + aPhase)) * 0.9 + 0.1;  // balises
      else if (aKind > 1.5) { pos.x += mod((aKind - 2.0) * 100.0 * uTime + 1600.0, 3200.0) - 1600.0; } // bateaux
      else vA = 0.55 + 0.45 * uLights;
      ${finishPoint}
    }`)));
  lamps.frustumCulled = false;
  scene.add(lamps);

  // trafic (phares blancs / feux rouges)
  const CARS = small ? 500 : 1000;
  const lane = new Float32Array(CARS * 4), ccol = new Float32Array(CARS * 3), csz = new Float32Array(CARS);
  for (let i = 0; i < CARS; i++) {
    const alongZ = R() < 0.5;
    const dir = R() < 0.5 ? 1 : -1;
    let coord;
    if (alongZ) coord = R() < 0.3 ? dir * 6 /* grande avenue */ : X0 - 23 + Math.floor(R() * (COLS + 1)) * PITCH + dir * 2.2;
    else coord = Z0 + 23 - Math.floor(R() * (ROWS + 1)) * PITCH + dir * 2.2;
    lane[i * 4] = alongZ ? 0 : 1; lane[i * 4 + 1] = coord; lane[i * 4 + 2] = R() * 2000; lane[i * 4 + 3] = dir * (9 + R() * 9);
    const c = dir > 0 ? white : red;
    ccol[i * 3] = c.r * 0.8; ccol[i * 3 + 1] = c.g * 0.8; ccol[i * 3 + 2] = c.b * 0.8;
    csz[i] = 1.1;
  }
  const carGeo = new THREE.BufferGeometry();
  carGeo.setAttribute("position", new THREE.Float32BufferAttribute(new Float32Array(CARS * 3), 3));
  carGeo.setAttribute("aLane", new THREE.Float32BufferAttribute(lane, 4));
  carGeo.setAttribute("aColor", new THREE.Float32BufferAttribute(ccol, 3));
  carGeo.setAttribute("aSize", new THREE.Float32BufferAttribute(csz, 1));
  const cars = new THREE.Points(carGeo, pointsMaterial(pointsVS(/* glsl */`
    attribute vec4 aLane; attribute vec3 aColor; attribute float aSize;
    void main(){
      float L = aLane.x < 0.5 ? 650.0 : 880.0;
      float s = mod(aLane.z + uTime * aLane.w, L);
      vec3 pos = aLane.x < 0.5 ? vec3(aLane.y, 1.3, -132.0 - s) : vec3(-440.0 + s, 1.3, aLane.y);
      vColor = aColor; vA = 0.4 + 0.6 * uLights;
      ${finishPoint}
    }`)));
  cars.frustumCulled = false;
  scene.add(cars);

  // ---------- poussière d'or → anneau de l'offre ----------
  const PN = small ? 900 : 1800;
  const pFree = new Float32Array(PN * 3), pR = new Float32Array(PN * 4), pSz = new Float32Array(PN);
  for (let i = 0; i < PN; i++) {
    pFree[i * 3] = (R() * 2 - 1) * 380; pFree[i * 3 + 1] = 8 + R() * 240; pFree[i * 3 + 2] = -480 + R() * 760;
    pR[i * 4] = R() * Math.PI * 2; pR[i * 4 + 1] = R(); pR[i * 4 + 2] = R(); pR[i * 4 + 3] = R();
    pSz[i] = R() < 0.1 ? 1.4 + R() * 1.8 : 0.45 + R() * 0.7;
  }
  const dustU = {
    uTime: lightsU.uTime, uPR: lightsU.uPR, uScale: lightsU.uScale, uLights: lightsU.uLights, uFog: lightsU.uFog, uDawn: lightsU.uDawn,
    uRing: { value: 0 }, uDens: { value: 0.3 }, uLift: { value: 0 },
    uC: { value: new THREE.Vector3() }, uU: { value: new THREE.Vector3(1, 0, 0) }, uV: { value: new THREE.Vector3(0, 1, 0) }, uR: { value: 40 },
  };
  const dustGeo = new THREE.BufferGeometry();
  dustGeo.setAttribute("position", new THREE.Float32BufferAttribute(pFree, 3));
  dustGeo.setAttribute("aR", new THREE.Float32BufferAttribute(pR, 4));
  dustGeo.setAttribute("aSize", new THREE.Float32BufferAttribute(pSz, 1));
  const dust = new THREE.Points(dustGeo, pointsMaterial(pointsVS(/* glsl */`
    uniform float uRing, uDens, uLift, uR; uniform vec3 uC, uU, uV;
    attribute vec4 aR; attribute float aSize;
    void main(){
      vec3 f = position;
      f.y = 8.0 + mod(f.y - 8.0 + uTime * (1.2 + aR.y * 2.6) + uLift * 90.0 * (0.5 + aR.y), 240.0);
      f.x += sin(uTime * 0.3 + aR.x * 5.0) * 5.0;
      f.z += cos(uTime * 0.23 + aR.x * 3.0) * 5.0;
      float k = clamp((uRing - aR.z * 0.45) / (1.0 - aR.z * 0.45), 0.0, 1.0); k = k * k * (3.0 - 2.0 * k);
      float an = aR.x + uTime * 0.22 * (0.6 + aR.y);
      float rr = uR * (0.9 + aR.y * 0.2);
      vec3 ringP = uC + (uU * cos(an) + uV * sin(an)) * rr + cross(uU, uV) * (aR.w - 0.5) * 6.0;
      vec3 pos = mix(f, ringP, k);
      vColor = vec3(1.0, 0.74, 0.38) * 1.8;
      float tw = 0.5 + 0.5 * sin(uTime * 1.7 + aR.x * 13.0);
      vA = step(aR.w, uDens) * (0.3 + 0.7 * tw) * (0.5 + 0.9 * k);
      ${finishPoint}
    }`), dustU));
  dust.frustumCulled = false;
  scene.add(dust);

  // ---------- trajectoire de la caméra ----------
  const V3 = (x, y, z) => new THREE.Vector3(x, y, z);
  const KP = [0, 0.3, 0.51, 0.71, 1];
  const camPath = new THREE.CatmullRomCurve3([V3(0, 36, 340), V3(-96, 13, 46), V3(165, 92, -14), V3(0, 24, -150), V3(24, 250, -330)], false, "centripetal");
  const lookPath = new THREE.CatmullRomCurve3([V3(0, 72, -420), V3(40, 46, -320), V3(-40, 96, -262), V3(0, 34, -720), V3(0, 150, -2100)], false, "centripetal");
  function pathU(p) {
    for (let i = 0; i < KP.length - 1; i++) if (p <= KP[i + 1]) return (i + (p - KP[i]) / (KP[i + 1] - KP[i])) / (KP.length - 1);
    return 1;
  }
  // l'anneau : placé dans le champ de la caméra à la scène 3
  (function placeRing() {
    const pos = camPath.getPoint(0.5), look = lookPath.getPoint(0.5);
    const fwd = look.clone().sub(pos).normalize();
    const right = fwd.clone().cross(V3(0, 1, 0)).normalize();
    const up = right.clone().cross(fwd).normalize();
    const c = pos.clone().addScaledVector(fwd, 180);
    if (!small) c.addScaledVector(right, -50); else c.addScaledVector(up, -6);
    dustU.uC.value.copy(c); dustU.uU.value.copy(right); dustU.uV.value.copy(up);
    dustU.uR.value = small ? 34 : 40;
  })();

  // ---------- post-traitement ----------
  const composer = new EffectComposer(renderer);
  composer.addPass(new RenderPass(scene, camera));
  const bloom = new UnrealBloomPass(new THREE.Vector2(256, 256), 0.55, 0.45, 0.92);
  const bloomScale = small ? 0.5 : 0.6;
  const bloomSetSize = bloom.setSize.bind(bloom);
  bloom.setSize = (w, h) => bloomSetSize(Math.max(1, Math.round(w * bloomScale)), Math.max(1, Math.round(h * bloomScale)));
  composer.addPass(bloom);
  composer.addPass(new OutputPass());
  const finish = new ShaderPass({
    uniforms: { tDiffuse: { value: null }, uTime: { value: 0 }, uRes: { value: new THREE.Vector2(1, 1) } },
    vertexShader: `varying vec2 vUv; void main(){ vUv = uv; gl_Position = projectionMatrix * modelViewMatrix * vec4(position, 1.0); }`,
    fragmentShader: /* glsl */`
      uniform sampler2D tDiffuse; uniform float uTime; uniform vec2 uRes; varying vec2 vUv;
      void main(){
        vec4 c = texture2D(tDiffuse, vUv);
        vec2 q = vUv - 0.5; q.x *= uRes.x / uRes.y * 0.75;
        c.rgb *= mix(0.38, 1.0, smoothstep(0.95, 0.25, length(q)));
        float g = fract(sin(dot(floor(vUv * uRes) + floor(uTime * 24.0) * 7.13, vec2(12.9898, 78.233))) * 43758.5453);
        c.rgb += (g - 0.5) * 0.03;
        gl_FragColor = c;
      }`,
  });
  composer.addPass(finish);

  // ---------- interaction : léger parallaxe au pointeur ----------
  const ptr = { x: 0, y: 0, sx: 0, sy: 0 };
  if (!small) window.addEventListener("pointermove", (e) => { ptr.x = e.clientX / window.innerWidth - 0.5; ptr.y = e.clientY / window.innerHeight - 0.5; }, { passive: true });

  // ---------- taille & qualité adaptative ----------
  let W = 1, H = 1, PR = 1, prCap = small ? 1.25 : 1.5, lastNow = 0, acc = 0, cnt = 0;
  function resize(w, h, dpr) {
    W = Math.max(1, w); H = Math.max(1, h);
    PR = Math.min(dpr, prCap);
    camera.aspect = W / H;
    camera.fov = W / H < 0.8 ? 64 : W / H < 1.2 ? 56 : 48;
    camera.updateProjectionMatrix();
    renderer.setPixelRatio(PR);
    renderer.setSize(W, H, false);
    composer.setPixelRatio(PR);
    composer.setSize(W, H);
    lightsU.uPR.value = PR;
    lightsU.uScale.value = H / (2 * Math.tan(THREE.MathUtils.degToRad(camera.fov) / 2));
    finish.uniforms.uRes.value.set(W * PR, H * PR);
  }
  function adapt() {
    const now = performance.now();
    if (lastNow) {
      const dt = now - lastNow;
      if (dt < 250) { acc += dt; cnt++; }
      if (cnt >= 90) {
        const avg = acc / cnt; acc = 0; cnt = 0;
        if (avg > 21 && prCap > 0.75) { prCap = Math.max(0.75, +(Math.min(prCap, PR) - 0.25).toFixed(2)); resize(W, H, PR); }
      }
    }
    lastNow = now;
  }

  // ---------- image ----------
  const sunDir = new THREE.Vector3();
  function render(p, t) {
    p = clamp(p, 0, 1);
    adapt();
    const reduced = reducedMQ.matches;

    const lights = 0.42 + 0.58 * smooth(0.1, 0.42, p);
    const ring = smooth(0.36, 0.47, p) * (1 - smooth(0.57, 0.68, p));
    const dawn = smooth(0.5, 1, p);
    const elev = THREE.MathUtils.degToRad(lerp(-9, 4.6, smooth(0.52, 1, p)));
    sunDir.set(0, Math.sin(elev), -Math.cos(elev)).normalize();

    // caméra
    const u = pathU(p);
    camPath.getPoint(u, camera.position);
    const look = lookPath.getPoint(u);
    if (!reduced) { ptr.sx += (ptr.x - ptr.sx) * 0.04; ptr.sy += (ptr.y - ptr.sy) * 0.04; }
    camera.position.x += ptr.sx * 8; camera.position.y -= ptr.sy * 5;
    camera.lookAt(look);
    sky.position.copy(camera.position);

    // ciel, brume, lumières
    skyU.uSunDir.value.copy(sunDir); skyU.uDawn.value = dawn; skyU.uTime.value = t;
    skyU.uStars.value = 1 - smooth(0.6, 0.92, p);
    skyU.uCity.value = 0.25 + 0.35 * lights;
    fog.color.copy(PAL.fogN).lerp(PAL.fogD, dawn);
    hemi.color.copy(tmpC.set(0x1a1c2c)).lerp(tmpC2.set(0x6a4a3a), dawn);
    hemi.intensity = 0.35 + 0.6 * dawn;
    sunLight.position.copy(sunDir).multiplyScalar(1000).add(V3(0, 0, -600));
    sunLight.target.position.set(0, 0, -600);
    sunLight.intensity = 2.2 * dawn;

    const sunCol = tmpC.copy(PAL.sun).multiplyScalar(dawn * 1.4);
    bMat.uniforms.uLights.value = lights; bMat.uniforms.uTime.value = t; bMat.uniforms.uDawn.value = dawn;
    bMat.uniforms.uSunDir.value.copy(sunDir); bMat.uniforms.uSunCol.value.copy(sunCol);
    bMat.uniforms.uAmb.value.copy(PAL.zenN).lerp(tmpC2.set(0x2a1c18), dawn);
    bMat.uniforms.uHor.value.copy(PAL.horN).lerp(PAL.horD, dawn);

    const wu = water.material.uniforms;
    wu.time.value = t * 0.35;
    if (sunDir.y > 0.02) wu.sunDirection.value.copy(sunDir); else wu.sunDirection.value.set(0, 0.05, -1).normalize();
    wu.sunColor.value.copy(PAL.sun).multiplyScalar(0.05 + 0.9 * dawn);

    lightsU.uTime.value = t; lightsU.uLights.value = lights; lightsU.uDawn.value = dawn; lightsU.uFog.value = fog.density;
    dustU.uRing.value = ring;
    dustU.uDens.value = 0.25 + 0.75 * smooth(0.14, 0.42, p);
    dustU.uLift.value = dawn;

    finish.uniforms.uTime.value = t;
    renderer.toneMappingExposure = 0.95;
    composer.render();
  }

  return { resize, render, animated: true, selfAdaptive: true, canvas };
}

window.ElioScene3D = create;
window.dispatchEvent(new CustomEvent("elio:3d", { detail: create }));
