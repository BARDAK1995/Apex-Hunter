/** The airfield under the course. A runway with worn paint, slabs, tar and the rubber of all recorded wheels, and the grass around it. */
import * as THREE from "three";
import { AIR, AIR_GLSL } from "./light.js";
import { AXLES, TRACK } from "./solid.js";

export const FINE = matchMedia("(min-width: 900px)").matches && !matchMedia("(pointer: coarse)").matches; // A PC gets larger textures and finer shapes.
export const LIGHTS = 2; // The two chosen cars carry headlights that light the ground and the cones.
export const REACH = 6000; // The ground ends this many metres from the origin, and the camera sees as far.

/** A texture that the graphics card paints. */
export const canvasOf = (width, height, options) => new THREE.WebGLRenderTarget(width, height, { depthBuffer: false, generateMipmaps: true, minFilter: THREE.LinearMipmapLinearFilter, anisotropy: FINE ? 8 : 4, ...options });
export const EYE = new THREE.Camera(); // It looks at a texture straight from the front, so the corners of a shape go from -1 to 1 over it.

/** Paint a shape on a texture. */
export function paintOn(renderer, target, shape, material) {
  const mesh = new THREE.Mesh(shape, material);
  mesh.frustumCulled = false;
  renderer.setRenderTarget(target);
  renderer.render(mesh, EYE);
  renderer.setRenderTarget(null);
  shape.dispose();
}

/** A tile of stones that repeats. Red is the brightness of the stones, green is a soft mottling, blue and alpha are the slope of the surface. */
const TILE = `
varying vec2 k;
float hash(vec2 p) { vec3 q = fract(vec3(p.xyx) * .1031); q += dot(q, q.yzx + 33.33); return fract((q.x + q.y) * q.z); }
float soft(vec2 p, float n, float seed) {
  p *= n; vec2 i = floor(p), f = fract(p); f = f * f * (3.0 - 2.0 * f);
  #define H(a) hash(mod(i + a, n) + seed)
  return mix(mix(H(vec2(0, 0)), H(vec2(1, 0)), f.x), mix(H(vec2(0, 1)), H(vec2(1, 1)), f.x), f.y);
}
/** Round stones in a dark binder. */
vec2 stones(vec2 p, float n) {
  p *= n; vec2 i = floor(p), f = fract(p); vec2 best = vec2(9.0, 0.0);
  for (int y = -1; y <= 1; y++) for (int x = -1; x <= 1; x++) {
    vec2 c = vec2(x, y), id = mod(i + c, n); float r = hash(id + 3.1);
    float d = length(c + .15 + .7 * vec2(hash(id), hash(id + 17.7)) - f) / mix(.55, 1.05, r);
    if (d < best.x) best = vec2(d, hash(id + 41.0));
  }
  return best;
}
/** The height of the surface and the brightness of the stone. */
vec2 surface(vec2 p) {
  vec2 a = stones(p, 256.0), b = stones(p + .013, 150.0);
  float small = 1.0 - smoothstep(.22, .80, a.x), large = 1.0 - smoothstep(.22, .74, b.x);
  float tone = mix(.22, mix(.30, .82, pow(a.y, 1.7)), small);
  tone = mix(tone, mix(.30, .98, hash(vec2(b.y * 91.0, 7.0))), large * step(.80, b.y));
  return vec2(.5 * small * (.5 + .5 * a.y) + .3 * large * b.y + .2 * soft(p, 64.0, 5.0), tone);
}
void main() {
  float e = 1.0 / 512.0; vec2 h = surface(k);
  vec2 slope = vec2(h.x - surface(k + vec2(e, 0)).x, h.x - surface(k + vec2(0, e)).x);
  float m = soft(k, 4.0, 1.0) * .34 + soft(k, 9.0, 2.0) * .27 + soft(k, 21.0, 3.0) * .22 + soft(k, 47.0, 4.0) * .17;
  gl_FragColor = vec4(h.y, m, .5 + slope * .9);
}`;

