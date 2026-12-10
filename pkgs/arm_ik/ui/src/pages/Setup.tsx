import { useEffect, useMemo, useState } from "react";
import { api, type ArmConfig, type Config, type ConfigJoint, type Model, type Storage, type UrdfInfo } from "../api";
import styles from "../arm.module.css";
import { Banner, Button, cx, Section } from "../components/ui";
import ui from "../ui.module.css";
import type { AppPageProps } from "../zara";

/*
 * Point the app at a robot: load a URDF, say which links make each arm, and which motor drives
 * each joint. Applying it replaces the running configuration and saves it on the robot with
 * its URDF, so nothing has to be rebuilt. The TOML at the bottom is the same thing as a file,
 * for changing what the app ships with (config/arms.toml).
 */

const SOURCE: Record<Storage["source"], string> = {
  saved: "saved on the robot",
  shipped: "shipped with the app",
  unsaved: "not saved, lasts until the app restarts",
};

type ChainJoint = NonNullable<UrdfInfo["chain"]>[number];
type ArmDraft = ArmConfig & { chain: ChainJoint[] | null; chainError: string | null };

const emptyJoint = (name: string): ConfigJoint => ({
  name,
  motor: null,
  motor_joint: name,
  brand: "HerkuleX",
  model: "0601",
  sign: 1,
  offset_deg: 0,
  limits_deg: null,
  hold_deg: 0,
});

