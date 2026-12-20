import test from "node:test";
import assert from "node:assert/strict";
import { mkdtemp, readFile, rm, writeFile } from "node:fs/promises";
import os from "node:os";
import path from "node:path";
import { Response } from "node-fetch";
import { z } from "zod";
import { registerExtendedTools, htmlToText, matchingLines, paginatePage } from "../extended-tools.js";
import { createSandboxResolver } from "../security.js";

async function fixture(t, { fetchPublic = async () => { throw new Error("unexpected public request"); }, fetchConfigured = async () => { throw new Error("unexpected configured request"); } } = {}) {
  const root = await mkdtemp(path.join(os.tmpdir(), "mcp-tool-test-"));
  t.after(() => rm(root, { recursive: true, force: true }));
  const tools = new Map();
  const server = { tool(name, description, schema, handler) { tools.set(name, { description, schema, handler }); } };
  registerExtendedTools(server, { z, safeText: (text) => text, fetchPublic, fetchConfigured, resolvePath: createSandboxResolver(root) });
  return { root, tools };
}
function parseResult(result) {
  assert.ok(result?.content?.[0]?.text, "tool returned a text result");
  return JSON.parse(result.content[0].text);
}
function responseJson(value, status = 200) {
  return new Response(JSON.stringify(value), { status, headers: { "content-type": "application/json" } });
}

const originalEnv = {};
function setEnv(t, name, value) {
  if (!(name in originalEnv)) originalEnv[name] = process.env[name];
  process.env[name] = value;
  t.after(() => {
    if (originalEnv[name] === undefined) delete process.env[name];
    else process.env[name] = originalEnv[name];
    delete originalEnv[name];
  });
}

test("registers 26 distinct, documented new tools", async (t) => {
  const { tools } = await fixture(t);
  assert.equal(tools.size, 26);
  assert.equal(new Set(tools.keys()).size, 26);
  for (const [name, tool] of tools) assert.ok(tool.description.length > 10, `${name} has a useful description`);
});

test("HTML conversion preserves paragraph boundaries and start-line pagination", () => {
  const source = "<h1>Title</h1><p>one &amp; two</p><p>three</p>";
  assert.equal(htmlToText(source), "Title\none & two\nthree");
  assert.equal(paginatePage(source, 2), "one & two\nthree");
  assert.equal(paginatePage(source, 3), "three");
  assert.throws(() => paginatePage(source, 0), /positive/);
});

test("bounded regex search returns matching lines and context", () => {
  const output = matchingLines("alpha\nbeta needle\ngamma\ndelta", "needle", 5, 1);
  assert.deepEqual(output.matches, [{ line: 2, text: "beta needle", context: ["alpha", "beta needle", "gamma"] }]);
  assert.throws(() => matchingLines("aaaa", "(a+)+", 5, 0), /nested quantifiers/);
  assert.throws(() => matchingLines("text", "[", 5, 0), /valid regular expression/);
});

test("open_page_with_find fetches a public page and returns matching text with context", async (t) => {
  const { tools } = await fixture(t, { fetchPublic: async () => new Response("<main><p>First line</p><p>Found needle</p><p>Third line</p></main>", { headers: { "content-type": "text/html" } }) });
  const result = await tools.get("open_page_with_find").handler({ url: "https://example.test/page", pattern: "needle", max_matches: 5, context_lines: 1 });
  const data = parseResult(result);
  assert.equal(data.match_count, 1);
  assert.deepEqual(data.matches[0].context, ["First line", "Found needle", "Third line"]);
});

test("X keyword search calls the X API instead of returning a fabricated preview", async (t) => {
  setEnv(t, "X_BEARER_TOKEN", "unit-test-bearer");
  let calledUrl;
  let calledHeaders;
  const { tools } = await fixture(t, { fetchPublic: async (url, options) => {
    calledUrl = new URL(url);
    calledHeaders = options.headers;
    return responseJson({ data: [{ id: "123456", text: "real API response" }] });
  } });
  const data = parseResult(await tools.get("x_keyword_search").handler({ query: "weather", limit: 1, mode: "Latest" }));
  assert.equal(calledUrl.hostname, "api.x.com");
  assert.equal(calledUrl.pathname, "/2/tweets/search/recent");
  assert.equal(calledHeaders.authorization, "Bearer unit-test-bearer");
  assert.equal(data.posts[0].text, "real API response");
});