/** The frame of a course. Its first axis runs along the course from the start to the far end, and the second one points to the right of it. */
function frameOf(event) {
  const points = event.course.points;
  const [cx, cz] = [0, 1].map((i) => points.reduce((s, p) => s + p[i], 0) / points.length);
  let [xx, xz, zz] = [0, 0, 0];
  for (const [x, z] of points) { xx += (x - cx) ** 2; xz += (x - cx) * (z - cz); zz += (z - cz) ** 2; }
  const turn = Math.atan2(2 * xz, xx - zz) / 2;
  let [ax, az] = [Math.cos(turn), Math.sin(turn)];
  if ((points[0][0] - cx) * ax + (points[0][1] - cz) * az > 0) [ax, az] = [-ax, -az];
  const all = [...points, ...event.cones.map((c) => [c.x, c.z])].map(([x, z]) => [x * ax + z * az, -x * az + z * ax]);
  const [u0, u1, v0, v1] = [0, 1].flatMap((i) => [Math.min(...all.map((p) => p[i])), Math.max(...all.map((p) => p[i]))]);
  const [u, v] = [(u0 + u1) / 2, (v0 + v1) / 2];
  return { ax, az, x: u * ax - v * az, z: u * az + v * ax, long: (u1 - u0) / 2, wide: (v1 - v0) / 2 };
}

const RUBBER = {
  depthTest: false, depthWrite: false, side: THREE.DoubleSide, transparent: true, blending: THREE.CustomBlending, blendSrc: THREE.OneMinusDstColorFactor, blendDst: THREE.OneFactor,
  vertexShader: "attribute float across; attribute vec2 strength; varying float a; varying vec2 s; void main(){ a = across; s = strength; gl_Position = vec4(position.xy, 0.0, 1.0); }",
  fragmentShader: "varying float a; varying vec2 s; void main(){ float e = abs(a); gl_FragColor = vec4(s.x * smoothstep(1.0, .72, e) * (.72 + .28 * e), s.y * pow(1.0 - e * e, 1.5), 0.0, 1.0); }",
};
const TYRES = [...AXLES.flatMap((axle) => [-1, 1].map((side) => [axle, side, 0.115])), [0, 0, 2.6]]; // The place, the side and half of the width. The last one is the lane of the whole car.
const STRIP = [-2, -1, 0, -1, 1, 0]; // The two triangles between the last two corners and the next two.

/**
 * The rubber of all wheels of all runs, as ribbons on a texture that reaches `long` and `wide` metres to each side of the middle.
 * A tyre that carries and slides more leaves more. Red is the rubber and green is the lane that all cars have swept.
 */
function rubberOf(tracks, frame, long, wide) {
  const room = tracks.reduce((n, { x }) => n + x.length, 0) * TYRES.length * 2;
  const [position, across, strength, index] = [new Float32Array(room * 3), new Float32Array(room), new Float32Array(room * 2), new Uint32Array(room * 3)];
  const share = 1.7 / Math.sqrt(tracks.length + 1);
  let [corners, used] = [0, 0]; // How many corners there are, and how many numbers of the index.
  for (const { x, z, h, replay: { lat_g, lon_g } } of tracks) {
    const [sin, cos, load] = [0, 1, 2].map(() => new Float64Array(x.length)); // All tyres of a car share them.
    for (let i = 0; i < x.length; i++) { sin[i] = Math.sin(h[i]); cos[i] = Math.cos(h[i]); load[i] = Math.min(1.3, Math.sqrt(lat_g[i] ** 2 + lon_g[i] ** 2)); }
    for (const [axle, side, half] of TYRES) {
      let [lastX, lastZ] = [Infinity, Infinity];
      for (let i = 0; i < x.length; i++) {
        const s = sin[i], c = cos[i], atX = x[i] + s * axle + c * side * TRACK, atZ = z[i] - c * axle + s * side * TRACK;
        if ((atX - lastX) ** 2 + (atZ - lastZ) ** 2 < 0.12 ** 2) continue;
        const work = load[i] * Math.max(0.2, 1 - 0.55 * lat_g[i] * side) * (axle > 0 ? 1 - 0.3 * lon_g[i] : 1 + 0.3 * lon_g[i]);
        const dark = side ? Math.min(0.8, share * (0.05 + 0.42 * work * work)) : 0.5 * share;
        if (lastX < Infinity) for (let k = 0; k < 6; k++) index[used++] = corners + STRIP[k];
        for (let edge = -1; edge < 2; edge += 2) {
          const dx = atX + c * half * edge - frame.x, dz = atZ + s * half * edge - frame.z;
          position[corners * 3] = (dx * frame.ax + dz * frame.az) / long;
          position[corners * 3 + 1] = (dz * frame.ax - dx * frame.az) / wide;
          across[corners] = edge;
          strength[corners * 2 + (side ? 0 : 1)] = dark;
          corners++;
        }
        lastX = atX; lastZ = atZ;
      }
    }
  }
  const g = new THREE.BufferGeometry().setIndex(new THREE.BufferAttribute(index.subarray(0, used), 1));
  for (const [name, list, n] of [["position", position, 3], ["across", across, 1], ["strength", strength, 2]]) g.setAttribute(name, new THREE.BufferAttribute(list.subarray(0, corners * n), n));
  return g;
}

