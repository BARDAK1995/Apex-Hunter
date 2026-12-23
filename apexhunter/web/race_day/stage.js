/** Everything that is drawn in three dimensions. It puts the cars, the lines and the marks of the race into the scene for one moment. */
import { NightScene } from "./scene.js";
import { Car, Crowd, LAMPS, glassOf } from "./car.js";
import { Embers, Flares, Lines, Sheet, Trail, pair, part } from "./trails.js";
import { ease } from "./camera.js";
import { LIGHT } from "./ink.js";

const clamp = (v, a, b) => Math.min(b, Math.max(a, v));
const glide = (now, goal, dt, speed) => (Math.abs(goal - now) < 0.004 ? goal : now + (goal - now) * (1 - Math.exp(-dt * speed)));

export class Stage {
  constructor(canvas) {
    this.picture = new NightScene(canvas);
    const { view, scene } = this.picture;
    this.cars = [new Car(LIGHT.a, 19), new Car(LIGHT.b, 21)];
    this.crowd = new Crowd(23);
    this.trails = [new Trail(view, LIGHT.a), new Trail(view, LIGHT.b)];
    this.embers = new Embers(view, LIGHT.ember);
    this.sheet = new Sheet(view, LIGHT.a, LIGHT.b);
    this.marks = new Lines(view, 320);
    this.flares = new Flares(view, 90);
    scene.add(this.embers.mesh, this.trails[0].mesh, this.sheet.group, this.marks.mesh, this.crowd.group, ...this.cars.map((c) => c.group), this.flares.points);
    this.power = { sheet: 0, marks: 0, crowd: 0, focus: 0, lean: 0, rise: 10 }; // Strengths that glide to their goals.
    this.awake = [];
    this.old = true; // The lines must be made again.
  }

  /** Set the hour from 0 (evening) to 1 (day). */
  setHour(hour) { this.picture.setHour(hour); }

  setEvent(event) {
    this.event = event;
    this.picture.setCourse(event);
    this.embers.setRuns(event.tracks);
    this.awake = event.tracks.map(() => 0);
    this.power.sheet = 0;
    this.old = true;
  }

  /** Let the graphics card prepare everything that can appear, also what is hidden now. The picture on the road mirror needs its own version. Without this the first tap on "All runs" waits for a second. */
  async prepare() {
    const { renderer, scene, camera, mirror, mirrorCamera } = this.picture;
    await renderer.compileAsync(scene, camera);
    renderer.setRenderTarget(mirror);
    const mirrored = renderer.compileAsync(scene, mirrorCamera);
    renderer.setRenderTarget(null);
    await mirrored;
  }

  /**
   * Draw one moment. `metre` is how many metres one pixel shows at the cars, `reveal` is how much of the course is drawn at the opening,
   * `fix` is the stretch of the headline, and `lean` tilts the sheet of the gap to the outside. The answer is true while something glides.
   */
  draw({ race, dt, quick, metre, reveal, everyone, metric, wake, fix, lean, height }) {
    const { event, power, trails, sheet, embers, marks } = this;
    const { stretch } = race;
    const inCorner = stretch.kind !== "course";
    let busy = false;
    const kind = inCorner ? "speed" : "gap"; // The whole course shows who was ahead, and a corner shows how fast both were.
    if (sheet.kind !== kind) sheet.setSheet(kind, quick ? 0 : 700);
    busy = sheet.step(dt) || busy;
    const near = (key, goal, speed = 4) => { power[key] = quick ? goal : glide(power[key], goal, dt, speed); if (power[key] !== goal) busy = true; };
    near("sheet", race.solo ? 0 : 1);
    near("marks", inCorner ? 1 : 0);
    near("crowd", everyone ? 1 : 0);
    near("focus", inCorner || everyone || !fix ? 0 : 1);
    near("lean", inCorner ? 0 : lean);

    if (this.old) {
      if (race.solo) part(...trails);
      race.slots.forEach(({ run, before, share }, i) => trails[i].set((before ?? run).line, run.line, before ? ease(share) : 1));
      if (!race.solo) pair(...trails); // The first trail draws both lines.
      sheet.set(trails[0], race.lineStations, race.lineGapShown(), trails[1]);
      this.old = false;
    }
    const { start_m, end_m } = stretch;
    const length = event.course.length_m;
    const [from, to] = inCorner ? [start_m, end_m] : [-40, reveal < 1 ? length * ease(reveal) * 1.06 : length + 40];
    const dash = Math.max(1.6, metre * 9);
    trails.forEach(({ uniforms: u }, i) => {
      u.uNow.value = reveal < 1 ? 1e3 : race.slots[i].time;
      u.uFrom.value = from; u.uTo.value = to;
      u.uOutside.value = reveal < 1 ? 0 : 0.2;
      u.uAhead.value = inCorner ? 0.42 : 0.6 - 0.3 * power.crowd;
      u.uPulse.value = inCorner ? 1 : 0;
      u.uPulseStart.value = race.slots[i].run.timeAt(start_m);
      u.uDash.value = dash;
    });
    const zero = race.gapAt(start_m, race.gapShown());
    const rise = (inCorner ? Math.min(3.2, (end_m - start_m) * 0.045) : metre * height) / this.#range(race, zero);
    power.rise = quick || Math.abs(rise - power.rise) < 0.01 * rise ? rise : glide(power.rise, rise, dt, 5);
    if (power.rise !== rise) busy = true;
    const values = { uNow: reveal < 1 ? 1e3 : race.slots[0].time, uFrom: from, uTo: to, uZero: zero, uRise: power.rise, uPower: power.sheet * (1 - power.crowd * 0.9), uAhead: 0.62, uFocus: power.focus, uLean: power.lean, uDash: dash, uTall: inCorner ? 0.17 : metre * height / 26, uGrade: metric ? 30 / 3.6 : 20 * 0.44704 };
    if (fix) Object.assign(values, { uFocusFrom: fix.start_m, uFocusTo: fix.end_m });
    for (const [key, value] of Object.entries(values)) sheet.uniforms[key].value = value;

    event.tracks.forEach((t, i) => {
      const chosen = t === race.a || t === race.b;
      const goal = wake === t ? 1 : chosen ? 0 : everyone ? 0.5 : inCorner ? 0.26 : 0.17;
      this.awake[i] = quick ? goal : glide(this.awake[i], goal, dt, 9);
      if (this.awake[i] !== goal) busy = true;
      embers.wake[i] = this.awake[i];
    });
    Object.entries({ uFrom: from, uTo: to, uDash: dash, uHot: power.crowd, uNow: race.clock }).forEach(([key, value]) => { embers.uniforms[key].value = value; });
    marks.uniforms.uPower.value = power.marks;
    marks.uniforms.uNow.value = race.clock;
    marks.mesh.visible = power.marks > 0.01;
    this.#cars(race, metre, reveal, wake);
    return busy;
  }

