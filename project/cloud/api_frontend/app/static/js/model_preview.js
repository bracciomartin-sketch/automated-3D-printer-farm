import * as THREE from "https://esm.sh/three@0.160.0";
import { OrbitControls } from "https://esm.sh/three@0.160.0/examples/jsm/controls/OrbitControls.js";
import { STLLoader } from "https://esm.sh/three@0.160.0/examples/jsm/loaders/STLLoader.js";
import { GCodeLoader } from "https://esm.sh/three@0.160.0/examples/jsm/loaders/GCodeLoader.js";

export function createModelPreview(container, options = {}) {
  const statusEl = options.statusEl || null;
  const labels = options.labels || {};
  let bedSize = Number(options.bedSize || 180);
  // Default off: G-code already uses bed coordinates. Shifting would move
  // parts into +Z while the bed lives in -Z (object sitting beside the grid).
  let shiftPositive = options.shiftPositive === true;

  const setStatus = (text) => {
    if (statusEl) statusEl.textContent = text;
  };

  const scene = new THREE.Scene();
  scene.background = new THREE.Color(0x0f172a);

  const camera = new THREE.PerspectiveCamera(45, 1, 0.1, 5000);

  const renderer = new THREE.WebGLRenderer({ antialias: true });
  renderer.setPixelRatio(window.devicePixelRatio || 1);
  container.appendChild(renderer.domElement);

  const controls = new OrbitControls(camera, renderer.domElement);
  controls.enableDamping = true;

  const ambient = new THREE.AmbientLight(0xffffff, 0.7);
  const dir = new THREE.DirectionalLight(0xffffff, 0.85);
  dir.position.set(200, 300, 150);
  const fill = new THREE.DirectionalLight(0xffffff, 0.35);
  fill.position.set(-120, 180, 80);
  scene.add(ambient, dir, fill);

  const grid = new THREE.GridHelper(bedSize, Math.max(10, Math.round(bedSize / 10)), 0x94a3b8, 0x334155);
  grid.position.set(bedSize / 2, 0, -bedSize / 2);
  scene.add(grid);

  const originLineMat = new THREE.LineBasicMaterial({ color: 0x94a3b8 });
  const originLineX = new THREE.Line(
    new THREE.BufferGeometry().setFromPoints([
      new THREE.Vector3(0, 0, 0),
      new THREE.Vector3(bedSize, 0, 0),
    ]),
    originLineMat
  );
  const originLineY = new THREE.Line(
    new THREE.BufferGeometry().setFromPoints([
      new THREE.Vector3(0, 0, 0),
      new THREE.Vector3(0, 0, -bedSize),
    ]),
    originLineMat
  );
  scene.add(originLineX, originLineY);

  const bed = new THREE.Mesh(
    new THREE.PlaneGeometry(bedSize, bedSize),
    new THREE.MeshStandardMaterial({ color: 0x1e293b, side: THREE.DoubleSide })
  );
  bed.rotation.x = -Math.PI / 2;
  bed.position.set(bedSize / 2, -0.4, -bedSize / 2);
  scene.add(bed);

  let currentObject = null;
  let disposed = false;

  const resize = () => {
    if (disposed) return;
    const { width, height } = container.getBoundingClientRect();
    if (width < 2 || height < 2) return;
    renderer.setSize(width, height);
    camera.aspect = width / height;
    camera.updateProjectionMatrix();
  };
  const resizeObserver = new ResizeObserver(resize);
  resizeObserver.observe(container);
  resize();

  const fitCameraToBed = () => {
    // Bed occupies X: 0..bedSize, Z: -bedSize..0 (printer Y maps to -Z).
    const center = new THREE.Vector3(bedSize / 2, bedSize * 0.08, -bedSize / 2);
    const distance = bedSize * 1.55;
    controls.target.copy(center);
    camera.position.set(
      center.x + distance * 0.72,
      center.y + distance * 0.58,
      center.z + distance * 0.72
    );
    camera.near = Math.max(0.1, distance / 100);
    camera.far = Math.max(5000, distance * 12);
    camera.updateProjectionMatrix();
    controls.update();
  };

  const updateDimensionLabels = (object) => {
    if (labels.xMin) labels.xMin.textContent = "X 0";
    if (labels.xMax) labels.xMax.textContent = `X ${bedSize}`;
    if (labels.yMin) labels.yMin.textContent = "Y 0";
    if (labels.yMax) labels.yMax.textContent = `Y ${-bedSize}`;
    if (labels.z) {
      if (object) {
        const box = new THREE.Box3().setFromObject(object);
        const zMin = Math.max(0, Math.round(box.min.y));
        const zMax = Math.max(0, Math.round(box.max.y));
        labels.z.textContent = `Z ${zMin}–${zMax}`;
      } else {
        labels.z.textContent = "Z —";
      }
    }
  };

  const clearSceneObject = () => {
    if (!currentObject) return;
    scene.remove(currentObject);
    currentObject.traverse((child) => {
      if (child.geometry) child.geometry.dispose();
      if (child.material) {
        const mats = Array.isArray(child.material) ? child.material : [child.material];
        mats.forEach((mat) => mat.dispose && mat.dispose());
      }
    });
    currentObject = null;
  };

  const applyPrinterOrientation = (object) => {
    // STL/G-code are Z-up (X right, Y back). Three.js is Y-up, and this
    // viewer's bed is in -Z, so rotate -90° around X: Y_printer → -Z.
    object.rotation.set(-Math.PI / 2, 0, 0);
    object.updateMatrixWorld(true);
  };

  const shiftToPositive = (object) => {
    object.updateMatrixWorld(true);
    const box = new THREE.Box3().setFromObject(object);
    // Snap onto the bed quadrant (X ≥ 0, sitting on Y = 0, Z ≤ 0).
    // Using min.z would move the part into +Z, i.e. beside the grid.
    object.position.x -= box.min.x;
    object.position.y -= box.min.y;
    object.position.z -= box.max.z;
    object.updateMatrixWorld(true);
  };

  const sitOnBed = (object) => {
    object.updateMatrixWorld(true);
    const box = new THREE.Box3().setFromObject(object);
    // Keep the part on the bed plane; a tiny lift avoids z-fighting with the grid.
    object.position.y += -box.min.y + 0.05;
    object.updateMatrixWorld(true);
  };

  const seedGcodeStart = (text) => {
    // GCodeLoader starts at (0,0,0) and draws a segment to the first move,
    // which looks like a false travel from the origin and shifts the bbox.
    const lines = text.split(/\r?\n/);
    for (const raw of lines) {
      const line = raw.replace(/;.*$/, "").trim();
      if (!line) continue;
      const cmd = line.split(/\s+/)[0].toUpperCase();
      if (cmd === "G0" || cmd === "G00" || cmd === "G1" || cmd === "G01") {
        const x = line.match(/X-?\d*\.?\d+/i);
        const y = line.match(/Y-?\d*\.?\d+/i);
        const z = line.match(/Z-?\d*\.?\d+/i);
        if (x || y || z) {
          return `G92 ${x ? x[0] : ""} ${y ? y[0] : ""} ${z ? z[0] : ""}\n${text}`;
        }
      }
    }
    return text;
  };

  const loadStl = (buffer) => {
    const geometry = new STLLoader().parse(buffer);
    geometry.computeVertexNormals();
    const material = new THREE.MeshStandardMaterial({
      color: 0x60a5fa,
      metalness: 0.15,
      roughness: 0.6,
      side: THREE.DoubleSide,
    });
    const mesh = new THREE.Mesh(geometry, material);
    applyPrinterOrientation(mesh);
    if (shiftPositive) shiftToPositive(mesh);
    sitOnBed(mesh);
    return mesh;
  };

  const loadGcode = (text) => {
    const object = new GCodeLoader().parse(seedGcodeStart(text));
    applyPrinterOrientation(object);
    if (shiftPositive) shiftToPositive(object);
    sitOnBed(object);
    return object;
  };

  const showObject = (object) => {
    clearSceneObject();
    currentObject = object;
    scene.add(currentObject);
    fitCameraToBed();
    updateDimensionLabels(currentObject);
  };

  const setBedSize = (size) => {
    bedSize = Number(size || bedSize);
    bed.geometry.dispose();
    bed.geometry = new THREE.PlaneGeometry(bedSize, bedSize);
    bed.position.set(bedSize / 2, -0.4, -bedSize / 2);
    grid.geometry.dispose();
    grid.geometry = new THREE.GridHelper(
      bedSize,
      Math.max(10, Math.round(bedSize / 10)),
      0x94a3b8,
      0x334155
    ).geometry;
    grid.position.set(bedSize / 2, 0, -bedSize / 2);
    originLineX.geometry.dispose();
    originLineX.geometry = new THREE.BufferGeometry().setFromPoints([
      new THREE.Vector3(0, 0, 0),
      new THREE.Vector3(bedSize, 0, 0),
    ]);
    originLineY.geometry.dispose();
    originLineY.geometry = new THREE.BufferGeometry().setFromPoints([
      new THREE.Vector3(0, 0, 0),
      new THREE.Vector3(0, 0, -bedSize),
    ]);
    updateDimensionLabels(currentObject);
    fitCameraToBed();
  };

  const setShiftPositive = (enabled) => {
    shiftPositive = Boolean(enabled);
    if (!currentObject) return;
    currentObject.position.set(0, 0, 0);
    applyPrinterOrientation(currentObject);
    if (shiftPositive) shiftToPositive(currentObject);
    sitOnBed(currentObject);
    fitCameraToBed();
    updateDimensionLabels(currentObject);
  };

  const loadFromUrl = async (url, kind) => {
    if (!url) {
      setStatus("File not available.");
      return;
    }
    setStatus(`Loading ${kind.toUpperCase()}…`);
    try {
      const resp = await fetch(url, { credentials: "same-origin" });
      if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
      if (kind === "stl") showObject(loadStl(await resp.arrayBuffer()));
      else showObject(loadGcode(await resp.text()));
      setStatus(`${kind.toUpperCase()} loaded. Drag to rotate.`);
    } catch (err) {
      console.error(err);
      setStatus(`Failed to load ${kind.toUpperCase()}.`);
    }
  };

  const loadFromFile = async (file) => {
    if (!file) return;
    const ext = file.name.toLowerCase().split(".").pop();
    setStatus(`Loading ${file.name}…`);
    try {
      if (ext === "stl") {
        showObject(loadStl(await file.arrayBuffer()));
      } else if (ext === "gcode" || ext === "gco") {
        showObject(loadGcode(await file.text()));
      } else {
        setStatus("Unsupported file type.");
        return;
      }
      setStatus(`Loaded ${file.name}.`);
    } catch (err) {
      console.error(err);
      setStatus("Failed to render file.");
    }
  };

  const resetView = () => {
    fitCameraToBed();
  };

  const clear = () => {
    clearSceneObject();
    updateDimensionLabels(null);
    setStatus("Cleared.");
  };

  setBedSize(bedSize);

  const animate = () => {
    if (disposed) return;
    requestAnimationFrame(animate);
    controls.update();
    renderer.render(scene, camera);
  };
  animate();

  const dispose = () => {
    disposed = true;
    resizeObserver.disconnect();
    clearSceneObject();
    renderer.dispose();
    if (renderer.domElement && renderer.domElement.parentNode === container) {
      container.removeChild(renderer.domElement);
    }
  };

  return {
    loadFromUrl,
    loadFromFile,
    setBedSize,
    setShiftPositive,
    resetView,
    clear,
    dispose,
  };
}
