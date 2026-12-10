// Clipper — chaîne en chrome en 3D derrière la page de vente (Three.js).
// Source lisible ; le fichier servi est static/chain.js, produit par :
//   npx esbuild static/src/chain.src.js --bundle --minify --format=esm --outfile=static/chain.js
// 80 maillons (un seul InstancedMesh = un appel de tirage) glissent le long d'une courbe fermée.
// Le défilement tire la chaîne ; la lumière change selon la section visible (data-light).
import {
  ACESFilmicToneMapping, CatmullRomCurve3, Color, DirectionalLight, InstancedMesh, Matrix4,
  MeshStandardMaterial, PerspectiveCamera, PMREMGenerator, PointLight, Quaternion, Scene,
  SRGBColorSpace, TorusGeometry, Vector3, WebGLRenderer,
} from "three";
import { RoomEnvironment } from "three/examples/jsm/environments/RoomEnvironment.js";

const LINKS = 80;
const LIGHTS = { blanc: new Color(1, 1, 1), rouge: new Color(1, 0.16, 0.12), cyan: new Color(80 / 255, 220 / 255, 1) };

function start(canvas) {
  let renderer;
  try {
    renderer = new WebGLRenderer({ canvas, antialias: true, alpha: true, powerPreference: "high-performance" });
  } catch {
    return; // pas de WebGL : la page reste telle quelle
  }
  const still = matchMedia("(prefers-reduced-motion: reduce)").matches;
  const small = matchMedia("(max-width: 700px)").matches;
  renderer.setPixelRatio(Math.min(devicePixelRatio || 1, small ? 2 : 2.5));
  renderer.outputColorSpace = SRGBColorSpace;
  renderer.toneMapping = ACESFilmicToneMapping;
  renderer.toneMappingExposure = 1.05;

  const scene = new Scene();
  const pmrem = new PMREMGenerator(renderer);
  scene.environment = pmrem.fromScene(new RoomEnvironment(), 0.04).texture; // sans elle, le chrome paraît noir
  const camera = new PerspectiveCamera(small ? 50 : 35, 1, 0.1, 200);
  camera.position.set(0, 0, 32);

  // Un maillon : un anneau étiré en hauteur, copié 80 fois.
  const geometry = new TorusGeometry(0.5, 0.12, 32, 96);
  const material = new MeshStandardMaterial({ color: 0xffffff, metalness: 1, roughness: 0.2, envMapIntensity: 1.15 });
  const chain = new InstancedMesh(geometry, material, LINKS);
  scene.add(chain);

  const key = new DirectionalLight(0xffffff, 2.2);
  key.position.set(6, 10, 14);
  const rim = new PointLight(0xffffff, 380, 80);
  rim.position.set(-12, -4, 10);
  const back = new PointLight(0xffffff, 260, 80);
  back.position.set(14, 6, -6);
  scene.add(key, rim, back);

  // Chemin : une boucle qui serpente à travers l'écran, en profondeur.
  const W = small ? 7 : 14, H = small ? 16 : 9;
  const curve = new CatmullRomCurve3([
    new Vector3(-W * 1.5, H * 1.25, -4), new Vector3(W * 0.2, H * 1.05, 0), new Vector3(W * 1.05, H * 0.55, 3),
    new Vector3(W * 1.2, -H * 0.2, 1), new Vector3(W * 0.75, -H * 0.95, 4), new Vector3(-W * 0.3, -H * 1.2, 0),
    new Vector3(-W * 1.6, -H * 0.9, -6), new Vector3(-W * 2.2, H * 0.1, -14),
  ], true, "centripetal");

  // Taille des maillons calée sur la longueur du chemin : 80 maillons font le tour en s'emboîtant
  // (pas d'un maillon ≈ 2 × (0,5 − 0,12) × 1,6 ≈ 1,22 fois sa taille).
  const k = curve.getLength() / (LINKS * 1.22);
  const m = new Matrix4(), q = new Quaternion(), s = new Vector3(k, 1.6 * k, k);
  const pos = new Vector3(), tan = new Vector3(), side = new Vector3(), norm = new Vector3(), up = new Vector3(0, 0, 1);
  const basis = new Matrix4();

  function place(offset) {
    for (let i = 0; i < LINKS; i++) {
      const t = (((i / LINKS + offset) % 1) + 1) % 1;
      curve.getPointAt(t, pos);
      curve.getTangentAt(t, tan);
      side.crossVectors(tan, up);
      if (side.lengthSq() < 1e-4) side.set(1, 0, 0);
      side.normalize();
      norm.crossVectors(side, tan).normalize();
      // L'axe long du maillon (y) suit la tangente ; un maillon sur deux tourne de 90° autour d'elle.
      if (i % 2) basis.makeBasis(norm, tan, side.clone().negate());
      else basis.makeBasis(side, tan, norm);
      q.setFromRotationMatrix(basis);
      chain.setMatrixAt(i, m.compose(pos, q, s));
    }
    chain.instanceMatrix.needsUpdate = true;
  }

  // Couleur de la lumière : celle de la section au milieu de l'écran.
  const sections = [...document.querySelectorAll("[data-light]")];
  const target = new Color(1, 1, 1), current = new Color(1, 1, 1);
  function pickLight() {
    const mid = innerHeight / 2;
    for (const el of sections) {
      const r = el.getBoundingClientRect();
      if (r.top <= mid && r.bottom >= mid) { target.copy(LIGHTS[el.dataset.light] || LIGHTS.blanc); return; }
    }
  }

  function resize() {
    const w = innerWidth, h = innerHeight;
    renderer.setSize(w, h, false);
    camera.aspect = w / h;
    camera.updateProjectionMatrix();
  }
  resize();
  addEventListener("resize", resize);

  let offset = 0, wanted = 0, drift = 0, last = performance.now(), visible = true;
  document.addEventListener("visibilitychange", () => { visible = !document.hidden; if (visible) { last = performance.now(); loop(); } });
  const pull = () => {
    const max = Math.max(1, document.documentElement.scrollHeight - innerHeight);
    wanted = (scrollY / max) * 0.9; // toute la page = presque un tour de chaîne
  };
  addEventListener("scroll", pull, { passive: true });
  pull();

  function frame(now) {
    const dt = Math.min(0.05, (now - last) / 1000);
    last = now;
    if (!still) drift += dt * 0.006;
    offset += (wanted - offset) * Math.min(1, dt * 4);
    place(offset + drift);
    pickLight();
    current.lerp(target, Math.min(1, dt * 2.5));
    material.color.copy(current).lerp(LIGHTS.blanc, 0.35); // le chrome prend la couleur
    rim.color.copy(current); back.color.copy(current); key.color.copy(current).lerp(LIGHTS.blanc, 0.5);
    chain.rotation.y = Math.sin(now / 9000) * 0.12;
    renderer.render(scene, camera);
  }
  function loop() {
    if (!visible) return;
    frame(performance.now());
    if (!still) requestAnimationFrame(loop);
  }
  if (still) {
    addEventListener("scroll", () => requestAnimationFrame(() => frame(performance.now())), { passive: true });
  }
  loop();
  canvas.classList.add("on");
}

const canvas = document.querySelector("canvas.cine-chain");
if (canvas) start(canvas);
