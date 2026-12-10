import { useEffect, useRef } from "react";
import type { Model } from "../api";
import styles from "../arm.module.css";
import { ArmScene, type SceneInput } from "../scene";

/** The three.js view. Loaded lazily, so three.js arrives in its own chunk after the page shows. */
export default function ArmView({
  model,
  input,
  onDrag,
}: {
  model: Model;
  input: SceneInput;
  onDrag: (mm: [number, number, number], final: boolean) => void;
}) {
  const host = useRef<HTMLDivElement>(null);
  const scene = useRef<ArmScene | null>(null);
  const dragRef = useRef(onDrag);
  dragRef.current = onDrag;

  useEffect(() => {
    if (!host.current) return;
    const s = new ArmScene(host.current, model, (mm, final) => dragRef.current(mm, final));
    scene.current = s;
    return () => {
      s.dispose();
      scene.current = null;
    };
  }, [model]);

  useEffect(() => {
    scene.current?.set(input);
  }, [input, model]);

  return (
    <div
      ref={host}
      className={styles.scene}
      role="img"
      aria-label="3D view of the robot: the arm as it is, the target pose, and a handle to drag the hand"
    />
  );
}
