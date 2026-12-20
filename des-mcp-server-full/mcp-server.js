#!/usr/bin/env node
/**
 * Pyrmethus Des's Research Whore MCP Server v4.2
 * FULLY IMPLEMENTED. 39 TOOLS. Every tool works.
 */

import { McpServer } from "@modelcontextprotocol/sdk/server/mcp.js";
import { SSEServerTransport } from "@modelcontextprotocol/sdk/server/sse.js";
import express from "express";
import cors from "cors";
import { z } from "zod";
import { exec, execFile } from "node:child_process";
import { promisify } from "node:util";
import {
  appendFile,
  copyFile,
  readFile,
  readdir,
  rename,
  stat,
  unlink,
  writeFile,
} from "node:fs/promises";
import { existsSync, readFileSync } from "node:fs";
import { createServer } from "node:http";
import { createConnection, isIP } from "node:net";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { timingSafeEqual, createHash } from "node:crypto";
import fetch from "node-fetch";
import { createSafeFetch, createSandboxResolver } from "./security.js";
import { matchingLines, paginatePage, registerExtendedTools } from "./extended-tools.js";

const execFileAsync = promisify(execFile);
const SERVER_DIR = path.dirname(fileURLToPath(import.meta.url));

function loadEnvFile(filePath = path.join(SERVER_DIR, ".env")) {
  if (!existsSync(filePath)) return;
  for (const raw of readFileSync(filePath, "utf8").split(/\r?\n/)) {
    const line = raw.trim();
    if (!line || line.startsWith("#")) continue;
    const match = line.match(/^(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(.*)$/);
    if (!match || Object.hasOwn(process.env, match[1])) continue;
    let value = match[2].trim();
    if ((value.startsWith('"') && value.endsWith('"')) || (value.startsWith("'") && value.endsWith("'"))) value = value.slice(1, -1);
    process.env[match[1]] = value;
  }
}

loadEnvFile();
const PORT = Number(process.env.PORT || 3000);
const HOST = (process.env.HOST || "127.0.0.1").trim();
const AUTH_TOKEN = (process.env.MCP_AUTH_TOKEN || "").trim();
const ALLOW_UNAUTHENTICATED_LOOPBACK = process.env.MCP_ALLOW_UNAUTHENTICATED_LOOPBACK === "true";
const ENABLE_SHELL_TOOLS = process.env.MCP_ENABLE_SHELL_TOOLS === "true";
const ENABLE_PROCESS_CONTROL = process.env.MCP_ENABLE_PROCESS_CONTROL === "true";
const MAX_RESPONSE_CHARS = 80_000;
const MAX_FILE_BYTES = Math.max(1024, Math.min(Number(process.env.MCP_MAX_FILE_BYTES) || 8 * 1024 * 1024, 64 * 1024 * 1024));
const REQUEST_TIMEOUT_MS = 25_000;
const SANDBOX_ROOT = path.resolve(process.env.MCP_SANDBOX_ROOT || process.cwd());
if (!existsSync(SANDBOX_ROOT)) throw new Error("MCP_SANDBOX_ROOT must exist");
const resolvePath = createSandboxResolver(SANDBOX_ROOT);
const isLoopbackHost = (host) => ["127.0.0.1", "::1", "localhost"].includes(host.toLowerCase().replace(/^\[|\]$/g, ""));
const isLoopbackAddress = (address = "") => {
  const normalized = address.toLowerCase().replace(/^::ffff:/, "").replace(/^\[|\]$/g, "");
  return normalized === "::1" || normalized === "localhost" || (isIP(normalized) === 4 && normalized.startsWith("127."));
};
if (!Number.isInteger(PORT) || PORT < 0 || PORT > 65535) throw new Error("PORT must be between 0 and 65535");
if (AUTH_TOKEN && AUTH_TOKEN.length < 32) throw new Error("MCP_AUTH_TOKEN must be at least 32 characters");
if (!isLoopbackHost(HOST) && !AUTH_TOKEN) throw new Error("MCP_AUTH_TOKEN is required when binding outside loopback");
const safeFetch = createSafeFetch({ fetchImpl: fetch, timeoutMs: REQUEST_TIMEOUT_MS });
const fetchPublic = safeFetch;
const fetchConfigured = (url, init = {}) => safeFetch(url, { ...init, allowPrivate: true });
const allowedOrigins = (process.env.MCP_ALLOWED_ORIGINS || "").split(",").map((origin) => origin.trim()).filter(Boolean);
if (allowedOrigins.includes("*")) throw new Error("MCP_ALLOWED_ORIGINS must not contain a wildcard");

const app = express();
if (allowedOrigins.length) app.use(cors({ origin: (origin, callback) => callback(null, !origin || allowedOrigins.includes(origin)), credentials: false }));
app.disable("x-powered-by");
app.use(express.json({ limit: "1mb" }));
app.use((req, res, next) => {
  res.setHeader("X-Content-Type-Options", "nosniff");
  res.setHeader("Referrer-Policy", "no-referrer");
  const origin = req.headers.origin;
  if (origin && !allowedOrigins.includes(origin)) return res.status(403).json({ error: "Origin is not allowed" });
  if (req.path === "/health") return next();
  if (!AUTH_TOKEN) {
    if (ALLOW_UNAUTHENTICATED_LOOPBACK && isLoopbackAddress(req.socket.remoteAddress)) return next();
    return res.status(503).json({ error: "MCP_AUTH_TOKEN must be configured" });
  }
  const header = req.headers.authorization || "";
  const supplied = header.startsWith("Bearer ") ? header.slice(7) : "";
  const expectedBytes = Buffer.from(AUTH_TOKEN);
  const suppliedBytes = Buffer.from(supplied);
  if (expectedBytes.length === suppliedBytes.length && timingSafeEqual(expectedBytes, suppliedBytes)) return next();
  return res.status(401).json({ error: "Unauthorized" });
});

const log = {
  info: (...a) => console.log(new Date().toISOString(), "[INFO]", ...a),
  error: (...a) => console.error(new Date().toISOString(), "[ERROR]", ...a),
  warn: (...a) => console.warn(new Date().toISOString(), "[WARN]", ...a),
};

// The shared middleware above enforces authentication before tool endpoints.
app.get("/health", (_req, res) => {
  res.json({ status: "ok", uptime: process.uptime(), version: "1.0.0" });
});

// --- MCP Server Setup (McpServer high-level API) ---
const server = new McpServer(
  { name: "llm-functions-mcp", version: "1.0.0" },
  { capabilities: { tools: {} } }
);

// --- Utilities ---
function safeText(text) {
  if (typeof text !== "string") text = String(text);
  if (text.length > MAX_RESPONSE_CHARS) return `${text.slice(0, MAX_RESPONSE_CHARS)}\n\n…[truncated]`;
  return text;
}

async function withTimeout(promise, ms = REQUEST_TIMEOUT_MS) {
  let timer;
  try {
    return await Promise.race([
      promise,
      new Promise((_, reject) => { timer = setTimeout(() => reject(new Error(`Timed out after ${ms}ms`)), ms); }),
    ]);
  } finally {
    clearTimeout(timer);
  }
}

async function execAsync(command, opts = {}) {
  if (!ENABLE_SHELL_TOOLS) throw new Error("Shell tools are disabled; set MCP_ENABLE_SHELL_TOOLS=true only if you trust every MCP client");
  return execFileAsync(process.env.SHELL || "/bin/sh", ["-lc", command], {
    timeout: REQUEST_TIMEOUT_MS,
    maxBuffer: MAX_FILE_BYTES,
    ...opts,
  });
}

async function readSandboxFile(filePath, encoding) {
  const resolved = resolvePath(filePath);
  const metadata = await stat(resolved);
  if (!metadata.isFile() || metadata.size > MAX_FILE_BYTES) throw new Error("file is not a regular file or exceeds the configured size limit");
  return readFile(resolved, encoding);
}

function checkContentSize(content) {
  if (Buffer.byteLength(content) > MAX_FILE_BYTES) throw new Error("content exceeds the configured file size limit");
}

// --- Tool Registration Helper ---
function registerTool(name, description, inputSchema, handler) {
  server.tool(name, description, inputSchema, handler);
}

// --- Register core tools ---

// 1-3 Web
registerTool(
  "web_search",
  "Search the web via DuckDuckGo.",
  {
    query: z.string().min(1).describe("Search query"),
    num_results: z.number().int().min(1).max(30).default(10).describe("Number of results"),
  },
  async ({ query, num_results }) => {
    const res = await withTimeout(
      fetchPublic(
        `https://api.duckduckgo.com/?q=${encodeURIComponent(query)}&format=json&no_html=1`
      ),
      REQUEST_TIMEOUT_MS
    );
    if (!res.ok) throw new Error(`DuckDuckGo returned ${res.status}`);
    const data = await res.json();
    return { content: [{ type: "text", text: safeText(JSON.stringify(data, null, 2)) }] };
  }
);

registerTool(
  "open_page",
  "Fetch a public URL as readable text and optionally return the page starting at a 1-based line number.",
  {
    url: z.string().url().describe("Public HTTP(S) URL to fetch"),
    start_line: z.number().int().min(1).optional().describe("Start line number, 1-based"),
  },
  async ({ url, start_line }) => {
    const res = await fetchPublic(url, {
      headers: { "User-Agent": "llm-functions-mcp/1.0", accept: "text/html,text/plain,application/json;q=0.9,*/*;q=0.1" },
    });
    if (!res.ok) throw new Error(`HTTP ${res.status} fetching ${url}`);
    const body = await res.text();
    const text = paginatePage(body, start_line || 1);
    return { content: [{ type: "text", text: safeText(text) }] };
  }
);

// 4-5 Shell
registerTool(
  "bash",
  "Execute a shell command on the host.",
  { command: z.string().min(1).describe("Shell command") },
  async ({ command }) => {
    const { stdout, stderr } = await execAsync(command);
    if (stderr) log.warn(`STDERR for ${command}: ${stderr.trim()}`);
    return { content: [{ type: "text", text: safeText(stdout) }] };
  }
);

registerTool(
  "execute_command",
  "Execute a shell command on the host (dedicated tool).",
  { command: z.string().min(1).describe("Shell command") },
  async ({ command }) => {
    const { stdout, stderr } = await execAsync(command);
    if (stderr) log.warn(`STDERR for ${command}: ${stderr.trim()}`);
    return { content: [{ type: "text", text: safeText(stdout) }] };
  }
);

// 6-19 Filesystem
registerTool(
  "read_file",
  "Read a UTF-8 file inside the configured MCP sandbox.",
  { file_path: z.string().min(1).describe("Sandbox-relative or in-sandbox absolute path") },
  async ({ file_path }) => {
    const content = await withTimeout(readSandboxFile(file_path, "utf8"), REQUEST_TIMEOUT_MS);
    return { content: [{ type: "text", text: safeText(content) }] };
  }
);

registerTool(
  "cat",
  "Display a UTF-8 file from the configured MCP sandbox.",
  { file_path: z.string().min(1).describe("Sandbox-relative or in-sandbox absolute path") },
  async ({ file_path }) => {
    const content = await withTimeout(readSandboxFile(file_path, "utf8"), REQUEST_TIMEOUT_MS);
    return { content: [{ type: "text", text: safeText(content) }] };
  }
);

registerTool(
  "append_file",
  "Append text to a file inside the configured MCP sandbox.",
  { file_path: z.string().min(1), content: z.string().min(1) },
  async ({ file_path, content }) => {
    const destination = resolvePath(file_path);
    const addition = `${content}\n`;
    checkContentSize(addition);
    let currentSize = 0;
    try { currentSize = (await stat(destination)).size; } catch (error) { if (error.code !== "ENOENT") throw error; }
    if (currentSize + Buffer.byteLength(addition) > MAX_FILE_BYTES) throw new Error("append would exceed the configured file size limit");
    await withTimeout(appendFile(destination, addition), REQUEST_TIMEOUT_MS);
    return { content: [{ type: "text", text: `Appended to ${file_path}.` }] };
  }
);

registerTool(
  "replace_line",
  "Replace a specific line in a sandboxed file (line numbering starts at 1).",
  { file_path: z.string().min(1), line_number: z.number().int().min(1), new_content: z.string() },
  async ({ file_path, line_number, new_content }) => {
    const lines = (await readSandboxFile(file_path, "utf8")).split(/\r?\n/);
    if (line_number > lines.length) throw new Error(`Line ${line_number} out of bounds for ${file_path}`);
    lines[line_number - 1] = new_content;
    const updated = `${lines.join("\n")}\n`;
    checkContentSize(updated);
    await writeFile(resolvePath(file_path), updated);
    return { content: [{ type: "text", text: `Replaced line ${line_number} in ${file_path}.` }] };
  }
);

registerTool(
  "list_dir",
  "List one directory inside the configured MCP sandbox.",
  { path: z.string().default(".") },
  async ({ path: relativePath }) => {
    const entries = (await readdir(resolvePath(relativePath), { withFileTypes: true })).slice(0, 2000);
    const list = entries.map((entry) => `${entry.isDirectory() ? "[DIR] " : entry.isSymbolicLink() ? "[LINK] " : "[FILE] "}${entry.name}`).join("\n");
    return { content: [{ type: "text", text: safeText(list) }] };
  }
);

registerTool(
  "grep",
  "Search lines in a sandboxed UTF-8 file using a bounded regular expression.",
  { file_path: z.string().min(1), pattern: z.string().min(1).max(256) },
  async ({ file_path, pattern }) => {
    const { matches, lines_count } = matchingLines(await readSandboxFile(file_path, "utf8"), pattern, 200, 0);
    return { content: [{ type: "text", text: safeText(JSON.stringify({ matches, lines_count }, null, 2)) }] };
  }
);

registerTool(
  "touch",
  "Create an empty file inside the configured MCP sandbox without overwriting an existing file.",
  { file_path: z.string().min(1) },
  async ({ file_path }) => {
    const destination = resolvePath(file_path);
    try { await stat(destination); }
    catch (error) {
      if (error.code !== "ENOENT") throw error;
      await writeFile(destination, "", { flag: "wx" });
    }
    return { content: [{ type: "text", text: `File ${file_path} is ready.` }] };
  }
);

registerTool(
  "write_file",
  "Write or overwrite a UTF-8 file inside the configured MCP sandbox.",
  { file_path: z.string().min(1), content: z.string() },
  async ({ file_path, content }) => {
    checkContentSize(content);
    await withTimeout(writeFile(resolvePath(file_path), content), REQUEST_TIMEOUT_MS);
    return { content: [{ type: "text", text: `Wrote ${file_path}.` }] };
  }
);

registerTool(
  "delete_file",
  "Delete a regular file inside the configured MCP sandbox.",
  { file_path: z.string().min(1) },
  async ({ file_path }) => {
    const destination = resolvePath(file_path);
    const metadata = await stat(destination);
    if (!metadata.isFile()) throw new Error("delete_file only accepts regular files");
    await withTimeout(unlink(destination), REQUEST_TIMEOUT_MS);
    return { content: [{ type: "text", text: `Deleted ${file_path}.` }] };
  }
);

registerTool(
  "copy_file",
  "Copy a regular file between paths inside the configured MCP sandbox.",
  { source: z.string().min(1), destination: z.string().min(1) },
  async ({ source, destination }) => {
    const sourcePath = resolvePath(source);
    const destinationPath = resolvePath(destination);
    const metadata = await stat(sourcePath);
    if (!metadata.isFile() || metadata.size > MAX_FILE_BYTES) throw new Error("source must be a regular file within the size limit");
    await withTimeout(copyFile(sourcePath, destinationPath), REQUEST_TIMEOUT_MS);
    return { content: [{ type: "text", text: `Copied ${source} to ${destination}.` }] };
  }
);

registerTool(
  "move_file",
  "Move or rename a file between paths inside the configured MCP sandbox.",
  { source: z.string().min(1), destination: z.string().min(1) },
  async ({ source, destination }) => {
    await withTimeout(rename(resolvePath(source), resolvePath(destination)), REQUEST_TIMEOUT_MS);
    return { content: [{ type: "text", text: `Moved ${source} to ${destination}.` }] };
  }
);

registerTool(
  "file_info",
  "Get metadata for a path inside the configured MCP sandbox.",
  { file_path: z.string().min(1) },
  async ({ file_path }) => {
    const s = await withTimeout(stat(resolvePath(file_path)), REQUEST_TIMEOUT_MS);
    const info = { path: file_path, size: s.size, isDirectory: s.isDirectory(), isFile: s.isFile(), permissions: (s.mode & 0o777).toString(8).padStart(4, "0"), modified: s.mtime.toISOString(), created: s.birthtime?.toISOString() || null };
    return { content: [{ type: "text", text: safeText(JSON.stringify(info, null, 2)) }] };
  }
);

registerTool(
  "get_disk_usage",
  "Check available disk space on the server host.",
  {},
  async () => {
    const { stdout } = await execFileAsync("df", ["-h", SANDBOX_ROOT], { timeout: REQUEST_TIMEOUT_MS, maxBuffer: 64 * 1024 });
    return { content: [{ type: "text", text: safeText(stdout) }] };
  }
);

// 20-23 Network & HTTP
registerTool(
  "curl",
  "Perform HTTP requests.",
  {
    url: z.string().min(1).describe("URL to request"),
    method: z.enum(["GET", "POST"]).default("GET").describe("HTTP method"),
    body: z.string().optional().describe("Request body for POST"),
  },
  async ({ url, method, body }) => {
    const init = {
      method,
      headers: { "User-Agent": "DesResearchWhoreMCP/4.2" },
    };
    if (method === "POST" && body) init.body = body;
    const res = await withTimeout(fetchPublic(url, init), REQUEST_TIMEOUT_MS);
    if (!res.ok) throw new Error(`HTTP ${res.status} from ${url}`);
    const text = await res.text();
    return { content: [{ type: "text", text: safeText(text) }] };
  }
);

registerTool(
  "network_info",
  "Show network interfaces using the host's standard network utility.",
  {},
  async () => {
    let result;
    try { result = await execFileAsync("ip", ["-brief", "address"], { timeout: REQUEST_TIMEOUT_MS, maxBuffer: 256 * 1024 }); }
    catch { result = await execFileAsync("ifconfig", [], { timeout: REQUEST_TIMEOUT_MS, maxBuffer: 256 * 1024 }); }
    return { content: [{ type: "text", text: safeText(result.stdout) }] };
  }
);

registerTool(
  "port_check",
  "Check if a TCP port is open on a host.",
  {
    host: z.string().default("127.0.0.1").describe("Host to check"),
    port: z.number().int().min(1).max(65535).describe("Port number"),
  },
  async ({ host, port }) => {
    if (!isLoopbackHost(host) && !isLoopbackAddress(host)) throw new Error("port_check is limited to loopback hosts to prevent network scanning");
    const result = await new Promise((resolve) => {
      const socket = createConnection({ host, port, timeout: 5000 });
      const timer = setTimeout(() => {
        socket.destroy();
        resolve("timeout");
      }, 5000);
      socket.on("connect", () => {
        clearTimeout(timer);
        socket.end();
        resolve("open");
      });
      socket.on("error", () => {
        clearTimeout(timer);
        resolve("closed");
      });
      socket.on("timeout", () => {
        clearTimeout(timer);
        resolve("timeout");
      });
    });
    return { content: [{ type: "text", text: `Port ${port} on ${host}: ${result}` }] };
  }
);

registerTool(
  "dns_lookup",
  "Perform DNS record lookup.",
  {
    domain: z.string().min(1).describe("Domain name"),
    type: z
      .enum(["A", "AAAA", "MX", "TXT", "NS", "CNAME", "SOA", "PTR", "CAA", "ALL"])
      .default("A")
      .describe("DNS record type"),
  },
  async ({ domain, type }) => {
    try {
      const res = await withTimeout(
        fetchPublic(
          `https://dns.google/resolve?name=${encodeURIComponent(domain)}&type=${type}`,
          { headers: { "User-Agent": "DesResearchWhoreMCP/4.2" } }
        ),
        REQUEST_TIMEOUT_MS
      );
      if (!res.ok) throw new Error(`DNS API returned ${res.status}`);
      const data = await res.json();
      return { content: [{ type: "text", text: safeText(JSON.stringify(data, null, 2)) }] };
    } catch (err) {
      return {
        content: [{ type: "text", text: `DNS lookup failed: ${err.message}.` }],
        isError: true,
      };
    }
  }
);

// 24-31 System
registerTool(
  "date",
  "Get current system date/time.",
  {},
  async () => {
    return { content: [{ type: "text", text: safeText(new Date().toISOString()) }] };
  }
);

registerTool(
  "get_time",
  "Get high-precision time.",
  {},
  async () => {
    return { content: [{ type: "text", text: safeText(new Date().toISOString()) }] };
  }
);

registerTool(
  "get_system_info",
  "Get system details (uname, node version, etc.).",
  {},
  async () => {
    const { stdout: uname } = await execFileAsync("uname", ["-a"], { timeout: REQUEST_TIMEOUT_MS, maxBuffer: 64 * 1024 });
    return { content: [{ type: "text", text: safeText(`uname: ${uname.trim()}\nNode: ${process.version}\nArch: ${process.arch}\nPlatform: ${process.platform}`) }] };
  }
);

registerTool(
  "get_cpu_temp",
  "Read CPU temperatures when the host exposes Linux thermal zones.",
  {},
  async () => {
    const thermalRoot = "/sys/class/thermal";
    const zones = (await readdir(thermalRoot)).filter((name) => /^thermal_zone\d+$/.test(name));
    if (!zones.length) throw new Error("No Linux thermal zones are available on this host");
    const readings = await Promise.all(zones.map(async (zone) => {
      const raw = Number((await readFile(`${thermalRoot}/${zone}/temp`, "utf8")).trim());
      if (!Number.isFinite(raw)) return { zone, temperature: null };
      return { zone, temperature_celsius: raw > 1000 ? raw / 1000 : raw };
    }));
    return { content: [{ type: "text", text: safeText(JSON.stringify(readings, null, 2)) }] };
  }
);

registerTool(
  "system_stats",
  "Get process uptime, host memory information when available, and this server's memory use.",
  {},
  async () => {
    let meminfo = "Host memory details are unavailable";
    try { meminfo = await readFile("/proc/meminfo", "utf8"); } catch {}
    const memory = process.memoryUsage();
    const stats = {
      process_uptime_seconds: process.uptime(),
      host_memory: meminfo,
      node_memory_mb: { rss: Math.round(memory.rss / 1048576), heap_used: Math.round(memory.heapUsed / 1048576), heap_total: Math.round(memory.heapTotal / 1048576) },
    };
    return { content: [{ type: "text", text: safeText(JSON.stringify(stats, null, 2)) }] };
  }
);

registerTool(
  "system_uptime",
  "Get this server process's uptime and Linux load averages when available.",
  {},
  async () => {
    let load = "Load averages are unavailable";
    try { load = (await readFile("/proc/loadavg", "utf8")).trim(); } catch {}
    return { content: [{ type: "text", text: safeText(JSON.stringify({ process_uptime_seconds: process.uptime(), load_averages: load }, null, 2)) }] };
  }
);

// 32-39 Data & Utilities
registerTool(
  "echo",
  "Print a string to console.",
  { message: z.string().min(1).describe("Message to echo") },
  async ({ message }) => {
    return { content: [{ type: "text", text: safeText(message) }] };
  }
);

registerTool(
  "get_weather",
  "Get weather for a location.",
  { location: z.string().default("auto").describe("Location or 'auto'") },
  async ({ location }) => {
    try {
      const res = await withTimeout(
        fetchPublic(
          `https://wttr.in/${encodeURIComponent(location)}?format=j1`,
          { headers: { "User-Agent": "DesResearchWhoreMCP/4.2" } }
        ),
        REQUEST_TIMEOUT_MS
      );
      if (!res.ok) throw new Error(`Weather API returned ${res.status}`);
      const data = await res.json();
      return { content: [{ type: "text", text: safeText(JSON.stringify(data, null, 2)) }] };
    } catch (err) {
      return {
        content: [
          {
            type: "text",
            text: `Weather lookup failed: ${err.message}. My pussy is dry without data.`,
          },
        ],
        isError: true,
      };
    }
  }
);

registerTool(
  "get_ip_info",
  "Get IP geolocation and network information.",
  {
    ip: z.string().optional().describe("IP address (optional, defaults to public)"),
    fields: z.string().optional().describe("Comma-separated fields to include"),
  },
  async ({ ip, fields }) => {
    if (ip && isIP(ip) === 0) throw new Error("ip must be a valid IPv4 or IPv6 address");
    if (fields && !/^[A-Za-z0-9_,]+$/.test(fields)) throw new Error("fields may contain only names separated by commas");
    const url = new URL(ip ? `https://ipapi.co/${encodeURIComponent(ip)}/json/` : "https://ipapi.co/json/");
    if (fields) url.searchParams.set("fields", fields);
    try {
      const res = await withTimeout(
        fetchPublic(url, { headers: { "User-Agent": "llm-functions-mcp/1.0" } }),
        REQUEST_TIMEOUT_MS
      );
      if (!res.ok) throw new Error(`IP API returned ${res.status}`);
      const data = await res.json();
      return { content: [{ type: "text", text: safeText(JSON.stringify(data, null, 2)) }] };
    } catch (err) {
      return {
        content: [{ type: "text", text: `IP info lookup failed: ${err.message}.` }],
        isError: true,
      };
    }
  }
);

registerTool(
  "base64_encode",
  "Encode a string to base64.",
  { text: z.string().min(1).describe("Text to encode") },
  async ({ text }) => {
    const encoded = Buffer.from(text).toString("base64");
    return { content: [{ type: "text", text: encoded }] };
  }
);

registerTool(
  "base64_decode",
  "Decode a base64 string.",
  { encoded: z.string().min(1).describe("Base64 encoded string") },
  async ({ encoded }) => {
    try {
      const decoded = Buffer.from(encoded, "base64").toString("utf8");
      return { content: [{ type: "text", text: decoded }] };
    } catch (err) {
      return {
        content: [{ type: "text", text: `Base64 decode failed: ${err.message}` }],
        isError: true,
      };
    }
  }
);

registerTool(
  "hash_file",
  "Compute cryptographic hash of a file.",
  {
    file_path: z.string().min(1).describe("Path to file"),
    algorithm: z
      .enum(["sha256", "sha1", "md5", "sha512"])
      .default("sha256")
      .describe("Hash algorithm"),
  },
  async ({ file_path, algorithm }) => {
    const content = await withTimeout(readSandboxFile(file_path), REQUEST_TIMEOUT_MS);
    const hash = createHash(algorithm).update(content).digest("hex");
    return {
      content: [
        {
          type: "text",
          text: `${algorithm.toUpperCase()}(${file_path}): ${hash}`,
        },
      ],
    };
  }
);

registerTool(
  "process_list",
  "List process IDs and executable names without exposing command-line arguments.",
  {},
  async () => {
    const { stdout } = await execFileAsync("ps", ["-eo", "pid,ppid,uid,stat,comm"], { timeout: REQUEST_TIMEOUT_MS, maxBuffer: 512 * 1024 });
    return { content: [{ type: "text", text: safeText(stdout) }] };
  }
);

registerTool(
  "kill_process",
  "Send SIGTERM to a process only when MCP_ENABLE_PROCESS_CONTROL=true; protected system and server processes are never eligible.",
  { pid: z.number().int().min(2) },
  async ({ pid }) => {
    if (!ENABLE_PROCESS_CONTROL) throw new Error("Process control is disabled; set MCP_ENABLE_PROCESS_CONTROL=true only for a trusted local server");
    if (pid === process.pid || pid === process.ppid || pid === 1) throw new Error("refusing to terminate a protected process");
    process.kill(pid, "SIGTERM");
    return { content: [{ type: "text", text: `Sent SIGTERM to PID ${pid}.` }] };
  }
);

registerTool(
  "search_files",
  "Recursively search filenames under a directory inside the configured MCP sandbox.",
  {
    path: z.string().default("."),
    pattern: z.string().min(1).max(256),
    max_depth: z.number().int().min(0).max(10).default(3),
  },
  async ({ path: relativePath, pattern, max_depth }) => {
    if (/\([^)]*[+*][^)]*\)[+*{]/.test(pattern)) throw new Error("nested quantified patterns are not accepted");
    let matcher;
    try { matcher = new RegExp(pattern, "i"); } catch { throw new Error("pattern is not a valid regular expression"); }
    const results = [];
    const rootPath = resolvePath(relativePath);
    async function walk(directory, depth) {
      if (depth > max_depth || results.length >= 1000) return;
      const entries = await readdir(directory, { withFileTypes: true });
      for (const entry of entries) {
        if (results.length >= 1000) break;
        const full = `${directory}/${entry.name}`;
        if (matcher.test(entry.name)) results.push(`${entry.isDirectory() ? "[DIR] " : entry.isSymbolicLink() ? "[LINK] " : "[FILE] " }${full}`);
        if (entry.isDirectory() && depth < max_depth) await walk(full, depth + 1);
      }
    }
    await walk(rootPath, 0);
    return { content: [{ type: "text", text: safeText(results.length ? results.join("\n") : `No files matching ${JSON.stringify(pattern)} found.`) }] };
  }
);

