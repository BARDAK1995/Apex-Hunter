/** The cars. One material draws paint, glass, lamps and wheels in the light of the hour. Forward is -z, right is +x, and the origin is on the road under the middle of the car. */
import * as THREE from "three";
import { AIR, AIR_GLSL, smooth } from "./light.js";
import { FINE } from "./ground.js";
import { LIGHT } from "./ink.js";
import { MAX_RUNS } from "./trails.js";
import { AXLES, CAR, PART, TRACK, WHOLE, carBody, carPlate, carWheel } from "./body.js";

export { CAR };
const STEERING_RATIO = 10.3; // Degrees of the steering wheel for one degree of the front wheels.
const [GONE, WHOLLY] = [0.02, 0.995];

let shapes = null;
/** The geometry that all cars share. */
export function carShapes() {
  const quality = FINE ? 2 : 1;
  return (shapes ??= { shell: carBody(quality), wheel: carWheel(quality), plate: carPlate(), far: carBody(0) });
}


/** Where the lamps are, for the glow around them, as [x, y, z, forward]. */
export const LAMPS = [[-0.66, 0.632, -2.22, 1], [0.66, 0.632, -2.22, 1], [-0.68, 0.915, 2.26, -1], [0.68, 0.915, 2.26, -1]];

const VERTEX = `
attribute vec4 tag; attribute vec3 tone;
varying vec3 vO; varying vec3 vW; varying vec3 vN; varying vec3 vTone; varying vec4 vTag; varying vec2 vLook;
#ifdef CROWD
attribute vec2 look; // How much of this car is shown, and how much of it is glass.
#endif
void main() {
  vLook = vec2(1.0, 0.0);
  #ifdef CROWD
  vLook = look;
  #endif
  mat4 m = modelMatrix;
  #ifdef USE_INSTANCING
  m = modelMatrix * instanceMatrix;
  #endif
  vec4 w = m * vec4(position, 1.0);
  vO = position; vW = w.xyz; vN = mat3(m) * normal; vTag = tag; vTone = tone;
  gl_Position = projectionMatrix * viewMatrix * w;
}`;

