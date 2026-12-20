import test from "node:test";
import assert from "node:assert/strict";
import { spawn } from "node:child_process";
import { mkdtemp, rm } from "node:fs/promises";
import os from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { setTimeout as delay } from "node:timers/promises";
import fetch from "node-fetch";

const serverDirectory = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const authToken = "test-token-0123456789abcdefghijklmnopqrstuvwxyz";

class SseReader {
  constructor(stream) {
    this.buffer = "";
    this.events = [];
    this.waiters = [];
    this.failure = null;
    stream.on("data", (chunk) => this.#consume(chunk.toString("utf8")));
    stream.on("error", (error) => { this.failure = error; this.#flush(); });
    stream.on("end", () => { this.failure ||= new Error("SSE stream ended"); this.#flush(); });
  }
  #consume(chunk) {
    this.buffer += chunk;
    const blocks = this.buffer.split(/\r?\n\r?\n/);
    this.buffer = blocks.pop() || "";
    for (const block of blocks) {
      const event = { event: "message", data: "" };
      for (const line of block.split(/\r?\n/)) {
        if (line.startsWith("event:")) event.event = line.slice(6).trim();
        if (line.startsWith("data:")) event.data += (event.data ? "\n" : "") + line.slice(5).trimStart();
      }
      if (event.data) { this.events.push(event); this.#flush(); }
    }
  }
  #flush() {
    for (let i = 0; i < this.waiters.length; i += 1) {
      const waiter = this.waiters[i];
      const index = this.events.findIndex(waiter.predicate);
      if (index >= 0) {
        this.waiters.splice(i--, 1);
        clearTimeout(waiter.timer);
        waiter.resolve(this.events.splice(index, 1)[0]);
      } else if (this.failure) {
        this.waiters.splice(i--, 1);
        clearTimeout(waiter.timer);
        waiter.reject(this.failure);
      }
    }
  }
  next(predicate, timeoutMs = 5000) {
    const index = this.events.findIndex(predicate);
    if (index >= 0) return Promise.resolve(this.events.splice(index, 1)[0]);
    if (this.failure) return Promise.reject(this.failure);
    return new Promise((resolve, reject) => {
      const waiter = { predicate, resolve, reject, timer: null };
      waiter.timer = setTimeout(() => {
        const index = this.waiters.indexOf(waiter);
        if (index >= 0) this.waiters.splice(index, 1);
        reject(new Error("timed out waiting for an SSE event"));
      }, timeoutMs);
      waiter.timer.unref?.();
      this.waiters.push(waiter);
    });
  }
}

test("standalone MCP server authenticates, exposes tools, and keeps dangerous access gated", { timeout: 20_000 }, async (t) => {
  const sandbox = await mkdtemp(path.join(os.tmpdir(), "mcp-server-test-"));
  const child = spawn(process.execPath, ["mcp-server.js"], {
    cwd: serverDirectory,
    env: {
      ...process.env,
      HOST: "127.0.0.1",
      PORT: "0",
      MCP_AUTH_TOKEN: authToken,
      MCP_SANDBOX_ROOT: sandbox,
      MCP_ALLOWED_ORIGINS: "",
      MCP_ENABLE_SHELL_TOOLS: "false",
      MCP_ENABLE_PROCESS_CONTROL: "false",
    },
    stdio: ["ignore", "pipe", "pipe"],
  });
  let stdout = "";
  let stderr = "";
  child.stdout.setEncoding("utf8").on("data", (chunk) => { stdout += chunk; });
  child.stderr.setEncoding("utf8").on("data", (chunk) => { stderr += chunk; });
  t.after(async () => {
    if (child.exitCode == null && child.signalCode == null) child.kill("SIGTERM");
    await Promise.race([new Promise((resolve) => child.once("exit", resolve)), delay(6000)]);
    if (child.exitCode == null && child.signalCode == null) child.kill("SIGKILL");
    await rm(sandbox, { recursive: true, force: true });
  });

  let port;
  const startupDeadline = Date.now() + 10_000;
  while (Date.now() < startupDeadline && child.exitCode == null && child.signalCode == null) {
    const match = stdout.match(/listening on 127\.0\.0\.1:(\d+)/);
    if (match) { port = Number(match[1]); break; }
    await delay(25);
  }
  assert.ok(port, `server did not start. stdout=${stdout}\nstderr=${stderr}`);
  const baseUrl = `http://127.0.0.1:${port}`;

  const health = await fetch(`${baseUrl}/health`);
  assert.equal(health.status, 200);
  assert.equal((await health.json()).status, "ok");
  const unauthorized = await fetch(`${baseUrl}/sse`);
  assert.equal(unauthorized.status, 401);
  const forbiddenOrigin = await fetch(`${baseUrl}/sse`, { headers: { authorization: `Bearer ${authToken}`, origin: "https://untrusted.example" } });
  assert.equal(forbiddenOrigin.status, 403);

  const sseResponse = await fetch(`${baseUrl}/sse`, { headers: { authorization: `Bearer ${authToken}`, accept: "text/event-stream" } });
  assert.equal(sseResponse.status, 200);
  const reader = new SseReader(sseResponse.body);
  const endpointEvent = await reader.next((event) => event.event === "endpoint");
  const messageUrl = new URL(endpointEvent.data, baseUrl);
  assert.equal(messageUrl.pathname, "/messages");
  const postMessage = (message) => fetch(messageUrl, {
    method: "POST",
    headers: { authorization: `Bearer ${authToken}`, "content-type": "application/json" },
    body: JSON.stringify(message),
  });
  const responseFor = async (id, method, params = {}) => {
    const responsePromise = reader.next((event) => {
      if (event.event !== "message") return false;
      try { return JSON.parse(event.data).id === id; } catch { return false; }
    });
    const accepted = await postMessage({ jsonrpc: "2.0", id, method, params });
    assert.ok(accepted.status < 300, `MCP POST failed with ${accepted.status}`);
    const event = await responsePromise;
    return JSON.parse(event.data);
  };

  const initialize = await responseFor(1, "initialize", {
    protocolVersion: "2024-11-05",
    capabilities: {},
    clientInfo: { name: "security-test", version: "1.0.0" },
  });
  assert.equal(initialize.id, 1);
  await postMessage({ jsonrpc: "2.0", method: "notifications/initialized" });
  const listing = await responseFor(2, "tools/list");
  const names = listing.result.tools.map((tool) => tool.name);
  assert.equal(names.length, 62);
  assert.equal(new Set(names).size, names.length);
  assert.ok(names.includes("weather_forecast"));
  assert.ok(names.includes("search_arxiv"));
  assert.ok(!names.includes("get_env"));

  const shellResult = await responseFor(3, "tools/call", { name: "bash", arguments: { command: "printf unsafe" } });
  assert.ok(shellResult.result?.isError || shellResult.error, "shell tool should fail closed when it is disabled");
  const traversalResult = await responseFor(4, "tools/call", { name: "read_file", arguments: { file_path: "../outside.txt" } });
  assert.ok(traversalResult.result?.isError || traversalResult.error, "filesystem traversal should be rejected");

  sseResponse.body.destroy();
});