/** The light of the headlights on a point at `p` (x, z). Outside of the borders it is 0, or so weak that no picture shows it. */
export const HEADLIGHTS = `
uniform vec4 uLamp[${LIGHTS}];
uniform vec4 uLampColor[${LIGHTS}];
float beam(vec4 lamp, vec2 p) {
  vec2 to = p - lamp.xy; float light = 0.0;
  float along = dot(to, lamp.zw), across = dot(to, vec2(-lamp.w, lamp.z)), spread = .55 + max(along, 0.0) * .34;
  if (along > -.1 && along < 46.0 && abs(across) < 3.6 * spread) {
    float side = exp(-pow(abs(across) / spread, 2.4)), twin = .82 + .18 * cos(clamp(across / spread, -1.0, 1.0) * 5.2);
    light = smoothstep(-.1, 1.7, along) * side * twin * 26.0 / (26.0 + along * along * .16) * smoothstep(46.0, 16.0, along);
  }
  return light;
}`;

/**
 * How a shadow is drawn. All shadows on the ground are drawn into a picture of their own, and the ground takes from there how much light is left.
 * Red is the light of the sun, green is the light of the sky, and blue is the light of the headlights.
 */
export const SHADOWS = 2; // The layer of the things that are drawn into this picture.
export const SHADE = { transparent: true, depthTest: false, depthWrite: false, blending: THREE.CustomBlending, blendSrc: THREE.ZeroFactor, blendDst: THREE.SrcColorFactor };