const FRAGMENT = `
varying vec3 vO; varying vec3 vW; varying vec3 vN; varying vec3 vTone; varying vec4 vTag; varying vec2 vLook;
uniform vec3 uPaint, uRim; uniform float uGlass, uTint, uBrake, uFade, uSpin;
${AIR_GLSL}
const float WHOLE = ${WHOLE.toFixed(4)};
float px; // The size of a pixel on the car in metres.
float fill(float d) { return clamp(d / px + .5, 0.0, 1.0); }
float gap(float d, float w) { return clamp((w - abs(d)) / px + .5, 0.0, 1.0) * min(1.0, 2.0 * w / px); }
float slab(vec2 p, vec2 h, float r) { vec2 d = abs(p) - h + r; return r - length(max(d, 0.0)) - min(max(d.x, d.y), 0.0); }
float segment(vec2 p, vec2 a, vec2 b) { vec2 d = b - a; return length(p - a - d * clamp(dot(p - a, d) / dot(d, d), 0.0, 1.0)); }
/** Where two areas overlap, with a round corner. Inside is positive. */
float both(float a, float b, float r) { return max(r, min(a, b)) - length(max(vec2(r - a, r - b), 0.0)); }
/** A distance in metres from a value that changes evenly over the surface. */
float metres(float v) { return v * px / max(fwidth(v), 1e-5); }

vec3 light = vec3(0.0);
float black = 0.0, glass = 0.0, lines = 0.0, red = 0.0;
const vec3 WHITE = vec3(1.0, .97, .92), RED = vec3(1.0, .016, .010);

/** Everything that is drawn on the painted shell. */
void onBody(float s, float j, float ahead, float side, float y) {
  float back = WHOLE - s;
  if (s < 1.3 && j < 10.0) { // The nose. A slim lamp, one low intake and an opening for the air beside it.
    float q = s - .66, low = .598 + q * q * (q < 0.0 ? .417 : .708), high = .627 + .11 * (s - .42) / .68;
    float lamp = min(y - low, high - y), on = fill(lamp);
    glass = max(glass, on);
    light += WHITE * on * (gap(high - y - .0105, .0042) * 1.0 + fill(slab(vec2(s - .70, y - .621), vec2(.030, .0085), .006)) * .8 + fill(slab(vec2(s - .80, y - .636), vec2(.026, .0085), .006)) * .8);
    black = max(black, fill(slab(vec2(s, y - .282), vec2(.62, .040), .032)));
    black = max(black, fill(slab(vec2(s - .90 - (y - .36) * .12, y - .365), vec2(.020, .078), .018)));
    black = max(black, fill(.222 - y));
    lines = max(lines, gap(segment(vec2(ahead, y), vec2(1.905, .735), vec2(1.86, .55)), .0028));
  }
  if (s < 2.1) lines = max(lines, gap(metres(j - 9.12 - .55 * smoothstep(.45, 1.1, s)), .0032) * step(1.03, ahead)); // Around the bonnet.
  if (ahead < 1.15 && ahead > -1.55 && j < 9.6) { // The doors.
    float doors = min(min(abs(ahead - .868 - (y - .6) * .05), abs(ahead + .325 - (y - .6) * .08)), abs(ahead + .86 + .44 * smoothstep(.42, 1.0, y)));
    float grip = max(slab(vec2(ahead + .165, y - .862), vec2(.105, .011), .010), slab(vec2(ahead + 1.02, y - .893), vec2(.105, .011), .010));
    lines = max(lines, max(gap(doors, .0030) * fill(y - .262), gap(grip, .0018) * .8));
    black = max(black, fill(.262 - y));
  }
  if (back < 1.7) { // The tail. The boot with its lamps, and the dark lower part of the bumper.
    float top = .986 + .020 * smoothstep(.45, .95, back), low = .834 + .022 * smoothstep(.45, .95, back);
    float lamp = both(min(top - y, y - low), min(back - .405 - (top - y) * .30, .988 - back), .030);
    float on = fill(lamp) * step(j, 9.2);
    red = max(red, on);
    float hook = gap(lamp - .0205, .0100) * smoothstep(.46, .53, back);
    light += RED * on * (hook * mix(.30, 1.0, uNight) * (1.0 - uBrake) + uBrake * (.70 * fill(lamp - .005) + .6 * hook)) + vec3(.55, .16, .11) * hook * on * uBrake;
    lines = max(lines, gap(y - .760, .0034) * step(back, 1.012) * step(j, 8.0));
    lines = max(lines, gap(back - 1.010, .0032) * step(.760, y) * step(j, 9.0));
    lines = max(lines, gap(segment(vec2(ahead, side), vec2(-2.048, .742), vec2(-1.80, .655)), .0034) * step(8.9, j));
    lines = max(lines, gap(segment(vec2(ahead, y), vec2(-2.045, .800), vec2(-1.70, .548)), .0028) * step(1.0, back));
    float dark = .512 - .150 * smoothstep(.55, 1.22, back) - y;
    black = max(black, fill(dark));
    lines = max(lines, gap(mod(back + .075, .15) - .075, .005) * fill(dark - .06) * fill(y - .235) * step(back, .50) * .9);
    float cat = fill(slab(vec2(back - .66, y - .452), vec2(.110, .0105), .008));
    red = max(red, cat); light += RED * cat * .05;
  }
}

/** The windows, the roof of glass and the black frames around them. */
void onCabin(float u, float v, float ahead, float side, float y) {
  float roof = both(metres(.405 - v), min(metres(u - .20), metres(9.52 - u)), .055);
  float belt = y - (.9475 - .035 * ahead + .020 * smoothstep(-.9, -1.4, ahead));
  float window = both(both(metres(v - .625), belt, .028), dot(vec2(ahead + .93, y - 1.312), vec2(.4357, -.9001)), .05);
  float post = max(gap(ahead + .325 - (y - .6) * .08, .030), gap(ahead + 1.13, .010));
  glass = max(fill(roof) * (1.0 - gap(metres(u - 2.98), .022) - gap(metres(u - 7.35), .016)), fill(window) * (1.0 - post));
  black = max(max(fill(roof + .017), fill(window + .016)), max(step(u, .5) * step(v, .55) * fill(metres(.22 - u)), step(.625, v) * fill(-belt)));
  if (v > .5 && belt < 0.0) black = 1.0;
  light += RED * fill(slab(vec2(side, metres(u - 7.75)), vec2(.14, .010), .008)) * (uBrake * 1.1 + .03);
}

/** What a surface sees in a direction. It is the road, the woods at the edge of the airfield, and the sky. */
vec3 around(vec3 r, float rough) {
  // A few long clouds, so that glass and paint have something to show.
  vec2 q = r.xz / (abs(r.y) + .35);
  float veil = sin(q.x * 2.1 + q.y * 1.2 + 1.5 * sin(q.y * 1.3 - q.x * .6)) * .6 + sin(q.x * 4.7 - q.y * 1.1 + 1.3 * sin(q.y * 2.9)) * .4;
  float cloud = smoothstep(-.15, .95, veil) * smoothstep(.05, .30, r.y) * (1.0 - smoothstep(.1, .5, rough)) * mix(.35, .55, uHour);
  vec3 road = vec3(.105, .102, .098) * (uSunLight * max(uSun.y, 0.0) + uSkyLight);
  vec3 wood = mix(vec3(dot(uTree, vec3(.33))), uTree, .35) * (uSunLight * .35 + uSkyLight) * .8;
  vec3 c = mix(road, wood, smoothstep(-.012 - rough, .004 + rough, r.y)); // Both edges of the woods are soft on both sides.
  vec3 lit = mix(uCloud, mix(uAway, uHalo, towardWest(r)), uNight * .8); // In the evening the clouds still catch the last light.
  return mix(c, mix(skyLight(vec3(r.x, max(r.y, 0.0), r.z), rough * .6), lit, cloud), smoothstep(.030 - rough, .042 + rough, r.y));
}

void main() {
  vec3 to = cameraPosition - vW; float far = length(to); vec3 v = to / far, n = normalize(vN);
  n = normalize(n - v * min(dot(n, v), 0.0)); // At the outline a normal can point away from the eye. It is turned back to the edge.
  float kind = floor(vTag.x + .5), ahead = -vO.z, side = abs(vO.x), y = vO.y, shade = vTag.w;
  px = max(length(dFdx(vO)), length(dFdy(vO))) * .8 + 1e-5;
  if (kind < .5) onBody(vTag.y, vTag.z, ahead, side, y);
  else if (kind < 1.5) onCabin(vTag.y, vTag.z, ahead, side, y);

  vec3 paint = pow(uPaint, vec3(2.2)), base = paint * mix(vec3(.92, .80, .74), vec3(.76), uHour); // In the dusk a paint is deeper than the light of its line.
  float metal = .42, coat = 1.0, rough = .012;
  if (kind > 1.5 && kind < 2.5) { base = vTone; metal = 0.0; coat = .25; rough = .3; }
  if (kind > 4.5) { base = vec3(.013); metal = 0.0; coat = .16; rough = .5; }
  if (kind > 2.5 && kind < 3.5) { // Ten spokes. While the wheel turns fast, the eye sees them as a haze.
    float a = vTag.y, r = vTag.z, soft = px + uSpin * r * .6;
    float spoke = abs(fract((a + .55 * smoothstep(.04, .22, r)) * 10.0 / 6.2831853) - .5) * .62831853 * r;
    float bar = 1.0 - smoothstep(-soft, soft, spoke - mix(.021, .0125, r / .22));
    bar = max(max(bar, fill(r - .206)), fill(.050 - r));
    vec3 behind = mix(vec3(.010), vec3(.09), fill(.165 - r) * .8);
    base = mix(behind, vec3(.24, .243, .25), bar) * mix(1.0, .5, fill(.022 - r)); metal = .5 * bar; coat = .5 * bar; rough = .16; shade = mix(.4, 1.0, bar);
  }
  // Glass and black parts lie over the paint, and the gaps are cut last.
  base = mix(base, vec3(.010, .0105, .011), black); metal *= 1.0 - black; coat = mix(coat, .30, black); rough = mix(rough, .22, black);
  base = mix(base, vec3(.0060, .0058, .0055), glass); metal *= 1.0 - glass; coat = mix(coat, 1.0, glass); rough = mix(rough, .004, glass);
  base = mix(base, vec3(.16, .004, .003), red); metal *= 1.0 - red; coat = mix(coat, 1.0, red); rough = mix(rough, .02, red);
  float cut = lines * (1.0 - glass) * (1.0 - red);
  base *= 1.0 - .88 * cut; coat *= 1.0 - .85 * cut; metal *= 1.0 - .7 * cut;

  coat *= smoothstep(.12, .42, shade); // Nothing shines inside a wheel arch.
  // A tight curve spreads what it mirrors over the pixel, so a small car does not flicker and the sun on an edge is a soft line.
  float bend = length(fwidth(n)), plain = min(1.0, rough * 4.0), fine = mix(1400.0, 30.0, plain), wide = fine / (1.0 + 1.5 * fine * bend * bend), glint = mix(5.0, .12, plain) * wide / fine;
  rough = min(1.0, rough + .4 * bend);
  float facing = max(dot(n, v), 0.0), sun = max(dot(n, uSun), 0.0);
  vec3 sky = mix(uSkyLight, vec3(.98, .92, .88) * dot(uSkyLight, vec3(.4)), .8); // The eye corrects the blue of the sky, so gold stays gold.
  vec3 r = reflect(-v, n);
  float seen = mix(shade, 1.0, .25);
  vec3 below = mix(vec3(.10), vec3(.27, .245, .215), uHour) * (uSunLight * max(uSun.y, 0.0) + uSkyLight); // The bright road lights the sides of a car in the shade.
  // A weak soft light comes from behind the eye and from above. It shows the shape and the colour of the car from every side.
  float soft = pow(max(dot(n, normalize(v + vec3(0.0, .85, 0.0))), 0.0), 1.5) * mix(1.0, .36, uHour);
  vec3 c = base * (1.0 - metal * .55) * (uSunLight * sun + (sky * (.56 + .44 * n.y) + below * (.5 - .5 * n.y) + vec3(.92, .86, .78) * soft) * shade);
  if (metal > 0.0) c += base * around(r, .38) * metal * 1.7 * seen + base * uSunLight * pow(max(dot(r, uSun), 0.0), 14.0) * metal * .8;
  float mirror = (.045 + .955 * pow(1.0 - facing, 5.0)) * coat;
  c = c * (1.0 - min(mirror, 1.0)) + around(r, rough) * mirror * seen;
  c += uSunLight * pow(max(dot(r, uSun), 0.0), wide) * coat * glint;
  c += vec3(.92, .86, .78) * uNight * pow(max(dot(n, normalize(2.0 * v + vec3(0.0, .85, 0.0))), 0.0), mix(240.0, 24.0, min(1.0, rough * 3.0))) * coat * .16 * seen; // The soft light of the dusk in the varnish.
  c += light;

  // Beside the first car this one is a shell of dark glass. Its edges and its lamps stay bright.
  float glassy = max(uGlass, vLook.y), turned = fwidth(facing), a = 1.0;
  if (glassy > 0.0) {
    float edge = min(1.0, pow(1.0 - facing, 4.5) + .7 * (1.0 - smoothstep(0.0, 3.0 * turned + .02, facing)));
    float tint = uTint * mix(1.0, .35, smoothstep(.015, .055, px)); // On a small car far away the rim alone shows the shell, so the paint behind it keeps its colour there too.
    vec3 rim = pow(uRim, vec3(2.2));
    c = mix(c, rim * (edge * 1.35 + .5 * lines) + around(r, .02) * mirror * .35 * edge + light, glassy); // Inside it only darkens what is behind it, so that the other paint keeps its colour.
    a = mix(1.0, clamp(tint + (1.0 - tint) * edge + dot(light, vec3(.6)) + .25 * lines, 0.0, 1.0), glassy);
  }
  a *= uFade * vLook.x;
  c = mix(c, uAir, 1.0 - exp(-pow(far / 3600.0, 1.7)));
  float most = max(max(c.r, c.g), max(c.b, 1e-4));
  gl_FragColor = vec4(coded(mix(bent(max(c, 0.0)), max(c, 0.0) * bent(vec3(most)).r / most, .7)) * a, a); // A bright paint keeps its colour.
}`;

