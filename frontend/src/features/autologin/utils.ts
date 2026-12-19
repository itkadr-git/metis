export function decodeSeparator(value: string): string {
  return value.replace(/\\n|\\r|\\t|\\\\/g, (part) => ({ "\\n": "\n", "\\r": "\r", "\\t": "\t", "\\\\": "\\" })[part] ?? part);
}
