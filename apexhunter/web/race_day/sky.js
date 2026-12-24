/** The sky with its clouds, the far woods, and the few lamps at the edge of the airfield. */
import * as THREE from "three";
import { AIR, AIR_GLSL } from "./light.js";
import { EYE, FINE, REACH, canvasOf, paintOn } from "./ground.js";

/**
 * The clouds as one picture that is painted once. The zenith is its middle, the horizon is its border, and the sun goes down on the right.
 * Red says where clouds are, so that the hour can let them grow. Green is how much light of the west a cloud catches, and blue is how thick it is.
 */
const CLOUDS = `
varying vec2 k;
vec2 hash(vec2 p) { vec3 q = fract(vec3(p.xyx) * vec3(.1031, .1030, .0973)); q += dot(q, q.yzx + 33.33); return fract((q.xx + q.yz) * q.zy) * 2.0 - 1.0; }
/** A soft noise from -1 to 1. */
float noise(vec2 p) {
  vec2 i = floor(p), f = fract(p), u = f * f * f * (f * (f * 6.0 - 15.0) + 10.0);
  #define G(a) dot(hash(i + a), f - a)
  return 1.4 * mix(mix(G(vec2(0, 0)), G(vec2(1, 0)), u.x), mix(G(vec2(0, 1)), G(vec2(1, 1)), u.x), u.y);
}
float px; // The size of a point of the picture on the layer of the clouds.
uniform int uPlaces; // How many places the painter looks at for each point.
/** How much cloud is over a place. The first axis goes to the west. */
float cloud(vec2 q, int n) {
  q += vec2(66.0, 65.0) + 1.1 * vec2(noise(q * .31 - 2.8), noise(q * .31 + 11.8));
  float sum = noise(q * vec2(.15, .22) + 7.0) * .62, a = .42, f = .62; vec2 p = q * vec2(.8, 1.0);
  for (int i = 0; i < n; i++) {
    float m = noise(p * f + float(i) * 17.3);
    sum += a * (i > 0 ? .5 - 1.6 * abs(m) : m) * smoothstep(.55, .18, px * f); // Details that are smaller than a point of the picture fade out.
    f *= 2.07; a *= .59; p = vec2(.8 * p.x - .6 * p.y, .6 * p.x + .8 * p.y);
  }
  return sum;
}
void main() {
  vec2 t = k * 2.0 - 1.0; float s = max(abs(t.x), abs(t.y)), h = (1.0 - s) * (1.0 - s);
  vec2 q = normalize(t + 1e-5) * sqrt(1.0 - h * h) / (h + .07);
  px = max(length(dFdx(q)), length(dFdy(q)));
  // The first place is the point itself. The next four lie towards the west, where the light has to pass, and the last one lies so near that it shows the slope. The count comes from outside, because a compiler writes out every step of a loop that it knows, and that takes it most of a second.
  float d = 0.0, way = 0.0, slope = 0.0;
  for (int i = 0; i < uPlaces; i++) {
    float c = cloud(q + vec2(i == 0 ? 0.0 : i < 5 ? .09 * float(i * i) + .04 : .10, 0.0), i == 0 ? 9 : i < 5 ? 4 : 6);
    if (i == 0) d = c; else if (i < 5) way += max(0.0, c); else slope = clamp((d - c) * 5.0, 0.0, 1.0);
  }
  float thick = smoothstep(.10, .70, d);
  float lit = exp(-way * 2.6) * mix(1.0, .5, thick) + slope * .8 * exp(-way * .5);
  gl_FragColor = vec4(.3 + .7 * d, lit, thick, 1.0);
}`;

/**
 * The lowest row of the dome lies just under the edge of the ground, because the ground covers everything below it. A look that goes down by more than h / far,
 * with h as the height of the camera, meets the ground in every direction. Where no such ring exists, all points of the row meet straight below and close the dome.
 */
const DOME = `
varying vec3 vDirection;
void main() {
  vDirection = position;
  if (position.y < -.01) {
    vec3 eye = abs(cameraPosition); float far = max(${REACH}.0 - max(eye.x, max(eye.y, eye.z)), 0.0);
    vec2 away = normalize(position.xz) * far;
    vDirection = normalize(vec3(away.x, -1.02 * eye.y - .003 * far, away.y));
  }
  gl_Position = (projectionMatrix * vec4(mat3(viewMatrix) * vDirection, 1.0)).xyww;
}`;