const layered = { blending: THREE.CustomBlending, blendSrc: THREE.OneFactor, blendDst: THREE.OneMinusSrcAlphaFactor };
const material = (uniforms, more) => new THREE.ShaderMaterial({ uniforms, vertexShader: VERTEX, fragmentShader: FRAGMENT, side: THREE.DoubleSide, ...layered, ...more }); // Both sides are drawn, so the seams between two pieces stay closed.
/** It fills the depth only. After it, a translucent car shows its nearest surface and nothing from inside. */
const depth = (more) => new THREE.ShaderMaterial({ colorWrite: false, transparent: true, side: THREE.DoubleSide, vertexShader: VERTEX, fragmentShader: "varying vec2 vLook; void main(){ if (vLook.x < .35) discard; gl_FragColor = vec4(0.0); }", ...more }); // A car that is almost gone hides nothing.

/** The soft shadow of a car. In the day it lies away from the sun. At every hour the road is darker under the car. */
class Shadows {
  constructor(room) {
    const g = new THREE.InstancedBufferGeometry();
    g.setAttribute("position", new THREE.Float32BufferAttribute([-1, -1, 0, 1, -1, 0, 1, 1, 0, -1, 1, 0], 3));
    g.setIndex([0, 1, 2, 0, 2, 3]);
    this.place = new THREE.InstancedBufferAttribute(new Float32Array(room * 4), 4);
    this.power = new THREE.InstancedBufferAttribute(new Float32Array(room), 1);
    g.setAttribute("place", this.place);
    g.setAttribute("power", this.power);
    g.instanceCount = 0;
    this.mesh = new THREE.Mesh(g, new THREE.ShaderMaterial({
      uniforms: AIR, transparent: true, depthWrite: false, side: THREE.DoubleSide,
      vertexShader: `
        attribute vec4 place; attribute float power; varying vec2 k; varying vec2 fall; varying float p; uniform vec3 uSun;
        void main() {
          vec2 ahead = vec2(place.z, -place.w), right = vec2(place.w, place.z);
          vec2 away = -uSun.xz / max(uSun.y, .02); float l = length(away); away *= min(1.0, 5.4 / l);
          fall = vec2(dot(away, right), dot(away, ahead)); p = power;
          vec2 e = fall * 1.44, low = min(vec2(0.0), e) - vec2(1.55, 2.95), high = max(vec2(0.0), e) + vec2(1.55, 2.95);
          k = mix(low, high, position.xy * .5 + .5);
          vec2 q = place.xy + right * k.x + ahead * k.y;
          gl_Position = projectionMatrix * viewMatrix * vec4(q.x, 0.0, q.y, 1.0);
        }`,
      fragmentShader: `
        varying vec2 k; varying vec2 fall; varying float p; uniform vec3 uSun, uSunLight, uSkyLight;
        float box(vec2 q, vec2 h, float r) { vec2 d = abs(q) - h + r; return length(max(d, 0.0)) + min(max(d.x, d.y), 0.0) - r; }
        void main() {
          float sun = 0.0;
          float strength = smoothstep(.03, .16, uSun.y);
          if (strength > .001) for (int i = 0; i < 9; i++) {
            float y = .12 + float(i) * .163, f = clamp((y - .93) / .49, 0.0, 1.0), soft = .025 + y * .055 + max(0.0, length(fall) - .9) * .10; // A low sun draws soft edges.
            vec2 h = y < .93 ? vec2(.90, 2.30) : mix(vec2(.80, 1.62), vec2(.56, .62), f);
            sun = max(sun, smoothstep(soft, -soft, box(k - fall * y - vec2(0.0, y < .93 ? 0.0 : -.36), h, y < .93 ? .42 : .30)));
          }
          float under = smoothstep(.46, -.34, box(k, vec2(.90, 2.30), .42));
          vec2 t = vec2(abs(k.x) - ${TRACK}, k.y - (k.y > 0.0 ? ${AXLES[0]} : ${AXLES[1]}));
          under = max(under * .86, .97 * smoothstep(.13, -.05, box(t, vec2(.115, .13), .05)));
          float s = uSunLight.g * max(uSun.y, 0.0) * strength, all = s + uSkyLight.g;
          float dark = 1.0 - (s * (1.0 - sun) + uSkyLight.g * (1.0 - under)) / all;
          gl_FragColor = vec4(.004, .005, .008, dark * p);
        }`,
    }));
    this.mesh.frustumCulled = false;
    this.mesh.renderOrder = 6;
  }

