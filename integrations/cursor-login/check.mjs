import { spawn } from "node:child_process";
import { once } from "node:events";
import { createInterface } from "node:readline";
import assert from "node:assert/strict";

assert.notEqual(process.getuid(), 0, "Check SDK access as the runtime user");
const child = spawn(process.execPath, ["./login.mjs"], {
  env: { HOME: "/nonexistent", NODE_ENV: "production", NO_OPEN_BROWSER: "1" },
  stdio: ["pipe", "pipe", "ignore"],
});
const deadline = setTimeout(() => child.kill("SIGKILL"), 10_000);
const exited = once(child, "exit");
try {
  const lines = createInterface({ input: child.stdout });
  const line = await lines[Symbol.asyncIterator]().next();
  assert.ok(!line.done, "SDK did not produce an approval link");
  const message = JSON.parse(line.value);
  assert.ok(Object.keys(message).length === 1 && typeof message.verificationUrl === "string");
  const url = new URL(message.verificationUrl);
  assert.ok(url.origin === "https://cursor.com" && url.pathname === "/loginDeepControl");
  assert.ok(url.searchParams.get("redirectTarget") === "sdk" && url.searchParams.get("mode") === "login");
  assert.ok(/^[A-Za-z0-9_-]{43}$/.test(url.searchParams.get("challenge")));
  assert.ok(/^[0-9a-f-]{36}$/.test(url.searchParams.get("uuid")));
  child.stdin.end();
  const [code, signal] = await exited;
  assert.ok(code === 1 && signal === null, "helper did not stop on closing parent pipe");
} finally {
  clearTimeout(deadline);
  if (child.exitCode === null && child.signalCode === null) child.kill("SIGKILL");
}
