import {
  AmbientLight,
  AxesHelper,
  Color,
  CylinderGeometry,
  DirectionalLight,
  GridHelper,
  Group,
  Mesh,
  MeshStandardMaterial,
  PerspectiveCamera,
  Quaternion,
  Scene,
  SphereGeometry,
  Vector3,
  WebGLRenderer,
} from "three";
import { OrbitControls } from "three/examples/jsm/controls/OrbitControls.js";
import { TransformControls } from "three/examples/jsm/controls/TransformControls.js";
import type { ArmInfo, Model } from "./api";
import { baseToWorld, type JointValues, linkPoses, tipWorld, worldToBase } from "./robot";

/*
 * A stick-figure robot drawn from the URDF's joint tree: a rod from each link's origin to its
 * child's, and a ball at every moving joint. Meshes aren't loaded (the URDF's mesh paths point
 * into the CAD repo), so this is a stand-in for the real shape, true to the kinematics.
 *
 * Two figures share the scene: the robot as it is (current) and, for the selected arm, where
 * it's going (target, in the accent colour). A handle at the target's hand can be dragged; the
 * page solves IK for wherever it's dropped.
 */

const UP = new Vector3(0, 1, 0);

type Palette = { body: Color; arm: Color; accent: Color; bad: Color; grid: Color };

class Figure {
  readonly group = new Group();
  private rods = new Map<string, Mesh>();
  private balls = new Map<string, Mesh>();

  constructor(
    private model: Model,
    private only: Set<string> | null,
    private material: (joint: string) => MeshStandardMaterial,
    private radius: number
  ) {
    const rod = new CylinderGeometry(1, 1, 1, 10);
    const ball = new SphereGeometry(1, 16, 12);
    for (const j of model.tree) {
      if (only && !only.has(j.name)) continue;
      const m = this.material(j.name);
      const r = new Mesh(rod, m);
      this.rods.set(j.name, r);
      this.group.add(r);
      if (j.type !== "fixed") {
        const b = new Mesh(ball, m);
        b.scale.setScalar(radius * 2.2);
        this.balls.set(j.name, b);
        this.group.add(b);
      }
    }
  }

  update(values: JointValues) {
    const poses = linkPoses(this.model, values);
    for (const j of this.model.tree) {
      const rod = this.rods.get(j.name);
      if (!rod) continue;
      const a = new Vector3().setFromMatrixPosition(poses.get(j.parent)!);
      const b = new Vector3().setFromMatrixPosition(poses.get(j.child)!);
      const d = b.clone().sub(a);
      const length = d.length();
      rod.visible = length > 1e-5;
      if (rod.visible) {
        rod.position.copy(a).addScaledVector(d, 0.5);
        rod.quaternion.copy(new Quaternion().setFromUnitVectors(UP, d.normalize()));
        rod.scale.set(this.radius, length, this.radius);
      }
      this.balls.get(j.name)?.position.copy(b);
    }
    return poses;
  }
}

export type SceneInput = {
  arm: ArmInfo;
  current: JointValues;
  /** Target joint values of the selected arm, or null to hide the target figure. */
  target: JointValues | null;
  /** Where the handle sits, in the arm's base frame (mm). */
  handle: [number, number, number] | null;
  reachable: boolean;
};

export class ArmScene {
  private renderer: WebGLRenderer;
  private scene = new Scene();
  private camera = new PerspectiveCamera(40, 1, 0.01, 50);
  private orbit: OrbitControls;
  private gizmo: TransformControls;
  private handle: Mesh;
  private currentTip: Mesh;
  private current: Figure;
  private target: Figure | null = null;
  private targetArm: string | null = null;
  private palette: Palette;
  private materials: { body: MeshStandardMaterial; arm: MeshStandardMaterial; ghost: MeshStandardMaterial };
  private handleOk: MeshStandardMaterial;
  private handleBad: MeshStandardMaterial;
  private resize: ResizeObserver;
  private input: SceneInput | null = null;
  private dragging = false;
  private frame = 0;
  private rodRadius = 0.004;