  put(i, { x, z, h }, power) {
    this.place.setXYZW(i, x, z, Math.sin(h), Math.cos(h));
    this.power.setX(i, power);
  }

  end(count) {
    this.mesh.geometry.instanceCount = count;
    this.mesh.visible = count > 0;
    this.place.needsUpdate = this.power.needsUpdate = true;
  }
}

/** The number plate. */
function plateOf(uniforms) {
  const canvas = document.createElement("canvas");
  [canvas.width, canvas.height] = [264, 120];
  const texture = new THREE.CanvasTexture(canvas);
  texture.anisotropy = 4;
  const mesh = new THREE.Mesh(carShapes().plate, new THREE.ShaderMaterial({
    uniforms: { ...uniforms, uText: { value: texture } }, ...layered,
    vertexShader: "varying vec2 k; varying vec3 n; void main(){ k = uv; n = mat3(modelMatrix) * normal; gl_Position = projectionMatrix * modelViewMatrix * vec4(position, 1.0); }",
    fragmentShader: `varying vec2 k; varying vec3 n; uniform sampler2D uText; uniform float uFade, uGlass; ${AIR_GLSL}
      void main() {
        vec3 c = texture2D(uText, k).rgb; vec3 m = normalize(n);
        c = c * c * (uSunLight * max(dot(m, uSun), 0.0) * .8 + mix(uSkyLight, vec3(dot(uSkyLight, vec3(.4))), .7) * .9 + .22 * uHour + uNight * vec3(.42, .40, .36) * smoothstep(-.3, 1.0, k.y)) * (1.0 - .35 * smoothstep(.75, 1.0, k.y) * (1.0 - uNight));
        float a = uFade * (1.0 - uGlass);
        gl_FragColor = vec4(picture(c) * a, a);
      }`,
  }));
  mesh.userData.write = (text) => {
    const c = canvas.getContext("2d");
    c.fillStyle = "#f3f2ec"; c.fillRect(0, 0, 264, 120);
    c.strokeStyle = "#20242b"; c.lineWidth = 5; c.strokeRect(7, 7, 250, 106);
    c.fillStyle = "#14171c"; c.textAlign = "center"; c.textBaseline = "middle";
    let size = 98;
    do { c.font = `700 ${size}px "Arial Narrow", Arial, sans-serif`; size -= 4; } while (c.measureText(text).width > 222 && size > 20);
    c.fillText(text, 132, 65);
    texture.needsUpdate = true;
  };
  return mesh;
}

