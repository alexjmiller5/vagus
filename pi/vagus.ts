import type { ExtensionAPI } from "@earendil-works/pi-coding-agent";
import { spawnSync } from "node:child_process";

// Once after a Pi session starts or resumes, `vagus resume-context` brings the
// session's open wakes to this Mac and its output (wakes whose delivery is
// uncertain) joins the system prompt.
export default function vagus(pi: ExtensionAPI) {
  let pending = false;
  pi.on("session_start", () => { pending = true; });
  pi.on("before_agent_start", (event, ctx) => {
    const session = ctx.sessionManager?.getSessionFile?.();
    if (!pending || ctx.mode !== "tui" || !session) return;
    pending = false;
    const context = spawnSync("vagus", ["resume-context"],
      { timeout: 5000, encoding: "utf8", env: { ...process.env, PI_SESSION_FILE: session } });
    if (context.status === 0 && context.stdout.trim()) {
      return { systemPrompt: `${event.systemPrompt}\n\n${context.stdout.trim()}` };
    }
  });
}