export default function Setup({ services }: AppPageProps) {
  const client = useMemo(() => api(services), [services]);
  const [model, setModel] = useState<Model | null>(null);
  const [urdf, setUrdf] = useState<{ text: string; name: string } | null>(null);
  const [info, setInfo] = useState<UrdfInfo | null>(null);
  const [arms, setArms] = useState<ArmDraft[]>([]);
  const [motion, setMotion] = useState<Config["motion"]>({ segment_seconds: 0.3, max_speed_deg_s: 45 });
  const [error, setError] = useState<string | null>(null);
  const [applied, setApplied] = useState<string | null>(null);
  const [busy, setBusy] = useState<"apply" | "reset" | null>(null);
  const [confirmReset, setConfirmReset] = useState(false);

  // Start from the running configuration.
  useEffect(() => {
    let live = true;
    Promise.all([client.model(), client.inspectUrdf("")])
      .then(async ([m, i]) => {
        if (!live) return;
        setModel(m);
        setInfo(i);
        setMotion(m.config.motion);
        const drafts = await Promise.all(m.config.arms.map((a) => withChain(a, "")));
        if (live) setArms(drafts);
      })
      .catch((e) => live && setError(e instanceof Error ? e.message : String(e)));
    return () => {
      live = false;
    };
  }, [client]);

  async function withChain(a: ArmConfig, text: string): Promise<ArmDraft> {
    if (!a.base_link || !a.tip_link) return { ...a, chain: null, chainError: null };
    try {
      const r = await client.inspectUrdf(text, a.base_link, a.tip_link);
      const chain = r.chain ?? [];
      // Keep the mapping of joints that are still in the chain; add rows for new ones.
      const joints = chain.map((c) => a.joints.find((j) => j.name === c.name) ?? emptyJoint(c.name));
      return { ...a, joints, chain, chainError: null };
    } catch (e) {
      return { ...a, chain: null, chainError: e instanceof Error ? e.message : String(e) };
    }
  }

  async function loadFile(file: File) {
    setError(null);
    setApplied(null);
    const text = await file.text();
    try {
      const i = await client.inspectUrdf(text);
      setUrdf({ text, name: file.name });
      setInfo(i);
      // Re-check each arm against the new URDF; arms whose links are gone keep their rows to fix.
      setArms(await Promise.all(arms.map((a) => withChain(a, text))));
    } catch (e) {
      setError(`${file.name}: ${e instanceof Error ? e.message : String(e)}`);
    }
  }

  async function update(index: number, patch: Partial<ArmDraft>, rechain = false) {
    const next = { ...arms[index], ...patch };
    const done = rechain ? await withChain(next, urdf?.text ?? "") : next;
    setArms((list) => list.map((a, i) => (i === index ? done : a)));
  }

  function updateJoint(armIndex: number, jointIndex: number, patch: Partial<ConfigJoint>) {
    setArms((list) =>
      list.map((a, i) =>
        i === armIndex ? { ...a, joints: a.joints.map((j, k) => (k === jointIndex ? { ...j, ...patch } : j)) } : a
      )
    );
  }

  const config = { motion, arms: arms.map(({ chain: _c, chainError: _e, ...a }) => a) };

  async function apply() {
    setBusy("apply");
    setError(null);
    setApplied(null);
    try {
      const m = await client.configure(config, urdf?.text, urdf?.name);
      setModel(m);
      setUrdf(null);
      const running = `Running with ${m.urdf_name}: ${m.arms.map((a) => `${a.name} (${a.joints.length} joints)`).join(", ")}.`;
      // An unsaved configuration is shown by the warning under the header, not as a success.
      setApplied(m.storage.source === "saved" ? `${running} Saved on the robot.` : running);
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(null);
    }
  }

  async function reset() {
    setBusy("reset");
    setConfirmReset(false);
    setError(null);
    setApplied(null);
    try {
      const m = await client.resetConfig();
      const i = await client.inspectUrdf("");
      setModel(m);
      setInfo(i);
      setUrdf(null);
      setMotion(m.config.motion);
      setArms(await Promise.all(m.config.arms.map((a) => withChain(a, ""))));
      setApplied(`Running the configuration shipped with the app (${m.urdf_name}).`);
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(null);
    }
  }

  if (!model || !info) {
    return (
      <div className={ui.page}>
        {error ? (
          <Banner variant="error" role="alert" title="Couldn't load the configuration" description={error} />
        ) : (
          <p className={ui.small}>Loading…</p>
        )}
      </div>
    );
  }

  const links = info.links;

  return (
    <div className={ui.page}>
      <header className={ui.pageHeader}>
        <div className={ui.stack}>
          <h1 className={ui.title}>Setup</h1>
          <p className={cx(ui.small, ui.subtle)}>
            Any URDF works: pick the link each arm starts from and its hand link, then map joints to motors. Applying saves
            the configuration and its URDF on the robot, so it is still there after a restart.
          </p>
        </div>
      </header>

      {model.storage.error && (
        <Banner
          variant="error"
          role="alert"
          title={model.storage.source === "unsaved" ? "This configuration isn't saved" : "The saved configuration wasn't loaded"}
          description={
            model.storage.source === "unsaved"
              ? `${model.storage.error} It runs until the app restarts.`
              : model.storage.error
          }
        />
      )}

      <Section
        title="Robot model"
        description={
          urdf ? `New: ${urdf.name} (not applied yet)` : `Running: ${model.urdf_name} (${SOURCE[model.storage.source]})`
        }
      >
        <div className={styles.actions}>
          <label className={styles.fileButton}>
            Load a URDF…
            <input
              type="file"
              accept=".urdf,.xml,application/xml,text/xml"
              onChange={(e) => {
                const f = e.target.files?.[0];
                if (f) void loadFile(f);
                e.target.value = "";
              }}
            />
          </label>
          <span className={cx(ui.tiny, ui.subtle)}>
            {info.name}: {info.links.length} links, {info.joints.length} joints, root {info.roots.join(", ")}
          </span>
        </div>
      </Section>

      {arms.map((a, ai) => (
        <Section key={ai} title={`Arm: ${a.name || "unnamed"}`} description="The chain runs from the base link to the tip link.">
          <div className={styles.setupGrid}>
            <label className={ui.stack}>
              <span className={ui.label}>Name</span>
              <input className={styles.box} value={a.name} onChange={(e) => update(ai, { name: e.target.value })} />
            </label>
            <label className={ui.stack}>
              <span className={ui.label}>Base link</span>
              <select className={styles.box} value={a.base_link} onChange={(e) => update(ai, { base_link: e.target.value }, true)}>
                {!links.includes(a.base_link) && <option value={a.base_link}>{a.base_link || "—"} (missing)</option>}
                {links.map((l) => (
                  <option key={l}>{l}</option>
                ))}
              </select>
            </label>
            <label className={ui.stack}>
              <span className={ui.label}>Tip link (hand)</span>
              <select className={styles.box} value={a.tip_link} onChange={(e) => update(ai, { tip_link: e.target.value }, true)}>
                {!links.includes(a.tip_link) && <option value={a.tip_link}>{a.tip_link || "—"} (missing)</option>}
                {links.map((l) => (
                  <option key={l}>{l}</option>
                ))}
              </select>
            </label>
            <div className={ui.stack}>
              <span className={ui.label}>Tool point offset from the tip link (mm)</span>
              <div className={styles.triple}>
                {a.tip_offset_mm.map((v, k) => (
                  <input
                    key={k}
                    className={styles.box}
                    aria-label={`offset ${"xyz"[k]}`}
                    inputMode="decimal"
                    value={v}
                    onChange={(e) => {
                      const o = [...a.tip_offset_mm] as [number, number, number];
                      o[k] = Number(e.target.value) || 0;
                      void update(ai, { tip_offset_mm: o });
                    }}
                  />
                ))}
              </div>
            </div>
          </div>

          {a.chainError && <Banner variant="error" role="alert" title="No chain between those links" description={a.chainError} />}

          {a.chain && (
            <div className={styles.tableWrap}>
              <table className={styles.table}>
                <thead>
                  <tr>
                    <th>Joint</th>
                    <th>URDF range</th>
                    <th>Motor #</th>
                    <th>Sign</th>
                    <th>Offset °</th>
                    <th>Limit min</th>
                    <th>Limit max</th>
                  </tr>
                </thead>
                <tbody>
                  {a.joints.map((j, ji) => {
                    const c = a.chain!.find((x) => x.name === j.name);
                    return (
                      <tr key={j.name}>
                        <td className={ui.mono}>{j.name}</td>
                        <td className={cx(ui.tiny, ui.subtle)}>
                          {c ? `${c.min.toFixed(0)} … ${c.max.toFixed(0)}${c.type === "prismatic" ? " mm" : "°"}` : ""}
                        </td>
                        <td>
                          <input
                            className={styles.box}
                            inputMode="numeric"
                            placeholder="none"
                            value={j.motor ?? ""}
                            onChange={(e) =>
                              updateJoint(ai, ji, { motor: e.target.value.trim() === "" ? null : Number(e.target.value) })
                            }
                          />
                        </td>
                        <td>
                          <button
                            type="button"
                            className={styles.box}
                            onClick={() => updateJoint(ai, ji, { sign: j.sign === 1 ? -1 : 1 })}
                          >
                            {j.sign === 1 ? "+1" : "−1"}
                          </button>
                        </td>
                        <td>
                          <input
                            className={styles.box}
                            inputMode="decimal"
                            value={j.offset_deg}
                            onChange={(e) => updateJoint(ai, ji, { offset_deg: Number(e.target.value) || 0 })}
                          />
                        </td>
                        {[0, 1].map((k) => (
                          <td key={k}>
                            <input
                              className={styles.box}
                              inputMode="decimal"
                              placeholder="URDF"
                              value={j.limits_deg ? j.limits_deg[k] : ""}
                              onChange={(e) => {
                                // Clearing either box goes back to the URDF's limits.
                                const v = e.target.value.trim();
                                if (v === "" || v === "-") return updateJoint(ai, ji, { limits_deg: null });
                                const next: [number, number] = j.limits_deg
                                  ? [...j.limits_deg]
                                  : [c?.min ?? -90, c?.max ?? 90];
                                next[k] = Number(v) || 0;
                                updateJoint(ai, ji, { limits_deg: next });
                              }}
                            />
                          </td>
                        ))}
                      </tr>
                    );
                  })}
                </tbody>
              </table>
              <p className={cx(ui.tiny, ui.subtle)}>
                Motor degrees = sign × joint degrees + offset. A joint without a motor is held at 0. Limits narrow the URDF's
                (exports often have placeholders).
              </p>
            </div>
          )}

          <div className={styles.actions}>
            <Button variant="destructive" onClick={() => setArms((l) => l.filter((_, i) => i !== ai))}>
              Remove arm
            </Button>
          </div>
        </Section>
      ))}

      <div className={styles.actions}>
        <Button
          onClick={() =>
            setArms((l) => [
              ...l,
              {
                name: `arm${l.length + 1}`,
                base_link: info.roots[0] ?? "",
                tip_link: "",
                tip_offset_mm: [0, 0, 0],
                seeds_deg: [],
                joints: [],
                chain: null,
                chainError: null,
              },
            ])
          }
        >
          Add arm
        </Button>
      </div>

      <Section title="Motion" description="How moves are cut into crab_api MotorMoves.">
        <div className={styles.setupGrid}>
          <label className={ui.stack}>
            <span className={ui.label}>Segment length (s, at most 0.49)</span>
            <input
              className={styles.box}
              inputMode="decimal"
              value={motion.segment_seconds}
              onChange={(e) => setMotion({ ...motion, segment_seconds: Number(e.target.value) || 0 })}
            />
          </label>
          <label className={ui.stack}>
            <span className={ui.label}>Default top speed (°/s)</span>
            <input
              className={styles.box}
              inputMode="decimal"
              value={motion.max_speed_deg_s}
              onChange={(e) => setMotion({ ...motion, max_speed_deg_s: Number(e.target.value) || 0 })}
            />
          </label>
        </div>
      </Section>

      {error && <Banner variant="error" role="alert" title="Not applied" description={error} />}
      {applied && <Banner role="note" title="Applied" description={applied} />}

      <div className={styles.actions}>
        <Button variant="primary" size="lg" onClick={apply} loading={busy === "apply"} disabled={!arms.length || busy === "reset"}>
          Apply and save
        </Button>
      </div>

      {(model.storage.source !== "shipped" || model.storage.error) && (
        <Section
          title="Shipped configuration"
          description="Forget what was applied here and run the configuration built into the app. Stops any move."
        >
          <div className={styles.actions}>
            {confirmReset ? (
              <>
                <Button variant="destructive" onClick={reset}>
                  Forget the saved configuration
                </Button>
                <Button onClick={() => setConfirmReset(false)}>Keep it</Button>
              </>
            ) : (
              <Button variant="destructive" onClick={() => setConfirmReset(true)} loading={busy === "reset"} disabled={busy === "apply"}>
                Reset to shipped…
              </Button>
            )}
          </div>
        </Section>
      )}

      <Section
        title="As TOML"
        description="The same configuration as a file. Only needed to change what the app ships with: paste it into config/arms.toml and commit the URDF next to it."
      >
        <textarea className={styles.toml} readOnly value={toToml(config, urdf?.name ?? model.urdf_name)} rows={14} />
      </Section>
    </div>
  );
}

