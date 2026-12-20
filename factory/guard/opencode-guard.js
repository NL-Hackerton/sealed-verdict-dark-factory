// OpenCode plugin for factory seats.
//
// Every tool call passes through the shared Python policy (policy.py --json) before it
// runs; a refused call throws an Error whose message is the reason, which blocks the call
// and shows the reason to the agent. If the policy cannot be run, the call is refused.
//
// Policy location, first match wins:
//   $FACTORY_GUARD_POLICY
//   $FACTORY_HOME/kit/factory/guard/policy.py
//   policy.py beside this file
// Interpreter: $FACTORY_PYTHON or python3.

import { spawnSync } from "node:child_process"
import { existsSync } from "node:fs"
import { dirname, join } from "node:path"
import { fileURLToPath } from "node:url"

function policyPath() {
  const candidates = []
  if (process.env.FACTORY_GUARD_POLICY) candidates.push(process.env.FACTORY_GUARD_POLICY)
  if (process.env.FACTORY_HOME) {
    candidates.push(join(process.env.FACTORY_HOME, "kit", "factory", "guard", "policy.py"))
  }
  try {
    candidates.push(join(dirname(fileURLToPath(import.meta.url)), "policy.py"))
  } catch {
    // import.meta.url is not a file URL; rely on the other candidates
  }
  return candidates.find((p) => existsSync(p))
}

function decide(tool, args, cwd) {
  const policy = policyPath()
  if (!policy) {
    return { decision: "deny", reason: "factory guard: policy.py not found (set FACTORY_HOME or FACTORY_GUARD_POLICY)" }
  }
  const request = JSON.stringify({ tool, input: args ?? {}, cwd: cwd || process.cwd() })
  const run = spawnSync(process.env.FACTORY_PYTHON || "python3", [policy, "--json"], {
    input: request,
    encoding: "utf8",
    timeout: 30000,
    env: process.env,
  })
  if (run.error || run.status !== 0) {
    const detail = run.error ? run.error.message : (run.stderr || "").trim() || `exit ${run.status}`
    return { decision: "deny", reason: `factory guard error: ${detail}` }
  }
  try {
    const result = JSON.parse(run.stdout)
    if (result.decision === "allow") return { decision: "allow", reason: "" }
    return { decision: "deny", reason: result.reason || "factory guard: refused" }
  } catch {
    return { decision: "deny", reason: "factory guard error: unreadable policy output" }
  }
}

function enforce(tool, args, cwd) {
  const verdict = decide(tool, args, cwd)
  if (verdict.decision !== "allow") throw new Error(verdict.reason)
}

// OpenCode plugin API v1: a plugin function returning hooks keyed by event name.
export const FactoryGuard = async ({ directory, worktree } = {}) => ({
  "tool.execute.before": async (input, output) => {
    enforce(input.tool, output?.args, directory || worktree)
  },
})