test("X search fails clearly when the real provider token is missing", async (t) => {
  setEnv(t, "X_BEARER_TOKEN", "");
  const { tools } = await fixture(t);
  await assert.rejects(tools.get("x_keyword_search").handler({ query: "query", limit: 1, mode: "Top" }), /X_BEARER_TOKEN/);
});

test("OpenAI image generation stores returned image bytes under the sandbox", async (t) => {
  setEnv(t, "OPENAI_API_KEY", "unit-test-key");
  let request;
  const imageBytes = Buffer.from("test-png-bytes");
  const { root, tools } = await fixture(t, { fetchConfigured: async (url, options) => {
    request = { url: String(url), options, body: JSON.parse(options.body) };
    return responseJson({ data: [{ b64_json: imageBytes.toString("base64") }] });
  } });
  const data = parseResult(await tools.get("generate_image").handler({ prompt: "A blue bird", orientation: "landscape" }));
  assert.equal(request.url, "https://api.openai.com/v1/images/generations");
  assert.equal(request.body.model, "gpt-image-1");
  assert.equal(request.body.size, "1536x1024");
  assert.equal((await readFile(path.join(root, data.file_path))).toString(), imageBytes.toString());
  assert.equal(data.success, true);
});

test("Replicate video generation reports a queued job instead of claiming a completed video", async (t) => {
  setEnv(t, "REPLICATE_API_TOKEN", "replicate-test-token");
  setEnv(t, "REPLICATE_VIDEO_MODEL", "example/video-model");
  setEnv(t, "REPLICATE_VIDEO_VERSION", "");
  let request;
  const { tools } = await fixture(t, { fetchConfigured: async (url, options) => {
    request = { url: String(url), body: JSON.parse(options.body), headers: options.headers };
    return responseJson({ id: "prediction-1", status: "starting", output: null, urls: { get: "https://api.replicate.com/v1/predictions/prediction-1" } });
  } });
  const data = parseResult(await tools.get("generate_video").handler({ prompt: "A wave rolling ashore", duration: 5 }));
  assert.equal(request.url, "https://api.replicate.com/v1/models/example/video-model/predictions");
  assert.equal(request.body.input.prompt, "A wave rolling ashore");
  assert.equal(data.status, "starting");
  assert.equal(data.job_id, "prediction-1");
  assert.equal(data.file_path, undefined);
});

test("weather_forecast uses Open-Meteo coordinates and returns actual provider fields", async (t) => {
  let requested;
  const { tools } = await fixture(t, { fetchPublic: async (url) => {
    requested = new URL(url);
    return responseJson({
      current: { temperature_2m: 18, weather_code: 1 },
      daily: { time: ["2026-12-19"], temperature_2m_max: [20], temperature_2m_min: [10], precipitation_probability_max: [15], snowfall_sum: [0] },
      hourly: { time: ["2026-12-19T12:00"], temperature_2m: [18], precipitation_probability: [5], precipitation: [0], snowfall: [0], weather_code: [1], wind_speed_10m: [4] },
      timezone: "America/Chicago",
    });
  } });
  const data = parseResult(await tools.get("weather_forecast").handler({ latitude: 37.7, longitude: -89.2, location: "", focus: "none", scale: "fahrenheit" }));
  assert.equal(requested.hostname, "api.open-meteo.com");
  assert.equal(requested.searchParams.get("temperature_unit"), "fahrenheit");
  assert.equal(data.current.temperature_2m, 18);
  assert.equal(data.daily[0].date, "2026-12-19");
});

test("sports_search filters actual ESPN team results", async (t) => {
  let requested;
  const { tools } = await fixture(t, { fetchPublic: async (url) => {
    requested = new URL(url);
    return responseJson({ sports: [{ leagues: [{ teams: [
      { team: { id: "1", displayName: "Chicago Bulls", abbreviation: "CHI" } },
      { team: { id: "2", displayName: "Los Angeles Lakers", abbreviation: "LAL" } },
    ] }] }] });
  } });
  const data = parseResult(await tools.get("sports_search").handler({ league: "nba", request: "team", team: "bulls" }));
  assert.equal(requested.hostname, "site.api.espn.com");
  assert.equal(data.count, 1);
  assert.equal(data.teams[0].displayName, "Chicago Bulls");
});

