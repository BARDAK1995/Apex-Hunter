/** What stands around the airfield. The woods at the edge of the clearing, the tower and the hangars. */
import * as THREE from "three";
import { AIR_GLSL } from "./light.js";
import { SHADE, SHADOWS } from "./ground.js";

const STEPS = 240;
const CLEARING = [390, -50, 690, 330]; // The middle of the clearing in the frame of the course, and how far it reaches beyond the course to each side.

/** The houses around the apron, behind the taxiway. Each one is its middle along and across the course, its length, its depth and its height. There are three hangars, a low house and the tower. */
function housesOf(frame) {
  const [u, line] = [frame.long * 0.35, -(frame.wide + 12 + 84 + 62)]; // The front of the houses.
  return [[u - 92, line - 17, 48, 34, 12], [u - 34, line - 15, 40, 30, 10.5], [u + 14, line - 13, 32, 26, 9], [u + 66, line - 8, 46, 14, 4.6], [u + 104, line - 10, 6.4, 6.4, 23]];
}

/** How far the edge of the clearing is from its middle, in a direction (c, s) in the frame of the course. */
const reachAt = (frame, c, s) => Math.pow(Math.abs(c / (frame.long + CLEARING[2])) ** 3 + Math.abs(s / (frame.wide + CLEARING[3])) ** 3, -1 / 3);

/** The edge of the woods at an angle, in the frame of the course. It leaves room for the runway and its far end. */
function edgeAt(frame, angle) {
  const [c, s] = [Math.cos(angle), Math.sin(angle)];
  const r = reachAt(frame, c, s) * (1 + 0.07 * Math.sin(3 * angle + 1) + 0.045 * Math.sin(7 * angle + 2.2) + 0.022 * Math.sin(17 * angle));
  return [CLEARING[0] + c * r, CLEARING[1] + s * r];
}

/**
 * The shadows of the woods and of the houses. They lie away from the sun, or at night away from the moon, and they get softer on their way. Each shape covers only the ground that its shadow can reach.
 * A place is (along, end, across) in the frame of the course, where `end` is 0 at the thing itself and 1 at the tip of its shadow. A house is its side, half of its length, half of its depth and its height.
 */
const SHADES = {
  vertexShader: `
    attribute vec4 house; varying vec2 q; varying vec3 way; varying vec4 k; uniform vec2 uFall; uniform vec4 uFrame;
    void main() {
      vec2 to = -vec2(dot(uFall, uFrame.xy), dot(uFall, vec2(-uFrame.y, uFrame.x)));
      way = vec3(normalize(to), length(to)); // The way to the sun, and the length of a shadow for each metre of height.
      vec2 aside = vec2(-way.y, way.x), size = vec2(dot(abs(aside), house.yz), dot(abs(way.xy), house.yz)); // Half of the width and half of the depth, as the sun sees them.
      float tall = house.w > 0.0 ? house.w : 35.0, from = mix(-size.y, size.y + 1.06 * way.z * tall, position.y);
      k = vec4(house.x * (size.x + 3.0), from - size.y, size.x, house.w);
      q = position.xz + aside * k.x - way.xy * from;
      gl_Position = projectionMatrix * viewMatrix * vec4(uFrame.z + uFrame.x * q.x - uFrame.y * q.y, 0.0, uFrame.w + uFrame.y * q.x + uFrame.x * q.y, 1.0);
    }`,
  fragmentShader: `
    varying vec2 q; varying vec3 way; varying vec4 k; uniform sampler2D uTile; uniform vec4 uClearing;
    void main() {
      float lit, pixel = length(fwidth(q));
      if (k.w > 0.0) {
        float beside = abs(k.x), tip = k.w * (.62 + .38 * sqrt(max(0.0, 1.0 - k.x * k.x / (k.z * k.z)))), soft = .15 + .006 * max(k.y, 0.0) + .5 * pixel; // The roofs are round.
        lit = 1.0 - smoothstep(soft, -soft, beside - k.z) * smoothstep(1.06, .92, max(k.y, 0.0) / way.z / tip);
      } else {
        float tall = 8.0 + 27.0 * textureLod(uTile, vec2(dot(q, vec2(-way.y, way.x)) / 330.0, .37), 2.0).g; // The height of the trees changes along the edge.
        vec2 e = abs(q + way.xy * way.z * tall - uClearing.xy) / uClearing.zw;
        lit = 1.0 - smoothstep(-.09, .09, dot(e * e, e) - 1.0);
      }
      gl_FragColor = vec4(lit, 1.0, 1.0, 1.0);
    }`,
};

