/** What stands around the airfield. The woods at the edge of the clearing, the tower and the hangars. */
import * as THREE from "three";
import { AIR_GLSL } from "./light.js";

const STEPS = 240;

/** The edge of the woods at an angle, in the frame of the course. It leaves room for the runway and its far end. */
function edgeAt(frame, angle) {
  const [long, wide] = [frame.long + 690, frame.wide + 330];
  const [c, s] = [Math.cos(angle), Math.sin(angle)];
  const r = Math.pow(Math.abs(c / long) ** 3 + Math.abs(s / wide) ** 3, -1 / 3) * (1 + 0.07 * Math.sin(3 * angle + 1) + 0.045 * Math.sin(7 * angle + 2.2) + 0.022 * Math.sin(17 * angle));
  return [390 + c * r, -50 + s * r];
}

const WOODS = `
varying vec3 vP; varying vec4 k; uniform sampler2D uTile;
${AIR_GLSL}
/** Tree tops that stand in front of each other. s is the way along the edge of the woods in metres. */
float tops(float s, float wide, float seed) {
  float best = 0.0;
  for (int i = 0; i < 3; i++) {
    float t = s / wide + float(i) * .37, id = floor(t), z = seed + float(i) * 5.0;
    float f = (fract(t) * 2.0 - 1.0 + (hash(vec2(id, z + 1.0)) - .5) * .5) * (.72 + .5 * hash(vec2(id, z + 2.0)));
    best = max(best, (.55 + .45 * hash(vec2(id, z))) * sqrt(max(0.0, 1.0 - f * f)));
  }
  return best;
}
void main() {
  vec3 to = vP - cameraPosition; float far = length(to); vec3 d = to / far, c;
  float a = 1.0;
  if (k.w < .5) {
    // The roof of the woods, seen from above.
    vec4 t = texture2D(uTile, vP.xz / 610.0, 1.0), m = texture2D(uTile, vP.zx / 1900.0 + .3);
    vec3 n = normalize(vec3((t.b - .5) * 5.0, 1.0, (t.a - .5) * 5.0));
    c = uTree * (.45 + .9 * t.r) * (.65 + .7 * m.g) * (uSunLight * max(dot(n, uSun), 0.0) + uSkyLight * (.5 + .5 * n.y)) * 1.5;
  } else {
    float s = k.x, y = k.y, row = k.w - 1.0;
    float big = textureLod(uTile, vec2(s / 1330.0, .21 + row * .4), 2.0).g, lumps = texture2D(uTile, vec2(s / 96.0, y / 80.0 + row * .3)).g - .5, leaves = texture2D(uTile, vec2(s / 33.0, y / 27.0)).g - .5;
    float top = mix(15.5, 7.0, row) + 9.0 * smoothstep(.30, .70, big) * (.55 + .45 * row) + 4.5 * tops(s, 8.5, row * 20.0 + 2.0) + lumps * 5.0 + leaves * 2.6;
    a = clamp(.5 + (top - y) / max(fwidth(y), .02), 0.0, 1.0) * (row < .5 ? smoothstep(.20, .07, -d.y) : 1.0); // From high above only the edge of the woods is a wall.
    float light = smoothstep(top - 9.0, top, y);
    vec3 n = normalize(vec3(-d.x, .35 + 1.0 * light, -d.z) + vec3(lumps * 2.0, leaves, -lumps * 2.0));
    c = uTree * (.30 + .85 * light) * (1.0 + 1.6 * leaves + .8 * lumps) * (uSunLight * max(dot(n, uSun), 0.0) + uSkyLight * (.4 + .6 * n.y)) * 1.5;
  }
  vec3 haze = mix(uAir, uLow, .45 * uHour);
  c = mix(c, haze, 1.0 - exp(-pow(far / 4600.0, 1.4)));
  gl_FragColor = vec4(shaken(picture(c)), a);
}`;

const HOUSES = `
varying vec3 vP; varying vec3 vN; varying vec3 vTone; varying vec3 vGlow; varying vec2 k;
${AIR_GLSL}
void main() {
  vec3 to = vP - cameraPosition; float far = length(to); vec3 n = normalize(vN), v = -to / far;
  float ribs = mix(1.0, .90 + .10 * sin(k.x * 7.0), (1.0 - smoothstep(.15, .6, fwidth(k.x))) * vGlow.z);
  vec3 c = vTone * ribs * (uSunLight * max(dot(n, uSun), 0.0) + uSkyLight * (.55 + .45 * n.y));
  // Windows and open doors. In the evening somebody has left the light on.
  vec2 pane = abs(fract(k / vec2(2.4, 9.0)) - .5);
  float room = vGlow.x * mix(1.0, step(pane.x, .42), vGlow.y);
  vec3 r = reflect(-v, n);
  c = mix(c, mix(skyLight(r, .02) * .5 + .01, vec3(1.0, .60, .25) * (.75 + .5 * hash(floor(k / vec2(2.4, 9.0)))), uNight), room);
  c = mix(c, uAir, 1.0 - exp(-pow(far / 3600.0, 1.4)));
  gl_FragColor = vec4(shaken(picture(c)), 1.0);
}`;

