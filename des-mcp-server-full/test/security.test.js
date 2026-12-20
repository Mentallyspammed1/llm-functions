import test from "node:test";
import assert from "node:assert/strict";
import { mkdtemp, mkdir, rm, symlink, writeFile } from "node:fs/promises";
import os from "node:os";
import path from "node:path";
import { Response } from "node-fetch";
import { createSafeFetch, createSandboxResolver, isBlockedAddress } from "../security.js";

const temporaryDirectories = [];
async function tempDirectory() {
  const directory = await mkdtemp(path.join(os.tmpdir(), "mcp-security-test-"));
  temporaryDirectories.push(directory);
  return directory;
}
test.after(async () => {
  await Promise.all(temporaryDirectories.map((directory) => rm(directory, { recursive: true, force: true })));
});

test("address filter rejects private, loopback, link-local, documentation and multicast ranges", () => {
  for (const address of ["127.0.0.1", "10.1.2.3", "172.20.0.1", "192.168.1.1", "169.254.169.254", "100.64.0.1", "224.0.0.1", "::1", "fc00::1", "fe80::1", "::ffff:192.168.0.1"]) {
    assert.equal(isBlockedAddress(address), true, `${address} should be blocked`);
  }
  for (const address of ["8.8.8.8", "1.1.1.1", "2606:4700:4700::1111"]) {
    assert.equal(isBlockedAddress(address), false, `${address} should be public`);
  }
});

test("sandbox path resolver rejects traversal and symlinks escaping the root", async (t) => {
  const root = await tempDirectory();
  const outside = await tempDirectory();
  const resolve = createSandboxResolver(root);
  assert.equal(resolve("note.txt"), path.join(root, "note.txt"));
  assert.throws(() => resolve("../escape.txt"), /outside/);
  assert.throws(() => resolve(path.join(outside, "private.txt")), /outside/);
  await writeFile(path.join(outside, "secret.txt"), "secret");
  try {
    await symlink(outside, path.join(root, "external"), "dir");
    assert.throws(() => resolve("external/secret.txt"), /outside/);
  } catch (error) {
    if (process.platform === "win32" && ["EPERM", "EACCES"].includes(error.code)) t.skip("symlink creation is unavailable on this Windows runner");
    else throw error;
  }
});

test("public fetch rejects DNS results in loopback/private networks before connecting", async () => {
  let requests = 0;
  const safeFetch = createSafeFetch({
    fetchImpl: async () => { requests += 1; return new Response("unexpected"); },
    lookup: async () => [{ address: "127.0.0.1", family: 4 }],
  });
  await assert.rejects(safeFetch("https://example.test/"), /private|local|reserved/);
  assert.equal(requests, 0);
});

test("public fetch pins DNS to the checked public IP and reads the response", async () => {
  let agentSeen = false;
  const safeFetch = createSafeFetch({
    fetchImpl: async (_url, options) => {
      agentSeen = Boolean(options.agent && options.redirect === "manual");
      return new Response("verified response", { status: 200 });
    },
    lookup: async () => [{ address: "93.184.216.34", family: 4 }],
  });
  const response = await safeFetch("https://example.test/data");
  assert.equal(await response.text(), "verified response");
  assert.equal(agentSeen, true);
});

test("authenticated public fetch refuses cross-origin redirects", async () => {
  const safeFetch = createSafeFetch({
    fetchImpl: async () => new Response("", { status: 302, headers: { location: "https://other.test/" } }),
    lookup: async () => [{ address: "93.184.216.34", family: 4 }],
  });
  await assert.rejects(safeFetch("https://example.test/", { headers: { authorization: "Bearer secret" } }), /cannot redirect/);
});

test("public fetch revalidates redirect destinations and blocks a private target", async () => {
  let lookups = 0;
  const safeFetch = createSafeFetch({
    fetchImpl: async () => new Response("", { status: 302, headers: { location: "http://127.0.0.1/admin" } }),
    lookup: async () => {
      lookups += 1;
      return [{ address: "93.184.216.34", family: 4 }];
    },
  });
  await assert.rejects(safeFetch("https://example.test/"), /private|local|reserved/);
  assert.equal(lookups, 1, "literal loopback redirects are rejected without a DNS lookup");
});

test("configured fetch can reach a loopback provider while public fetch cannot", async () => {
  let requests = 0;
  const safeFetch = createSafeFetch({
    fetchImpl: async () => { requests += 1; return new Response("ok"); },
    lookup: async () => [{ address: "127.0.0.1", family: 4 }],
  });
  const response = await safeFetch("http://localhost:9090/", { allowPrivate: true });
  assert.equal(await response.text(), "ok");
  assert.equal(requests, 1);
});
