import { lazy, Suspense, useCallback, useEffect, useMemo, useRef, useState } from "react";
import { api, type ArmInfo, type Model, type OrientationMode, type Solution, type State } from "../api";
import styles from "../arm.module.css";
import { Badge, Banner, Button, cx, Field, Section, ToggleGroup } from "../components/ui";
import { armValues, tipInBase } from "../robot";
import ui from "../ui.module.css";
import type { AppPageProps, JsonValue } from "../zara";

const ArmView = lazy(() => import("../components/ArmView"));

type Xyz = [number, number, number];

/** What the target figure shows: joint values, where the hand ends up, and how good the fit is. */
type Target = {
  joints: number[];
  tip: Xyz;
  reachable: boolean;
  positionError: number | null;
  rotationError: number | null;
  /** How the target was set: solved by the backend, or from the joint sliders (exact by definition). */
  source: "solve" | "sliders";
};

const AXES = ["X", "Y", "Z"] as const;
const ROTATIONS = ["Roll", "Pitch", "Yaw"] as const;
const round = (v: number, step = 0.1) => Math.round(v / step) * step + 0;
const fmt = (v: number, digits = 1) => (Number.isFinite(v) ? v.toFixed(digits) : "—");

export default function ArmControl({ services }: AppPageProps) {
  const client = useMemo(() => api(services), [services]);
  const [model, setModel] = useState<Model | null>(null);
  const [state, setState] = useState<State | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [armName, setArmName] = useState<string | null>(null);
  const [target, setTarget] = useState<Target | null>(null);
  const [xyzText, setXyzText] = useState<[string, string, string]>(["", "", ""]);
  const [mode, setMode] = useState<OrientationMode>("none");
  const [rpyText, setRpyText] = useState<[string, string, string]>(["0", "0", "0"]);
  const [solving, setSolving] = useState(false);
  const [busy, setBusy] = useState<string | null>(null);
  const [actionError, setActionError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [speed, setSpeed] = useState<number | null>(null);

  const arm: ArmInfo | null = model?.arms.find((a) => a.name === armName) ?? null;
  const armState = arm && state ? state.arms[arm.name] : null;
  const measuredFresh =
    armState?.measured && armState.measured_at && Date.now() / 1000 - armState.measured_at < 5;
  const currentJoints = armState ? (measuredFresh ? armState.measured! : armState.commanded) : null;

  // Load the model and the first state; then follow the state through telemetry.
  useEffect(() => {
    const abort = new AbortController();
    Promise.all([client.model(), client.state(), services.controls({ signal: abort.signal })])
      .then(([m, s, controls]) => {
        setModel(m);
        setState(s);
        const first = m.arms[0];
        setArmName((name) => name ?? first?.name ?? null);
        const sp = controls.find((c) => c.name === "speed_deg_s");
        setSpeed(typeof sp?.value === "number" ? sp.value : typeof sp?.default === "number" ? sp.default : null);
      })
      .catch((e) => !abort.signal.aborted && setLoadError(e instanceof Error ? e.message : String(e)));
    const stop = services.telemetry(
      (values: Record<string, JsonValue>) => {
        if (values.state) setState(values.state as unknown as State);
      },
      { signal: abort.signal, maxHz: 10 }
    );
    return () => {
      abort.abort();
      stop();
    };
  }, [client, services]);

  // A new arm (or model): start the target at where the arm is.
  const armKey = model && arm ? `${model.urdf_name}/${arm.name}/${arm.joints.map((j) => j.name).join()}` : "";
  const resetTarget = useCallback(() => {
    if (!model || !arm || !armState) return;
    const joints = [...armState.commanded];
    const tip = tipInBase(model, arm, joints);
    setTarget({ joints, tip, reachable: true, positionError: 0, rotationError: null, source: "sliders" });
    setXyzText(tip.map((v) => fmt(v)) as [string, string, string]);
  }, [model, arm, armState]);
  const initialised = useRef("");
  useEffect(() => {
    if (armKey && armState && initialised.current !== armKey) {
      initialised.current = armKey;
      resetTarget();
    }
  }, [armKey, armState, resetTarget]);

  // Solving: at most one request in flight; while dragging, only the newest position is solved next.
  const inflight = useRef(false);
  const pending = useRef<Xyz | null>(null);
  const latest = useRef({ arm, target, mode, rpyText });
  latest.current = { arm, target, mode, rpyText };

  const solve = useCallback(
    async (xyz: Xyz) => {
      pending.current = xyz;
      if (inflight.current) return;
      inflight.current = true;
      setSolving(true);
      try {
        while (pending.current) {
          const p = pending.current;
          pending.current = null;
          const { arm: a, target: t, mode: m, rpyText: r } = latest.current;
          if (!a) break;
          const rpy = r.map(Number);
          const s: Solution = await client.solve({
            arm: a.name,
            x: p[0],
            y: p[1],
            z: p[2],
            mode: m,
            roll: rpy[0] || 0,
            pitch: rpy[1] || 0,
            yaw: rpy[2] || 0,
            seed: t?.joints,
          });
          setTarget({
            joints: s.joints,
            tip: s.tip_mm,
            reachable: s.reachable,
            positionError: s.position_error_mm,
            rotationError: m === "none" ? null : s.rotation_error_deg,
            source: "solve",
          });
          setActionError(null);
        }
      } catch (e) {
        setActionError(e instanceof Error ? e.message : String(e));
      } finally {
        inflight.current = false;
        setSolving(false);
      }
    },
    [client]
  );

  const onDrag = useCallback(
    (mm: Xyz, final: boolean) => {
      const r = mm.map((v) => round(v)) as Xyz;
      setXyzText(r.map((v) => fmt(v)) as [string, string, string]);
      void solve(r);
      if (final) setNotice(null);
    },
    [solve]
  );

  const parsedXyz = xyzText.map((v) => Number(v));
  const xyzValid = xyzText.every((v) => v.trim() !== "") && parsedXyz.every(Number.isFinite);

  function setJoint(index: number, value: number) {
    if (!model || !arm || !target) return;
    const joints = target.joints.map((v, i) => (i === index ? value : v));
    const tip = tipInBase(model, arm, joints);
    setTarget({ joints, tip, reachable: true, positionError: 0, rotationError: null, source: "sliders" });
    setXyzText(tip.map((v) => fmt(v)) as [string, string, string]);
  }

  async function run(label: string, action: () => Promise<unknown>, done?: string) {
    setBusy(label);
    setActionError(null);
    setNotice(null);
    try {
      await action();
      if (done) setNotice(done);
    } catch (e) {
      setActionError(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(null);
    }
  }

  async function send() {
    if (!arm || !target) return;
    await run("send", async () => {
      const info = await client.move(arm.name, target.joints);
      setNotice(
        `${info.dry_run ? "Dry run: planned" : "Sent"} ${info.segments} segment${info.segments === 1 ? "" : "s"} over ${fmt(
          info.seconds
        )} s.${info.warning ? ` ${info.warning}` : ""}`
      );
    });
  }

  if (loadError) {
    return (
      <div className={ui.page}>
        <Banner variant="error" role="alert" title="Couldn't load the arm app" description={loadError} />
      </div>
    );
  }
  if (!model || !state || !arm || !armState) {
    return (
      <div className={ui.page}>
        <p className={ui.small}>Loading the robot model…</p>
      </div>
    );
  }

  const dryRun = state.dry_run;
  const sceneInput = {
    arm,
    current: Object.fromEntries(
      model.arms.flatMap((a) => {
        const s = state.arms[a.name];
        if (!s) return [];
        const fresh = s.measured && s.measured_at && Date.now() / 1000 - s.measured_at < 5;
        return Object.entries(armValues(a, fresh ? s.measured : s.commanded));
      })
    ),
    target: target ? armValues(arm, target.joints) : null,
    handle: target ? target.tip : null,
    reachable: target?.reachable ?? true,
  };

  return (
    <div className={ui.page}>
      <header className={ui.pageHeader}>
        <div className={ui.stack}>
          <h1 className={ui.title}>Arm</h1>
          <p className={cx(ui.small, ui.subtle)}>
            Drag the handle or type a point, check the pose, then send it. Model: {model.urdf_name}.
          </p>
        </div>
        <div className={styles.headerBadges}>
          {state.moving && <Badge variant="success">Moving</Badge>}
          <Badge variant={state.bridge.id !== null ? "success" : "outline"}>
            Motors: {state.bridge.id !== null ? `bridge ${state.bridge.id}` : state.bridge.status}
          </Badge>
        </div>
      </header>

      <div className={styles.safety} data-live={!dryRun || undefined}>
        <label className={styles.switch}>
          <input
            type="checkbox"
            role="switch"
            checked={!dryRun}
            onChange={(e) => run("dry", () => client.setDryRun(!e.target.checked))}
            disabled={busy === "dry"}
          />
          <span className={styles.switchTrack} aria-hidden="true" />
          <span className={ui.stack}>
            <strong>{dryRun ? "Dry run: motors won't move" : "Live: Send moves the real arm"}</strong>
            <span className={cx(ui.tiny, ui.subtle)}>
              {dryRun
                ? "Moves are planned and shown in the scene only."
                : "Keep a hand near the power switch. Stop halts after the current segment."}
            </span>
          </span>
        </label>
        <Button variant="destructive" onClick={() => run("stop", () => client.stop())} loading={busy === "stop"}>
          Stop
        </Button>
      </div>

      <div className={styles.layout}>
        <div className={styles.viewer}>
          <Suspense fallback={<div className={styles.scene} />}>
            <ArmView model={model} input={sceneInput} onDrag={onDrag} />
          </Suspense>
          <div className={styles.legend}>
            <span>
              <i className={styles.swatchCurrent} /> {measuredFresh ? "Current (read from motors)" : "Current (last commanded)"}
            </span>
            <span>
              <i className={styles.swatchTarget} /> Target
            </span>
            <span className={ui.subtle}>Drag to orbit · scroll to zoom · drag the arrows to move the hand</span>
          </div>
        </div>

        <div className={styles.panel}>
          {model.arms.length > 1 && (
            <div className={ui.stack}>
              <span id="arm-pick" className={ui.label}>
                Arm
              </span>
              <ToggleGroup
                labelledBy="arm-pick"
                value={arm.name}
                options={model.arms.map((a) => ({ value: a.name, label: a.name }))}
                onChange={(v) => {
                  setArmName(v);
                  setNotice(null);
                }}
              />
            </div>
          )}

          <Section title="Target" description={`Hand position in ${arm.base_link}'s frame, millimetres. Reach ≈ ${arm.reach_mm} mm.`}>
            <form
              className={styles.xyz}
              onSubmit={(e) => {
                e.preventDefault();
                if (xyzValid) void solve(parsedXyz as Xyz);
              }}
            >
              {AXES.map((axis, i) => (
                <Field key={axis} label={axis} inputId={`t-${axis}`} unit="mm">
                  <input
                    id={`t-${axis}`}
                    className={ui.input}
                    inputMode="decimal"
                    value={xyzText[i]}
                    onChange={(e) => setXyzText((t) => t.map((v, k) => (k === i ? e.target.value : v)) as [string, string, string])}
                  />
                </Field>
              ))}
              <Button type="submit" disabled={!xyzValid} loading={solving}>
                Solve
              </Button>
            </form>

            <div className={ui.stack}>
              <span id="orient" className={ui.label}>
                Hand orientation
              </span>
              <ToggleGroup
                labelledBy="orient"
                value={mode}
                options={[
                  { value: "none", label: "Any" },
                  { value: "full", label: "Roll / pitch / yaw" },
                ]}
                onChange={setMode}
              />
              {mode === "full" && (
                <div className={styles.xyz}>
                  {ROTATIONS.map((r, i) => (
                    <Field key={r} label={r} inputId={`r-${r}`} unit="°">
                      <input
                        id={`r-${r}`}
                        className={ui.input}
                        inputMode="decimal"
                        value={rpyText[i]}
                        onChange={(e) =>
                          setRpyText((t) => t.map((v, k) => (k === i ? e.target.value : v)) as [string, string, string])
                        }
                      />
                    </Field>
                  ))}
                </div>
              )}
              {mode === "full" && arm.joints.length < 6 && (
                <p className={cx(ui.tiny, ui.subtle)}>
                  This arm has {arm.joints.length} joints, so it can't take every orientation. The position comes first; the
                  leftover orientation error is shown below.
                </p>
              )}
            </div>

            {target && (
              <div className={styles.fit} data-bad={!target.reachable || undefined}>
                <strong>
                  {target.source === "sliders"
                    ? "Set from the joints"
                    : target.reachable
                      ? "Reachable"
                      : (target.positionError ?? 0) > 5
                        ? "Out of reach: showing the closest pose"
                        : "Position reached, orientation approximate"}
                </strong>
                <span className={ui.tiny}>
                  Hand at {target.tip.map((v) => fmt(v)).join(", ")} mm
                  {target.source === "solve" && target.positionError !== null && ` · off by ${fmt(target.positionError)} mm`}
                  {target.rotationError !== null && ` · ${fmt(target.rotationError)}° from the orientation`}
                </span>
              </div>
            )}
          </Section>

          <Section title="Joints" description="Target pose. Drag a slider to pose the arm by hand.">
            <div className={styles.joints}>
              {arm.joints.map((j, i) => {
                const value = target?.joints[i] ?? 0;
                const current = currentJoints?.[i];
                const held = j.motor === null;
                return (
                  <div key={j.name} className={styles.jointRow}>
                    <div className={styles.jointHead}>
                      <span className={cx(ui.small, ui.strong, ui.wrap)}>{j.name}</span>
                      <span className={cx(ui.tiny, ui.mono, ui.subtle)}>
                        {held ? "no motor" : `motor ${j.motor}`}
                      </span>
                    </div>
                    <input
                      type="range"
                      className={ui.slider}
                      min={j.min}
                      max={j.max}
                      step={0.5}
                      value={value}
                      disabled={held || !target}
                      aria-label={`${j.name} target`}
                      onChange={(e) => setJoint(i, Number(e.target.value))}
                    />
                    <span className={cx(ui.tiny, ui.mono)}>
                      {fmt(value)}
                      {j.unit === "mm" ? " mm" : "°"}
                      {current !== undefined && <span className={ui.subtle}> · now {fmt(current)}</span>}
                    </span>
                  </div>
                );
              })}
            </div>
          </Section>

          <div className={styles.actions}>
            <Button
              variant="primary"
              size="lg"
              onClick={send}
              loading={busy === "send"}
              disabled={!target || (!target.reachable && (target.positionError ?? 0) > 5)}
            >
              {dryRun ? "Send (dry run)" : "Send to arm"}
            </Button>
            <Button onClick={resetTarget}>Target = current</Button>
          </div>

          {!armState.commanded_known && (
            <Banner
              role="note"
              title="Where is the arm now?"
              description={
                <>
                  The app doesn't know the arm's pose, so the first move would jump straight to the target. Pose the arm at
                  home (all joints 0°) and press <em>Arm is at home</em>, or read it from the motors.
                </>
              }
            />
          )}

          <div className={styles.actions}>
            <Button
              onClick={() => run("home", () => client.assumePose(arm.name), "The app now assumes the arm is at home.")}
              loading={busy === "home"}
            >
              Arm is at home
            </Button>
            <Button
              onClick={() => run("read", () => client.readMotors(arm.name), "Read the arm's pose from the motors.")}
              loading={busy === "read"}
            >
              Read from motors
            </Button>
          </div>

          {speed !== null && (
            <label className={ui.stack}>
              <span className={ui.label}>Speed: {fmt(speed, 0)}°/s</span>
              <input
                type="range"
                className={ui.slider}
                min={5}
                max={180}
                step={5}
                value={speed}
                onChange={(e) => {
                  const v = Number(e.target.value);
                  setSpeed(v);
                  void client.setSpeed(v).catch(() => undefined);
                }}
              />
              <span className={cx(ui.tiny, ui.subtle)}>Fastest joint speed during a move.</span>
            </label>
          )}

          {actionError && <Banner variant="error" role="alert" title="That didn't work" description={actionError} />}
          {notice && <Banner role="note" title="Done" description={notice} />}
        </div>
      </div>
    </div>
  );
}