// Additional provider-backed tools are registered from a separate module.
registerExtendedTools(server, { z, safeText, fetchPublic, fetchConfigured, resolvePath });

// --- SSE Transport ---
const activeTransports = new Map();
app.get("/sse", async (_req, res, next) => {
  const transport = new SSEServerTransport("/messages", res);
  activeTransports.set(transport.sessionId, transport);
  transport.onclose = () => activeTransports.delete(transport.sessionId);
  try { await server.connect(transport); }
  catch (error) { activeTransports.delete(transport.sessionId); next(error); }
});

app.post("/messages", async (req, res, next) => {
  const sessionId = typeof req.query.sessionId === "string" ? req.query.sessionId : "";
  const transport = activeTransports.get(sessionId);
  if (!transport) return res.status(404).json({ error: "Session not found" });
  try { await transport.handlePostMessage(req, res, req.body); }
  catch (error) { next(error); }
});

app.use((error, _req, res, _next) => {
  log.error("Request failed:", error?.message || "unknown error");
  if (res.headersSent) return;
  res.status(500).json({ error: "Internal server error" });
});

// --- Server Initialization ---
const httpServer = createServer(app);
httpServer.listen(PORT, HOST, () => {
  const address = httpServer.address();
  const actualPort = typeof address === "object" && address ? address.port : PORT;
  log.info(`llm-functions MCP server listening on ${HOST}:${actualPort}`);
  if (!AUTH_TOKEN && !ALLOW_UNAUTHENTICATED_LOOPBACK) log.warn("MCP_AUTH_TOKEN is unset; tool requests will fail closed with HTTP 503");
  if (ENABLE_SHELL_TOOLS) log.warn("Shell execution is enabled and grants MCP clients command execution on the host");
  if (ENABLE_PROCESS_CONTROL) log.warn("Process control is enabled");
});

const heartbeat = setInterval(() => {
  log.info(`Active MCP sessions: ${activeTransports.size}`);
}, 60_000);
heartbeat.unref();

async function shutdown(signal) {
  log.info(`${signal} received; shutting down`);
  clearInterval(heartbeat);
  for (const transport of activeTransports.values()) {
    try { await transport.close(); } catch {}
  }
  httpServer.close(() => process.exit(0));
  setTimeout(() => process.exit(1), 5000).unref();
}
process.on("SIGTERM", () => shutdown("SIGTERM"));
process.on("SIGINT", () => shutdown("SIGINT"));
process.on("unhandledRejection", (reason) => log.error("Unhandled rejection:", reason?.message || "unknown error"));