const GROUND = `
varying vec3 vP;
uniform sampler2D uWear, uMirror, uShades; uniform vec4 uFrame; uniform vec4 uCourse; uniform vec2 uPixels; uniform float uMirrored;
${AIR_GLSL} ${HEADLIGHTS}
/** A line that never gets thinner than a pixel. It gets fainter instead. d is the distance, w half of the width and f the size of a pixel. */
float line(float d, float w, float f) { return clamp((w - abs(d)) / f + .5, 0.0, 1.0) * min(1.0, 2.0 * w / f); }
float box(vec2 p, vec2 h) { vec2 d = abs(p) - h; return length(max(d, 0.0)) + min(max(d.x, d.y), 0.0); }
float inside(float d, float f) { return clamp(.5 - d / f, 0.0, 1.0); }
/** Two areas that flow into each other with a round corner. */
float join(float a, float b, float k) { float h = max(k - abs(a - b), 0.0) / k; return min(a, b) - h * h * k * .25; }
void main() {
  vec3 to = cameraPosition - vP; float far = length(to); vec3 v = to / far; vec2 p = vP.xz;
  vec2 q = vec2(dot(p - uFrame.zw, uFrame.xy), dot(p - uFrame.zw, vec2(-uFrame.y, uFrame.x)));
  vec2 qx = dFdx(q), qy = dFdy(q), px = abs(qx) + abs(qy) + 1e-4; float pixel = max(px.x, px.y);
  float grown = log2(float(textureSize(uTile, 0).x)); // How often the picture of the stones can be halved. A soft look into it says itself how fine it is, which costs less.
  vec4 a = texture2D(uTile, p / 2.3), b = texture2D(uTile, p.yx / 14.0 + .37), m = textureLod(uTile, p / 83.0, grown + log2(pixel / 83.0)), l = textureLod(uTile, p.yx / 420.0 + .2, grown + log2(pixel / 420.0));
  float L = uCourse.x, W = uCourse.y + 12.0; // Half of the length of the course and half of the width of the runway.

  // Where the pavement is. The runway ends behind the start and goes on far beyond the other end. A taxiway runs beside it.
  float runway = box(q - vec2(390.0, 0.0), vec2(L + 455.0, W)), edge = runway;
  if (q.y < 1.0 + 2.0 * pixel - W) {
    float link = min(box(q + vec2(L * .52, W + 40.0), vec2(10.5, 60.0)), box(q + vec2(-L * .78, W + 40.0), vec2(10.5, 60.0)));
    float taxi = box(q + vec2(-320.0, W + 84.0), vec2(L + 460.0, 11.5));
    float apron = box(q + vec2(-L * .35, W + 126.0), vec2(136.0, 37.0)); // In front of the hangars.
    edge = join(join(join(runway, link, 26.0), taxi, 26.0), apron, 20.0);
  }
  edge += (b.g - .5) * .5 * smoothstep(1.0, .1, pixel);
  float grass = 1.0 - inside(edge, max(pixel, .12));

  // The joints of the slabs. They also take a little shine from the grass.
  vec2 size = vec2(7.5, 6.1), in_ = (fract(q / size) - .5) * size;
  float wander = (b.g - .5) * .05;
  float joint = max(line(size.y * .5 - abs(in_.y) + wander, .017, px.y), line(size.x * .5 - abs(in_.x) + wander, .014, px.x)) * .85;

  // The rubber of the day. To read a texture the graphics card compares neighbours, so this stands outside of the branches.
  vec2 at = vec2(q.x / uCourse.z, q.y / uCourse.w) * .5 + .5;
  vec2 wear = all(lessThan(abs(at - .5), vec2(.5))) ? texture2D(uWear, at).rg : vec2(0.0);
  float rubber = clamp(wear.x * (.55 + .9 * a.r), 0.0, 1.0);

  vec3 skin = vec3(0.0);
  if (edge < 2.0 * pixel + .6) { // The pavement and two pixels around it, so that a stone and its neighbours always take the same way.
    // The slabs. Each one has its own tone, and a few were laid later.
    vec2 cell = floor(q / size);
    float seen = 1.0 - smoothstep(.8, 3.2, pixel);
    float one = hash(cell), later = step(.94, fract(one * 91.7));
    float tone = 1.0 + ((one - .5) * .15 - later * .17) * seen;
    // Long streaks where aircraft have touched down for years.
    float streak = textureLod(uTile, vec2(q.x / 260.0, q.y / 11.0), grown + log2(px.y / 18.0)).g * .5 + textureLod(uTile, vec2(q.x / 170.0, q.y / 4.7 + .3), grown + log2(px.y / 8.0)).g * .5;
    tone *= 1.0 + (fract(floor(q.y / 12.2) * .618 + .27) - .5) * .10 * (1.0 - smoothstep(2.0, 7.0, px.y));
    tone *= (.76 + .48 * m.g) * (.80 + .40 * l.g) * (.88 + .24 * b.g) * (.84 + .38 * b.r) * (.42 + 1.36 * a.r);
    tone *= 1.0 - .42 * smoothstep(.42, .72, streak) * smoothstep(W * .75, W * .2, abs(q.y)) * (1.0 - smoothstep(1.0, 4.0, px.y));
    skin = vec3(.121, .118, .113) * tone * mix(vec3(1.03, 1.0, .96), vec3(.98, 1.0, 1.02), l.g);

    // The tar in the joints, and cracks that somebody has sealed.
    float bay = q.x / 27.0, k = floor(bay);
    // The way of a joint is only looked up where it can pass.
    float seam = (fract(bay) - .5) * 27.0, tar = 0.0;
    if (abs(seam) < 3.2 + px.x && fract(k * .618 + .4) > .30) tar = line(seam + (textureLod(uTile, vec2(q.y / 71.0, k * .173 + .05), 3.0).g - .5) * 6.0 + wander * 4.0, .022 + .05 * m.g * b.g, px.x);
    float row = q.y / 15.0, r = floor(row), crack = (fract(row) - .5) * 15.0;
    if (abs(crack) < 3.2 + px.y && fract(r * .618 + .1) > .42) {
      float sealed = line(crack + (textureLod(uTile, vec2(q.x / 97.0, r * .31 + .4), 3.0).g - .5) * 6.0 + wander * 4.0, .020 + .04 * m.g * b.g, px.y);
      if (sealed > 0.0) tar = max(tar, sealed * smoothstep(.40, .47, textureGrad(uTile, vec2(q.x / 160.0, r * .17), vec2(qx.x / 160.0, 0.0), vec2(qy.x / 160.0, 0.0)).g));
    }
    skin = mix(skin, vec3(.020, .021, .023), max(joint * .8, tar * .94));

    // Old white paint. The edges of the runway, the bars at its beginning, and two wide blocks.
    float paint = line(abs(q.y) - W + 3.2, .45, px.y) * inside(runway + 2.4, 1.0), begin = q.x + L;
    if (abs(begin - 21.5) < 75.0 + 2.0 * px.x) {
      float bar = line(abs(fract(q.y / 3.8) - .5) * 3.8, .85, px.y) * inside(abs(begin + 37.0) - 15.0, px.x) * inside(abs(abs(q.y) - W * .5 - .6) - W * .5 + 7.5, px.y);
      float block = inside(box(vec2(begin - 72.0, abs(q.y) - 10.5), vec2(23.0, 3.4)), max(px.x, px.y));
      paint = max(paint, max(bar, block * .80));
    }
    float worn = smoothstep(.20, .62, b.r * .52 + a.r * .30 + (m.g - .5) * .7 + (b.g - .5) * .5) * (1.0 - .45 * smoothstep(.40, .66, streak));
    paint *= mix(.06, .80, worn) * (1.0 - .8 * max(joint, tar));
    skin = mix(skin, vec3(.50, .50, .475) * (.62 + .7 * a.r), paint);

    skin *= (1.0 - .82 * rubber) * (1.0 - .15 * wear.y);
  }
  if (grass > 0.0) {
    // Dry grass of the late season, cut in stripes along the runway.
    float cut = clamp(sin(q.y * .21) * 5.0, -1.0, 1.0) * (1.0 - smoothstep(2.0, 6.0, px.y)) * smoothstep(150.0, 60.0, edge);
    vec3 field = mix(vec3(.074, .088, .034), vec3(.122, .114, .055), smoothstep(.25, .75, m.g * .5 + l.g * .5)) * (1.0 + .085 * cut) * (.74 + .52 * b.r) * (.60 + .80 * a.r) * (.80 + .40 * b.g);
    field = mix(vec3(.135, .115, .085) * (.6 + .8 * a.r), field, smoothstep(.05, .75, edge + (a.g - .5) * .5)); // Bare earth beside the pavement.
    skin = mix(skin, field, grass);
  }

  // Light. A low sun lights the sides of the stones, and the upright blades of the grass catch even more of it. Towards the sun all of this is brighter, and there the light comes through the grass.
  vec3 left = texture2D(uShades, gl_FragCoord.xy / uPixels).rgb, sun = uSunLight * left.r;
  float near = 1.0 - smoothstep(.003, .05, pixel), level = length(uSun.xz), toward = max(-dot(v, uSun), 0.0);
  float damp = smoothstep(.40, .66, m.g * .55 + b.g * .45 + .06 * uNight) * uNight, even = max(rubber, damp * .8) * (1.0 - grass);
  vec2 slope = ((a.ba - .5) * .9 * near + (b.ba - .5) * .25) * (1.0 - .7 * even);
  vec3 n = normalize(vec3(slope.x, 1.0, slope.y));
  float raking = max(dot(n, uSun), 0.0) + raked(v.y) * mix(1.0, .75, near);
  raking = mix(raking, .3 * level + .7 * raking, grass) * (1.0 + toward * toward);
  vec3 c = skin * (sun * (raking + vec3(.8, .7, .3) * grass * pow(toward, 5.0)) + uSkyLight * (.86 + .14 * n.y) * left.g);

  // The surface is a poor mirror, and in the evening it is damp in places. It shows most far away, where the eye meets it flat, and from above it shows nothing.
  float flat_ = pow(1.0 - max(v.y, 0.0), 4.0);
  if (flat_ > .08) {
    float gloss = mix(.10 + .17 * damp + .06 * rubber, .015, grass) * (1.0 - .5 * joint) * left.g * (1.0 - .6 * (1.0 - left.r) * min(1.0, 4.0 * uSunLight.r)); // What throws a shadow hides the brightest part of the sky. In the dusk nothing throws one.
    vec3 bounce = reflect(-v, normalize(vec3(slope.x * .3, 1.0, slope.y * .3)));
    c += skyLight(bounce, .10 + .12 * (1.0 - damp)) * (flat_ - .08) * gloss * mix(.45, 1.0, smoothstep(.0, .05, bounce.y)); // The woods hide the lowest part of the sky.
  }
  // The sun on the road. The rough stones spread it far, and the smooth rubber keeps it together. Away from the sun nothing of it is seen.
  if (toward > .05) c += uDisc * .2 * left.r * shine(v, n, mix(mix(10.0, 34.0, near), 110.0, even)) * (1.0 - .93 * grass) * (1.0 - .6 * joint);
  if (uMirrored > .004 && grass < 1.0) {
    vec2 uv = vec2(1.0 - gl_FragCoord.x / uPixels.x, gl_FragCoord.y / uPixels.y);
    vec2 shake = (a.ba - .5) * vec2(.05, .12) * mix(1.0, .4, damp) * smoothstep(150.0, 10.0, far);
    float smear = mix(.045, .020, damp), blur = log2(smear * float(textureSize(uMirror, 0).y) * .6); // Three soft pictures above each other are one long smear.
    vec3 s = textureLod(uMirror, uv + shake, blur).rgb * .40 + textureLod(uMirror, uv + shake + vec2(0.0, smear), blur).rgb * .32 + textureLod(uMirror, uv + shake - vec2(0.0, smear * .8), blur).rgb * .28;
    c += s * s * sqrt(s) * (.08 + .62 * flat_) * mix(.35, 1.0, damp) * uMirrored * (1.0 - grass);
  }
  for (int i = 0; i < ${LIGHTS}; i++) {
    float on = uLampColor[i].a * uNight * (1.0 + uStars);
    if (on > 0.0) c += uLampColor[i].rgb * on * left.b * beam(uLamp[i], p) * skin * (1.5 + 1.3 * a.r);
  }
  if (uNight > .6 && q.y < -W - 108.0) {
    vec2 wash = vec2(q.x - L * .35 + 38.0, q.y + W + 142.0) / vec2(74.0, 19.0); // After the sunset the lamps of the hangars light the apron.
    c += smoothstep(.6, 1.0, uNight) * vec3(1.0, .66, .34) * skin * exp(-dot(wash * wash, wash * wash)) * 1.1;
  }

  // Air between the eye and the ground.
  c = mix(c, hazeTo(-v), 1.0 - exp(-pow(far / 3600.0, 1.7)));
  gl_FragColor = vec4(shaken(picture(c)), 1.0);
}`;

