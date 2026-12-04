// crypto.randomUUID only exists in secure contexts, so it's undefined when a phone loads the dev server over a LAN IP.
export function randomId(): string {
  return Array.from(crypto.getRandomValues(new Uint8Array(16)), (b) =>
    b.toString(16).padStart(2, "0"),
  ).join("");
}