  constructor(
    private container: HTMLElement,
    private model: Model,
    private onDrag: (mm: [number, number, number], final: boolean) => void
  ) {
    this.palette = readPalette(container);
    this.renderer = new WebGLRenderer({ antialias: true, alpha: true });
    this.renderer.setPixelRatio(Math.min(window.devicePixelRatio, 2));
    container.appendChild(this.renderer.domElement);
    this.renderer.domElement.style.display = "block";
    this.renderer.domElement.style.touchAction = "none";

    this.scene.add(new AmbientLight(0xffffff, 1.6));
    const sun = new DirectionalLight(0xffffff, 1.6);
    sun.position.set(1, -2, 3);
    this.scene.add(sun);

    // URDF frames are Z-up.
    this.camera.up.set(0, 0, 1);
    const zero = linkPoses(model, {});
    const points = [...zero.values()].map((m) => new Vector3().setFromMatrixPosition(m));
    const centre = points.reduce((s, p) => s.add(p), new Vector3()).divideScalar(Math.max(1, points.length));
    const radius = Math.max(0.15, ...points.map((p) => p.distanceTo(centre)));
    // Frame the arms, not the whole robot: centre on their links, back off by their reach.
    const armLinks = new Set(model.arms.flatMap((a) => [a.base_link, a.tip_link]));
    for (const j of model.tree) if (model.arms.some((a) => a.path.includes(j.name))) armLinks.add(j.child);
    const armPoints = [...armLinks].flatMap((l) => (zero.has(l) ? [new Vector3().setFromMatrixPosition(zero.get(l)!)] : []));
    const focus = armPoints.length
      ? armPoints.reduce((s, p) => s.add(p), new Vector3()).divideScalar(armPoints.length)
      : centre.clone();
    const reach = Math.max(0.1, ...model.arms.map((a) => a.reach_mm / 1000));
    this.camera.position.copy(focus).add(new Vector3(reach * 2.4, -reach * 2.8, reach * 1.4));
    this.orbit = new OrbitControls(this.camera, this.renderer.domElement);
    this.orbit.target.copy(focus);
    this.orbit.addEventListener("change", () => this.render());
    this.orbit.update();

    const grid = new GridHelper(radius * 4, 20, this.palette.grid, this.palette.grid);
    grid.rotateX(Math.PI / 2);
    grid.position.set(centre.x, centre.y, Math.min(...points.map((p) => p.z)));
    for (const m of [grid.material].flat()) {
      m.transparent = true;
      m.opacity = 0.35;
    }
    this.scene.add(grid);
    this.scene.add(new AxesHelper(radius * 0.25));

    const solid = (c: Color, opacity = 1) =>
      new MeshStandardMaterial({ color: c, roughness: 0.6, transparent: opacity < 1, opacity });
    this.materials = {
      body: solid(this.palette.body, 0.45),
      arm: solid(this.palette.arm),
      ghost: solid(this.palette.accent, 0.55),
    };
    this.handleOk = solid(this.palette.accent, 0.9);
    this.handleBad = solid(this.palette.bad, 0.9);

    const armJoints = new Set(model.arms.flatMap((a) => a.path));
    const rodRadius = (this.rodRadius = Math.max(0.003, radius * 0.012));
    this.current = new Figure(
      model,
      null,
      (j) => (armJoints.has(j) ? this.materials.arm : this.materials.body),
      rodRadius
    );
    this.scene.add(this.current.group);

    const ball = new SphereGeometry(1, 20, 16);
    this.currentTip = new Mesh(ball, this.materials.arm);
    this.currentTip.scale.setScalar(rodRadius * 2.5);
    this.scene.add(this.currentTip);
    this.handle = new Mesh(ball, this.handleOk);
    this.handle.scale.setScalar(rodRadius * 3.5);
    this.scene.add(this.handle);

    this.gizmo = new TransformControls(this.camera, this.renderer.domElement);
    this.gizmo.setSize(0.7);
    this.gizmo.attach(this.handle);
    this.gizmo.addEventListener("change", () => this.render());
    this.gizmo.addEventListener("dragging-changed", (e) => {
      this.dragging = Boolean((e as unknown as { value: boolean }).value);
      this.orbit.enabled = !this.dragging;
      if (!this.dragging) this.emitDrag(true);
    });
    this.gizmo.addEventListener("objectChange", () => this.emitDrag(false));
    this.scene.add(this.gizmo.getHelper());

    this.resize = new ResizeObserver(() => this.fit());
    this.resize.observe(container);
    this.fit();
  }

