/** The airfield with its sky, its ground, the cones, the gates and the headlights that reach all of them. */
import * as THREE from "three";
import { AIR, AIR_GLSL, setLight, setWest } from "./light.js";
import { setInk } from "./ink.js";
import { Ground, HEADLIGHTS, LIGHTS, REACH, SHADE, SHADOWS } from "./ground.js";
import { Sky } from "./sky.js";
import { Place } from "./place.js";

const WEST = -1.6; // The sun goes down beside the far end of the runway.

export class Airfield {
  constructor(canvas) {
    this.renderer = new THREE.WebGLRenderer({ canvas, antialias: true, powerPreference: "high-performance" });
    this.renderer.toneMapping = THREE.NoToneMapping; // Every shader makes its own picture from the light.
    this.renderer.outputColorSpace = THREE.LinearSRGBColorSpace; // So a program serves both the page and the picture on the road.
    this.renderer.info.autoReset = false;
    this.scene = new THREE.Scene();
    this.scene.matrixWorldAutoUpdate = false; // It is done once for each picture, and up to three pictures of the scene are drawn for it.
    this.camera = new THREE.PerspectiveCamera(35, 1, 0.4, REACH);
    this.mirrorCamera = new THREE.PerspectiveCamera(35, 1, 0.4, REACH);
    this.mirrorCamera.layers.set(1);
    this.mirror = new THREE.WebGLRenderTarget(8, 8, { depthBuffer: true, generateMipmaps: true, minFilter: THREE.LinearMipmapLinearFilter }); // The rough road needs a blurred picture.
    this.shades = new THREE.WebGLRenderTarget(8, 8, { depthBuffer: false }); // How much light the shadows leave on the ground.
    this.lamps = {
      uLamp: { value: Array.from({ length: LIGHTS }, () => new THREE.Vector4(1e5, 1e5, 0, 1)) },
      uLampColor: { value: Array.from({ length: LIGHTS }, () => new THREE.Vector4(1, 1, 1, 0)) },
    };
    this.view = { ...AIR, uPixels: { value: new THREE.Vector2(1, 1) }, uScale: { value: 1 } };
    this.ground = new Ground(this.renderer, { ...this.view, ...this.lamps, uMirror: { value: this.mirror.texture }, uMirrored: { value: 0 }, uShades: { value: this.shades.texture } });
    this.sky = new Sky(this.renderer, this.view);
    this.sky.lamps.layers.enable(1);
    this.place = new Place(this.view);
    this.course = new THREE.Group().add(this.#cones(), this.#coneShadows(), this.#gate(false), this.#gate(true));
    this.scene.add(this.sky.group, this.ground.mesh, this.place.group, this.course);
    this.pixelRatio = 1;
    this.drawn = null; // The mark at the end of the last picture.
    this.setHour(0.5);
  }

  /** Build all programs side by side and draw one triangle of everything, also of what comes later. The first use of a program takes long, because the page waits for its values and some graphics cards finish it only then. Here nobody sees that. `meanwhile` is work of the page that does not need the programs. */
  async prepare(meanwhile) {
    const { renderer, scene, camera, mirror, mirrorCamera } = this, all = new THREE.Group();
    const none = new THREE.BufferAttribute(new Float32Array(0), 3); // Some shapes come with the first event, but a program must know that they will have places.
    scene.traverse((o) => {
      if (!o.material) return;
      const { attributes, index } = o.geometry, shape = Object.assign(new THREE.InstancedBufferGeometry(), { attributes: { position: none, ...attributes }, index, instanceCount: 1 });
      shape.setDrawRange(0, 3);
      all.add(Object.assign(o.clone(false), { geometry: shape, count: 1, visible: true, frustumCulled: false }));
    });
    const built = Promise.all([this.ground.prepare(), this.sky.prepare(), renderer.compileAsync(all, camera)]);
    meanwhile();
    await built;
    for (const [target, eye, layer] of [[mirror, mirrorCamera, 1], [this.shades, camera, SHADOWS], [null, camera, 0]]) { eye.layers.set(layer); renderer.setRenderTarget(target); renderer.render(all, eye); }
    this.#mark();
    while (this.late) await new Promise(requestAnimationFrame);
  }

  /** Set the hour, from 0 for the clear day to 1 for the night. It may be called for every picture. */
  setHour(hour) {
    setLight(hour);
    setInk(hour);
  }

  /** Put the runway, the cones and the gates of an event on the ground. Only shapes and values change, so no event waits for a program. */
  setCourse(event) {
    const frame = this.ground.setEvent(event);
    setWest(Math.atan2(frame.az, frame.ax) + WEST);
    this.place.setFrame(frame);
    const [cones, shadows, ...gates] = this.course.children;
    for (const { geometry } of this.course.children) geometry.dispose(); // It gives back the memory of the last course.
    const spread = ({ geometry: g }, size, list) => { g.instanceCount = list.length; g.setAttribute("cone", new THREE.InstancedBufferAttribute(Float32Array.from(list.flat()), size)); };
    spread(cones, 4, event.cones.map((c) => [c.x, c.z, c.lying ? 1 : 0, c.points_rad ?? 0]));
    spread(shadows, 3, event.cones.map((c) => [c.x, c.z, c.lying ? 0.45 : 1]));
    [[event.gates.start, 0.4], [event.gates.finish, 1.2]].forEach(([{ x, z, heading_deg, width_m }, deep], i) => {
      const line = gates[i];
      line.geometry = new THREE.PlaneGeometry(width_m, deep).rotateX(-Math.PI / 2);
      line.material.uniforms.uCells.value.x = Math.round(width_m / 0.6);
      line.position.set(x, 0, z);
      line.rotation.y = -heading_deg * Math.PI / 180;
    });
  }

  #coneShape() {
    const sides = 12;
    const profile = [[0.145, 0.028], [0.112, 0.125], [0.066, 0.29], [0.026, 0.435], [0, 0.452]];
    const [position, normal, index] = [[], [], []];
    for (let k = 0; k < sides; k++) {
      const a = k / sides * Math.PI * 2, [s, c] = [Math.sin(a), Math.cos(a)], next = (k + 1) % sides * profile.length;
      profile.forEach(([r, y], j) => {
        position.push(s * r, y, c * r); normal.push(s * 0.965, 0.262, c * 0.965);
        const [p, q] = [k * profile.length + j, next + j];
        if (j < profile.length - 1) index.push(p, q, q + 1, p, q + 1, p + 1);
      });
    }
    const base = new THREE.BoxGeometry(0.36, 0.028, 0.36).translate(0, 0.014, 0), before = position.length / 3;
    position.push(...base.attributes.position.array);
    normal.push(...base.attributes.normal.array);
    index.push(...Array.from(base.index.array, (i) => before + i));
    const g = new THREE.InstancedBufferGeometry().setIndex(index);
    g.setAttribute("position", new THREE.Float32BufferAttribute(position, 3));
    g.setAttribute("normal", new THREE.Float32BufferAttribute(normal, 3));
    g.setAttribute("cone", new THREE.InstancedBufferAttribute(new Float32Array(4), 4)); // The places come with an event.
    return g;
  }

