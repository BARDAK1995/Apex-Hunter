/** The sky with its clouds, the far woods, and the few lamps at the edge of the airfield. */
import * as THREE from "three";
import { AIR, AIR_GLSL } from "./light.js";
import { REACH } from "./ground.js";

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
varying vec3 vDirection; uniform sampler2D uTile;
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
  vec3 c = skyLight(d, 0.0);
  float glow = max(dot(d, uSun), 0.0);
  c += uSunLight * (pow(glow, 900.0) * 5.0 + pow(glow, 24.0) * .10);
  // Thin clouds. Near the horizon they lie as long bars in the last light.
  if (d.y > 0.0) {
    vec2 q = d.xz / (d.y + .05), wind = vec2(q.x * .8 + q.y * .6, q.y * .8 - q.x * .6) * vec2(.45, 1.0);
    wind += (vec2(textureLod(uTile, wind * .03, 2.0).g, textureLod(uTile, wind * .03 + .5, 2.0).g) - .5) * 2.6;
    float veil = textureLod(uTile, wind * .021 + .3, 1.0).g * .54 + textureLod(uTile, wind * .067 + .7, 1.0).g * .28 + textureLod(uTile, wind * .21, 1.0).g * .18;
    float cloud = smoothstep(mix(.52, .60, uHour), mix(.78, .84, uHour), veil) * smoothstep(.010, .06, d.y) * (1.0 - smoothstep(.35, .8, d.y));
    c = mix(c, uCloud * mix(.8, 1.1, west), cloud * mix(.70, .62, uHour));
  }
  // Far woods in the haze, up to .0116 above the horizon. The near ones are real and stand around the clearing.
  if (up < .0116 + f) {
    float around = atan(d.z, d.x), top = .0045 + .0040 * ring(around, 29.0, 3.0) + .0022 * ring(around, 171.0, 5.0) + .0009 * ring(around, 811.0, 7.0);
    c = mix(c, mix(uTree * .3, mix(uAir, uLow, .5), mix(.30, .86, uHour)), clamp(.5 + (top - up) / f, 0.0, 1.0));
  }
  gl_FragColor = vec4(shaken(picture(c)), 1.0);
}`;

export class Sky {
  constructor(tile, shared) {
    this.uniforms = { ...AIR, uTile: tile };
    const dome = new THREE.Mesh(new THREE.SphereGeometry(1, 48, 13, 0, Math.PI * 2, 0, Math.PI * 13 / 24), new THREE.ShaderMaterial({
      uniforms: this.uniforms, side: THREE.BackSide, depthTest: false, depthWrite: false,
      vertexShader: DOME, fragmentShader: SKY,
    }));
    dome.frustumCulled = false;
    dome.renderOrder = -10;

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
}