  set(input: SceneInput) {
    this.input = input;
    const { arm } = input;
    if (this.targetArm !== arm.name) {
      if (this.target) this.scene.remove(this.target.group);
      // Slightly fatter than the current figure, so it reads on top of it.
      this.target = new Figure(this.model, new Set(arm.path), () => this.materials.ghost, this.rodRadius * 1.3);
      this.scene.add(this.target.group);
      this.targetArm = arm.name;
    }
    const poses = this.current.update(input.current);
    this.currentTip.position.copy(tipWorld(arm, poses));

    this.target!.group.visible = input.target !== null;
    if (input.target) this.target!.update({ ...input.current, ...input.target });

    this.handle.visible = input.handle !== null;
    this.gizmo.enabled = input.handle !== null;
    this.gizmo.getHelper().visible = input.handle !== null;
    this.handle.material = input.reachable ? this.handleOk : this.handleBad;
    if (input.handle && !this.dragging) this.handle.position.copy(baseToWorld(arm, poses, input.handle));
    this.render();
  }

  dispose() {
    cancelAnimationFrame(this.frame);
    this.resize.disconnect();
    this.gizmo.detach();
    this.gizmo.dispose();
    this.orbit.dispose();
    this.renderer.dispose();
    this.renderer.domElement.remove();
  }

  private emitDrag(final: boolean) {
    if (!this.input) return;
    const poses = linkPoses(this.model, this.input.current);
    this.onDrag(worldToBase(this.input.arm, poses, this.handle.position.clone()), final);
  }

  private fit() {
    const w = this.container.clientWidth;
    const h = this.container.clientHeight;
    if (!w || !h) return;
    this.renderer.setSize(w, h, false);
    this.renderer.domElement.style.width = "100%";
    this.renderer.domElement.style.height = "100%";
    this.camera.aspect = w / h;
    this.camera.updateProjectionMatrix();
    this.render();
  }

  private render() {
    cancelAnimationFrame(this.frame);
    this.frame = requestAnimationFrame(() => {
      this.renderer.render(this.scene, this.camera);
      // Where the handle is on screen, for end-to-end tests that drag it.
      const p = this.handle.position.clone().project(this.camera);
      this.container.dataset.handle = `${Math.round(((p.x + 1) / 2) * this.container.clientWidth)},${Math.round(((1 - p.y) / 2) * this.container.clientHeight)}`;
    });
  }
}

/** Colours from the page's theme, so the scene follows the Driver Station's light and dark modes. */
function readPalette(el: HTMLElement): Palette {
  const style = getComputedStyle(el);
  const pick = (value: string, fallback: string) => {
    const c = new Color(fallback);
    const v = value.trim();
    if (/^(#|rgb|hsl)/i.test(v)) c.setStyle(v);
    return c;
  };
  const text = pick(style.color, "#888888");
  return {
    body: text.clone(),
    arm: text.clone(),
    accent: pick(style.getPropertyValue("--ui-brand"), "#3864f0"),
    bad: pick(style.getPropertyValue("--ui-danger"), "#dc2626"),
    grid: text.clone(),
  };
}