export class Ground {
  constructor(renderer, shared) {
    this.renderer = renderer;
    this.tile = canvasOf(FINE ? 1024 : 512, FINE ? 1024 : 512, { wrapS: THREE.RepeatWrapping, wrapT: THREE.RepeatWrapping });
    AIR.uTile.value = this.tile.texture; // The woods and the paint of the lines look at the stones, too.
    this.rubber = new THREE.ShaderMaterial(RUBBER);
    this.uniforms = {
      ...shared, uWear: { value: null },
      uFrame: { value: new THREE.Vector4(1, 0, 0, 0) }, uCourse: { value: new THREE.Vector4(200, 34, 1, 1) },
    };
    this.mesh = new THREE.Mesh(new THREE.PlaneGeometry(2 * REACH, 2 * REACH, 64, 64).rotateX(-Math.PI / 2), new THREE.ShaderMaterial({
      uniforms: this.uniforms, depthWrite: false,
      vertexShader: "varying vec3 vP; void main(){ vP = position; gl_Position = projectionMatrix * viewMatrix * vec4(position, 1.0); }",
      fragmentShader: GROUND,
    }));
    this.mesh.renderOrder = 11; // The cars, the cones and the houses are drawn first, so nothing is painted where they hide it.
    this.mesh.frustumCulled = false;
  }

