// Provider logos for Settings › Models and › Providers. Each one is a file in
// src/assets/providers/<provider>.svg, bundled with Quark (nothing is fetched when the page opens).
// A provider without a file shows its initial instead, so removing a logo = deleting its file.
// The logos are trademarks of their owners, shown unaltered only to say which provider a model
// comes from; they do not endorse Quark. Sources and licenses: THIRD-PARTY-NOTICES.md.
const files = import.meta.glob("../assets/providers/*.svg", { query: "?inline", import: "default", eager: true });

// Providers that reach the same company under another name.
const SAME = { chatgpt: "openai" };

export const PROVIDER_LOGOS = Object.fromEntries(
  Object.entries(files).map(([path, url]) => [path.split("/").pop().replace(/\.svg$/, ""), url]),
);

export function providerLogo(provider) {
  return PROVIDER_LOGOS[provider] ?? PROVIDER_LOGOS[SAME[provider]] ?? null;
}