const WOODS = `
varying vec3 vP; varying vec4 k;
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
    c += uSunLight * vec3(.9, .8, .4) * pow(max(dot(d, uSun), 0.0), 60.0) * light * light * .09; // Before the sun the light comes through the leaves of the tree tops.
  }
  c = mix(c, mix(hazeTo(d), uLow, .45 * uDay), 1.0 - exp(-pow(far / 4600.0, 1.4)));
  gl_FragColor = vec4(shaken(picture(c)), a);
}`;

const HOUSES = `
varying vec3 vP; varying vec3 vN; varying vec3 vTone; varying vec4 vGlow; varying vec2 k;
${AIR_GLSL}
void main() {
  vec3 to = vP - cameraPosition; float far = length(to); vec3 n = normalize(vN), v = -to / far;
  float ribs = mix(1.0, .90 + .10 * sin(k.x * 7.0), (1.0 - smoothstep(.15, .6, fwidth(k.x))) * vGlow.z);
  vec3 c = vTone * ribs * (uSunLight * max(dot(n, uSun), 0.0) + uSkyLight * (.55 + .45 * n.y));
  // After the sunset lamps shine down on the fronts of the hangars.
  if (uNight > .6 && vGlow.w < 9e4) {
    float beside = (fract(vGlow.w / 12.0) - .5) * 12.0, below = 6.3 - vP.y;
    c += smoothstep(.6, 1.0, uNight) * vec3(1.0, .66, .34) * (vTone * smoothstep(-.2, .7, below) * exp(-beside * beside / (.8 + .45 * below * below)) / (1.0 + .10 * below * below) * 1.3 + exp(-(beside * beside + below * below) * 4.0));
  }
  // Windows and open doors. In the evening somebody has left the light on. Through a door one sees the things that stand in the hangar.
  float pane = abs(fract(k.x / 2.4) - .5), room = vGlow.x * mix(1.0, step(pane, .42), vGlow.y);
  float inside = (.35 + .85 * smoothstep(.0, 3.6, k.y)) * (1.0 - .55 * smoothstep(4.4, 6.8, k.y)) * mix(.30, 1.0, smoothstep(-.1, .1, k.y - .5 - 2.4 * hash(vec2(floor(k.x / 1.7), 3.0))));
  vec3 r = reflect(-v, n);
  c = mix(c, mix(skyLight(r, .02) * .5 + .01, vec3(1.0, .60, .25) * mix(inside, .75 + .5 * hash(vec2(floor(k.x / 2.4), 0.0)), vGlow.y), uNight), room);
  c = mix(c, hazeTo(-v), 1.0 - exp(-pow(far / 3600.0, 1.4)));
  gl_FragColor = vec4(shaken(picture(c)), 1.0);
}`;

