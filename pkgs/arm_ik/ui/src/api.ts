import type { AppServices, JsonValue } from "./zara";

// The backend's replies (arm_ik/arm_ik_node.py). Positions are millimetres and angles degrees,
// in each arm's base link frame. Joint values are degrees (millimetres for a prismatic joint).

export type TreeJoint = {
  name: string;
  type: "revolute" | "continuous" | "prismatic" | "fixed" | string;
  parent: string;
  child: string;
  /** Row-major 4x4, parent link frame -> joint frame, metres. */
  origin: number[];
  axis: [number, number, number];
};

export type ArmJoint = {
  name: string;
  type: string;
  unit: "deg" | "mm";
  min: number;
  max: number;
  motor: number | null;
  motor_joint: string;
  sign: number;
  offset_deg: number;
};

export type ArmInfo = {
  name: string;
  base_link: string;
  tip_link: string;
  tip_offset_mm: [number, number, number];
  reach_mm: number;
  joints: ArmJoint[];
  /** Every joint from base to tip, including fixed ones. */
  path: string[];
};

export type ConfigJoint = {
  name: string;
  motor: number | null;
  motor_joint: string;
  brand: string;
  model: string;
  sign: number;
  offset_deg: number;
  limits_deg: [number, number] | null;
  hold_deg: number;
};

export type ArmConfig = {
  name: string;
  base_link: string;
  tip_link: string;
  tip_offset_mm: [number, number, number];
  seeds_deg: number[][];
  joints: ConfigJoint[];
};

export type Config = {
  urdf_name: string;
  motion: { segment_seconds: number; max_speed_deg_s: number };
  arms: ArmConfig[];
};

/**
 * Where the running configuration lives. "saved": on the robot, so it comes back after a
 * restart. "shipped": the one built into the app. "unsaved": applied but not saved (`error`
 * says why), so it lasts until the app restarts.
 */
export type Storage = { source: "saved" | "shipped" | "unsaved"; error: string | null };

export type Model = {
  urdf_name: string;
  root: string | null;
  tree: TreeJoint[];
  arms: ArmInfo[];
  config: Config;
  storage: Storage;
};

export type Pose = { tip_mm: [number, number, number]; tip_rpy_deg: [number, number, number] };

export type ArmState = {
  commanded: number[];
  commanded_known: boolean;
  commanded_tip: Pose;
  measured: number[] | null;
  measured_at: number | null;
  target: number[] | null;
};

export type MoveInfo = {
  arm: string;
  dry_run: boolean;
  segments: number;
  seconds: number;
  start_known: boolean;
  goal: number[];
  motors: Record<string, number>;
  finished: "done" | "stopped" | null;
  warning?: string;
};

export type State = {
  arms: Record<string, ArmState>;
  moving: boolean;
  dry_run: boolean;
  bridge: { id: number | null; status: string };
  last_move: MoveInfo | null;
};

export type Solution = Pose & {
  arm: string;
  reachable: boolean;
  joints: number[];
  position_error_mm: number;
  rotation_error_deg: number;
  solve_ms: number;
  starts_tried: number;
};

export type OrientationMode = "none" | "full";

export type SolveRequest = {
  arm: string;
  x: number;
  y: number;
  z: number;
  mode: OrientationMode;
  roll: number;
  pitch: number;
  yaw: number;
  seed?: number[];
};

export type UrdfInfo = {
  name: string;
  roots: string[];
  links: string[];
  joints: { name: string; type: string; parent: string; child: string }[];
  chain?: { name: string; type: string; min: number; max: number }[];
  reach_mm?: number;
};

/** Typed wrapper around the app's zara_commands, with errors worded for the page. */
export function api(services: AppServices) {
  async function call<T>(name: string, args: Record<string, JsonValue | undefined> = {}): Promise<T> {
    const clean = Object.fromEntries(Object.entries(args).filter(([, v]) => v !== undefined)) as Record<
      string,
      JsonValue
    >;
    try {
      return (await services.command(name, clean)) as T;
    } catch (error) {
      throw new Error(describeError(error), { cause: error });
    }
  }
  return {
    model: () => call<Model>("model"),
    state: () => call<State>("state"),
    solve: (r: SolveRequest) => call<Solution>("solve", r),
    move: (arm: string, joints: number[]) => call<MoveInfo>("move", { arm, joints }),
    stop: () => call<State>("stop"),
    assumePose: (arm: string, joints?: number[]) => call<State>("assume_pose", { arm, joints }),
    readMotors: (arm: string) => call<State>("read_motors", { arm }),
    inspectUrdf: (urdf: string, base_link = "", tip_link = "") =>
      call<UrdfInfo>("inspect_urdf", { urdf, base_link, tip_link }),
    configure: (config: { arms: ArmConfig[]; motion: Config["motion"] }, urdf?: string, urdf_name?: string) =>
      call<Model>("configure", { config: config as unknown as JsonValue, urdf, urdf_name }),
    resetConfig: () => call<Model>("reset_config"),
    setDryRun: (value: boolean) => services.setControl("dry_run", value),
    setSpeed: (value: number) => services.setControl("speed_deg_s", value),
  };
}

export type Api = ReturnType<typeof api>;

/**
 * The Driver Station rejects with an `AppRequestError` (lib/app-ui/services.ts) when Cortex or the
 * app answered with an error. The class isn't part of the page contract, so it is recognised by
 * shape. `explained` is false when the response had no JSON error message.
 */
type AppRequestError = Error & { status: number; explained: boolean };

function isAppRequestError(error: unknown): error is AppRequestError {
  return (
    error instanceof Error &&
    error.name === "AppRequestError" &&
    typeof (error as Partial<AppRequestError>).status === "number"
  );
}

export function describeError(error: unknown) {
  if (isAppRequestError(error)) {
    if (error.status === 404 && (!error.explained || error.message === "not found"))
      return "This robot's Cortex doesn't support app commands yet.";
    // The SDK reports handler failures as "ValueError: message"; the type adds nothing here.
    return error.message.replace(/^(ValueError|RuntimeError): /, "");
  }
  if (error instanceof TypeError) return `Could not reach the robot: ${error.message}`;
  return error instanceof Error ? error.message : String(error);
}