const WHEELS = [[-1, 0], [1, 0], [-1, 1], [1, 1]]; // The side and the axle.
const [UP, SIDE, one] = [new THREE.Vector3(0, 1, 0), new THREE.Vector3(1, 0, 0), new THREE.Vector3(1, 1, 1)];
const [spin, steered, matrix, place] = [new THREE.Quaternion(), new THREE.Quaternion(), new THREE.Matrix4(), new THREE.Vector3()]; // Used again for every wheel.
const TURNED = new THREE.Quaternion().setFromAxisAngle(UP, Math.PI); // The wheels of the left side look to the left.
const [tilt, whole] = [new THREE.Euler(0, 0, 0, "YXZ"), new THREE.Quaternion()];
const colorOf = (paint) => (paint?.isColor ? paint : new THREE.Color().setHex(paint, THREE.LinearSRGBColorSpace));

/** How much of the second car is glass, for the places of both cars. It is 0 when they are more than a car length apart and 1 when they share a place. */
export function glassOf(a, b) {
  const t = Math.min(1, Math.max(0, (CAR.length * 1.06 - Math.hypot(a.x - b.x, a.z - b.z)) / (CAR.length * 0.34)));
  return t * t * (3 - 2 * t);
}

export class Car {
  /** `paint` is a colour of ink.js, which follows the hour, or a fixed number. A translucent car is drawn at `order`, so that the second car can stand over the first one. */
  constructor(paint, order) {
    const { shell, wheel, far } = carShapes();
    const color = colorOf(paint);
    const uniforms = this.uniforms = { ...AIR, uPaint: { value: color }, uRim: { value: color }, uGlass: { value: 0 }, uTint: { value: 0.36 }, uBrake: { value: 0 }, uFade: { value: 1 }, uSpin: { value: 0 } };
    this.group = new THREE.Group();
    this.group.rotation.order = "YXZ";
    this.body = new THREE.Group();
    this.body.rotation.order = "YXZ";
    this.order = order;
    this.looks = [];
    this.first = []; // The depth of the car, for the time when it is translucent.
    const shown = (mesh) => { this.looks.push(mesh); return mesh; };
    const hidden = (mesh) => { mesh.renderOrder = order; this.first.push(mesh); return mesh; };
    const paintwork = material(uniforms);
    this.wheels = shown(new THREE.InstancedMesh(wheel, material(uniforms), 4));
    const under = hidden(new THREE.InstancedMesh(wheel, depth(), 4));
    under.instanceMatrix = this.wheels.instanceMatrix;
    this.wheels.frustumCulled = under.frustumCulled = false;
    this.plate = shown(plateOf(uniforms));
    this.body.add(shown(new THREE.Mesh(shell, paintwork)), hidden(new THREE.Mesh(shell, depth())), this.plate);
    this.mirrored = new THREE.Mesh(far, material({ ...uniforms, uFade: { value: 1 } })); // The road mirrors a simpler car.
    this.mirrored.layers.set(1);
    this.body.add(this.mirrored);
    this.shadow = new Shadows(1);
    this.group.add(this.body, this.wheels, under, this.shadow.mesh);
    this.turned = 0;
    this.setNumber("");
  }