  /** Each cone as (x, z, lying, direction). Far cones grow so that they stay visible. */
  #cones() {
    const mesh = new THREE.Mesh(this.#coneShape(), new THREE.ShaderMaterial({
      uniforms: { ...this.lamps, ...this.view },
      vertexShader: `
        attribute vec4 cone; varying vec3 n; varying vec3 w; varying vec3 y; uniform vec2 uPixels; uniform float uScale;
        void main() {
          vec3 q = position; vec3 m = normal; y = position;
          if (cone.z > .5) {
            // The cone lies on its side, so its axis is level and points to the cone that the car must pass.
            q = vec3(q.x, .165 - position.y * .30 + q.z * .96, -position.y * .95 + .2 - q.z * .28);
            m = vec3(m.x, m.z * .96 - m.y * .28, -m.y * .96 - m.z * .28);
            float s = sin(cone.w), c = cos(cone.w);
            q = vec3(q.x * c - q.z * s, q.y, q.x * s + q.z * c);
            m = vec3(m.x * c - m.z * s, m.y, m.x * s + m.z * c);
          }
          vec4 at = viewMatrix * vec4(cone.x, 0.0, cone.y, 1.0);
          float tall = .45 * projectionMatrix[1][1] * uPixels.y * .5 / max(1.0, -at.z);
          float grow = clamp(6.5 * uScale / max(tall, .001), 1.0, 9.0);
          w = vec3(cone.x, 0.0, cone.y) + q * grow;
          n = m;
          gl_Position = projectionMatrix * viewMatrix * vec4(w, 1.0);
        }`,
      fragmentShader: `
        varying vec3 n; varying vec3 w; varying vec3 y;
        ${AIR_GLSL} ${HEADLIGHTS}
        void main() {
          vec3 m = normalize(n), v = normalize(cameraPosition - w);
          float f = fwidth(y.y) + 1e-4;
          float collar = clamp(min(y.y - .205, .285 - y.y) / f + .5, 0.0, 1.0) * smoothstep(.075, .030, f); // A small cone is only orange.
          vec3 skin = mix(vec3(.80, .048, .006), vec3(.80, .80, .77), collar);
          skin *= mix(.62, 1.0, smoothstep(.026, .034, y.y)); // The foot is a little darker.
          skin = mix(skin, vec3(.05, .006, .002), step(y.y, .001) * smoothstep(.135, .125, length(y.xz))); // A cone is hollow, which shows when it lies.
          float up = .5 + .5 * m.y;
          vec3 c = skin * (uSunLight * (max(dot(m, uSun), 0.0) + .06) + uSkyLight * (.42 + .58 * up) + uSunLight * max(uSun.y, 0.0) * .14 * (1.0 - up));
          c += skin * uNight * .58; // The plastic glows a little in the last light, so that no cone gets lost.
          vec3 bounce = reflect(-v, m);
          c += skyLight(bounce, .5) * .035 + uSunLight * pow(max(dot(bounce, uSun), 0.0), 20.0) * .10;
          for (int i = 0; i < ${LIGHTS}; i++) {
            float b = beam(uLamp[i], w.xz) * uLampColor[i].a * uNight;
            float facing = max(0.0, dot(m, normalize(vec3(uLamp[i].x - w.x, .5, uLamp[i].y - w.z))));
            float back = max(0.0, dot(v, normalize(vec3(uLamp[i].x - w.x, .8, uLamp[i].y - w.z))));
            c += skin * uLampColor[i].rgb * b * (facing * 1.5 + collar * pow(back, 6.0) * 2.6);
          }
          float far = length(cameraPosition - w);
          c = mix(c, uAir, (1.0 - exp(-pow(far / 3600.0, 1.7))) * .6);
          gl_FragColor = vec4(picture(c), 1.0);
        }`,
    }));
    mesh.frustumCulled = false;
    mesh.layers.enable(1);
    return mesh;
  }

  /** The shadows of the cones. They lie away from the sun, or at night from the moon, and in the evening also away from the headlights, where they turn while a car goes by. */
  #coneShadows() {
    const g = new THREE.InstancedBufferGeometry();
    const [corner, lamp] = [[], []];
    for (let i = 0; i <= LIGHTS; i++) for (const [x, y] of [[-1, 0], [1, 0], [1, 1], [-1, 0], [1, 1], [-1, 1]]) { corner.push(x, y, 0); lamp.push(i); }
    g.setAttribute("position", new THREE.Float32BufferAttribute(corner, 3));
    g.setAttribute("lamp", new THREE.Float32BufferAttribute(lamp, 1));
    g.setAttribute("cone", new THREE.InstancedBufferAttribute(new Float32Array(3), 3));
    const mesh = new THREE.Mesh(g, new THREE.ShaderMaterial({
      uniforms: { ...this.lamps, ...this.view }, ...SHADE,
      vertexShader: `
        attribute float lamp; attribute vec3 cone; varying vec2 k; varying vec3 form; varying vec3 left; uniform vec2 uFall, uPixels; uniform float uScale, uNight;
        ${HEADLIGHTS}
        void main() {
          vec2 away; float reach, wide = .15, shown = 1.0;
          if (lamp > ${LIGHTS}.0 - .5) {
            vec4 at = viewMatrix * vec4(cone.x, 0.0, cone.y, 1.0);
            float grow = clamp(6.5 * uScale / max(.45 * projectionMatrix[1][1] * uPixels.y * .5 / max(1.0, -at.z), .001), 1.0, 9.0);
            away = normalize(uFall); reach = sqrt(grow) * cone.z * .45 * length(uFall); wide *= grow;
            left = vec3(0.0, 1.0, 1.0); form = vec3(.02 * grow, .012 * reach, .92);
          } else {
            vec4 l = lamp < .5 ? uLamp[0] : uLamp[1]; float on = lamp < .5 ? uLampColor[0].a : uLampColor[1].a;
            away = cone.xy - l.xy; float d = length(away); away /= max(d, .01);
            shown = on * uNight * smoothstep(.02, .3, beam(l, cone.xy)) * smoothstep(.8, 2.5, d);
            reach = cone.z * min(9.0, .45 * d / .28); left = vec3(1.0, 1.0, 1.0 - shown); form = vec3(.02, .10, 0.0);
          }
          float room = wide + form.x + form.y;
          k = vec2(position.x * room / wide, position.y * 1.06); form.xy /= wide;
          vec2 q = cone.xy + away * (k.y * reach - .04) + vec2(-away.y, away.x) * position.x * room;
          gl_Position = projectionMatrix * viewMatrix * vec4(q.x, 0.0, q.y, 1.0);
          if (shown < .01) gl_Position = vec4(2.0, 2.0, 2.0, 1.0);
        }`,
      fragmentShader: `varying vec2 k; varying vec3 form; varying vec3 left;
        void main() {
          // The shadow of the sun is as narrow as the cone at each height, and its edge gets softer on the way. The one of a lamp fades instead.
          float wide = 1.0 - form.z * k.y, soft = form.x + form.y * k.y + .5 * fwidth(k.x), fade = form.z > 0.0 ? 1.0 : 1.0 - k.y;
          gl_FragColor = vec4(mix(vec3(1.0), left, smoothstep(wide + soft, wide - soft, abs(k.x)) * smoothstep(1.06, .9, k.y) * fade), 1.0);
        }`,
    }));
    mesh.frustumCulled = false;
    mesh.layers.set(SHADOWS);
    return mesh;
  }

  /** A painted line across the road. In the evening it is a line of light. The finish is chequered. */
  #gate(chequered) {
    const line = new THREE.Mesh(new THREE.PlaneGeometry(), new THREE.ShaderMaterial({
      transparent: true, depthWrite: false, uniforms: { ...this.view, uCells: { value: new THREE.Vector2(1, 2) }, uChequered: { value: chequered ? 1 : 0 } },
      vertexShader: "varying vec2 k; void main(){ k = uv; gl_Position = projectionMatrix * modelViewMatrix * vec4(position, 1.0); }",
      fragmentShader: `varying vec2 k; uniform vec2 uCells; uniform float uChequered; uniform float uNight;
        void main() {
          vec2 c = k * uCells, f = fwidth(c), s = clamp((abs(fract(c * .5) - .5) - .25) / f * 2.0, -.5, .5);
          float check = mix(.5, .5 + 2.0 * s.x * s.y, 1.0 - smoothstep(.4, 1.2, max(f.x, f.y)));
          float white = mix(1.0, check, uChequered);
          vec2 e = min(k, 1.0 - k) / fwidth(k);
          gl_FragColor = vec4(mix(vec3(.02), vec3(.95, .95, .94), white), clamp(min(e.x, e.y) + .5, 0.0, 1.0) * mix(.94, .86, uNight));
        }`,
    }));
    line.renderOrder = 2;
    return line;
  }

  /** The headlights of car `i`. They fall on the road in front of the bumper. */
  setLamp(i, state, color, strength) {
    const [fx, fz] = [Math.sin(state.h), -Math.cos(state.h)];
    this.lamps.uLamp.value[i].set(state.x + fx * 2.3, state.z + fz * 2.3, fx, fz);
    this.lamps.uLampColor.value[i].set(color.r, color.g, color.b, strength);
  }

  resize(width, height, pixelRatio) {
    this.pixelRatio = pixelRatio;
    this.renderer.setPixelRatio(pixelRatio);
    this.renderer.setSize(width, height, false);
    const [w, h] = [Math.round(width * pixelRatio), Math.round(height * pixelRatio)];
    this.mirrorShare = Math.min(0.5, 420 / Math.max(w, h)); // The rough road looks only at soft copies of this picture, so it can be small.
    this.mirror.setSize(Math.round(w * this.mirrorShare), Math.round(h * this.mirrorShare));
    this.shades.setSize(Math.min(w, width), Math.min(h, height));
    this.camera.aspect = width / height;
    this.view.uPixels.value.set(w, h);
    this.view.uScale.value = pixelRatio;
  }

  /** Draw the picture. In the evening and with a low camera the damp ground mirrors the lamps and the cones, so that image is drawn first. */
  render() {
    const { camera, renderer } = this;
    renderer.info.reset();
    this.scene.updateMatrixWorld();
    camera.updateMatrixWorld();
    const e = camera.matrixWorld.elements;
    const flat = 1 - Math.min(1, Math.max(0, (e[9] - 0.30) / 0.22)); // e[9] is how steeply the camera looks down.
    const mirrored = this.ground.uniforms.uMirrored.value = flat * AIR.uNight.value;
    if (mirrored > 0.004) this.#mirror(e);
    renderer.setClearColor(0xffffff);
    camera.layers.set(SHADOWS);
    renderer.setRenderTarget(this.shades);
    renderer.render(this.scene, camera);
    renderer.setRenderTarget(null);
    camera.layers.set(0);
    renderer.setClearColor(0x000000);
    renderer.render(this.scene, camera);
    this.#mark();
  }

  /** Put a mark after a picture. The graphics card reaches it when the picture is finished. */
  #mark() {
    const gl = this.renderer.getContext();
    gl.deleteSync(this.drawn);
    this.drawn = gl.fenceSync(gl.SYNC_GPU_COMMANDS_COMPLETE, 0);
    gl.flush();
  }

  /** True while the graphics card still draws the last picture. */
  get late() {
    const gl = this.renderer.getContext();
    return Boolean(this.drawn) && gl.getSyncParameter(this.drawn, gl.SYNC_STATUS) === gl.UNSIGNALED;
  }

  /** The camera carries a lens shift, which is turned round for the mirror. */
  #mirror(e) {
    const { camera, mirrorCamera: m, renderer } = this;
    m.position.set(camera.position.x, -camera.position.y, camera.position.z);
    m.up.set(e[4], -e[5], e[6]);
    m.lookAt(camera.position.x - e[8], -(camera.position.y - e[9]), camera.position.z - e[10]);
    m.updateMatrixWorld();
    m.matrixWorldInverse.copy(m.matrixWorld).invert();
    m.projectionMatrix.copy(camera.projectionMatrix);
    m.projectionMatrix.elements[8] *= -1;
    m.projectionMatrixInverse.copy(m.projectionMatrix).invert();
    this.view.uPixels.value.multiplyScalar(this.mirrorShare);
    this.view.uScale.value *= this.mirrorShare;
    renderer.setRenderTarget(this.mirror);
    renderer.render(this.scene, m);
    renderer.setRenderTarget(null);
    this.view.uPixels.value.divideScalar(this.mirrorShare);
    this.view.uScale.value /= this.mirrorShare;
  }
}
