import { Cursor } from "@cursor/sdk";

// stdout is the private pipe to the parent. Never forward SDK errors or console output.
const write = process.stdout.write.bind(process.stdout);
process.stdout.write = () => true;
const abort = new AbortController();
const deadline = setTimeout(() => abort.abort(), 180_000);
process.once("SIGTERM", () => abort.abort());
process.stdin.once("end", () => abort.abort());
process.stdin.resume();

try {
  const { apiKey, apiKeyExpiresAtMs } = await Cursor.auth.login({
    apiKeyName: "Metis",
    store: null,
    openBrowser: false,
    signal: abort.signal,
    onLoginUrl: (verificationUrl) => write(JSON.stringify({ verificationUrl }) + "\n"),
  });
  if (abort.signal.aborted) process.exitCode = 1;
  else await new Promise((resolve) => write(JSON.stringify({ apiKey, apiKeyExpiresAtMs }) + "\n", resolve));
} catch {
  process.exitCode = 1;
} finally {
  clearTimeout(deadline);
  process.stdin.destroy();
}
