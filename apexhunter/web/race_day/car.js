/** The cars. One material draws paint, glass, lamps and wheels in the light of the hour. Forward is -z, right is +x, and the origin is on the road under the middle of the car. */
import * as THREE from "three";
import { AIR, AIR_GLSL, smooth } from "./light.js";
import { FINE, SHADE, SHADOWS } from "./ground.js";
import { LIGHT } from "./ink.js";
import { MAX_RUNS } from "./trails.js";
import { AXLES, CAR, Pile, TRACK } from "./solid.js";
import { carBody } from "./body.js";
import { WHEEL_FRAGMENT, WHEEL_STAND, WHEEL_VERTEX, carWheel } from "./wheel.js";

const STEERING_RATIO = 10.3; // Degrees of the steering wheel for one degree of the front wheels.
const [GONE, WHOLLY] = [0.02, 0.995];
const STEALTH_GREY = new THREE.Color(0.152, 0.157, 0.166); // The paint of both cars, as it appears on a screen.

/** The shapes that all cars share. They have no points until buildCars makes them. */
const shapes = { shell: new Pile().geometry(), wheel: new Pile().geometry(), far: new Pile().geometry() };
/** Make the shapes of the cars. The page does it while the programs are built, so nobody waits for it. */
export function buildCars() {
  const quality = FINE ? 2 : 1;
  for (const [name, made] of Object.entries({ shell: carBody(quality), wheel: carWheel(quality), far: carBody(0) })) {
    for (const [key, list] of Object.entries(made.attributes)) shapes[name].attributes[key].copy(list);
    shapes[name].index.copy(made.index);
  }
}

/** Where the lamps are, for the glow around them, as [x, y, z, forward]. */
export const LAMPS = [[-0.72, 0.685, -2.11, 1], [0.72, 0.685, -2.11, 1], [-0.66, 0.9, 2.13, -1], [0.66, 0.9, 2.13, -1]];

const VERTEX = `
attribute vec4 tag;
varying vec3 vO; varying vec3 vW; varying vec3 vN; varying vec4 vTag; varying vec2 vLook; varying vec3 vRay; varying vec3 vPaint; varying vec3 vRun;
uniform vec3 uPaint, uRun;
#ifdef CROWD
attribute vec2 look; // How much of this car is shown, and how much of it is glass.
#endif
${WHEEL_STAND}
void main() {
  vLook = vec2(1.0, 0.0);
  #ifdef CROWD
  vLook = look;
  #endif
  mat4 m = modelMatrix;
  #ifdef USE_INSTANCING
  m = modelMatrix * instanceMatrix;
  #endif
  vec3 p = position, q = normal;
  ${WHEEL_VERTEX}
  vec4 w = m * vec4(p, 1.0);
  vO = p; vW = w.xyz; vN = mat3(m) * q; vTag = tag;
  vRay = (w.xyz - cameraPosition) * mat3(m); // The look of the eye in the axes of the car.
  vPaint = pow(uPaint, vec3(2.2)); vRun = pow(uRun, vec3(2.2)); // The colours come as they appear on a screen, and here they become light.
  gl_Position = projectionMatrix * viewMatrix * w;
}`;

