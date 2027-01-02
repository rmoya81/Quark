# Third-party notices

Files in this repository that come from other projects, with their source and license.
(The Windows `.exe` release also ships `THIRD-PARTY-LICENSES.txt`, generated at build time, with
the licenses of the Python packages it bundles.)

## Provider logos

`desktop/src/lib/providerLogos.js` holds the logos shown next to each model provider in
Settings › Models and › Providers of `quark web`, the desktop app and the Android app. They are
bundled with Quark; nothing is downloaded when the page opens. The SVG paths are copied unchanged
(only the `<title>` and the outer `<svg>` element were dropped).

| Provider | Drawing from | License of the drawing | Owner's brand terms |
|---|---|---|---|
| OpenAI | [@lobehub/icons-static-svg](https://www.npmjs.com/package/@lobehub/icons-static-svg) 1.107.0, `openai.svg` | MIT | [openai.com/brand](https://openai.com/brand/): may be used when directly related to OpenAI services, exactly as provided, without recolouring or implying endorsement |
| Ollama | [Simple Icons](https://simpleicons.org) 16.42.0, `ollama.svg` | CC0 1.0 | none published |
| Mistral AI | @lobehub/icons-static-svg 1.107.0, `mistral-color.svg` | MIT | [mistral.ai/brand](https://mistral.ai/brand): official colours, no recolouring, no coloured background or frame |
| Hugging Face | @lobehub/icons-static-svg 1.107.0, `huggingface-color.svg` | MIT | [huggingface.co/brand](https://huggingface.co/brand): assets offered for use in projects |
| OpenRouter | Simple Icons 16.42.0, `openrouter.svg` | CC0 1.0 | [openrouter.ai/brand](https://openrouter.ai/brand): not altered or recoloured; dark mark on light backgrounds |
| Together AI | @lobehub/icons-static-svg 1.107.0, `together-color.svg` | MIT | [together.ai/brand](https://www.together.ai/brand): colours not altered, no partial marks |

All logos are shown on a white tile, in their own colours (the one-colour marks in black), in both
the light and the dark theme.

These logos are trademarks of their owners. Quark uses them only to show which provider a model
comes from; it is not affiliated with or endorsed by any of them. The licenses above cover the
drawings, not the trademarks.

Providers whose terms ask for permission before their logo is used (Anthropic, Google Gemini,
Groq, xAI, DeepSeek), or that publish no terms for it (Fireworks AI, Cerebras, Moonshot AI), are
shown with the first letter of their name instead. A local OpenAI-compatible server is not a
brand and gets a server icon.