  /** Write the number of the run on the plate. */
  setNumber(text) {
    if (this.number === text) return;
    this.number = text;
    this.plate.userData.write(text);
  }

  /** Put the car on its place. `turn_m` is the way that the wheels roll. `glass` goes from 0 for paint to 1 for a shell of dark glass. */
  set({ x, z, h, roll, pitch, steer, brake }, turn_m, opacity, glass = 0) {
    this.group.position.set(x, 0, z);
    this.group.rotation.y = -h;
    this.body.rotation.set(pitch, 0, -roll);
    const turned = turn_m / CAR.wheel;
    this.uniforms.uSpin.value = Math.min(0.9, Math.abs(turned - this.turned));
    this.turned = turned;
    WHEELS.forEach(([side, axle], i) => {
      steered.setFromAxisAngle(UP, axle ? 0 : -steer / STEERING_RATIO * Math.PI / 180);
      steered.multiply(spin.setFromAxisAngle(SIDE, -turned));
      if (side < 0) steered.multiply(TURNED);
      this.wheels.setMatrixAt(i, matrix.compose(place.set(side * TRACK, CAR.wheel, -AXLES[axle]), steered, one));
    });
    this.wheels.instanceMatrix.needsUpdate = true;
    const u = this.uniforms;
    u.uBrake.value = brake ? 1 : 0;
    u.uGlass.value = glass;
    u.uFade.value = opacity;
    this.group.visible = opacity > GONE;
    const clear = glass > 0.002 || opacity < WHOLLY;
    for (const mesh of this.first) mesh.visible = clear;
    for (const mesh of this.looks) { mesh.material.transparent = clear; mesh.renderOrder = clear ? this.order + 1 : 1; }
    this.mirrored.material.uniforms.uFade.value = opacity * (1 - 0.65 * glass); // A shell of glass has a weaker mirror image and a weaker shadow.
    this.shadow.put(0, { x, z, h }, opacity * (1 - 0.75 * glass));
    this.shadow.end(1);
  }
}

