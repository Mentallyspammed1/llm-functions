import path from "node:path";
import { randomUUID } from "node:crypto";
import { execFile } from "node:child_process";
import { mkdir, readFile, rename, writeFile } from "node:fs/promises";
import { promisify } from "node:util";

const execFileAsync = promisify(execFile);
const MAX_TEXT_BYTES = 2 * 1024 * 1024;
const MAX_IMAGE_BYTES = 12 * 1024 * 1024;
const MAX_VIDEO_BYTES = 80 * 1024 * 1024;

function textResult(value, safeText) {
  const text = typeof value === "string" ? value : JSON.stringify(value, null, 2);
  return { content: [{ type: "text", text: safeText(text) }] };
}

function htmlToText(html) {
  return String(html)
    .replace(/<script\b[^>]*>[\s\S]*?<\/script\s*>/gi, " ")
    .replace(/<style\b[^>]*>[\s\S]*?<\/style\s*>/gi, " ")
    .replace(/<(br|hr)\b[^>]*\/?>/gi, "\n")
    .replace(/<\/(p|div|li|h[1-6]|tr|section|article|blockquote|pre|table|ul|ol)\s*>/gi, "\n")
    .replace(/<[^>]+>/g, " ")
    .replace(/&nbsp;|&#160;/gi, " ")
    .replace(/&amp;/gi, "&")
    .replace(/&lt;/gi, "<")
    .replace(/&gt;/gi, ">")
    .replace(/&quot;/gi, '"')
    .replace(/&#39;|&apos;/gi, "'")
    .replace(/&#(\d+);/g, (_, n) => String.fromCodePoint(Number(n)))
    .replace(/[\t\f\v ]+/g, " ")
    .replace(/[ ]*\n[ ]*/g, "\n")
    .replace(/\n{3,}/g, "\n\n")
    .trim();
}

function paginatePage(html, startLine = 1) {
  if (!Number.isInteger(startLine) || startLine < 1) throw new Error("startLine must be a positive 1-based integer");
  return htmlToText(html).split(/\r\n|\n|\r/).slice(startLine - 1).join("\n");
}

function matchingLines(text, pattern, maxMatches, contextLines) {
  if (pattern.length > 256) throw new Error("pattern must be at most 256 characters");
  if (/\([^)]*[+*][^)]*\)[+*{]/.test(pattern)) {
    throw new Error("nested quantifiers are not accepted in search patterns");
  }
  let matcher;
  try {
    matcher = new RegExp(pattern, "i");
  } catch {
    throw new Error("pattern is not a valid regular expression");
  }
  const lines = text.split(/\r\n|\n|\r/);
  const matches = [];
  for (let i = 0; i < lines.length && matches.length < maxMatches; i += 1) {
    if (!matcher.test(lines[i])) continue;
    const from = Math.max(0, i - contextLines);
    const to = Math.min(lines.length, i + contextLines + 1);
    matches.push({ line: i + 1, text: lines[i], context: lines.slice(from, to) });
  }
  return { matches, lines_count: lines.length };
}

async function boundedBody(response, maxBytes) {
  const headerSize = Number(response.headers?.get?.("content-length") || 0);
  if (headerSize > maxBytes) throw new Error("response exceeds the configured size limit");
  const chunks = [];
  let size = 0;
  if (!response.body) return Buffer.alloc(0);
  for await (const chunk of response.body) {
    const data = Buffer.from(chunk);
    size += data.length;
    if (size > maxBytes) {
      response.body.destroy?.();
      throw new Error("response exceeds the configured size limit");
    }
    chunks.push(data);
  }
  return Buffer.concat(chunks, size);
}

async function parseJsonResponse(response, label, maxBytes = MAX_TEXT_BYTES) {
  const bytes = await boundedBody(response, maxBytes);
  if (!response.ok) throw new Error(`${label} returned HTTP ${response.status}`);
  try {
    return JSON.parse(bytes.toString("utf8"));
  } catch {
    throw new Error(`${label} returned an invalid JSON response`);
  }
}

function configuredEndpoint(envName) {
  const raw = process.env[envName]?.trim();
  if (!raw) throw new Error(`${envName} must be configured to use this tool`);
  let url;
  try {
    url = new URL(raw);
  } catch {
    throw new Error(`${envName} must be a valid URL`);
  }
  if (!['https:', 'http:'].includes(url.protocol)) {
    throw new Error(`${envName} must use HTTP or HTTPS`);
  }
  if (url.protocol === "http:" && !["localhost", "127.0.0.1", "::1"].includes(url.hostname)) {
    throw new Error(`${envName} must use HTTPS except for a loopback service`);
  }
  return url;
}

async function requestConfigured(fetchConfigured, envName, payload, tokenEnv, label) {
  const url = configuredEndpoint(envName);
  const headers = { "content-type": "application/json", accept: "application/json" };
  const token = tokenEnv ? process.env[tokenEnv]?.trim() : "";
  if (token) headers.authorization = `Bearer ${token}`;
  const response = await fetchConfigured(url, {
    method: "POST",
    headers,
    body: JSON.stringify(payload),
  });
  return parseJsonResponse(response, label);
}

async function getConfigured(fetchConfigured, envName, tokenEnv, label) {
  const url = configuredEndpoint(envName);
  const headers = { accept: "application/json" };
  const token = tokenEnv ? process.env[tokenEnv]?.trim() : "";
  if (token) headers.authorization = `Bearer ${token}`;
  const response = await fetchConfigured(url, { method: "GET", headers });
  return parseJsonResponse(response, label);
}

async function xApi(fetchPublic, route) {
  const token = process.env.X_BEARER_TOKEN?.trim();
  if (!token) throw new Error("X_BEARER_TOKEN must be configured to use X search tools");
  const base = (process.env.X_API_BASE || "https://api.x.com/2").replace(/\/+$/, "");
  const response = await fetchPublic(`${base}${route}`, {
    headers: { authorization: `Bearer ${token}`, accept: "application/json" },
  });
  return parseJsonResponse(response, "X API");
}

function imageExtension(contentType, fallback = ".png") {
  const type = String(contentType || "").split(";")[0].toLowerCase();
  return ({
    "image/jpeg": ".jpg",
    "image/png": ".png",
    "image/webp": ".webp",
    "image/gif": ".gif",
    "video/mp4": ".mp4",
    "video/webm": ".webm",
  })[type] || fallback;
}

async function saveDownloadedAsset({ url, fetchPublic, resolvePath, prefix, mediaType, maxBytes }) {
  const response = await fetchPublic(url, { headers: { accept: mediaType }, maxBytes });
  if (!response.ok) throw new Error(`asset download returned HTTP ${response.status}`);
  const contentType = response.headers.get("content-type") || "";
  if (!contentType.toLowerCase().startsWith(mediaType.split("/")[0] + "/")) {
    throw new Error(`asset endpoint did not return ${mediaType.split("/")[0]} content`);
  }
  const bytes = await boundedBody(response, maxBytes);
  const extension = imageExtension(contentType, mediaType === "video/*" ? ".mp4" : ".png");
  const relative = path.join("artifacts", prefix, `${randomUUID()}${extension}`);
  const destination = resolvePath(relative);
  await mkdir(path.dirname(destination), { recursive: true });
  await writeFile(destination, bytes, { flag: "wx", mode: 0o600 });
  return { file_path: relative, bytes: bytes.length, content_type: contentType };
}

function extractGeneratedUrl(payload) {
  return payload?.data?.[0]?.url || payload?.image_url || payload?.video_url || payload?.url || null;
}

function extractGeneratedBase64(payload) {
  return payload?.data?.[0]?.b64_json || payload?.image_base64 || payload?.video_base64 || payload?.b64_json || null;
}

async function saveGeneratedBase64({ encoded, resolvePath, prefix, contentType, fallbackExtension, maxBytes }) {
  const bytes = Buffer.from(encoded, "base64");
  if (!bytes.length || bytes.length > maxBytes) throw new Error("generated asset is empty or exceeds the size limit");
  const extension = imageExtension(contentType, fallbackExtension);
  const relative = path.join("artifacts", prefix, `${randomUUID()}${extension}`);
  const destination = resolvePath(relative);
  await mkdir(path.dirname(destination), { recursive: true });
  await writeFile(destination, bytes, { flag: "wx", mode: 0o600 });
  return { file_path: relative, bytes: bytes.length, content_type: contentType || "application/octet-stream" };
}

async function atomicWrite(destination, contents) {
  await mkdir(path.dirname(destination), { recursive: true });
  const temporary = `${destination}.${randomUUID()}.tmp`;
  await writeFile(temporary, contents, { flag: "wx", mode: 0o600 });
  try {
    await rename(temporary, destination);
  } catch (error) {
    const { unlink } = await import("node:fs/promises");
    await unlink(temporary).catch(() => {});
    throw error;
  }
}

export function registerExtendedTools(server, deps) {
  const { z, safeText, fetchPublic, fetchConfigured, resolvePath } = deps;
  const register = (name, description, schema, handler) => server.tool(name, description, schema, handler);
  const maxLimit = (fallback = 10, max = 30) => z.number().int().min(1).max(max).default(fallback);

  register(
    "open_page_with_find",
    "Fetch a public web page and return matching text lines with surrounding context.",
    {
      url: z.string().url(),
      pattern: z.string().min(1).max(256),
      max_matches: maxLimit(50, 100),
      context_lines: z.number().int().min(0).max(20).default(3),
    },
    async ({ url, pattern, max_matches, context_lines }) => {
      const response = await fetchPublic(url, { headers: { accept: "text/html,text/plain;q=0.9" } });
      if (!response.ok) throw new Error(`page fetch returned HTTP ${response.status}`);
      const body = await boundedBody(response, MAX_TEXT_BYTES);
      const text = htmlToText(body.toString("utf8"));
      const { matches, lines_count } = matchingLines(text, pattern, max_matches, context_lines);
      return textResult({ success: true, url, pattern, matches, match_count: matches.length, lines_count }, safeText);
    },
  );

  register(
    "view_image",
    "Describe an image using OpenAI's vision-capable Chat Completions API.",
    { image_url: z.string().url(), prompt: z.string().max(1000).default("Describe the image accurately.") },
    async ({ image_url, prompt }) => {
      const key = process.env.OPENAI_API_KEY;
      if (!key) throw new Error("Set OPENAI_API_KEY to use OpenAI image analysis");
      const imageResponse = await fetchPublic(image_url, { headers: { accept: "image/*" }, maxBytes: MAX_IMAGE_BYTES });
      if (!imageResponse.ok) throw new Error(`image fetch returned HTTP ${imageResponse.status}`);
      const contentType = (imageResponse.headers.get("content-type") || "").split(";")[0];
      if (!contentType.startsWith("image/")) throw new Error("image_url did not return an image");
      const bytes = await boundedBody(imageResponse, MAX_IMAGE_BYTES);
      const response = await fetchConfigured("https://api.openai.com/v1/chat/completions", {
        method: "POST",
        headers: { authorization: `Bearer ${key}`, "content-type": "application/json", accept: "application/json" },
        body: JSON.stringify({
          model: "gpt-4o-mini",
          messages: [{ role: "user", content: [
            { type: "text", text: prompt },
            { type: "image_url", image_url: { url: `data:${contentType};base64,${bytes.toString("base64")}` } },
          ] }],
          max_tokens: 1024,
        }),
      });
      const data = await parseJsonResponse(response, "OpenAI vision API");
      const description = data?.choices?.[0]?.message?.content;
      if (typeof description !== "string" || !description.trim()) throw new Error("OpenAI vision API returned no description");
      return textResult({ success: true, image_url, model: data?.model || "gpt-4o-mini", description }, safeText);
    },
  );

  register(
    "x_keyword_search",
    "Search recent X posts using the configured X API bearer token.",
    {
      query: z.string().min(1).max(512),
      limit: maxLimit(3, 100),
      mode: z.enum(["Top", "Latest"]).default("Top"),
    },
    async ({ query, limit, mode }) => {
      const params = new URLSearchParams({
        query,
        max_results: String(Math.max(10, limit)),
        "tweet.fields": "created_at,public_metrics,conversation_id,lang",
        expansions: "author_id",
        "user.fields": "name,username,verified",
        sort_order: mode === "Latest" ? "recency" : "relevancy",
      });
      const data = await xApi(fetchPublic, `/tweets/search/recent?${params}`);
      const posts = (data.data || []).slice(0, limit);
      return textResult({ success: true, query, mode, posts, count: posts.length, errors: data.errors || [] }, safeText);
    },
  );

  register(
    "x_semantic_search",
    "Run neural search over X posts through Exa; matches are retrieved from x.com and twitter.com domains.",
    { query: z.string().min(1).max(1000), limit: maxLimit(10, 100), since: z.string().optional() },
    async ({ query, limit, since }) => {
      const key = process.env.EXA_API_KEY;
      if (!key) throw new Error("Set EXA_API_KEY to use Exa neural search");
      const searchQuery = since ? `${query} after:${since}` : query;
      const response = await fetchConfigured("https://api.exa.ai/search", {
        method: "POST",
        headers: { "x-api-key": key, "content-type": "application/json", accept: "application/json" },
        body: JSON.stringify({
          query: searchQuery,
          type: "neural",
          useAutoprompt: true,
          numResults: limit,
          includeDomains: ["x.com", "twitter.com"],
          contents: { text: { maxCharacters: 1200 } },
        }),
      });
      const data = await parseJsonResponse(response, "Exa search API");
      return textResult({ success: true, query, results: data.results || [], count: data.results?.length || 0 }, safeText);
    },
  );

  register(
    "x_user_search",
    "Search X users through the configured X API.",
    { query: z.string().min(1).max(256), limit: maxLimit(10, 100) },
    async ({ query, limit }) => {
      const params = new URLSearchParams({ query, max_results: String(Math.max(10, limit)), "user.fields": "created_at,description,public_metrics,verified" });
      const data = await xApi(fetchPublic, `/users/search?${params}`);
      const users = (data.data || []).slice(0, limit);
      return textResult({ success: true, query, users, count: users.length, errors: data.errors || [] }, safeText);
    },
  );

  register(
    "x_thread_fetch",
    "Fetch an X post and recent replies in its conversation.",
    { post_id: z.string().regex(/^\d{5,30}$/), limit: maxLimit(20, 100) },
    async ({ post_id, limit }) => {
      const params = new URLSearchParams({
        query: `conversation_id:${post_id}`,
        max_results: String(Math.max(10, limit)),
        "tweet.fields": "created_at,public_metrics,conversation_id,in_reply_to_user_id",
      });
      const data = await xApi(fetchPublic, `/tweets/search/recent?${params}`);
      return textResult({ success: true, post_id, posts: (data.data || []).slice(0, limit), count: Math.min(limit, data.data?.length || 0), errors: data.errors || [] }, safeText);
    },
  );

  register(
    "view_x_video",
    "Return metadata and playable variants attached to an X post, if available.",
    { post_id: z.string().regex(/^\d{5,30}$/) },
    async ({ post_id }) => {
      const params = new URLSearchParams({
        ids: post_id,
        expansions: "attachments.media_keys",
        "media.fields": "duration_ms,media_key,preview_image_url,public_metrics,type,variants,width,height",
        "tweet.fields": "created_at,text,attachments",
      });
      const data = await xApi(fetchPublic, `/tweets?${params}`);
      const media = data.includes?.media || [];
      return textResult({ success: true, post_id, posts: data.data || [], media, errors: data.errors || [] }, safeText);
    },
  );

  register(
    "generate_image",
    "Generate an image through OpenAI's Images API and save the returned image in the sandbox.",
    { prompt: z.string().min(1).max(4000), orientation: z.enum(["portrait", "landscape", "square"]).default("portrait") },
    async ({ prompt, orientation }) => {
      const key = process.env.OPENAI_API_KEY;
      if (!key) throw new Error("Set OPENAI_API_KEY to use OpenAI image generation");
      const size = { portrait: "1024x1536", landscape: "1536x1024", square: "1024x1024" }[orientation];
      const response = await fetchConfigured("https://api.openai.com/v1/images/generations", {
        method: "POST",
        headers: { authorization: `Bearer ${key}`, "content-type": "application/json", accept: "application/json" },
        body: JSON.stringify({ model: "gpt-image-1", prompt, size, n: 1, output_format: "png" }),
        maxBytes: MAX_IMAGE_BYTES * 2,
      });
      const payload = await parseJsonResponse(response, "OpenAI Images API", MAX_IMAGE_BYTES * 2);
      const encoded = extractGeneratedBase64(payload);
      if (!encoded) throw new Error("OpenAI Images API returned no image data");
      const asset = await saveGeneratedBase64({ encoded, resolvePath, prefix: "imagine_images", contentType: "image/png", fallbackExtension: ".png", maxBytes: MAX_IMAGE_BYTES });
      return textResult({ success: true, prompt, orientation, ...asset }, safeText);
    },
  );

  register(
    "generate_video",
    "Submit a text-to-video or image-to-video prediction to a Replicate model; save completed MP4/WebM output in the sandbox.",
    { prompt: z.string().min(1).max(4000), duration: z.number().min(2).max(12).default(6), image_path: z.string().optional() },
    async ({ prompt, duration, image_path }) => {
      const token = process.env.REPLICATE_API_TOKEN;
      const model = process.env.REPLICATE_VIDEO_MODEL;
      if (!token || !model) throw new Error("Set REPLICATE_API_TOKEN and REPLICATE_VIDEO_MODEL (owner/model) to use Replicate video generation");
      if (!/^[A-Za-z0-9_.-]+\/[A-Za-z0-9_.-]+$/.test(model)) throw new Error("REPLICATE_VIDEO_MODEL must use owner/model format");
      const input = { prompt, duration };
      if (image_path) {
        const image = await readFile(resolvePath(image_path));
        if (image.length > MAX_IMAGE_BYTES) throw new Error("source image exceeds the size limit");
        const extension = path.extname(image_path).toLowerCase();
        const contentType = ({ ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png", ".webp": "image/webp" })[extension];
        if (!contentType) throw new Error("source image must be JPG, PNG, or WebP");
        input.image = `data:${contentType};base64,${image.toString("base64")}`;
      }
      const version = process.env.REPLICATE_VIDEO_VERSION?.trim();
      const endpoint = version ? "https://api.replicate.com/v1/predictions" : `https://api.replicate.com/v1/models/${model.split("/").map(encodeURIComponent).join("/")}/predictions`;
      const body = version ? { version, input } : { input };
      const response = await fetchConfigured(endpoint, {
        method: "POST",
        headers: { authorization: `Bearer ${token}`, "content-type": "application/json", accept: "application/json", prefer: "wait=20" },
        body: JSON.stringify(body),
        timeout: 60_000,
      });
      const payload = await parseJsonResponse(response, "Replicate predictions API");
      if (["failed", "canceled"].includes(payload.status)) throw new Error(`Replicate video prediction ${payload.status}: ${payload.error || "provider returned no details"}`);
      let output = payload.output;
      if (Array.isArray(output)) output = output.find((item) => typeof item === "string");
      if (typeof output === "string" && payload.status === "succeeded") {
        const asset = await saveDownloadedAsset({ url: output, fetchPublic, resolvePath, prefix: "imagine_videos", mediaType: "video/*", maxBytes: MAX_VIDEO_BYTES });
        return textResult({ success: true, status: payload.status, job_id: payload.id, mode: image_path ? "I2V" : "T2V", ...asset }, safeText);
      }
      if (payload.id) return textResult({ success: true, status: payload.status || "starting", job_id: payload.id, poll_url: payload.urls?.get || null, mode: image_path ? "I2V" : "T2V" }, safeText);
      throw new Error("Replicate returned neither a prediction ID nor a video");
    },
  );

  register(
    "edit_memory",
    "Append, replace, or delete an exact string in a sandboxed persistent memory file.",
    { old_str: z.string().max(100000).default(""), new_str: z.string().max(100000).default(""), memory_path: z.string().optional() },
    async ({ old_str, new_str, memory_path }) => {
      const relativePath = memory_path || process.env.MCP_MEMORY_PATH || ".memory/memory.md";
      const destination = resolvePath(relativePath);
      let current = "";
      try { current = await readFile(destination, "utf8"); } catch (error) { if (error.code !== "ENOENT") throw error; }
      let updated;
      let action;
      if (!old_str) {
        updated = current + (current && !current.endsWith("\n") ? "\n" : "") + new_str;
        action = "append";
      } else {
        const first = current.indexOf(old_str);
        if (first < 0) throw new Error("old_str was not found in the memory file");
        if (current.indexOf(old_str, first + old_str.length) >= 0) throw new Error("old_str matches more than once; use a unique snippet");
        updated = current.slice(0, first) + new_str + current.slice(first + old_str.length);
        action = new_str ? "replace" : "delete";
      }
      await atomicWrite(destination, updated);
      return textResult({ success: true, action, memory_path: relativePath, bytes: Buffer.byteLength(updated) }, safeText);
    },
  );

  register(
    "search_connected_tools",
    "Search tools exposed by a configured connector proxy.",
    { query: z.string().min(1).max(500), limit: maxLimit(10, 50) },
    async (args) => textResult(await requestConfigured(fetchConfigured, "CONNECTOR_SEARCH_URL", args, "CONNECTOR_PROXY_TOKEN", "connector search proxy"), safeText),
  );

  register(
    "call_connected_tool",
    "Call a tool on a configured connector proxy; connector IDs and tool names must come from its listing.",
    { connector: z.string().min(1).max(128), tool: z.string().min(1).max(128), arguments: z.record(z.unknown()).default({}) },
    async (args) => textResult(await requestConfigured(fetchConfigured, "CONNECTOR_CALL_URL", args, "CONNECTOR_PROXY_TOKEN", "connector call proxy"), safeText),
  );

  register(
    "list_available_connectors",
    "List connectors exposed by a configured connector proxy.",
    {},
    async () => textResult(await getConfigured(fetchConfigured, "CONNECTOR_LIST_URL", "CONNECTOR_PROXY_TOKEN", "connector list proxy"), safeText),
  );

  register(
    "weather_forecast",
    "Get current conditions and up to ten days of forecast from Open-Meteo.",
    {
      location: z.string().max(200).optional().default(""),
      latitude: z.number().min(-90).max(90).optional(),
      longitude: z.number().min(-180).max(180).optional(),
      focus: z.enum(["none", "precipitation", "snowfall"]).default("none"),
      specific_date: z.string().regex(/^\d{4}-\d{2}-\d{2}$/).optional(),
      scale: z.enum(["auto", "celsius", "fahrenheit"]).default("auto"),
    },
    async ({ location, latitude, longitude, focus, specific_date, scale }) => {
      if ((latitude == null) !== (longitude == null)) throw new Error("latitude and longitude must be supplied together");
      let lat = latitude;
      let lon = longitude;
      let place = location;
      if (lat == null) {
        if (!location.trim()) throw new Error("provide a location or a latitude/longitude pair");
        const geo = new URL("https://geocoding-api.open-meteo.com/v1/search");
        geo.search = new URLSearchParams({ name: location, count: "1", language: "en", format: "json" }).toString();
        const result = await parseJsonResponse(await fetchPublic(geo), "weather geocoder");
        const found = result.results?.[0];
        if (!found) throw new Error(`no location matched ${location}`);
        lat = found.latitude; lon = found.longitude; place = [found.name, found.admin1, found.country].filter(Boolean).join(", ");
      }
      const unit = scale === "fahrenheit" ? "fahrenheit" : "celsius";
      const forecast = new URL("https://api.open-meteo.com/v1/forecast");
      const params = {
        latitude: String(lat), longitude: String(lon), timezone: "auto", forecast_days: "10",
        temperature_unit: unit, current: "temperature_2m,relative_humidity_2m,apparent_temperature,is_day,precipitation,weather_code,wind_speed_10m",
        daily: "weather_code,temperature_2m_max,temperature_2m_min,precipitation_probability_max,snowfall_sum,sunrise,sunset",
        hourly: "temperature_2m,precipitation_probability,precipitation,snowfall,weather_code,wind_speed_10m",
      };
      forecast.search = new URLSearchParams(params).toString();
      const data = await parseJsonResponse(await fetchPublic(forecast), "weather forecast");
      const daily = data.daily?.time?.map((date, i) => ({
        date,
        weather_code: data.daily.weather_code?.[i],
        temperature_max: data.daily.temperature_2m_max?.[i],
        temperature_min: data.daily.temperature_2m_min?.[i],
        precipitation_probability_max: data.daily.precipitation_probability_max?.[i],
        snowfall_sum: data.daily.snowfall_sum?.[i],
        sunrise: data.daily.sunrise?.[i],
        sunset: data.daily.sunset?.[i],
      })) || [];
      const hourly = data.hourly?.time?.map((time, i) => ({
        time,
        temperature: data.hourly.temperature_2m?.[i],
        precipitation_probability: data.hourly.precipitation_probability?.[i],
        precipitation: data.hourly.precipitation?.[i],
        snowfall: data.hourly.snowfall?.[i],
        weather_code: data.hourly.weather_code?.[i],
        wind_speed: data.hourly.wind_speed_10m?.[i],
      })) || [];
      const selectedDaily = specific_date ? daily.filter((row) => row.date === specific_date) : daily;
      const selectedHourly = specific_date ? hourly.filter((row) => row.time.startsWith(specific_date)) : hourly;
      if (specific_date && !selectedDaily.length) throw new Error("specific_date is outside the available forecast range");
      const filtered = focus === "precipitation" ? selectedDaily.filter((row) => Number(row.precipitation_probability_max || 0) > 0) : focus === "snowfall" ? selectedDaily.filter((row) => Number(row.snowfall_sum || 0) > 0) : selectedDaily;
      return textResult({ success: true, location: place || "coordinates", latitude: lat, longitude: lon, scale: unit, current: data.current || {}, daily: filtered, hourly: selectedHourly, timezone: data.timezone }, safeText);
    },
  );

  register(
    "sports_search",
    "Search real team, player roster, event, schedule, standings, and leader data from ESPN's public sports API.",
    {
      league: z.enum(["nfl", "nba", "mlb", "nhl", "epl", "laliga", "seriea", "bundesliga", "ligue1"]),
      request: z.enum(["team", "player", "event", "schedule", "standings", "leaders"]),
      team: z.string().max(100).optional(), opponent: z.string().max(100).optional(),
      player: z.string().max(100).optional(), event: z.enum(["last", "next", "live"]).optional(),
      date: z.string().regex(/^\d{4}-\d{2}-\d{2}$/).optional(), round: z.number().int().min(0).max(100).optional(),
    },
    async ({ league, request, team, opponent, player, event, date, round }) => {
      const leagueMap = {
        nfl: ["football", "nfl"], nba: ["basketball", "nba"], mlb: ["baseball", "mlb"], nhl: ["hockey", "nhl"],
        epl: ["soccer", "eng.1"], laliga: ["soccer", "esp.1"], seriea: ["soccer", "ita.1"],
        bundesliga: ["soccer", "ger.1"], ligue1: ["soccer", "fra.1"],
      };
      const [sport, espnLeague] = leagueMap[league];
      const base = `https://site.api.espn.com/apis/site/v2/sports/${sport}/${espnLeague}`;
      const fetchJson = async (url) => parseJsonResponse(await fetchPublic(url), "ESPN sports API");
      let data;
      if (request === "team") {
        data = await fetchJson(`${base}/teams?limit=1000`);
        const teams = data.sports?.[0]?.leagues?.[0]?.teams?.map((entry) => entry.team).filter(Boolean) || [];
        const term = (team || "").toLowerCase();
        const matches = term ? teams.filter((item) => [item.displayName, item.name, item.location, item.abbreviation, item.shortDisplayName].some((value) => String(value || "").toLowerCase().includes(term))) : teams;
        return textResult({ success: true, league, teams: matches, count: matches.length }, safeText);
      }
      if (request === "player") {
        if (!team || !player) throw new Error("player lookup requires both player and team so results come from the correct roster");
        const teamsData = await fetchJson(`${base}/teams?limit=1000`);
        const teams = teamsData.sports?.[0]?.leagues?.[0]?.teams?.map((entry) => entry.team).filter(Boolean) || [];
        const term = team.toLowerCase();
        const matches = teams.filter((item) => [item.displayName, item.name, item.location, item.abbreviation, item.shortDisplayName].some((value) => String(value || "").toLowerCase().includes(term)));
        const selected = matches[0];
        if (!selected) throw new Error(`ESPN did not find a team matching ${team}`);
        const roster = await fetchJson(`${base}/teams/${encodeURIComponent(selected.id)}/roster`);
        const athletes = roster.athletes?.flatMap((group) => group.items || []) || roster.items || [];
        const playerTerm = player.toLowerCase();
        const found = athletes.filter((athlete) => [athlete.fullName, athlete.displayName, athlete.firstName, athlete.lastName].some((value) => String(value || "").toLowerCase().includes(playerTerm)));
        return textResult({ success: true, league, team: selected.displayName, players: found, count: found.length }, safeText);
      }
      if (request === "standings" || request === "leaders") {
        const params = new URLSearchParams({ region: "us", lang: "en", contentorigin: "espn" });
        if (round != null) params.set("season", String(round));
        const endpoint = request === "standings" ? "standings" : "leaders";
        data = await fetchJson(`${base}/${endpoint}?${params}`);
        return textResult({ success: true, league, request, data }, safeText);
      }
      const params = new URLSearchParams({ limit: "100" });
      if (date) params.set("dates", date.replaceAll("-", ""));
      else if (event === "last") params.set("dates", new Date(Date.now() - 7 * 86400000).toISOString().slice(0, 10).replaceAll("-", "") + "-" + new Date().toISOString().slice(0, 10).replaceAll("-", ""));
      else if (event === "next") params.set("dates", new Date().toISOString().slice(0, 10).replaceAll("-", "") + "-" + new Date(Date.now() + 7 * 86400000).toISOString().slice(0, 10).replaceAll("-", ""));
      data = await fetchJson(`${base}/scoreboard?${params}`);
      let events = data.events || [];
      const teamTerm = (team || "").toLowerCase();
      const opponentTerm = (opponent || "").toLowerCase();
      if (teamTerm || opponentTerm) {
        events = events.filter((item) => {
          const competitors = item.competitions?.[0]?.competitors || [];
          const names = competitors.flatMap((entry) => [entry.team?.displayName, entry.team?.name, entry.team?.abbreviation]).filter(Boolean).map((value) => value.toLowerCase());
          return (!teamTerm || names.some((name) => name.includes(teamTerm))) && (!opponentTerm || names.some((name) => name.includes(opponentTerm)));
        });
      }
      if (event === "live") events = events.filter((item) => item.status?.type?.state === "in");
      if (event === "last") events = events.filter((item) => item.status?.type?.completed).sort((a, b) => String(b.date).localeCompare(String(a.date))).slice(0, 1);
      if (event === "next") events = events.filter((item) => !item.status?.type?.completed).sort((a, b) => String(a.date).localeCompare(String(b.date))).slice(0, 1);
      return textResult({ success: true, league, request, events, count: events.length, source: "ESPN" }, safeText);
    },
  );

  register(
    "edit_file",
    "Replace one exact snippet in a sandboxed UTF-8 file; refuses ambiguous or stale matches.",
    { file_path: z.string().min(1), old_str: z.string().min(1).max(100000), new_str: z.string().max(100000) },
    async ({ file_path: relativePath, old_str, new_str }) => {
      const destination = resolvePath(relativePath);
      const current = await readFile(destination, "utf8");
      const first = current.indexOf(old_str);
      if (first < 0) throw new Error("old_str was not found");
      if (current.indexOf(old_str, first + old_str.length) >= 0) throw new Error("old_str matches more than once; provide a unique snippet");
      const updated = current.slice(0, first) + new_str + current.slice(first + old_str.length);
      await atomicWrite(destination, updated);
      return textResult({ success: true, file_path: relativePath, bytes: Buffer.byteLength(updated) }, safeText);
    },
  );

  register(
    "browser_tab",
    "Control a configured browser automation proxy. Configure BROWSER_TAB_URL and BROWSER_PROXY_TOKEN.",
    { action: z.enum(["open", "navigate", "click", "type", "snapshot", "close"]), url: z.string().url().optional(), selector: z.string().max(1000).optional(), text: z.string().max(10000).optional(), tab_id: z.string().max(256).optional() },
    async (args) => textResult(await requestConfigured(fetchConfigured, "BROWSER_TAB_URL", args, "BROWSER_PROXY_TOKEN", "browser proxy"), safeText),
  );

  register(
    "browser_network_details",
    "Retrieve network request details from a configured browser automation proxy.",
    { tab_id: z.string().max(256).optional(), limit: maxLimit(100, 1000) },
    async (args) => textResult(await requestConfigured(fetchConfigured, "BROWSER_NETWORK_URL", args, "BROWSER_PROXY_TOKEN", "browser network proxy"), safeText),
  );

  register(
    "request_connector_auth",
    "Request authorization through a configured connector control plane; never collect credentials in this tool.",
    { connector: z.string().min(1).max(128), scopes: z.array(z.string().max(128)).max(50).default([]), return_url: z.string().url().optional() },
    async (args) => textResult(await requestConfigured(fetchConfigured, "CONNECTOR_AUTH_URL", args, "CONNECTOR_PROXY_TOKEN", "connector auth proxy"), safeText),
  );

  register(
    "get_device_location",
    "Read the device location using Termux:API; this is unavailable on hosts without termux-location.",
    { provider: z.enum(["gps", "network", "passive"]).default("gps"), timeout: z.number().int().min(1).max(30).default(15) },
    async ({ provider, timeout }) => {
      if (!process.env.PREFIX?.includes("com.termux")) throw new Error("device location is only available in Termux; no location data was fabricated");
      const { stdout } = await execFileAsync("termux-location", ["-p", provider, "-r", "once"], { timeout: timeout * 1000, maxBuffer: 64 * 1024 });
      let location;
      try { location = JSON.parse(stdout); } catch { throw new Error("termux-location returned invalid JSON"); }
      return textResult({ success: true, location }, safeText);
    },
  );

  register(
    "ask_user_question",
    "Forward a question to the configured host UI; fails clearly when no interactive UI proxy is connected.",
    { question: z.string().min(1).max(2000), options: z.array(z.object({ id: z.string().min(1).max(128), label: z.string().min(1).max(200), description: z.string().max(1000).optional() })).min(2).max(6), allow_custom_response: z.boolean().default(true) },
    async (args) => textResult(await requestConfigured(fetchConfigured, "USER_INTERACTION_URL", args, "USER_INTERACTION_TOKEN", "user interaction proxy"), safeText),
  );

  register(
    "search_wikipedia",
    "Search Wikipedia's official MediaWiki API for article summaries and links.",
    { query: z.string().min(1).max(500), limit: maxLimit(5, 20), language: z.string().regex(/^[a-z]{2,12}$/).default("en") },
    async ({ query, limit, language }) => {
      const url = new URL(`https://${language}.wikipedia.org/w/api.php`);
      url.search = new URLSearchParams({ action: "query", list: "search", srsearch: query, srlimit: String(limit), format: "json", origin: "*" }).toString();
      const response = await fetchPublic(url, { headers: { accept: "application/json", "user-agent": "llm-functions-mcp/1.0 (Wikipedia search tool)" } });
      const data = await parseJsonResponse(response, "Wikipedia API");
      const results = (data.query?.search || []).map((item) => ({
        title: item.title,
        page_id: item.pageid,
        url: `https://${language}.wikipedia.org/?curid=${item.pageid}`,
        snippet: htmlToText(item.snippet || ""),
        timestamp: item.timestamp,
      }));
      return textResult({ success: true, query, language, results, count: results.length }, safeText);
    },
  );

  register(
    "search_arxiv",
    "Search arXiv's Atom API for scholarly preprints and return titles, authors, abstracts, and links.",
    { query: z.string().min(1).max(500), limit: maxLimit(5, 25) },
    async ({ query, limit }) => {
      const url = new URL("https://export.arxiv.org/api/query");
      url.search = new URLSearchParams({ search_query: `all:${query}`, start: "0", max_results: String(limit), sortBy: "relevance", sortOrder: "descending" }).toString();
      const response = await fetchPublic(url, { headers: { accept: "application/atom+xml,application/xml,text/xml" } });
      if (!response.ok) throw new Error(`arXiv API returned HTTP ${response.status}`);
      const xml = (await boundedBody(response, MAX_TEXT_BYTES)).toString("utf8");
      const decodeXml = (value) => value.replace(/<!\[CDATA\[([\s\S]*?)\]\]>/g, "$1").replace(/&amp;/g, "&").replace(/&lt;/g, "<").replace(/&gt;/g, ">").replace(/&quot;/g, '"').replace(/&apos;|&#39;/g, "'").replace(/&#(\d+);/g, (_, n) => String.fromCodePoint(Number(n))).trim();
      const tag = (block, name) => decodeXml(block.match(new RegExp(`<${name}(?:\\s[^>]*)?>([\\s\\S]*?)<\\/${name}>`, "i"))?.[1] || "").replace(/\s+/g, " ");
      const results = [...xml.matchAll(/<entry(?:\s[^>]*)?>([\s\S]*?)<\/entry>/gi)].map(([, block]) => ({
        id: tag(block, "id"),
        title: tag(block, "title"),
        summary: tag(block, "summary"),
        published: tag(block, "published"),
        authors: [...block.matchAll(/<author(?:\s[^>]*)?>[\s\S]*?<name(?:\s[^>]*)?>([\s\S]*?)<\/name>[\s\S]*?<\/author>/gi)].map(([, name]) => decodeXml(name)),
      }));
      return textResult({ success: true, query, results, count: results.length }, safeText);
    },
  );

  register(
    "search_wolframalpha",
    "Evaluate a factual or mathematical query using Wolfram|Alpha's Simple API.",
    { query: z.string().min(1).max(1000), units: z.enum(["metric", "nonMetric"]).default("metric") },
    async ({ query, units }) => {
      const appId = process.env.WOLFRAM_ALPHA_APPID;
      if (!appId) throw new Error("Set WOLFRAM_ALPHA_APPID to use the Wolfram|Alpha Simple API");
      const url = new URL("https://api.wolframalpha.com/v1/result");
      url.search = new URLSearchParams({ appid: appId, i: query, units }).toString();
      const response = await fetchPublic(url, { headers: { accept: "text/plain" }, maxBytes: 64 * 1024 });
      const answer = (await boundedBody(response, 64 * 1024)).toString("utf8").trim();
      if (!response.ok) throw new Error(`Wolfram|Alpha API returned HTTP ${response.status}: ${answer.slice(0, 300)}`);
      if (!answer) throw new Error("Wolfram|Alpha returned an empty result");
      return textResult({ success: true, query, answer }, safeText);
    },
  );

  register(
    "get_crypto_price",
    "Get current cryptocurrency spot prices from CoinGecko's public simple-price API.",
    { ids: z.array(z.string().regex(/^[a-z0-9-]{1,64}$/)).min(1).max(20), currencies: z.array(z.string().regex(/^[a-z]{2,12}$/i)).min(1).max(20).default(["usd"]) },
    async ({ ids, currencies }) => {
      const url = new URL("https://api.coingecko.com/api/v3/simple/price");
      url.search = new URLSearchParams({ ids: [...new Set(ids)].join(","), vs_currencies: [...new Set(currencies.map((value) => value.toLowerCase()))].join(","), include_24hr_change: "true", include_last_updated_at: "true" }).toString();
      const data = await parseJsonResponse(await fetchPublic(url, { headers: { accept: "application/json", "user-agent": "llm-functions-mcp/1.0" } }), "CoinGecko API");
      const missing = [...new Set(ids)].filter((id) => !Object.hasOwn(data, id));
      return textResult({ success: true, prices: data, missing_ids: missing }, safeText);
    },
  );

  register(
    "convert_currency",
    "Convert between currencies using Frankfurter's reference exchange-rate API.",
    { amount: z.number().finite().positive().max(1_000_000_000_000), from: z.string().regex(/^[a-z]{3}$/i), to: z.string().regex(/^[a-z]{3}$/i), date: z.string().regex(/^\d{4}-\d{2}-\d{2}$/).optional() },
    async ({ amount, from, to, date }) => {
      const endpoint = date ? `https://api.frankfurter.app/${date}` : "https://api.frankfurter.app/latest";
      const url = new URL(endpoint);
      url.search = new URLSearchParams({ amount: String(amount), from: from.toUpperCase(), to: to.toUpperCase() }).toString();
      const data = await parseJsonResponse(await fetchPublic(url), "Frankfurter exchange-rate API");
      const converted = data.rates?.[to.toUpperCase()];
      if (typeof converted !== "number" || !Number.isFinite(converted)) throw new Error("Frankfurter returned no rate for the requested currency pair");
      return textResult({ success: true, amount, from: data.base, to: to.toUpperCase(), converted, date: data.date, source: "Frankfurter" }, safeText);
    },
  );
}

export { htmlToText, matchingLines, paginatePage, parseJsonResponse };