function toToml(config: { motion: Config["motion"]; arms: ArmConfig[] }, urdfName: string) {
  const q = (s: string) => JSON.stringify(s);
  const lines = [
    `urdf = ${q(`../urdf/${urdfName}`)}`,
    "",
    "[motion]",
    `segment_seconds = ${config.motion.segment_seconds}`,
    `max_speed_deg_s = ${config.motion.max_speed_deg_s}`,
  ];
  for (const a of config.arms) {
    lines.push("", "[[arm]]", `name = ${q(a.name)}`, `base_link = ${q(a.base_link)}`, `tip_link = ${q(a.tip_link)}`);
    lines.push(`tip_offset_mm = [${a.tip_offset_mm.join(", ")}]`);
    if (a.seeds_deg.length) lines.push(`seeds_deg = ${JSON.stringify(a.seeds_deg)}`);
    for (const j of a.joints) {
      lines.push("", "  [[arm.joint]]", `  name = ${q(j.name)}`);
      if (j.motor !== null) lines.push(`  motor = ${j.motor}`);
      if (j.motor_joint !== j.name) lines.push(`  motor_joint = ${q(j.motor_joint)}`);
      if (j.sign !== 1) lines.push(`  sign = ${j.sign}`);
      if (j.offset_deg) lines.push(`  offset_deg = ${j.offset_deg}`);
      if (j.limits_deg) lines.push(`  limits_deg = [${j.limits_deg.join(", ")}]`);
      if (j.hold_deg) lines.push(`  hold_deg = ${j.hold_deg}`);
      if (j.brand !== "HerkuleX") lines.push(`  brand = ${q(j.brand)}`);
      if (j.model !== "0601") lines.push(`  model = ${q(j.model)}`);
    }
  }
  return `${lines.join("\n")}\n`;
}
