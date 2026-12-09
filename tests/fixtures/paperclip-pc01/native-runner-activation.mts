// Test-only provider gate. One gate owns a generation. Use fresh only for a
// newly issued generation. Reopening a generation cannot renew its authority.
import { randomUUID } from "node:crypto";
import { closeSync, fsyncSync, openSync, readFileSync, renameSync, writeFileSync } from "node:fs";
import { join } from "node:path";

export function fixtureActivation(directory: string, generation: string, mode: "fresh" | "recovered") {
  if (!/^[a-f0-9]{64}$/.test(generation)) throw new Error("Invalid fixture generation");
  const path = join(directory, generation);
  let stopRequested = false;
  let stopConfirmed = false;
  function read() {
    try {
      const state = readFileSync(path, "utf8");
      if (state !== "started\n" && state !== "stopped\n") throw new Error("Invalid fixture activation state");
      return state;
    } catch (error) {
      if ((error as NodeJS.ErrnoException).code === "ENOENT") return null;
      throw error;
    }
  }

  function record(state: "started\n" | "stopped\n") {
    const scratch = join(directory, randomUUID());
    const file = openSync(scratch, "wx", 0o600);
    try {
      writeFileSync(file, state);
      fsyncSync(file);
    } finally {
      closeSync(file);
    }
    renameSync(scratch, path);
    const parent = openSync(directory, "r");
    try {
      fsyncSync(parent);
    } finally {
      closeSync(parent);
    }
  }

  return {
    stopped: () => stopConfirmed,
    // No await between the admission check and invoking the existing handoff.
    start<T>(approval: string, launch: () => T): T | null {
      if (mode !== "fresh" || stopRequested || approval !== generation || read() !== null) return null;
      record("started\n");
      return launch();
    },
    stop() {
      // Keep fencing this generation even if persistence throws and is retried.
      stopRequested = true;
      record("stopped\n");
      stopConfirmed = true;
    },
  };
}