export class Place {
  constructor(shared) {
    this.group = new THREE.Group();
    this.woods = new THREE.Mesh(new THREE.BufferGeometry(), new THREE.ShaderMaterial({
      uniforms: shared, depthWrite: false, blending: THREE.CustomBlending, blendSrc: THREE.SrcAlphaFactor, blendDst: THREE.OneMinusSrcAlphaFactor, blendSrcAlpha: THREE.OneFactor, // It belongs to the background, so it is drawn before everything that is translucent.
      vertexShader: "attribute vec4 way; varying vec3 vP; varying vec4 k; void main(){ k = way; vP = position; gl_Position = projectionMatrix * viewMatrix * vec4(position, 1.0); }",
      fragmentShader: WOODS,
    }));
    this.houses = new THREE.Mesh(new THREE.BufferGeometry(), new THREE.ShaderMaterial({
      uniforms: shared,
      vertexShader: "attribute vec3 away; attribute vec3 tone; attribute vec4 glow; varying vec3 vP; varying vec3 vN; varying vec3 vTone; varying vec4 vGlow; varying vec2 k; void main(){ vP = position; vN = away; vTone = tone; vGlow = glow; k = uv; gl_Position = projectionMatrix * viewMatrix * vec4(position, 1.0); }",
      fragmentShader: HOUSES,
    }));
    this.shades = new THREE.Mesh(new THREE.BufferGeometry(), new THREE.ShaderMaterial({ uniforms: { ...shared, uFrame: { value: new THREE.Vector4() }, uClearing: { value: new THREE.Vector4() } }, side: THREE.DoubleSide, ...SHADE, ...SHADES }));
    this.shades.layers.set(SHADOWS);
    // The lamps of the airfield come on after the sunset. They stand along the edges of the runway and in the middle of the taxiway, and a far one never gets smaller than a few pixels.
    this.lamps = new THREE.Points(new THREE.BufferGeometry(), new THREE.ShaderMaterial({
      uniforms: shared, transparent: true, depthWrite: false, blending: THREE.AdditiveBlending,
      vertexShader: `
        attribute vec3 tint; varying vec3 c; varying float near; uniform vec2 uPixels; uniform float uScale, uNight;
        void main() {
          gl_Position = projectionMatrix * viewMatrix * vec4(position, 1.0);
          float size = 1.7 * projectionMatrix[1][1] * uPixels.y / max(gl_Position.w, .1), least = 7.0 * uScale;
          near = smoothstep(1.0, 4.0, size / least); gl_PointSize = max(size, least);
          c = tint * smoothstep(.6, 1.0, uNight) * mix(sqrt(min(1.0, size / least)), 1.0, near);
          if (uNight < .61) gl_Position = vec4(2.0, 2.0, 2.0, 1.0);
        }`,
      fragmentShader: "varying vec3 c; varying float near; void main(){ float d = length(gl_PointCoord - .5) * 2.0; gl_FragColor = vec4(c * (.9 * exp(-d * d * mix(30.0, 160.0, near)) + .30 * pow(max(0.0, 1.0 - d), 3.0)), 1.0); }",
    }));
    this.lamps.layers.enable(1); // The damp road mirrors them.
    this.lamps.renderOrder = -8;
    this.woods.renderOrder = 12;
    this.houses.renderOrder = 2;
    for (const m of [this.woods, this.houses, this.shades, this.lamps]) { m.frustumCulled = false; this.group.add(m); }
  }

  /** Set the woods and the houses around a course. */
  setFrame(frame) {
    for (const { geometry } of [this.woods, this.houses, this.shades, this.lamps]) geometry.dispose(); // It gives back the memory of the last course.
    const world = (u, v) => [frame.x + frame.ax * u - frame.az * v, frame.z + frame.az * u + frame.ax * v];
    this.#plant(frame, world);
    this.#build(frame, world);
    this.#shade(frame);
    const [position, tint] = [[], []], [L, W] = [frame.long, frame.wide + 12]; // Half of the length of the course and half of the width of the runway.
    const row = (from, to, v, color) => { for (let u = Math.ceil(from / 30) * 30; u <= to; u += 30) { const [x, z] = world(u, v); position.push(x, 0.3, z); tint.push(...color); } };
    for (const side of [-1, 1]) row(-L - 65, L + 845, side * (W - 1.2), [1, 0.74, 0.44]);
    row(-L - 140, L + 780, -W - 84, [0.22, 0.9, 0.5]);
    this.lamps.geometry.setAttribute("position", new THREE.Float32BufferAttribute(position, 3));
    this.lamps.geometry.setAttribute("tint", new THREE.Float32BufferAttribute(tint, 3));
  }

