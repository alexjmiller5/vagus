import { afterEach, expect, test } from "bun:test";
import vagus from "./vagus.ts";
import { mkdtempSync, writeFileSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";

const callerEnv = { ...process.env };
afterEach(() => { process.env = { ...callerEnv }; });

test("a Pi session reads its wake context once after each start", () => {
  const bin = mkdtempSync(join(tmpdir(), "pi-vagus-"));
  try {
    writeFileSync(join(bin, "vagus"), '#!/bin/sh\n[ "$1" = resume-context ] && printf "%s" "$VAGUS_TEST_CONTEXT$PI_SESSION_FILE"\n', { mode: 0o700 });
    process.env.PATH = `${bin}:${process.env.PATH}`;
    process.env.VAGUS_TEST_CONTEXT = "uncertain wake for ";
    const handlers = new Map();
    vagus({ on: (name: string, fn: unknown) => handlers.set(name, fn) } as any);
    const prepare = handlers.get("before_agent_start");
    const event = { systemPrompt: "fixture" };
    const ctx = { mode: "tui", sessionManager: { getSessionFile: () => "/sessions/exact.jsonl" } };
    expect(prepare(event, ctx)).toBeUndefined(); // no session started yet
    handlers.get("session_start")({}, ctx);
    expect(prepare(event, { ...ctx, mode: "print" })).toBeUndefined();
    expect(prepare(event, ctx).systemPrompt).toBe("fixture\n\nuncertain wake for /sessions/exact.jsonl");
    expect(prepare(event, ctx)).toBeUndefined();
    handlers.get("session_start")({}, ctx);
    process.env.VAGUS_TEST_CONTEXT = "";
    process.env.PATH = `${bin}:/usr/bin:/bin`;
    expect(prepare(event, { ...ctx, sessionManager: { getSessionFile: () => "" } })).toBeUndefined();
  } finally { rmSync(bin, { recursive: true, force: true }); }
});