export class Place {
  constructor(tile, shared) {
    this.group = new THREE.Group();
    this.woods = new THREE.Mesh(new THREE.BufferGeometry(), new THREE.ShaderMaterial({
      uniforms: { ...shared, uTile: tile }, depthTest: false, depthWrite: false, blending: THREE.CustomBlending, blendSrc: THREE.SrcAlphaFactor, blendDst: THREE.OneMinusSrcAlphaFactor, blendSrcAlpha: THREE.OneFactor, // It belongs to the background, so it is drawn before the cars.
      vertexShader: "attribute vec4 way; varying vec3 vP; varying vec4 k; void main(){ k = way; vP = position; gl_Position = projectionMatrix * viewMatrix * vec4(position, 1.0); }",
      fragmentShader: WOODS,
    }));
    this.houses = new THREE.Mesh(new THREE.BufferGeometry(), new THREE.ShaderMaterial({
      uniforms: { ...shared },
      vertexShader: "attribute vec3 tone; attribute vec3 glow; varying vec3 vP; varying vec3 vN; varying vec3 vTone; varying vec3 vGlow; varying vec2 k; void main(){ vP = position; vN = normal; vTone = tone; vGlow = glow; k = uv; gl_Position = projectionMatrix * viewMatrix * vec4(position, 1.0); }",
      fragmentShader: HOUSES,
    }));
    this.woods.renderOrder = -4;
    this.houses.renderOrder = -3;
    for (const m of [this.woods, this.houses]) { m.frustumCulled = false; this.group.add(m); }
    this.setFrame({ ax: 1, az: 0, x: 0, z: 0, long: 200, wide: 34 }); // An event brings the true frame. The programs are built before it, and they depend on what a shape consists of.
  }

  /** Set the woods and the houses around a course. */
  setFrame(frame) {
    for (const { geometry } of [this.woods, this.houses]) geometry.dispose(); // It gives back the memory of the last course.
    const world = (u, v) => [frame.x + frame.ax * u - frame.az * v, frame.z + frame.az * u + frame.ax * v];
    this.#plant(frame, world);
    this.#build(frame, world);
  }