const FRAGMENT = `
varying vec3 vO; varying vec3 vW; varying vec3 vN; varying vec4 vTag; varying vec2 vLook; varying vec3 vRay; varying vec3 vPaint; varying vec3 vRun;
uniform float uGlass, uTint, uBrake, uFade, uTurn, uSpin; uniform vec2 uFall; uniform sampler2D uText;
${AIR_GLSL}
float px; // The size of a pixel on the car in metres.
float fill(float d) { return clamp(d / px + .5, 0.0, 1.0); }
float gap(float d, float w) { return clamp((w - abs(d)) / px + .5, 0.0, 1.0) * min(1.0, 2.0 * w / px); }
float slab(vec2 p, vec2 h, float r) { vec2 d = abs(p) - h + r; return r - length(max(d, 0.0)) - min(max(d.x, d.y), 0.0); }
float block(vec2 p, vec2 h) { vec2 d = h - abs(p); return min(d.x, d.y); }
/** Where two areas overlap, with a round corner. Inside is positive. */
float both(float a, float b, float r) { return max(r, min(a, b)) - length(max(vec2(r - a, r - b), 0.0)); }

vec3 light = vec3(0.0), dx, dy; // dx and dy are the steps on the car from one pixel to the next.
float black = 0.0, glass = 0.0, lines = 0.0, red = 0.0, panel = 0.0, ink = 0.0, bright = 0.0, hollow = 0.0, clear = 0.0; // clear is the light that a window lets through.
const vec3 WHITE = vec3(1.0, .97, .92), RED = vec3(1.0, .016, .010);

/** The number of the run on a panel in its colour. h is half of the size of the panel, and the figures are as high as it. */
void number(vec2 p, vec2 across, vec2 up, vec2 h, float r) {
  #ifndef CROWD
  vec2 k = vec2(.79, 1.0) * .5 / h.y;
  panel = fill(slab(p, h, r));
  ink = textureGrad(uText, p * k + .5, across * k, up * k).r;
  #endif
}

/** The front, drawn as it looks from ahead. */
void onNose(float ahead, float side, float y) {
  float t = .8445 - side, low = y - .6205 - .080 * (side - .46), high = .7505 - .10 * t - .25 * t * t - y;
  float lamp = min(both(low, t, .045), min(high, (.628 + side - .455 - y) * .7));
  vec2 cell = vec2(side - .745, y - .700 - (side - .745) * .12); // The lens has three cells behind the glass.
  float on = fill(lamp), lens = on * fill(min(block(cell, vec2(.052, .022)), abs(abs(cell.x) - .0175) - .0025)) * .24;
  glass = max(glass, on - lens); bright = max(bright, lens);
  float bar = both(low, t, .07) - .020; // The light runs along the lower and the outer edge.
  vec2 beam = vec2(side - .775, y - .705) / vec2(.034, .020);
  light += WHITE * on * (gap(bar, .0045) * step(.50, side) * 1.2 + .9 * uNight * exp(-dot(beam, beam)));
  hollow = fill(min(min(.3270 - y, y - .2590), (.590 - side - (y - .259) * 2.1) * .43)); // The low intake.
  black = max(black, hollow);
  black = max(black, fill(.204 - .012 * smoothstep(.45, .62, side) - y));
  lines = max(lines, gap(both(.752 - y, (ahead - 1.627 - 1.41 * (y - .711)) * .58, .075), .0022) * step(ahead, 1.79)); // The gap from the lamp to the wheel arch.
  if (side < .17 && abs(y - .480) < .09) number(vec2(-vO.x, y - .480), vec2(-dx.x, dx.y), vec2(-dy.x, dy.y), vec2(.155, .0775), .012);
}

/** The side, drawn as it looks from beside the car. */
void onSide(float ahead, float side, float y) {
  float sill = y - .2895 + .0206 * ahead;
  float front = ahead - .975 + .20 * (y - .62) * (y - .62), middle = ahead + .165 + .22 * (y - .5) * (y - .5);
  float rear = both(min((ahead + 1.275 - .77 * (.957 - y)) * .79, ahead + 1.275 - .5 * (y - .957)), sill, .07);
  float doors = min(min(abs(front), abs(middle)) + step(sill, 0.0), max(abs(rear), front));
  lines = max(lines, gap(doors, .0024));
  vec3 door = ahead > -.5 ? vec3(-.005, .850, .17) : vec3(-1.008, .8875, .12); // The place of the handle and how much it leans.
  vec2 g = vec2(ahead - door.x, y - door.y + door.z * (ahead - door.x));
  black = max(black, fill(max(slab(g, vec2(.104, .0085), .008), slab(g + vec2(.071, .004), vec2(.036, .0135), .010))));
  float eye = min(min(.7545 - .033 * (ahead - 1.03) - y, (y - .705 - 1.0 * (ahead - 1.135)) * .707), (y - .705 + .476 * (ahead - 1.135)) * .903);
  black = max(black, fill(eye)); glass = max(glass, fill(eye - .006));
  float s = sign(vO.x);
  if (abs(ahead - .40) < .21 && abs(y - .605) < .17) number(vec2((ahead - .40) * s, y - .605), vec2(-dx.z * s, dx.y), vec2(-dy.z * s, dy.y), vec2(.19, .15), .035);
}

/** The gap of the boot between the rear window and the lamp. */
float deck(float ahead, float side) { float x = -1.885 - ahead; return gap((.608 - side + .48 * (x + length(vec2(x, .03)))) * .85, .0024); }

/** The rear, drawn as it looks from behind. */
void onTail(float ahead, float side, float y) {
  // The lamp is a piece of black glass that goes around the corner, and a red band in the shape of a C lies in it.
  float d, band = -1.0;
  if (ahead > -2.03) d = min(min(.967 - y, y - .825), (y - .942 - .65 * (ahead + 1.82)) * .84);
  else {
    float past = max(0.0, .50 - side), top = .966 - .05 * (.70 - side) - past * past - y, bottom = y - .825 - .06 * max(0.0, .65 - side);
    float under = .9195 - .06 * max(0.0, side - .52);
    float notch = both(min(under - y, y - .859), .700 - side, .028);
    d = min(min(top, bottom), min(-notch, y > .888 ? (side - .378 - .9 * (y - .92)) * .74 : (side - .530 - 1.4 * (.859 - y)) * .58));
    float inner = min(both(.9375 - y, .733 - .24 * (y - .85) - side, .045), y - .850);
    band = min(min(both(top - .011, .766 - .26 * (y - .833) - side, .04), bottom - .009), min(-inner, d - .005));
    bright = max(bright, gap(inner - .006, .004) * fill(d - .006) * .3); // A clear edge lies along its inner side.
  }
  float on = fill(d), hook = on * fill(band);
  glass = max(glass, on);
  light += RED * (hook * (mix(.6, 1.0, uNight) + uBrake * 1.6) + on * uBrake * .12) + vec3(.55, .16, .11) * hook * uBrake;
  red = max(red, max(hook, ahead > -2.03 ? on * fill(min(block(vec2(ahead + 1.94, y - .902 - .1 * (ahead + 1.94)), vec2(.07, .021)), d - .008)) * .8 : 0.0));
  // The gaps around the boot and between the bumper and the wing.
  lines = max(lines, deck(ahead, side) * step(.966, y));
  if (y < .83) lines = max(lines, gap(both(y - .645, .588 - side - .55 * max(0.0, .74 - y) * max(0.0, .74 - y), .11), .0030) * step(ahead, -1.95));
  lines = max(lines, gap(both(y - .600 + .04 * (ahead + 1.80), ahead + 2.035, .06), .0022) * step(y, .83));
  // The dark lower part with its reflectors.
  float dark = both(.4455 - .055 * side * side - y, (.700 - (y - .215) * .515 - side) * .89, .05);
  hollow = fill(dark) * step(ahead, -1.90); black = max(black, hollow); hollow *= .6;
  float cat = fill(min(block(vec2(side - .445, y - .401 + .22 * (side - .40) * (side - .40)), vec2(.142, .014)), dark - .012));
  red = max(red, cat);
  if (abs(vO.x) < .26 && abs(y - .9275) < .012 && ahead < -2.1) { // The letters.
    float i = floor(vO.x / .1135 + .5); vec2 p = vec2(vO.x - i * .1135, y - .9275);
    vec2 wide = vec2(.0145, .0019), tall = vec2(.0020, .0074);
    float a = block(p - vec2(0.0, .0055), wide), b = block(p, wide), c = block(p + vec2(0.0, .0055), wide), l = block(p + vec2(.0125, 0.0), tall), r = block(p - vec2(.0125, 0.0), tall);
    float t = i < -1.5 ? max(a, block(p, tall)) : i < -.5 ? max(a, max(b, c)) : i < .5 ? max(max(a, max(b, c)), max(min(l, p.y), min(r, -p.y))) : i < 1.5 ? max(l, c) : max(max(a, b), max(min(l, .001 - p.y), min(r, .001 - p.y)));
    bright = max(bright, fill(t));
  }
  if (side < .17 && abs(y - .745) < .09 && ahead < -2.1) number(vec2(vO.x, y - .745), vec2(dx.x, dx.y), vec2(dy.x, dy.y), vec2(.155, .0775), .012);
}

/** The side windows with their black frame. The way up from the lower edge and down from the upper edge comes with the tag. */
void onWindow(float ahead, float side, float y) {
  float back = max(0.0, -1.0 - ahead), up = ahead < -1.0 ? (y - 1.010 - .09 * back - .85 * back * back * back * back) / (1.0 + 1.3 * back * back) : vTag.y;
  float d = min(min(up, vTag.z), (1.025 - .90 * (ahead - .80) - y) * .743);
  black = fill(d); clear = .33;
  float post = abs(ahead + .235 + .284 * (y - .97)) - .075 + .068 * (y - .97), pane = abs(ahead + 1.128 + .2 * (y - 1.14)) - .013;
  glass = fill(min(min(d - .020, .80 - ahead), min(post, pane)));
  if (ahead < -1.5) lines = max(lines, deck(ahead, side) * (1.0 - black));
}

/** The glass from the windscreen to the boot. The way from its outer edge comes with the tag. */
void onRoof(float ahead, float side) {
  glass = fill(min(vTag.y - .022, 1.260 - .367 * side * side - ahead)); black = 1.0 - glass;
  clear = ahead > 0.0 ? .33 * smoothstep(.20, .45, ahead) : .17 * smoothstep(-.56, -.95, ahead); // The middle of the roof is almost black, and the rear glass is dark.
  lines = max(gap(ahead - .20 - .16 * side * side, .004), gap(ahead + .565, .004));
  light += RED * fill(block(vec2(side, vTag.y - .055), vec2(.30, .006))) * (uBrake * 1.4 + .04);
}

/** The rail between the side windows and the roof, and ahead of it the edge of the wing along the bonnet. */
void onRail(float ahead, float side) {
  if (ahead > 1.09) lines = gap(vTag.z, .0022);
  else if (ahead < -1.5) lines = gap(ahead + 1.545 + .5 * (side - .53), .0022);
}

void onBonnet(float ahead, float side) {
  lines = max(gap(vTag.y, .0022), gap(1.315 - .367 * side * side - ahead, .006));
  vec2 p = vec2(side, 2.225 - ahead); // The emblem.
  bright = fill(max(block(p - vec2(0.0, .024 - p.x * p.x * 3.0), vec2(.030, .004)), block(p + vec2(0.0, .004), vec2(.0045 + .06 * max(0.0, p.y + .03), .028))));
}

${WHEEL_FRAGMENT}

/** The light on the road that the car sees in a direction. The sun does not reach the road in the shadow of the car. */
vec3 onRoad(vec3 r) {
  float l = length(r.xz), fall = length(uFall), way = vW.y * l / max(-r.y, .001);
  float shadow = smoothstep(.70, .95, dot(r.xz, uFall) / (l * fall + 1e-4)) * smoothstep(1.4, .8, way / (fall + 1e-4));
  return uSunLight * (max(uSun.y, 0.0) + raked(.3)) * (1.0 - shadow) + uSkyLight;
}
/** What a surface sees in a direction. It is the road, the woods at the edge of the airfield, and the sky with the clouds that stand above the car. rough says how far the surface spreads it. */
vec3 around(vec3 r, float rough) {
  vec3 road = vec3(.105, .102, .098) * onRoad(r) * (1.4 + r.y); // It is dark close to the car and bright far away.
  vec3 wood = mix(vec3(dot(uTree, vec3(.33))), uTree, .35) * (uSunLight * (.12 + .5 * max(-dot(r, uSun), 0.0)) + uSkyLight) * .8; // The sun lights the woods on the other side of the sky.
  vec3 c = mix(road, wood, smoothstep(-.012 - rough, .004 + rough, r.y)), up = vec3(r.x, max(r.y, 0.0), r.z); // Both edges of the woods are soft on both sides.
  vec3 sky = skyLight(up, rough * .6); float clear = 1.0 - rough * 3.0; // A rough surface spreads the clouds until nothing is left of them.
  if (clear > 0.0) sky = mix(sky, clouded(sky, up, cloudsAt(up, log2(1.0 + rough * .32 * float(textureSize(uClouds, 0).x)))), min(1.0, clear * 2.0));
  return mix(c, sky, smoothstep(.030 - rough, .042 + rough, r.y));
}

/** How much of the look goes past two round things that stand beside each other in the cabin. r holds the radius of their dark core and of their edge. */
float past(vec3 p, vec3 d, float y, float z, vec2 r) {
  vec2 x = vec2(-.37, .37) - p.x; y -= p.y; z -= p.z;
  vec2 a = x * d.x + y * d.y + z * d.z, q = smoothstep(vec2(r.x * r.x), vec2(r.y * r.y), x * x + y * y + z * z - a * a);
  return q.x * q.y;
}
/** How much light the eye sees through a window. The look d goes through the cabin, past the seats, and leaves it on the other side. */
float through(vec3 d) {
  vec2 s = vec2(d.x < 0.0 ? -1.0 : 1.0, d.z < 0.0 ? -1.0 : 1.0), way = (vec2(0.0, .35) + vec2(.69, 1.40) * s - vO.xz) / (d.xz + .001 * s);
  float l = min(way.x, way.y); vec3 e = vO + d * l;
  float open = smoothstep(.93, .99, e.y) * smoothstep(1.42, 1.30, e.y + .25 * abs(e.z - .3)) * smoothstep(.25, .75, l); // The frame of the roof hides a short way through a corner.
  return open * past(vO, d, 1.15, .22, vec2(.115, .150)) * past(vO, d, .90, .20, vec2(.24, .27)) * past(vO, d, 1.02, 1.05, vec2(.12, .15)); // The head rests in front, the backs of the seats, and the head rests behind.
}

void main() {
  vec3 to = cameraPosition - vW; float far = length(to); vec3 v = to / far, n = normalize(vN); float inner = smoothstep(-.15, -.35, dot(n, v)); // It is 1 where the eye looks at the skin from inside.
  n = normalize(n - v * min(dot(n, v), 0.0)); // At the outline a normal can point away from the eye. It is turned back to the edge.
  float kind = floor(vTag.x + .5), ahead = -vO.z, side = abs(vO.x), y = vO.y, shade = vTag.w;
  dx = dFdx(vO); dy = dFdy(vO);
  px = max(length(dx), length(dy)) * .8 + 1e-5;
  #ifndef WHEEL
  if (kind < -2.5) onRoof(ahead, side);
  else if (kind < -1.5) onBonnet(ahead, side);
  else if (kind < -.5) onRail(ahead, side);
  else if (kind < .5) { if (ahead > 1.60) onNose(ahead, side, y); else if (ahead < -1.60) onTail(ahead, side, y); if (abs(ahead) < 1.45) onSide(ahead, side, y); }
  else if (kind < 1.5) onWindow(ahead, side, y);
  #endif

  // The paint is a dark layer with small flakes of metal under a clear varnish.
  vec3 base = vPaint; vec4 flakes = vec4(sqrt(base) * vec3(.28, .265, .245), 4.5); // The last number tells how much the flakes answer the sun.
  float metal = 1.0, coat = 1.0, rough = .010;
  if (kind > 1.5 && kind < 2.5) { base = vec3(.008, .008, .009); metal = 0.0; coat = .25; rough = .3; } // The dark plastic.
  if (kind > 4.5 || (kind > 2.5 && kind < 3.5)) { onWheel(kind, v, n, base, metal, coat, rough, shade); flakes = vec4(base * 1.6, 1.0); base *= 1.0 - .55 * metal; }
  // Glass and black parts lie over the paint, and the gaps are cut last.
  base = mix(base, vec3(.40, .41, .43), bright);
  base = mix(base, vec3(.010, .0105, .011), black); metal *= 1.0 - black; coat = mix(coat, .30, black); rough = mix(rough, .22, black);
  base = mix(base, vec3(.004), glass); metal *= 1.0 - glass; coat = mix(coat, 1.0, glass); rough = mix(rough, .004, glass);
  base = mix(base, vec3(.11, .003, .003), red); metal *= 1.0 - red; coat = mix(coat, 1.0, red); rough = mix(rough, .02, red);
  float cut = lines * (1.0 - glass) * (1.0 - red);
  base *= 1.0 - .88 * cut; coat *= 1.0 - .85 * cut; metal *= 1.0 - .7 * cut;
  vec3 run = vRun, figure = dot(run, vec3(.21, .72, .07)) > .20 ? vec3(.008, .007, .006) : vec3(.85);
  base = mix(base, mix(run, figure, ink), panel); metal *= 1.0 - panel; coat *= 1.0 - .7 * panel;

  coat *= smoothstep(.12, .42, shade) * (1.0 - .9 * hollow); // Nothing shines inside a wheel arch or an intake.
  // A tight curve spreads what it mirrors over the pixel, so a small car does not flicker and the sun on an edge is a soft line.
  float bend = length(fwidth(n)), plain = min(1.0, rough * 4.0), fine = mix(1400.0, 30.0, plain), wide = fine / (1.0 + 1.5 * fine * bend * bend), glint = mix(5.0, .12, plain) * wide / fine;
  rough = min(1.0, rough + 1.2 * bend);
  vec3 r = reflect(-v, n);
  float facing = clamp(dot(n, v), 0.0, 1.0), sun = max(dot(n, uSun), 0.0), ray = max(dot(r, uSun), 0.0), seen = mix(shade, 1.0, .25);
  vec3 below = mix(vec3(.10), vec3(.27, .245, .215), uDay) * onRoad(vec3(n.x, -.4, n.z)); // The bright road lights the sides of a car in the shade.
  #ifndef CROWD
  if (uNight > 0.0) below += run * uNight * .5 * smoothstep(.9, .1, vW.y); // In the evening the glow on the road does it.
  #endif
  vec3 c = base * (uSunLight * sun + (uSkyLight * (.56 + .44 * n.y) + below * (.5 - .5 * n.y)) * shade);
  float open = 4.5 * uNight; // The eye gets used to less light, so the car stays bright in the evening. This part of the light has no colour, so the grey paint stays grey.
  // A second look goes into the flakes of the paint, or through a window to the other side of the car.
  float cabin = 0.0;
  #ifndef WHEEL
  if (glass > .5 && clear > 0.0 && px < .05) cabin = clear * through(vRay / far);
  #endif
  if (metal > 0.0 || cabin > 0.0) {
    vec3 second = around(cabin > 0.0 ? -v : r, cabin > 0.0 ? .05 : .30);
    c += cabin > 0.0 ? second * cabin : metal * flakes.rgb * (mix(vec3(dot(second, vec3(.3, .5, .2))), second, .15) * (1.5 + open) * seen + uSunLight * flakes.a * (pow(ray, 10.0) * .5 + pow(ray, 60.0) * .9));
  }
  float mirror = (.06 + .94 * pow(1.0 - facing, 5.0)) * coat;
  vec3 image = around(r, rough), rim = image * mirror * .35;
  image += (image * .5 + dot(image, vec3(.3, .5, .2)) * open * (.25 + .75 * metal)) * smoothstep(-.02, .06, r.y); // The road is not brighter in the paint than it is beside the car, and glass stays darker than the paint.
  #ifndef CROWD
  if (uNight > 0.0 && r.y < 0.0) image += run * uNight * .8 * exp(-3.2 * vW.y * length(r.xz) / max(-r.y, .02));
  #endif
  c = c * (1.0 - min(mirror, 1.0)) + image * mirror * seen;
  c += uSunLight * pow(ray, wide) * coat * glint;
  c += light + run * (1.0 - ink) * uNight * .55 * panel; // In the evening the panels have a little light of their own.

  // Beside the first car this one is a shell of dark glass. Its edges and its lamps stay bright.
  float glassy = max(uGlass, vLook.y), turned = fwidth(facing), a = 1.0;
  if (glassy > 0.0) {
    float edge = min(1.0, pow(1.0 - facing, 4.5) + .7 * (1.0 - smoothstep(0.0, 3.0 * turned + .02, facing))) * (1.0 - inner);
    float tint = uTint * mix(1.0, .35, smoothstep(.015, .055, px)); // On a small car far away the rim alone shows the shell, so the paint behind it keeps its colour there too.
    c = mix(c, run * (edge * 1.35 + .5 * lines) + rim * edge + light, glassy); // Inside it only darkens what is behind it, so that the other paint keeps its colour.
    a = mix(1.0, clamp(tint + (1.0 - tint) * edge + dot(light, vec3(.6)) + .25 * lines, 0.0, 1.0), glassy);
  }
  a *= uFade * vLook.x;
  c = mix(c, uAir, 1.0 - exp(-pow(far / 3600.0, 1.7)));
  gl_FragColor = vec4(picture(c) * a, a);
}`;

