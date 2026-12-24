/** The wheels of the car and how they look. A wheel is a body of revolution, so its shape stands still and only the drawing on it turns. */
import { PART, Pile, steps } from "./solid.js";

// The profiles of the tyre and of the rim, from the inner side of the wheel to its middle, as (distance from the middle of the tyre, radius, how much the wheel arch hides it from the sky). A phone uses every second point.
const TYRE = [[-0.106, 0.2425, 0.9], [-0.1175, 0.288, 0.9], [-0.099, 0.3315, 1], [0, 0.334, 1], [0.089, 0.333, 1], [0.1035, 0.327, 0.9], [0.1125, 0.316, 0.7], [0.117, 0.301, 0.6], [0.1172, 0.28, 0.5], [0.1135, 0.258, 0.4], [0.1075, 0.2425, 0.3]];
const RIM = [[0.1065, 0.2425, 0.3], [0.1092, 0.2415, 0.2], [0.1095, 0.2392, 0.2], [0.1068, 0.2365, 0.2], [0.1055, 0.2325, 0.2], [0.1045, 0.2258, 0.2], [0.1005, 0.2225, 0.2], [0.0995, 0.2172, 0.2], [0.105, 0.2, 0.1], [0.1057, 0.196, 0.1], [0.109, 0.162, 0.1], [0.1106, 0.142, 0], [0.111, 0.127, 0], [0.1085, 0.109, 0], [0.101, 0.093, 0], [0.092, 0.081, 0], [0.0865, 0.0745, 0], [0.085, 0.0705, 0], [0.087, 0, 0]];

/** A wheel that looks to +x. The tag has the place on the wheel, measured from the axle to the back and up. */
export function carWheel(quality) {
  const pile = new Pile();
  const turn = steps(0, Math.PI * 2, quality > 1 ? 48 : 36).map((a) => [Math.cos(a), Math.sin(a)]);
  for (const [part, all] of [[PART.tyre, TYRE], [PART.rim, RIM]]) {
    const profile = all.filter((_, i) => quality > 1 || i % 2 === 0);
    const rows = profile.map(([out, r, hidden], i) => {
      const [[x0, r0], [x1, r1]] = [profile[Math.max(0, i - 1)], profile[Math.min(profile.length - 1, i + 1)]];
      return turn.map(([c, s]) => pile.point([-c * r, s * r, out], [-c * (x1 - x0), s * (x1 - x0), r0 - r1], [part, c * r, s * r, 1 - 0.85 * hidden * Math.min(1, Math.max(0, s * 1.2 + 0.2))]));
    });
    rows.slice(1).forEach((row, i) => turn.slice(1).forEach((_, k) => pile.index.push(rows[i][k], rows[i][k + 1], row[k], rows[i][k + 1], row[k + 1], row[k])));
  }
  return pile.geometry();
}

/** How a near wheel stands. It holds the way out of the wheel along the ground, the side of the car (1 is right) and the side of the caliper (1 is behind the axle). */
export const WHEEL_STAND = `
#ifdef WHEEL
varying vec4 vStand;
#endif`;
export const WHEEL_VERTEX = `
  #ifdef WHEEL
  vStand = vec4(m[0].xz, sign(instanceMatrix[3].x), -sign(instanceMatrix[3].z)); // Both calipers stand towards the middle of the car.
  #endif`;