  /** Prepare the two programs that paint a texture, and paint the stones. */
  async prepare() {
    const stones = new THREE.ShaderMaterial({ depthTest: false, depthWrite: false, vertexShader: "varying vec2 k; void main(){ k = uv; gl_Position = vec4(position.xy, 0.0, 1.0); }", fragmentShader: TILE });
    const square = new THREE.PlaneGeometry(2, 2).deleteAttribute("normal"); // The rubber has no normals either, and a program depends on that.
    await Promise.all([stones, this.rubber].map((material) => this.renderer.compileAsync(new THREE.Mesh(square, material), EYE)));
    paintOn(this.renderer, this.tile, square, stones);
    stones.dispose();
  }

  /** Lay the runway under an event. */
  setEvent(event) {
    const { uniforms, renderer } = this;
    const frame = frameOf(event);
    const [long, wide] = [frame.long + 16, frame.wide + 10];
    const width = Math.min(renderer.capabilities.maxTextureSize, FINE ? 8192 : 4096);
    this.wear?.dispose();
    this.wear = canvasOf(width, Math.min(width, Math.round(width * wide / long)), { format: THREE.RGFormat, samples: 4 });
    paintOn(renderer, this.wear, rubberOf(event.tracks, frame, long, wide), this.rubber);
    uniforms.uWear.value = this.wear.texture;
    uniforms.uFrame.value.set(frame.ax, frame.az, frame.x, frame.z);
    uniforms.uCourse.value.set(frame.long, frame.wide, long, wide);
    return frame;
  }
}