const layered = { blending: THREE.CustomBlending, blendSrc: THREE.OneFactor, blendDst: THREE.OneMinusSrcAlphaFactor };
const material = (uniforms, more) => new THREE.ShaderMaterial({ uniforms, vertexShader: VERTEX, fragmentShader: FRAGMENT, side: THREE.DoubleSide, ...layered, ...more }); // Both sides are drawn, so the seams between two pieces stay closed.
/** It fills the depth only. After it, a translucent car shows its nearest surface and nothing from inside. */
const depth = (more) => new THREE.ShaderMaterial({ colorWrite: false, transparent: true, side: THREE.DoubleSide, vertexShader: VERTEX, fragmentShader: "varying vec2 vLook; void main(){ if (vLook.x < .35) discard; gl_FragColor = vec4(0.0); }", ...more }); // A car that is almost gone hides nothing.

/** The shadows of the cars. They lie away from the sun, or at night away from the moon, and they get softer on their way. At every hour the road is darker under a car. */
class Shadows {
  constructor(room) {
    const g = new THREE.InstancedBufferGeometry();
    g.setAttribute("position", new THREE.Float32BufferAttribute([-1, 0, 0, 1, 0, 0, 1, 1, 0, -1, 1, 0], 3));
    g.setIndex([0, 1, 2, 0, 2, 3]);
    this.place = new THREE.InstancedBufferAttribute(new Float32Array(room * 4), 4);
    this.power = new THREE.InstancedBufferAttribute(new Float32Array(room), 1);
    g.setAttribute("place", this.place);
    g.setAttribute("power", this.power);
    g.instanceCount = 0;
    this.mesh = new THREE.Mesh(g, new THREE.ShaderMaterial({
      uniforms: AIR, side: THREE.DoubleSide, ...SHADE,
      vertexShader: `
        attribute vec4 place; attribute float power; varying vec2 k; varying vec2 fall; varying float p; uniform vec2 uFall;
        void main() {
          vec2 ahead = vec2(place.z, -place.w), right = vec2(place.w, place.z);
          fall = vec2(dot(uFall, right), dot(uFall, ahead)); p = power; // The way of the shadow for each metre of height, as the car sees it.
          vec2 on = normalize(fall), aside = vec2(-on.y, on.x), half_ = vec2(1.05, 2.45);
          float wide = dot(half_, abs(aside)) + .015 * length(fall), deep = dot(half_, abs(on));
          k = aside * position.x * wide + on * mix(-deep, deep + length(fall) * 1.56, position.y);
          vec2 q = place.xy + right * k.x + ahead * k.y;
          gl_Position = projectionMatrix * viewMatrix * vec4(q.x, 0.0, q.y, 1.0);
        }`,
      fragmentShader: `
        varying vec2 k; varying vec2 fall; varying float p;
        float box(vec2 q, vec2 h, float r) { vec2 d = abs(q) - h + r; return length(max(d, 0.0)) + min(max(d.x, d.y), 0.0) - r; }
        /** The shadow of one part of the car. low and high are half of its width, its back, its front and the height, at its lower and at its upper end. The way to the sun crosses the four sides, and between two of them it is inside of the part. */
        float thrown(vec4 low, vec4 high) {
          vec3 rise = (high.xyz - low.xyz) / (high.w - low.w), foot = low.xyz - rise * low.w;
          vec4 side = vec4(foot.x - k.x, foot.x + k.x, foot.z - k.y, k.y - foot.y), turn = vec4(rise.x + fall.x, rise.x - fall.x, rise.z + fall.y, -rise.y - fall.y);
          vec4 cross_ = -side / turn, in_ = mix(vec4(-1e3), cross_, step(0.0, turn)), out_ = mix(cross_, vec4(1e3), step(0.0, turn));
          float enter = max(max(in_.x, in_.y), max(in_.z, in_.w)), leave = min(min(out_.x, out_.y), min(out_.z, out_.w)), y = clamp((enter + leave) * .5, low.w, high.w);
          vec3 size = foot + rise * y; vec2 aside = normalize(vec2(-fall.y, fall.x));
          float edge = dot(vec2(size.x, (size.z - size.y) * .5), abs(aside)) - abs(dot(k - vec2(0.0, (size.y + size.z) * .5), aside)), tip = min(high.w - enter, leave - low.w);
          float turned = max(.24 - abs(edge - tip), 0.0), soft = .012 + .006 * y * length(vec3(fall, 1.0)) + .5 * length(fwidth(k)); // The corners are round, and the sun is not a point, so an edge gets softer with the way of the light.
          return smoothstep(-soft, soft, min(edge, tip) - turned * turned);
        }
        void main() {
          float lit = (1.0 - thrown(vec4(.88, -2.28, 2.30, 0.0), vec4(.92, -2.32, 2.24, .66))) * (1.0 - thrown(vec4(.93, -2.32, 2.34, .58), vec4(.80, -2.16, .92, 1.04))) * (1.0 - thrown(vec4(.76, -1.95, 1.02, .92), vec4(.56, -.62, -.02, 1.43)));
          float under = smoothstep(.46, -.34, box(k, vec2(.90, 2.30), .42));
          vec2 t = vec2(abs(k.x) - ${TRACK}, k.y - (k.y > 0.0 ? ${AXLES[0]} : ${AXLES[1]}));
          under = max(under * .86, .97 * smoothstep(.13, -.05, box(t, vec2(.115, .13), .05)));
          gl_FragColor = vec4(mix(1.0, lit, p), 1.0 - .8 * under * p, 1.0, 1.0);
        }`,
    }));
    this.mesh.frustumCulled = false;
    this.mesh.layers.set(SHADOWS);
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

/** The light that a chosen car throws on the road in the colour of its run. It comes with the dark, and it tells the two grey cars apart. */
const glowOf = (color, fade) => {
  const mesh = new THREE.Mesh(new THREE.PlaneGeometry(5.4, 8).rotateX(-Math.PI / 2), new THREE.ShaderMaterial({
    uniforms: { ...AIR, uRun: { value: color }, uFade: fade }, transparent: true, depthWrite: false, blending: THREE.AdditiveBlending,
    vertexShader: "varying vec2 k; varying vec3 c; uniform vec3 uRun; uniform float uNight, uFade; void main(){ k = position.xz; c = pow(uRun, vec3(2.2)) * uNight * uFade; gl_Position = projectionMatrix * modelViewMatrix * vec4(position, 1.0); }",
    fragmentShader: `varying vec2 k; varying vec3 c;
      void main() {
        vec2 d = abs(k) - vec2(.46, 1.86), t = vec2(abs(k.x) - ${TRACK}, k.y + (k.y < 0.0 ? ${AXLES[0]} : ${AXLES[1]}));
        float off = length(max(d, 0.0)) + min(max(d.x, d.y), 0.0) - .42, foot = length(max(abs(t) - vec2(.065, .08), 0.0));
        gl_FragColor = vec4(c * .35 * pow(smoothstep(1.7, -.35, off), 2.2) * (.2 + .8 * smoothstep(.0, .17, foot)), 1.0); // The tyres stand in it.
      }`,
  }));
  mesh.renderOrder = 3; // It lies on the road and under the lines.
  return mesh;
};

const [WIDE, HIGH] = [256, 202];
/** The number of a run as a picture. White is the figure and black is the ground. The panels on the doors and the plates read it. */
class Digits {
  constructor() {
    this.canvas = document.createElement("canvas");
    [this.canvas.width, this.canvas.height] = [WIDE, HIGH];
    this.texture = new THREE.CanvasTexture(this.canvas);
    this.texture.anisotropy = 4;
  }
  write(text) {
    const c = this.canvas.getContext("2d");
    c.fillStyle = "#000"; c.fillRect(0, 0, WIDE, HIGH);
    c.fillStyle = "#fff"; c.textAlign = "center"; c.textBaseline = "alphabetic";
    let size = 200;
    do { c.font = `700 ${size}px "Arial Narrow", Arial, sans-serif`; size -= 4; } while (c.measureText(text).width > WIDE * 0.86 && size > 20);
    c.fillText(text, WIDE / 2, HIGH / 2 + size * 0.37);
    this.texture.needsUpdate = true;
  }
}

const WHEELS = [[-1, 0], [1, 0], [-1, 1], [1, 1]]; // The side and the axle.
const [UP, one] = [new THREE.Vector3(0, 1, 0), new THREE.Vector3(1, 1, 1)];
const [steered, matrix, place, flip] = [new THREE.Quaternion(), new THREE.Matrix4(), new THREE.Vector3(), new THREE.Vector3()]; // Used again for every wheel. The wheels of the left side are the mirror image of the right ones.
const [tilt, whole] = [new THREE.Euler(0, 0, 0, "YXZ"), new THREE.Quaternion()];

/** How much of the second car is glass, for the places of both cars. It is 0 when they are more than a car length apart and 1 when they share a place. */
export function glassOf(a, b) {
  return smooth(0, 0.34, 1.06 - Math.hypot(a.x - b.x, a.z - b.z) / CAR.length);
}

export class Car {
  /** `run` is the colour of the run, a colour of ink.js that follows the hour. The panels on the doors, the plates and the glow on the road show it. A translucent car is drawn at `order`, so that the second car can stand over the first one. */
  constructor(run, order) {
    const { shell, wheel, far } = shapes;
    this.panel = new Digits();
    const uniforms = this.uniforms = { ...AIR, uPaint: { value: STEALTH_GREY }, uRun: { value: run }, uText: { value: this.panel.texture }, uGlass: { value: 0 }, uTint: { value: 0.36 }, uBrake: { value: 0 }, uFade: { value: 1 }, uTurn: { value: 0 }, uSpin: { value: 0 } };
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
    this.wheels = shown(new THREE.InstancedMesh(wheel, material(uniforms, { defines: { WHEEL: 1 } }), 4));
    const under = hidden(new THREE.InstancedMesh(wheel, depth(), 4));
    under.instanceMatrix = this.wheels.instanceMatrix;
    this.wheels.frustumCulled = under.frustumCulled = false;
    this.body.add(shown(new THREE.Mesh(shell, paintwork)), hidden(new THREE.Mesh(shell, depth())));
    this.mirrored = new THREE.Mesh(far, material({ ...uniforms, uFade: { value: 1 } })); // The road mirrors a simpler car.
    this.mirrored.layers.set(1);
    this.body.add(this.mirrored);
    this.shadow = new Shadows(1);
    this.glow = glowOf(run, uniforms.uFade);
    this.group.add(this.body, this.wheels, under, this.shadow.mesh, this.glow);
    this.turned = 0;
    this.setNumber("");
  }

  /** Write the number of the run on the panels and the plates. */
  setNumber(text) {
    if (this.number === text) return;
    this.number = text;
    this.panel.write(text);
  }

  /** Put the car on its place. `turn_m` is the way that the wheels roll. `glass` goes from 0 for paint to 1 for a shell of dark glass. */
  set({ x, z, h, roll, pitch, steer, brake }, turn_m, opacity, glass = 0) {
    this.group.position.set(x, 0, z);
    this.group.rotation.y = -h;
    this.body.rotation.set(pitch, 0, -roll);
    const turned = turn_m / CAR.wheel;
    this.uniforms.uTurn.value = turned % (2 * Math.PI);
    this.uniforms.uSpin.value = 2 * Math.abs(turned - this.turned); // It is twice the angle of one picture, so the spokes are a haze before they could seem to turn backwards.
    this.turned = turned;
    WHEELS.forEach(([side, axle], i) => {
      steered.setFromAxisAngle(UP, axle ? 0 : -steer / STEERING_RATIO * Math.PI / 180);
      this.wheels.setMatrixAt(i, matrix.compose(place.set(side * TRACK, CAR.wheel, -AXLES[axle]), steered, flip.set(side, 1, 1)));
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
    const { far } = shapes;
    this.uniforms = { ...AIR, uPaint: { value: LIGHT.crowd }, uRun: { value: LIGHT.crowd }, uGlass: { value: 0 }, uTint: { value: 0 }, uBrake: { value: 0 }, uFade: { value: 1 } };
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
