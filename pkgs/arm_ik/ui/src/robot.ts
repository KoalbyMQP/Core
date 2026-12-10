import { Matrix4, Vector3 } from "three";
import type { ArmInfo, Model, TreeJoint } from "./api";

/** Joint values by joint name, in the page's units: degrees, or millimetres for a prismatic joint. */
export type JointValues = Record<string, number>;

const DEG = Math.PI / 180;

function originMatrix(joint: TreeJoint) {
  const o = joint.origin;
  // Matrix4.set takes row-major arguments, which is how the backend sends them.
  return new Matrix4().set(o[0], o[1], o[2], o[3], o[4], o[5], o[6], o[7], o[8], o[9], o[10], o[11], o[12], o[13], o[14], o[15]);
}

function motionMatrix(joint: TreeJoint, value: number) {
  const axis = new Vector3(...joint.axis);
  if (joint.type === "prismatic") {
    const t = axis.multiplyScalar(value / 1000);
    return new Matrix4().makeTranslation(t.x, t.y, t.z);
  }
  if (joint.type === "revolute" || joint.type === "continuous") {
    return new Matrix4().makeRotationAxis(axis.normalize(), value * DEG);
  }
  return new Matrix4();
}

/** Every link's pose in the root frame (metres), for the given joint values (missing = 0). */
export function linkPoses(model: Model, values: JointValues): Map<string, Matrix4> {
  const children = new Map<string, TreeJoint[]>();
  const childLinks = new Set<string>();
  for (const j of model.tree) {
    const list = children.get(j.parent) ?? [];
    list.push(j);
    children.set(j.parent, list);
    childLinks.add(j.child);
  }
  const poses = new Map<string, Matrix4>();
  const roots = [...children.keys()].filter((link) => !childLinks.has(link));
  const queue = roots.map((link) => {
    poses.set(link, new Matrix4());
    return link;
  });
  while (queue.length) {
    const link = queue.shift()!;
    const parentPose = poses.get(link)!;
    for (const j of children.get(link) ?? []) {
      if (poses.has(j.child)) continue;
      const pose = parentPose.clone().multiply(originMatrix(j)).multiply(motionMatrix(j, values[j.name] ?? 0));
      poses.set(j.child, pose);
      queue.push(j.child);
    }
  }
  return poses;
}

export function armValues(arm: ArmInfo, values: number[] | null | undefined): JointValues {
  const out: JointValues = {};
  if (!values) return out;
  arm.joints.forEach((j, i) => {
    out[j.name] = values[i];
  });
  return out;
}

/** The arm's tool point in the root frame (metres). */
export function tipWorld(arm: ArmInfo, poses: Map<string, Matrix4>) {
  const tip = poses.get(arm.tip_link) ?? new Matrix4();
  return new Vector3(...arm.tip_offset_mm.map((v) => v / 1000)).applyMatrix4(tip);
}

/** Base-frame millimetres (what the backend speaks) to root-frame metres (what the scene draws). */
export function baseToWorld(arm: ArmInfo, poses: Map<string, Matrix4>, mm: [number, number, number]) {
  const base = poses.get(arm.base_link) ?? new Matrix4();
  return new Vector3(mm[0] / 1000, mm[1] / 1000, mm[2] / 1000).applyMatrix4(base);
}

export function worldToBase(arm: ArmInfo, poses: Map<string, Matrix4>, world: Vector3): [number, number, number] {
  const base = poses.get(arm.base_link) ?? new Matrix4();
  const p = world.clone().applyMatrix4(base.clone().invert());
  return [p.x * 1000, p.y * 1000, p.z * 1000];
}

/** The tool point in the arm's base frame (mm), from joint values, without asking the backend. */
export function tipInBase(model: Model, arm: ArmInfo, values: number[]): [number, number, number] {
  const poses = linkPoses(model, armValues(arm, values));
  return worldToBase(arm, poses, tipWorld(arm, poses));
}