  #plant(frame, world) {
    const [position, way, index] = [[], [], []];
    const ring = Array.from({ length: STEPS + 1 }, (_, i) => edgeAt(frame, i / STEPS * Math.PI * 2));
    const middle = [390, -50];
    const out = (p, by) => [middle[0] + (p[0] - middle[0]) * by, middle[1] + (p[1] - middle[1]) * by];
    const band = (inner, outer, low, high, row) => {
      let s = 0;
      for (let i = 0; i <= STEPS; i++) {
        const [p, q] = [out(ring[i], inner), out(ring[i], outer)];
        if (i) { const o = out(ring[i - 1], inner); s += Math.hypot(p[0] - o[0], p[1] - o[1]); }
        const n = position.length / 3;
        const [a, b] = [world(...p), world(...q)];
        position.push(a[0], low, a[1], b[0], high, b[1]);
        way.push(s, low, 0, row, s, high, 0, row);
        if (i < STEPS) index.push(n, n + 2, n + 1, n + 1, n + 2, n + 3);
      }
    };
    band(1, 9, 11, 11, 0);
    band(1.10, 1.10, 9, 34, 1);
    band(1, 1, 0, 28, 2);
    const g = this.woods.geometry;
    g.setAttribute("position", new THREE.Float32BufferAttribute(position, 3));
    g.setAttribute("way", new THREE.Float32BufferAttribute(way, 4));
    g.setIndex(index);
  }

  #build(frame, world) {
    const [position, normal, uv, tone, glow, index] = [[], [], [], [], [], []];
    const wall = (a, b, c, d, out, color, light = [0, 0, 0]) => { // Four corners in the frame of the course, as (along, up, across).
      const n = position.length / 3;
      const [wide, high] = [Math.hypot(b[0] - a[0], b[1] - a[1], b[2] - a[2]), Math.hypot(d[0] - a[0], d[1] - a[1], d[2] - a[2])];
      for (const [p, k] of [[a, [0, 0]], [b, [wide, 0]], [c, [wide, high]], [d, [0, high]]]) {
        const [x, z] = world(p[0], p[2]);
        position.push(x, p[1], z);
        const [ox, oz] = [frame.ax * out[0] - frame.az * out[2], frame.az * out[0] + frame.ax * out[2]];
        normal.push(ox, out[1], oz);
        uv.push(...k); tone.push(...color); glow.push(...light);
      }
      index.push(n, n + 1, n + 2, n, n + 2, n + 3);
    };
    const box = (u, v, y, lu, lv, h, color, light) => {
      const [a, b, c, d, t] = [u - lu / 2, u + lu / 2, v - lv / 2, v + lv / 2, y + h];
      wall([a, y, d], [b, y, d], [b, t, d], [a, t, d], [0, 0, 1], color, light);
      wall([b, y, c], [a, y, c], [a, t, c], [b, t, c], [0, 0, -1], color, light);
      wall([b, y, d], [b, y, c], [b, t, c], [b, t, d], [1, 0, 0], color, light);
      wall([a, y, c], [a, y, d], [a, t, d], [a, t, c], [-1, 0, 0], color, light);
      wall([a, t, d], [b, t, d], [b, t, c], [a, t, c], [0, 1, 0], color);
    };
    const hangar = (u, v, lu, lv, h, color, open) => {
      const eave = h * 0.62;
      box(u, v, 0, lu, lv, eave, color, [0, 0, 1]);
      const arc = Array.from({ length: 11 }, (_, i) => { const a = i / 10 * Math.PI; return [-Math.cos(a) * lu / 2, eave + Math.sin(a) * (h - eave)]; });
      for (let i = 0; i < 10; i++) {
        const [p, q] = [arc[i], arc[i + 1]];
        const m = (i + 0.5) / 10 * Math.PI, n = [-Math.cos(m) * 0.6, Math.sin(m), 0], l = Math.hypot(...n);
        wall([u + p[0], p[1], v + lv / 2], [u + q[0], q[1], v + lv / 2], [u + q[0], q[1], v - lv / 2], [u + p[0], p[1], v - lv / 2], n.map((e) => e / l), color.map((e) => e * 0.8), [0, 0, 1]);
        wall([u + p[0], eave, v + lv / 2], [u + q[0], eave, v + lv / 2], [u + q[0], q[1], v + lv / 2], [u + p[0], p[1], v + lv / 2], [0, 0, 1], color);
      }
      // The gate looks to the runway and stands open a little.
      const y = eave * 0.94;
      wall([u - lu * 0.42, 0, v + lv / 2 + 0.15], [u + lu * 0.42, 0, v + lv / 2 + 0.15], [u + lu * 0.42, y, v + lv / 2 + 0.15], [u - lu * 0.42, y, v + lv / 2 + 0.15], [0, 0, 1], color.map((e) => e * 0.6), [0, 0, 1]);
      if (open) wall([u - lu * open, 0, v + lv / 2 + 0.3], [u + lu * open * 0.7, 0, v + lv / 2 + 0.3], [u + lu * open * 0.7, y * 0.98, v + lv / 2 + 0.3], [u - lu * open, y * 0.98, v + lv / 2 + 0.3], [0, 0, 1], [0.02, 0.02, 0.02], [1, 0, 0]);
    };
    const line = -(frame.wide + 12 + 84 + 62); // The front of the houses, behind the taxiway and the apron.
    const u = frame.long * 0.35;
    hangar(u - 92, line - 17, 48, 34, 14, [0.34, 0.36, 0.38], 0.16);
    hangar(u - 34, line - 15, 40, 30, 12, [0.42, 0.42, 0.40], 0);
    hangar(u + 14, line - 13, 32, 26, 10, [0.30, 0.33, 0.37], 0.30);
    box(u + 66, line - 8, 0, 46, 14, 4.6, [0.46, 0.45, 0.42], [0, 0, 0]);
    wall([u + 45, 1.0, line - 0.9], [u + 87, 1.0, line - 0.9], [u + 87, 3.0, line - 0.9], [u + 45, 3.0, line - 0.9], [0, 0, 1], [0.05, 0.06, 0.07], [1, 1, 0]);
    box(u + 104, line - 10, 0, 6.4, 6.4, 19, [0.50, 0.49, 0.46], [0, 0, 0]);
    box(u + 104, line - 10, 19, 10.4, 10.4, 0.7, [0.30, 0.30, 0.30], [0, 0, 0]);
    box(u + 104, line - 10, 19.7, 9.2, 9.2, 3.0, [0.05, 0.06, 0.07], [1, 0, 0]);
    box(u + 104, line - 10, 22.7, 10.2, 10.2, 0.6, [0.36, 0.36, 0.36], [0, 0, 0]);
    box(u + 104, line - 10, 23.3, 0.3, 0.3, 6.0, [0.5, 0.2, 0.15], [0, 0, 0]);
    const g = this.houses.geometry;
    for (const [name, list, n] of [["position", position, 3], ["normal", normal, 3], ["uv", uv, 2], ["tone", tone, 3], ["glow", glow, 3]]) g.setAttribute(name, new THREE.Float32BufferAttribute(list, n));
    g.setIndex(index);
  }
}