  /** The largest gap in the shown part. The sheet of light uses its full height for it. */
  #range(race) {
    const { start_m, end_m } = race.stretch;
    if (this.range?.gap === race.gap && this.range.from === start_m && this.range.to === end_m) return this.range.value;
    let value = 0.05;
    for (let s = Math.ceil(start_m); s <= end_m; s++) value = Math.max(value, Math.abs(race.gapAt(s) - race.gapAt(start_m)));
    this.range = { gap: race.gap, from: start_m, to: end_m, value };
    return value;
  }

  #cars(race, metre, reveal, wake) {
    const { cars, crowd, flares, picture, power, event } = this;
    const carPx = 4.72 / metre;
    const star = 1 - clamp((carPx - 34) / 50, 0, 1); // Far away a car is a point of light, and near it is a car.
    const [sa, sb] = race.slots.map((s) => s.state);
    const lit = reveal < 1 ? 0 : race.shutter;
    flares.begin();
    race.slots.forEach((slot, i) => {
      const { state } = slot;
      const here = i < race.racing.length ? lit : 0;
      cars[i].setNumber(slot.run.label.replace(/^\D+/, ""));
      cars[i].set(state, slot.station, here * (state.over ? 0.45 : 1), i ? glassOf(sa, sb) : 0); // Where both cars share a place, the second one is a shell of glass.
      picture.setLamp(i, state, i ? LIGHT.lampB : LIGHT.lampA, here * (carPx > 8 ? 1 : 0.8));
      flares.add(state.x, 0.7, state.z, i ? LIGHT.b : LIGHT.a, here * star * 1.1, 9, i ? 46 : 54, 1);
      this.#glow(state, here * (1 - star));
    });
    crowd.begin(race.racing.map((s) => s.state), picture.camera.position);
    if (power.crowd > 0.01) {
      for (const t of event.tracks) {
        if (t === race.a || t === race.b) continue;
        const s = t.at(race.timeOf(t), this.other ??= {});
        crowd.add(s);
        flares.add(s.x, 0.7, s.z, LIGHT.ember, power.crowd * lit * (wake === t ? 1.4 : 0.75) * (0.35 + 0.65 * star), 5, wake === t ? 40 : 24, 0.6);
      }
    }
    crowd.end(power.crowd * 0.75 * lit);
    flares.end();
  }

  /** The light around the lamps of a car that is near. */
  #glow(s, strength) {
    if (strength < 0.02) return;
    const eye = this.picture.camera.position;
    const [sin, cos] = [Math.sin(s.h), Math.cos(s.h)];
    for (const [x, y, z, forward] of LAMPS) {
      const [wx, wz] = [s.x + cos * x - sin * z, s.z + sin * x + cos * z];
      const [ex, ez] = [eye.x - wx, eye.z - wz];
      const facing = (ex * sin - ez * cos) * forward / Math.hypot(ex, ez, eye.y - y);
      if (facing < 0.02) continue;
      if (forward > 0) this.flares.add(wx, y, wz, LIGHT.lampA, strength * facing * 1.1, 2.4, 10, facing ** 2);
      else this.flares.add(wx, y, wz, LIGHT.red, strength * facing * (s.brake ? 1.2 : 0.45), s.brake ? 1.7 : 1.1, 6, 0);
    }
  }
}
