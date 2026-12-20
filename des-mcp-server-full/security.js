import path from "node:path";
import { lstatSync, realpathSync } from "node:fs";
import { lookup as dnsLookup } from "node:dns/promises";
import { Agent as HttpAgent } from "node:http";
import { Agent as HttpsAgent } from "node:https";
import { isIP } from "node:net";

function ipv4ToInt(address) {
  return address.split(".").reduce((value, part) => ((value << 8) | Number(part)) >>> 0, 0);
}

function isIPv4InSubnet(address, network, prefix) {
  const mask = prefix === 0 ? 0 : (0xffffffff << (32 - prefix)) >>> 0;
  return (ipv4ToInt(address) & mask) === (ipv4ToInt(network) & mask);
}

export function isBlockedAddress(address) {
  const family = isIP(address);
  if (family === 4) {
    return [
      ["0.0.0.0", 8], ["10.0.0.0", 8], ["100.64.0.0", 10], ["127.0.0.0", 8],
      ["169.254.0.0", 16], ["172.16.0.0", 12], ["192.0.0.0", 24], ["192.0.2.0", 24],
      ["192.88.99.0", 24], ["192.168.0.0", 16], ["198.18.0.0", 15], ["198.51.100.0", 24],
      ["203.0.113.0", 24], ["224.0.0.0", 4], ["240.0.0.0", 4],
    ].some(([network, prefix]) => isIPv4InSubnet(address, network, prefix));
  }
  if (family === 6) {
    const normalized = address.toLowerCase().split("%", 1)[0];
    if (normalized.startsWith("::ffff:")) {
      const mapped = normalized.slice(7);
      if (isIP(mapped) === 4) return isBlockedAddress(mapped);
    }
    return normalized === "::" || normalized === "::1" || normalized.startsWith("fc") ||
      normalized.startsWith("fd") || /^fe[89ab]/.test(normalized) || normalized.startsWith("ff");
  }
  return true;
}

function isWithin(root, candidate) {
  const relative = path.relative(root, candidate);
  return relative === "" || (!relative.startsWith(`..${path.sep}`) && relative !== ".." && !path.isAbsolute(relative));
}

export function createSandboxResolver(rootDirectory) {
  const root = realpathSync(path.resolve(rootDirectory));
  return function resolveSandboxPath(input) {
    if (typeof input !== "string" || !input || input.includes("\0")) {
      throw new Error("file path must be a non-empty string without NUL bytes");
    }
    const candidate = path.resolve(root, input);
    if (!isWithin(root, candidate)) throw new Error("file path is outside the configured sandbox");

    let existing = candidate;
    const missing = [];
    while (true) {
      try {
        lstatSync(existing);
        break;
      } catch (error) {
        if (error.code !== "ENOENT") throw error;
        const parent = path.dirname(existing);
        if (parent === existing) throw new Error("cannot resolve the requested file path");
        missing.unshift(path.basename(existing));
        existing = parent;
      }
    }
    const realExisting = realpathSync(existing);
    if (!isWithin(root, realExisting)) throw new Error("file path resolves outside the configured sandbox");
    const resolved = path.resolve(realExisting, ...missing);
    if (!isWithin(root, resolved)) throw new Error("file path is outside the configured sandbox");
    return resolved;
  };
}

function normalizedHeader(headers, name) {
  if (headers instanceof Headers) return headers.get(name) || "";
  if (Array.isArray(headers)) return headers.find(([key]) => String(key).toLowerCase() === name)?.[1] || "";
  const key = Object.keys(headers || {}).find((candidate) => candidate.toLowerCase() === name);
  return key ? String(headers[key]) : "";
}

export function createSafeFetch({
  fetchImpl,
  maxRedirects = 3,
  defaultMaxBytes = 4 * 1024 * 1024,
  timeoutMs = 25_000,
  lookup = dnsLookup,
} = {}) {
  if (typeof fetchImpl !== "function") throw new TypeError("fetchImpl is required");
  return async function safeFetch(input, init = {}) {
    const { allowPrivate = false, maxBytes = defaultMaxBytes, timeout = timeoutMs, ...requestInit } = init;
    let url;
    try { url = new URL(input); } catch { throw new Error("URL must be absolute"); }
    if (!["http:", "https:"].includes(url.protocol)) throw new Error("only HTTP and HTTPS URLs are supported");
    if (url.username || url.password) throw new Error("credentials in URLs are not allowed");
    const originalAuthorization = normalizedHeader(requestInit.headers, "authorization");

    for (let redirects = 0; ; redirects += 1) {
      if (!["http:", "https:"].includes(url.protocol)) throw new Error("redirect used an unsupported protocol");
      if (url.username || url.password) throw new Error("redirects with URL credentials are not allowed");
      let addresses;
      const normalizedHostname = url.hostname.replace(/^\[|\]$/g, "");
      if (isIP(normalizedHostname)) {
        addresses = [{ address: normalizedHostname, family: isIP(normalizedHostname) }];
      } else {
        const hostname = normalizedHostname.replace(/\.$/, "");
        if (!hostname || (!allowPrivate && (hostname === "localhost" || hostname.endsWith(".localhost") || hostname.endsWith(".local")))) {
          throw new Error("local network destinations are not allowed");
        }
        try {
          addresses = await lookup(hostname, { all: true, verbatim: true });
        } catch {
          throw new Error("could not resolve the requested host");
        }
      }
      if (!addresses.length || (!allowPrivate && addresses.some(({ address }) => isBlockedAddress(address)))) {
        throw new Error("local, private, or reserved network destinations are not allowed");
      }
      const selected = addresses[0];
      const pinnedLookup = (_hostname, options, callback) => {
        if (options?.all) callback(null, [selected]);
        else callback(null, selected.address, selected.family);
      };
      const agent = url.protocol === "https:"
        ? new HttpsAgent({ keepAlive: false, lookup: pinnedLookup })
        : new HttpAgent({ keepAlive: false, lookup: pinnedLookup });
      let response;
      try {
        response = await fetchImpl(url, {
          ...requestInit,
          agent,
          size: maxBytes,
          redirect: "manual",
          signal: requestInit.signal || AbortSignal.timeout(timeout),
        });
      } catch (error) {
        agent.destroy();
        throw error;
      }
      if (response.body) {
        let cleanupTimer;
        const cleanup = () => { clearTimeout(cleanupTimer); agent.destroy(); };
        response.body.once?.("end", cleanup);
        response.body.once?.("close", cleanup);
        cleanupTimer = setTimeout(cleanup, timeout + 1000);
        cleanupTimer.unref?.();
      } else {
        agent.destroy();
      }
      if (![301, 302, 303, 307, 308].includes(response.status)) return response;
      const location = response.headers?.get?.("location");
      response.body?.destroy?.();
      agent.destroy();
      if (!location) return response;
      if (redirects >= maxRedirects) throw new Error("too many redirects");
      const nextUrl = new URL(location, url);
      if (originalAuthorization && nextUrl.origin !== url.origin) {
        throw new Error("authenticated requests cannot redirect to another origin");
      }
      url = nextUrl;
    }
  };
}