/** What the wheel is made of. It is drawn as it looks from the left side of the car, and a wheel of the right side is its mirror image. */
export const WHEEL_FRAGMENT = `${WHEEL_STAND}
const vec3 METAL = vec3(.098, .101, .108), RUBBER = vec3(.0135);

/** The long and the short opening of a pair of spokes at a radius, each from one side to the other. */
vec4 openings(float r) {
  float end = .45 - 1.05 * (r - .12), mid = -.185 - 1.2 * (r - .13), wide = .825 * sqrt(max(r - .122, 0.0));
  return vec4(min(.053 + .428 * exp((.0815 - r) * 105.0), end), end, mid - wide, mid + wide);
}

#ifdef WHEEL
const float PAIRS = 1.1140846, NUTS = .7957747, BLOCKS = 10.5042262; // Seven pairs of spokes, five nuts and 66 blocks of the tread stand around a wheel. Their angles are counted in pairs, nuts and blocks.

/** How much of a window around a place lies between two places that come again after every whole number. It smooths the drawing, and on a wheel that turns fast it is the haze that the eye sees. */
vec4 share(float at, float window, vec4 from, vec4 to) {
  vec4 a = at - .5 * window - from, b = a + window, l = max(to - from, 0.0);
  return (floor(b) * l + min(fract(b), l) - floor(a) * l - min(fract(a), l)) / window;
}

/** The five letters on the caliper. The place is counted in letters along the line and in heights across it. The answer is a distance. */
float letters(vec2 q) {
  float i = floor(q.x), x = 1.5 * fract(q.x) - .75, y = q.y;
  vec3 lie = mix(vec3(-1.0), .07 - abs(y - vec3(.43, 0.0, -.43)), vec3(i != 3.0, abs(i - 1.5) < 1.0, abs(i - 2.0) < 1.5));
  bool stands = x < 0.0 ? i > (y > 0.0 ? 1.5 : 2.5) : i > 3.5 || (i > 1.5 && i < 2.5 && y < 0.0);
  float d = max(min(max(max(lie.x, lie.y), lie.z), .5 - abs(x)), stands ? .07 - abs(abs(x) - .43) : -1.0);
  return i < 0.0 || i > 4.0 ? -1.0 : min(max(d, i < .5 ? .07 - abs(x) : -1.0), .5 - abs(y));
}

void onWheel(float kind, vec3 v, inout vec3 n, inout vec3 base, inout float metal, inout float coat, inout float rough, inout float shade) {
  vec2 p = vTag.yz + 1e-6, dx = dFdx(p), dy = dFdy(p); // The exact middle would have no angle.
  float r = length(p); vec2 away = p / max(r, 1e-4), along = vec2(-away.y, away.x);
  float a = atan(p.y, p.x) - uTurn, window = (abs(dot(dx, along)) + abs(dot(dy, along))) / max(r, .01) + uSpin; // The angle of a pixel and the angle that passes while the eye looks.
  if (kind > 4.5) { // The tyre has fine rings on its side, blocks on its shoulder and four grooves around it.
    float dark = .5 * (gap(r - .2535, .0010) + gap(r - .2985, .0008) + gap(r - .3075, .0008));
    float x = abs(vO.x), block = share(a * BLOCKS + x * 5.0, window * BLOCKS, vec4(0.0), vec4(.17)).x;
    dark = max(dark, max(fill(r - .3265) * max(gap(x - .029, .0045), gap(x - .073, .0040)), block * fill(r - .3185) * fill(x - .077)));
    base = RUBBER * (1.0 - .8 * dark); metal = 0.0; coat = .16 * (1.0 - dark); rough = .5;
    return;
  }
  // The metal has a gap around the middle, and the lip has a groove and a bright edge.
  float hub = .0722;
  base = METAL * (1.0 - .8 * gap(r - hub, .0016) - .5 * gap(r - .2355, .0014)) + .24 * gap(r - .2400, .0009);
  metal = .9; coat = .4; rough = .25; shade *= mix(.72, 1.0, smoothstep(.066, .115, r));
  vec3 way = vec3(vStand.x, 0.0, vStand.y), back = vec3(-way.z, 0.0, way.x) * vStand.z; // The way out of the wheel and the way to the back of the car.
  vec3 e = vec3(dot(v, way), dot(v, back), v.y), on = along.x * back + vec3(0.0, along.y, 0.0), off = away.x * back + vec3(0.0, away.y, 0.0);
  if (e.x < .03) { base = vec3(.006); metal = coat = 0.0; shade = .2; return; } // The inner side.
  vec2 slant = -e.yz / e.x; // How far the view goes along the wheel for every metre into it.
  if (r < hub) { // The middle has five nuts and a dark cap with the emblem.
    float five = (a + 1.5707963) * NUTS, y = r - .05715, k = NUTS / max(r, .01);
    vec4 size = k * vec4(max(.0116 - .577 * abs(y), 0.0), sqrt(max(vec2(.0148, .0128) * vec2(.0148, .0128) - y * y, 0.0)), 0.0);
    vec4 nut = share(five, window * NUTS, -size, size); nut.x *= fill(.0100 - abs(y));
    base = mix(mix(mix(base, vec3(.30, .305, .32), nut.y), vec3(.010), nut.z), vec3(.42, .43, .45), nut.x);
    float cap = fill(.0258 - r), still = 1.0 - smoothstep(.05, .5, uSpin);
    vec2 q = r * vec2(cos(a), sin(a)); float h = q.y + 9.0 * q.x * q.x, x = abs(q.x);
    float mark = cap * mix(.25, fill(max(min(.0011 - abs(h - .0108), .0150 - x), max(min(min(.0084 - h, h - .0044 - .22 * x), .0130 - x), min(.0011 + .10 * (q.y + .0145) - x, min(q.y + .0145, .008 - h))))), still);
    base = mix(mix(mix(base, vec3(.006), cap), vec3(.45), gap(r - .0264, .0006)), vec3(.55), mark);
    metal *= 1.0 - cap + mark; coat = mix(coat, 1.0, cap); rough = mix(rough, .02, cap);
    vec2 s = vec2((fract(five + .5) - .5) / k, y) / .0095;
    n = normalize(n + .8 * nut.x * still * smoothstep(.65, 1.0, length(s)) * (s.x * on + s.y * off));
  } else if (r < .222) {
    float at = a * PAIRS, wide = window * PAIRS, inside = fill(.2165 - r);
    vec4 o = openings(r), g = openings(r + .004), l = g.yyww - g.xxzz, k;
    g += vec4(-1.0, 1.0, -1.0, 1.0) * min(vec4(.003 / r * PAIRS), l); k = r * (g - o) / (.004 * PAIRS); // An opening has a round edge. Here g is where this edge begins, and k is its slope.
    float corner = max(r - .2095, 0.0); o += 5.2 * (.007 - sqrt(max(.000049 - corner * corner, 0.0))) * vec4(1.0, -1.0, 1.0, -1.0); // The outer corners are round, too.
    // The spokes are deep. An opening is seen through where its front and its back lie behind each other.
    vec2 q = p + slant * (vO.x - .066); float rq = length(q);
    vec4 u = openings(rq) - (p.x * q.y - p.y * q.x) / (r * rq) * PAIRS;
    vec4 s = share(at, wide, vec4(o.xz, max(o.xz, u.xz)), vec4(o.yw, min(o.yw, u.yw)));
    float open = (s.x + s.y) * inside, through = (s.z + s.w) * inside, bare = (s.z + s.w) * step(.5, inside); // At the border to the lip a pixel has the colour of both and the direction of the larger part.
    // On the round edge the surface looks into the opening.
    vec4 t = share(at, wide, vec4(g.xz, o.yw), vec4(o.xz, g.yw)).xzyw * inversesqrt(1.0 + k * k) * step(.004, l) * inside; lines = dot(t, vec4(1.0)) * min(1.0, .004 / px);
    n = normalize(n + .9 * ((t.x + t.z - t.y - t.w) * on + dot(t * k, vec4(-1.0, 1.0, -1.0, 1.0)) * off));
    // Behind the spokes the view meets the barrel of the rim, the caliper or the disc.
    vec2 c = p + slant * (vO.x - .058), d = p + slant * (vO.x - .032); float rd = length(d), deep = clamp((.2165 - r) / max(rd - r + .0225, 1e-4), 0.0, 1.0);
    vec2 b = normalize(mix(p, d, deep)); float barrel = fill(rd - .194), steel = fill(.158 - rd) * fill(rd - .099);
    vec3 inner = mix(mix(vec3(.004), vec3(.035), fill(.099 - rd)), vec3(.30, .30, .31) * (.6 + .8 * d.y * d.y / (rd * rd)), steel), face = way;
    inner = mix(inner, base * mix(1.3, .3, deep), barrel); face = mix(face, .3 * way - b.x * back - vec3(0.0, b.y, 0.0), barrel);
    c.x *= vStand.w; float edge = both(both(c.x - .112, .194 - length(c), .014), .124 - abs(c.y), .012), caliper = fill(edge) * (1.0 - barrel);
    float word = clamp(letters(vec2(c.y * vStand.z * vStand.w / .0225 + 2.5, (c.x - .1395) / .021)) * .018 / px + .5, 0.0, 1.0) * min(1.0, .0028 / px);
    float bolt = min(length(vec2(c.x - .127, abs(c.y) - .104)), length(vec2(c.x - .164, abs(c.y) - .053)));
    inner = mix(inner, mix(vec3(.50, .011, .008) * mix(.4, 1.0, smoothstep(0.0, .008, edge)), vec3(.8), word) * (1.0 - .85 * fill(.0065 - bolt)), caliper);
    face += caliper * .7 * smoothstep(.168, .194, length(c)) * vec3(c.x * vStand.w * back + vec3(0.0, c.y, 0.0)) / .19;
    base = base * (1.0 - open + .12 * (open - through)) + .6 * inner * through;
    metal *= 1.0 - through * (1.0 - barrel); coat = coat * (1.0 - open) * (1.0 - bare) + .5 * caliper * through; rough = mix(rough, .3, through); shade *= 1.0 - .5 * open;
    n = mix(n, normalize(face), bare); n = normalize(n + v * max(.35 - dot(n, v), 0.0)); // An edge that looks away from the eye is hidden behind the edge before it.
  }
  n = normalize(mix(n, v, uGlass)); lines = uGlass * max(lines, gap(r - .2400, .0050)); // On a shell of glass the edges are thin lines.
}
#else
/** The wheel of a far car is flat and shows the average of a whole turn. */
void onWheel(float kind, vec3 v, inout vec3 n, inout vec3 base, inout float metal, inout float coat, inout float rough, inout float shade) {
  if (kind > 4.5) { base = RUBBER; metal = 0.0; coat = .16; rough = .5; return; }
  float r = length(vTag.yz), open = dot(openings(r), vec4(-1.0, 1.0, -1.0, 1.0)) * fill(.2165 - r);
  base = mix(METAL + .24 * gap(r - .2400, .0009), mix(vec3(.004), vec3(.10), fill(.158 - r)), open);
  metal = .9 * (1.0 - open); coat = .4 * (1.0 - open); rough = .25; shade *= 1.0 - .5 * open;
}
#endif`;