  #shade(frame) {
    const [u, v, long, wide] = CLEARING, { uFrame, uClearing } = this.shades.material.uniforms;
    uFrame.value.set(frame.ax, frame.az, frame.x, frame.z);
    uClearing.value.set(u, v, frame.long + long, frame.wide + wide);
    const [position, house, index] = [[], [], []];
    const strip = () => { const n = position.length / 3; index.push(n, n + 1, n + 2, n + 1, n + 2, n + 3); };
    for (let i = 0; i <= 72; i++) {
      const [c, s] = [Math.cos(i / 36 * Math.PI), Math.sin(i / 36 * Math.PI)], r = reachAt(frame, c, s);
      if (i < 72) strip();
      for (const end of [0, 1]) { position.push(u + c * r * (1.06 - 0.12 * end), end, v + s * r * (1.06 - 0.12 * end)); house.push(0, 0, 0, 0); } // The edge of this shadow is soft, so the strip is wider.
    }
    for (const [along, across, length, depth, height] of housesOf(frame)) {
      strip();
      for (const side of [-1, 1]) for (const end of [0, 1]) { position.push(along, end, across); house.push(side, length / 2, depth / 2, height); }
    }
    const g = this.shades.geometry;
    g.setAttribute("position", new THREE.Float32BufferAttribute(position, 3));
    g.setAttribute("house", new THREE.Float32BufferAttribute(house, 4));
    g.setIndex(index);
  }

  #plant(frame, world) {
    const [position, way, index] = [[], [], []];
    const ring = Array.from({ length: STEPS + 1 }, (_, i) => edgeAt(frame, i / STEPS * Math.PI * 2));
    const middle = CLEARING;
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
    band(1.10, 1.10, 9, 29, 1);
    band(1, 1, 0, 24.5, 2);
    const g = this.woods.geometry;
    g.setAttribute("position", new THREE.Float32BufferAttribute(position, 3));
    g.setAttribute("way", new THREE.Float32BufferAttribute(way, 4));
    g.setIndex(index);
  }

  #build(frame, world) {
    const [position, away, uv, tone, glow, index] = [[], [], [], [], [], []];
    /** Four corners in the frame of the course, as (along, up, across). `light` says whether there is a room behind the wall, whether it has windows, whether it has ribs, and whether lamps shine on its front. */
    const wall = (a, b, c, d, out, color, light = [0, 0, 0]) => {
      const n = position.length / 3;
      const [wide, high] = [Math.hypot(b[0] - a[0], b[1] - a[1], b[2] - a[2]), Math.hypot(d[0] - a[0], d[1] - a[1], d[2] - a[2])];
      for (const [p, k] of [[a, [0, 0]], [b, [wide, 0]], [c, [wide, high]], [d, [0, high]]]) {
        const [x, z] = world(p[0], p[2]);
        position.push(x, p[1], z);
        const [ox, oz] = [frame.ax * out[0] - frame.az * out[2], frame.az * out[0] + frame.ax * out[2]];
        away.push(ox, out[1], oz);
        uv.push(...k); tone.push(...color); glow.push(light[0], light[1], light[2], light[3] && out[2] > 0.5 ? p[0] : 1e5);
      }
      index.push(n, n + 1, n + 2, n, n + 2, n + 3);
    };
    const box = (u, v, lu, lv, h, color, light, y = 0) => {
      const [a, b, c, d, t] = [u - lu / 2, u + lu / 2, v - lv / 2, v + lv / 2, y + h];
      wall([a, y, d], [b, y, d], [b, t, d], [a, t, d], [0, 0, 1], color, light);
      wall([b, y, c], [a, y, c], [a, t, c], [b, t, c], [0, 0, -1], color, light);
      wall([b, y, d], [b, y, c], [b, t, c], [b, t, d], [1, 0, 0], color, light);
      wall([a, y, c], [a, y, d], [a, t, d], [a, t, c], [-1, 0, 0], color, light);
      wall([a, t, d], [b, t, d], [b, t, c], [a, t, c], [0, 1, 0], color);
    };
    const hangar = (u, v, lu, lv, h, color, open) => {
      const eave = h * 0.62;
      box(u, v, lu, lv, eave, color, [0, 0, 1, 1]);
      const arc = Array.from({ length: 11 }, (_, i) => { const a = i / 10 * Math.PI; return [-Math.cos(a) * lu / 2, eave + Math.sin(a) * (h - eave)]; });
      for (let i = 0; i < 10; i++) {
        const [p, q] = [arc[i], arc[i + 1]];
        const m = (i + 0.5) / 10 * Math.PI, n = [-Math.cos(m) * 0.6, Math.sin(m), 0], l = Math.hypot(...n);
        wall([u + p[0], p[1], v + lv / 2], [u + q[0], q[1], v + lv / 2], [u + q[0], q[1], v - lv / 2], [u + p[0], p[1], v - lv / 2], n.map((e) => e / l), color.map((e) => e * 0.8), [0, 0, 1]);
        wall([u + p[0], eave, v + lv / 2], [u + q[0], eave, v + lv / 2], [u + q[0], q[1], v + lv / 2], [u + p[0], p[1], v + lv / 2], [0, 0, 1], color, [0, 0, 0, 1]);
      }
      // The gate looks to the runway and stands open a little.
      const y = eave * 0.94;
      wall([u - lu * 0.42, 0, v + lv / 2 + 0.15], [u + lu * 0.42, 0, v + lv / 2 + 0.15], [u + lu * 0.42, y, v + lv / 2 + 0.15], [u - lu * 0.42, y, v + lv / 2 + 0.15], [0, 0, 1], color.map((e) => e * 0.6), [0, 0, 1, 1]);
      if (open) wall([u - lu * open, 0, v + lv / 2 + 0.3], [u + lu * open * 0.7, 0, v + lv / 2 + 0.3], [u + lu * open * 0.7, y * 0.98, v + lv / 2 + 0.3], [u - lu * open, y * 0.98, v + lv / 2 + 0.3], [0, 0, 1], [0.02, 0.02, 0.02], [1, 0, 0]);
    };
    const [first, second, third, low, tower] = housesOf(frame);
    hangar(...first, [0.34, 0.36, 0.38], 0.16);
    hangar(...second, [0.42, 0.42, 0.40], 0);
    hangar(...third, [0.30, 0.33, 0.37], 0.30);
    box(...low, [0.46, 0.45, 0.42]);
    const [a, b, front] = [low[0] - 21, low[0] + 21, low[1] + low[3] / 2 + 0.1];
    wall([a, 1, front], [b, 1, front], [b, 3, front], [a, 3, front], [0, 0, 1], [0.05, 0.06, 0.07], [1, 1, 0]); // Its row of windows.
    const [u, v, wide] = tower;
    box(u, v, wide, wide, 19, [0.50, 0.49, 0.46]);
    box(u, v, 10.4, 10.4, 0.7, [0.30, 0.30, 0.30], undefined, 19);
    box(u, v, 9.2, 9.2, 3.0, [0.05, 0.06, 0.07], [1, 0, 0], 19.7);
    box(u, v, 10.2, 10.2, 0.6, [0.36, 0.36, 0.36], undefined, 22.7);
    box(u, v, 0.3, 0.3, 6.0, [0.5, 0.2, 0.15], undefined, 23.3);
    const g = this.houses.geometry;
    for (const [name, list, n] of [["position", position, 3], ["away", away, 3], ["uv", uv, 2], ["tone", tone, 3], ["glow", glow, 4]]) g.setAttribute(name, new THREE.Float32BufferAttribute(list, n));
    g.setIndex(index);
  }
}
