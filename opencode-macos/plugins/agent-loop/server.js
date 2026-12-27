// agent-loop — OpenCode 2.x adapter for the shared ~/.local/bin/agent-hook engine.
//
// Hooks:
//   tool.execute.before -> secret-file guard + 1-shot Grep->LSP nudge + telemetry
//   tool.execute.after  -> repo .agent/post-edit.sh lint-as-prompt + telemetry
//   event subscription  -> session start / stop telemetry

import { spawnSync } from 'node:child_process';
import { existsSync } from 'node:fs';
import { homedir } from 'node:os';
import { join } from 'node:path';

const ACTIVE = Symbol.for('agent-loop.opencode.setup');
const active = globalThis[ACTIVE] instanceof Set ? globalThis[ACTIVE] : (globalThis[ACTIVE] = new Set());
const SESSION_EVENTS = Symbol.for('agent-loop.opencode.session-events');
const seenSessionEvents = globalThis[SESSION_EVENTS] instanceof Map
  ? globalThis[SESSION_EVENTS]
  : (globalThis[SESSION_EVENTS] = new Map());

function shouldEmitSessionEvent(type, sessionID) {
  const key = `${type}:${sessionID}`;
  const now = Date.now();
  const prev = seenSessionEvents.get(key) || 0;
  if (now - prev < 1500) return false;
  seenSessionEvents.set(key, now);
  if (seenSessionEvents.size > 200) {
    for (const [k, ts] of seenSessionEvents) {
      if (now - ts > 60000) seenSessionEvents.delete(k);
    }
  }
  return true;
}

function resolveHookBinary() {
  const candidates = [
    process.env.AGENT_HOOK_BIN,
    join(homedir(), '.local/bin/agent-hook'),
    join(homedir(), 'configs/scripts/agent-hook.py'),
  ].filter(Boolean);
  for (const candidate of candidates) {
    if (existsSync(candidate)) return candidate;
  }
  return null;
}

function runAgentHook(eventName, payload) {
  const bin = resolveHookBinary();
  if (!bin) return {};
  const cmd = bin.endsWith('.py') ? 'python3' : bin;
  const args = bin.endsWith('.py') ? [bin, 'opencode', eventName] : ['opencode', eventName];
  const res = spawnSync(cmd, args, {
    input: JSON.stringify(payload),
    encoding: 'utf-8',
    timeout: 9000,
    maxBuffer: 1024 * 1024,
  });
  if (res.error || res.status !== 0 || !res.stdout) return {};
  try {
    const parsed = JSON.parse(res.stdout.trim());
    return parsed && typeof parsed === 'object' ? parsed : {};
  } catch {
    return {};
  }
}

function extractResultText(result) {
  if (!result) return '';
  if (typeof result.content === 'string') return result.content;
  if (Array.isArray(result.content)) {
    return result.content.map((p) => (p && typeof p.text === 'string' ? p.text : '')).join('\n');
  }
  if (typeof result.output === 'string') return result.output;
  return '';
}

function resultTaskNotFound(result) {
  const text = extractResultText(result);
  if (!text.includes('task_not_found')) return '';
  try {
    const parsed = JSON.parse(text.trim());
    if (Array.isArray(parsed) && parsed.length > 0 && parsed.every((x) => x && typeof x === 'object' && 'status' in x)) {
      const allDead = parsed.every(
        (x) => x.status === 'rejected' && JSON.stringify(x.reason || '').includes('task_not_found'),
      );
      return allDead ? 'all' : 'partial';
    }
  } catch {
    // Non-JSON output containing task_not_found is treated as a single-call failure.
  }
  return 'all';
}

function appendContextToResult(result, text) {
  if (!result || !text) return result;
  if (typeof result.content === 'string') {
    return { ...result, content: `${result.content}\n\n${text}` };
  }
  if (Array.isArray(result.content)) {
    return { ...result, content: [...result.content, { type: 'text', text }] };
  }
  if (typeof result.output === 'string') {
    return { ...result, output: `${result.output}\n\n${text}` };
  }
  return { ...result, content: text };
}

function locationKey(ctx) {
  const loc = ctx && ctx.location;
  if (!loc || typeof loc.directory !== 'string') return '';
  return `${loc.directory}\0${loc.workspaceID || ''}`;
}

export default {
  id: 'agent-loop',
  async setup(ctx) {
    const key = locationKey(ctx);
    if (active.has(key)) return () => {};
    active.add(key);

    const cwd = (ctx && ctx.location && ctx.location.directory) || process.cwd();
    const pendingByCall = new Map();
    const controller = new AbortController();

    await ctx.tool.hook('execute.before', async (event) => {
      const resp = runAgentHook('PreToolUse', {
        sessionID: event.sessionID,
        cwd,
        tool: event.tool,
        input: event.input,
      });
      if (resp.decision === 'deny') {
        throw new Error(resp.reason || 'Blocked by agent-hook policy.');
      }
      if (resp.additionalContext) {
        pendingByCall.set(event.id, resp.additionalContext);
      }
    });

    await ctx.tool.hook('execute.after', async (event) => {
      const resp = runAgentHook('PostToolUse', {
        sessionID: event.sessionID,
        cwd,
        tool: event.tool,
        input: event.input,
        status: event.status,
        error: event.status === 'error' ? String(event.error || '') : '',
        taskNotFound: resultTaskNotFound(event.result),
      });
      const notes = [];
      const fromBefore = pendingByCall.get(event.id);
      if (fromBefore) {
        pendingByCall.delete(event.id);
        notes.push(fromBefore);
      }
      if (resp.additionalContext) notes.push(resp.additionalContext);
      if (notes.length > 0 && event.status === 'completed' && event.result) {
        event.result = appendContextToResult(event.result, notes.join('\n\n'));
      }
    });

    const task = (async () => {
      for await (const event of ctx.event.subscribe({ signal: controller.signal })) {
        const data = event && event.data;
        if (!data || !data.sessionID) continue;
        if (event.type === 'session.created' && shouldEmitSessionEvent('start', data.sessionID)) {
          runAgentHook('SessionStart', { sessionID: data.sessionID, cwd });
        } else if (event.type === 'session.execution.succeeded' && shouldEmitSessionEvent('stop', data.sessionID)) {
          runAgentHook('Stop', { sessionID: data.sessionID, cwd });
        }
      }
    })().catch(() => {});

    return async () => {
      controller.abort();
      active.delete(key);
      await task;
    };
  },
};