const [CLOSE, CLEAR] = [8, 14]; // A silver car nearer to the eye than CLOSE metres is not shown, and from CLEAR metres on it is shown wholly.
/** The other runs of the day as silver cars. The solid ones are drawn first. The others lie over them, so that an outline hides nothing. */
export class Crowd {
  constructor(order) {
    const { far } = carShapes();
    this.uniforms = { ...AIR, uPaint: { value: LIGHT.crowd }, uRim: { value: LIGHT.crowd }, uGlass: { value: 0 }, uTint: { value: 0 }, uBrake: { value: 0 }, uFade: { value: 1 }, uSpin: { value: 0 } };
    this.group = new THREE.Group();
    const own = { defines: { CROWD: 1 }, side: THREE.FrontSide };
    this.steps = [order, order + 2].map((at) => {
      const shape = new THREE.BufferGeometry().setIndex(far.index); // It shares the shape of the far car, and each car has its own look.
      for (const [name, list] of Object.entries(far.attributes)) shape.setAttribute(name, list);
      const look = new THREE.InstancedBufferAttribute(new Float32Array(MAX_RUNS * 2), 2);
      shape.setAttribute("look", look);
      const cars = new THREE.InstancedMesh(shape, material(this.uniforms, { ...own, transparent: true, depthWrite: false }), MAX_RUNS);
      const first = new THREE.InstancedMesh(shape, depth(own), MAX_RUNS);
      first.instanceMatrix = cars.instanceMatrix;
      [first, cars].forEach((mesh, i) => { mesh.renderOrder = at + i; mesh.frustumCulled = false; mesh.layers.enable(1); this.group.add(mesh); });
      return { cars, first, look };
    });
    this.shadows = new Shadows(MAX_RUNS);
    this.group.add(this.shadows.mesh);
    this.begin();
  }