const SKY = `
varying vec3 vDirection;
${AIR_GLSL}
const float ROUND = 6.2831853;
/** A soft noise around the horizon without a seam. */
float ring(float around, float n, float seed) {
  float t = around / ROUND * n, i = floor(t), f = fract(t); f = f * f * (3.0 - 2.0 * f);
  return mix(hash(vec2(mod(i, n), seed)), hash(vec2(mod(i + 1.0, n), seed)), f);
}
void main() {
  vec3 d = normalize(vDirection);
  float up = asin(clamp(d.y, -1.0, 1.0)), f = max(fwidth(up), 2e-4), west = towardWest(d);
  vec4 k = cloudsAt(d, 0.0);
  vec3 c = clouded(skyLight(d, 0.0), d, k);
  // The sun and the glow around it. A thin cloud lets them through.
  float off = 2.0 - 2.0 * dot(d, uSun), through = 1.0 - coverOf(k) * (.3 + .7 * k.b);
  c += uDisc * (exp(-off / .0009) * .05 + exp(-off / .010) * .032) * through + uSunLight * uSunLight * exp(-off / .09) * .016 * through;
  c += uDisc * exp(-off / .00009) * through * through;
  if (uStars > 0.0) {
    // Each field of the sky holds one star, and half of them are too faint to be seen. A star is never smaller than a pixel, so it does not flicker.
    vec2 id = floor(skyPlace(d) * 88.0); vec4 r = fract(vec4(id.xyxy) * vec4(.1031, .1030, .0973, .1099)); r += dot(r, r.wzxy + 33.33); r = fract((r.xxyz + r.yzzw) * r.zywx);
    vec3 aside = d - skyFrom((id + .2 + .6 * r.xy) / 88.0); float size = pow(r.z, 9.0), wide = f * (.6 + .4 * size);
    c += mix(vec3(1.0, .82, .66), vec3(.75, .86, 1.0), r.w) * uStars * (.07 * max(r.z * 2.0 - 1.0, 0.0) + 1.2 * size) * exp(-dot(aside, aside) / (wide * wide)) * smoothstep(.02, .22, d.y) * (1.0 - coverOf(k));
  }
  // Far woods in the haze, up to .0116 above the horizon. The near ones are real and stand around the clearing.
  if (up < .0116 + f) {
    float around = atan(d.z, d.x), top = .0045 + .0040 * ring(around, 29.0, 3.0) + .0022 * ring(around, 171.0, 5.0) + .0009 * ring(around, 811.0, 7.0);
    c = mix(c, mix(uTree * .3, mix(hazeTo(d), uLow, .45 * uDay), .84), clamp(.5 + (top - up) / f, 0.0, 1.0));
  }
  gl_FragColor = vec4(shaken(picture(c)), 1.0);
}`;

export class Sky {
  constructor(renderer, shared) {
    this.renderer = renderer;
    this.clouds = canvasOf(FINE ? 2048 : 1024, FINE ? 2048 : 1024, { wrapS: THREE.ClampToEdgeWrapping, wrapT: THREE.ClampToEdgeWrapping });
    AIR.uClouds.value = this.clouds.texture;
    const dome = new THREE.Mesh(new THREE.SphereGeometry(1, 48, 13, 0, Math.PI * 2, 0, Math.PI * 13 / 24), new THREE.ShaderMaterial({
      uniforms: AIR, side: THREE.BackSide, depthWrite: false,
      vertexShader: DOME, fragmentShader: SKY,
    }));
    dome.frustumCulled = false;
    dome.renderOrder = 10;

    // The lamps at the far edge of the airfield. They go out when the day comes.
    let seed = 21;
    const next = () => (seed = (seed * 16807) % 2147483647) / 2147483647;
    const [position, tint, size] = [[], [], []];
    for (let i = 0; i < 84; i++) {
      const a = (i + next() * 0.9) / 84 * Math.PI * 2;
      const r = 1150 + next() * 450;
      position.push(Math.cos(a) * r, 1.5 + next() * next() * 12, Math.sin(a) * r);
      tint.push(...(next() < 0.7 ? [1, 0.72, 0.42] : [0.86, 0.93, 1]));
      size.push(1.3 + next() * next() * 3.2);
    }
    const g = new THREE.BufferGeometry();
    for (const [name, list, n] of [["position", position, 3], ["tint", tint, 3], ["size", size, 1]]) g.setAttribute(name, new THREE.Float32BufferAttribute(list, n));
    const lamps = new THREE.Points(g, new THREE.ShaderMaterial({
      uniforms: shared, transparent: true, depthWrite: false, blending: THREE.AdditiveBlending,
      vertexShader: "attribute vec3 tint; attribute float size; varying vec3 c; uniform float uScale, uNight; void main(){ c = tint * uNight; gl_Position = projectionMatrix * vec4(mat3(viewMatrix) * (position + vec3(0.0, -cameraPosition.y, 0.0)), 1.0); gl_PointSize = size * 2.2 * uScale; if (uNight < .01) gl_Position = vec4(2.0, 2.0, 2.0, 1.0); }",
      fragmentShader: "varying vec3 c; void main(){ float d = length(gl_PointCoord - .5) * 2.0; gl_FragColor = vec4(c * (smoothstep(.45, .15, d) * .85 + .22 * pow(max(0.0, 1.0 - d), 2.0)), 1.0); }",
    }));
    lamps.frustumCulled = false;
    lamps.renderOrder = -9;
    this.group = new THREE.Group();
    this.group.add(dome, lamps);
    this.lamps = lamps;
  }

  /** Paint the clouds. */
  async prepare() {
    const material = new THREE.ShaderMaterial({ uniforms: { uPlaces: { value: 6 } }, depthTest: false, depthWrite: false, vertexShader: "varying vec2 k; void main(){ k = uv; gl_Position = vec4(position.xy, 0.0, 1.0); }", fragmentShader: CLOUDS });
    const square = new THREE.PlaneGeometry(2, 2).deleteAttribute("normal");
    await this.renderer.compileAsync(new THREE.Mesh(square, material), EYE);
    paintOn(this.renderer, this.clouds, square, material);
    material.dispose();
  }
}