test("sandboxed edit_file requires one exact match and writes the updated text", async (t) => {
  const { root, tools } = await fixture(t);
  await writeFile(path.join(root, "note.txt"), "start\nold text\nend\n");
  const data = parseResult(await tools.get("edit_file").handler({ file_path: "note.txt", old_str: "old text", new_str: "new text" }));
  assert.equal(data.success, true);
  assert.equal(await readFile(path.join(root, "note.txt"), "utf8"), "start\nnew text\nend\n");
  await writeFile(path.join(root, "note.txt"), "same same");
  await assert.rejects(tools.get("edit_file").handler({ file_path: "note.txt", old_str: "same", new_str: "x" }), /more than once/);
});

test("edit_memory appends and edits a sandboxed file without external state", async (t) => {
  const { root, tools } = await fixture(t);
  const added = parseResult(await tools.get("edit_memory").handler({ old_str: "", new_str: "remember this", memory_path: "memory.md" }));
  assert.equal(added.action, "append");
  assert.equal(await readFile(path.join(root, "memory.md"), "utf8"), "remember this");
  const replaced = parseResult(await tools.get("edit_memory").handler({ old_str: "remember this", new_str: "updated", memory_path: "memory.md" }));
  assert.equal(replaced.action, "replace");
  assert.equal(await readFile(path.join(root, "memory.md"), "utf8"), "updated");
});

test("currency conversion checks the Frankfurter response and result", async (t) => {
  let requested;
  const { tools } = await fixture(t, { fetchPublic: async (url) => {
    requested = new URL(url);
    return responseJson({ amount: 5, base: "USD", date: "2026-12-18", rates: { EUR: 4.6 } });
  } });
  const data = parseResult(await tools.get("convert_currency").handler({ amount: 5, from: "usd", to: "eur" }));
  assert.equal(requested.hostname, "api.frankfurter.app");
  assert.equal(data.converted, 4.6);
  assert.equal(data.to, "EUR");
});

test("Wikipedia and arXiv tools parse actual API response formats", async (t) => {
  const { tools: wikipediaTools } = await fixture(t, { fetchPublic: async () => responseJson({ query: { search: [{ pageid: 42, title: "Safety", snippet: "Use <b>safe</b> systems", timestamp: "2026-01-01T00:00:00Z" }] } }) });
  const wiki = parseResult(await wikipediaTools.get("search_wikipedia").handler({ query: "safety", limit: 1, language: "en" }));
  assert.equal(wiki.results[0].snippet, "Use safe systems");
  const { tools: arxivTools } = await fixture(t, { fetchPublic: async () => new Response("<feed><entry><id>https://arxiv.org/abs/1234.56789</id><title>Test &amp; Paper</title><summary>Abstract text</summary><published>2026-01-01T00:00:00Z</published><author><name>Jane Doe</name></author></entry></feed>", { headers: { "content-type": "application/atom+xml" } }) });
  const arxiv = parseResult(await arxivTools.get("search_arxiv").handler({ query: "systems", limit: 1 }));
  assert.equal(arxiv.results[0].title, "Test & Paper");
  assert.deepEqual(arxiv.results[0].authors, ["Jane Doe"]);
});

test("connector tools require a real configured proxy and pass through its response", async (t) => {
  setEnv(t, "CONNECTOR_SEARCH_URL", "https://connector-proxy.example/v1/search");
  setEnv(t, "CONNECTOR_PROXY_TOKEN", "connector-test");
  let request;
  const { tools } = await fixture(t, { fetchConfigured: async (url, options) => {
    request = { url: String(url), headers: options.headers, body: JSON.parse(options.body) };
    return responseJson({ tools: [{ connector: "demo", name: "list_records" }] });
  } });
  const data = parseResult(await tools.get("search_connected_tools").handler({ query: "records", limit: 4 }));
  assert.equal(request.url, "https://connector-proxy.example/v1/search");
  assert.equal(request.headers.authorization, "Bearer connector-test");
  assert.equal(data.tools[0].name, "list_records");
});

test("provider-backed tools fail explicitly when credentials or endpoints are missing", async (t) => {
  setEnv(t, "OPENAI_API_KEY", "");
  setEnv(t, "EXA_API_KEY", "");
  setEnv(t, "WOLFRAM_ALPHA_APPID", "");
  const { tools } = await fixture(t);
  await assert.rejects(tools.get("generate_image").handler({ prompt: "test", orientation: "square" }), /OPENAI_API_KEY/);
  await assert.rejects(tools.get("x_semantic_search").handler({ query: "test", limit: 2 }), /EXA_API_KEY/);
  await assert.rejects(tools.get("search_wolframalpha").handler({ query: "2+2", units: "metric" }), /WOLFRAM_ALPHA_APPID/);
});