  /** Start a picture. In the place of a chosen car a silver car is only an outline, and directly before the eye it is not shown, so it never covers the paint of a chosen car. `chosen` holds the places of the chosen cars, and `eye` is the place of the camera. */
  begin(chosen = [], eye = null) {
    this.chosen = chosen;
    this.eye = eye;
    this.list = [];
  }

  add(state) {
    const { x, z, h, pitch, roll } = state;
    const clear = this.eye ? smooth(CLOSE, CLEAR, Math.hypot(x - this.eye.x, this.eye.y, z - this.eye.z)) : 1;
    if (clear < GONE || this.list.length >= MAX_RUNS) return;
    this.list.push({ x, z, h, pitch, roll, clear, glass: Math.max(0, ...this.chosen.map((c) => glassOf(c, state))) });
  }

  end(opacity) {
    this.uniforms.uFade.value = opacity;
    this.group.visible = opacity > GONE && this.list.length > 0;
    const counts = [0, 0];
    this.list.forEach(({ x, z, h, pitch, roll, clear, glass }, i) => {
      const step = clear < 1 || glass > 0 ? 1 : 0;
      const { cars, look } = this.steps[step];
      whole.setFromEuler(tilt.set(pitch, -h, -roll));
      cars.setMatrixAt(counts[step], matrix.compose(place.set(x, 0, z), whole, one));
      look.setXY(counts[step]++, clear, glass);
      this.shadows.put(i, { x, z, h }, opacity * clear * (1 - glass));
    });
    this.steps.forEach(({ cars, first, look }, i) => {
      cars.count = first.count = counts[i];
      cars.visible = first.visible = counts[i] > 0;
      cars.instanceMatrix.needsUpdate = look.needsUpdate = true;
    });
    this.shadows.end(this.list.length);
  }
}
