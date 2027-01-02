# Third-party notices

Files in this repository that come from other projects, with their source and license.
(The Windows `.exe` release also ships `THIRD-PARTY-LICENSES.txt`, generated at build time, with
the licenses of the Python packages it bundles.)

## Provider logos

`desktop/src/assets/providers/<provider>.svg` are the logos shown next to each model provider in
Settings › Models and › Providers of `quark web`, the desktop app and the Android app. They are
bundled with Quark (built into `quark/web_ui`); nothing is downloaded when the page opens. Each
file is the drawing from its source, unchanged. Removing a file brings back the provider's initial.

| Provider | Drawing from | License of the drawing | Owner's brand terms |
|---|---|---|---|
| OpenAI (also ChatGPT) | [@lobehub/icons-static-svg](https://www.npmjs.com/package/@lobehub/icons-static-svg) 1.107.0, `openai.svg` | MIT | [openai.com/brand](https://openai.com/brand/): may be used when directly related to OpenAI services, exactly as provided, without recolouring or implying endorsement |
| Ollama | [Simple Icons](https://simpleicons.org) 16.42.0, `ollama.svg` | CC0 1.0 | none published |
| Mistral AI | @lobehub/icons-static-svg 1.107.0, `mistral-color.svg` | MIT | [mistral.ai/brand](https://mistral.ai/brand): official colours, no recolouring, no coloured background or frame |
| Hugging Face | @lobehub/icons-static-svg 1.107.0, `huggingface-color.svg` | MIT | [huggingface.co/brand](https://huggingface.co/brand): assets offered for use in projects |
| OpenRouter | Simple Icons 16.42.0, `openrouter.svg` | CC0 1.0 | [openrouter.ai/brand](https://openrouter.ai/brand): not altered or recoloured; dark mark on light backgrounds |
| Together AI | @lobehub/icons-static-svg 1.107.0, `together-color.svg` | MIT | [together.ai/brand](https://www.together.ai/brand): colours not altered, no partial marks |
| Anthropic | @lobehub/icons-static-svg 1.107.0, `anthropic.svg` | MIT | Anthropic's terms allow its marks only in materials it approves beforehand. **No permission has been asked for or given.** |
| Google Gemini | @lobehub/icons-static-svg 1.107.0, `gemini-color.svg` | MIT | Google's brand permissions ask for approval before use. **No permission has been asked for or given.** |
| Groq | @lobehub/icons-static-svg 1.107.0, `groq.svg` | MIT | Groq's terms do not allow its logo without a license. **No license has been asked for or given.** |
| xAI | @lobehub/icons-static-svg 1.107.0, `xai.svg` | MIT | xAI asks for permission before its marks are used. **No permission has been asked for or given.** |
| DeepSeek | @lobehub/icons-static-svg 1.107.0, `deepseek-color.svg` | MIT | DeepSeek's platform terms reserve its marks. **No permission has been asked for or given.** |
| Fireworks AI | @lobehub/icons-static-svg 1.107.0, `fireworks-color.svg` | MIT | none found |
| Cerebras | @lobehub/icons-static-svg 1.107.0, `cerebras-color.svg` | MIT | none found for the logo; its site content is for personal, non-commercial use |
| Moonshot AI | @lobehub/icons-static-svg 1.107.0, `moonshot.svg` | MIT | brand guide with assets, no terms of use published |

All logos are shown on a white tile, in their own colours (the one-colour marks in black), in both
the light and the dark theme, and only to show which provider a model comes from.

These logos are trademarks of their owners. Quark is not affiliated with, sponsored or endorsed by
any of them. The licenses above cover the drawings, not the trademarks. If an owner asks for its
logo to be removed, delete its file and the provider's initial is shown instead.

A local OpenAI-compatible server is not a brand and gets a server icon.

## The list of every provider (models.dev)

Settings › Providers › Every provider reads [models.dev](https://models.dev)'s public list of AI
providers and models (MIT, github.com/sst/models.dev) when it is opened, and keeps a copy in
`~/.quark/cache/models-dev.json`. The logos in that list are downloaded from models.dev when a
provider's row is shown and kept in `~/.quark/cache/logos/`; nothing of them ships with Quark. They
are the providers' trademarks, shown only to say which provider is which; no permission has been
asked for or given. Ollama's catalog (Settings › Models › More Ollama models) reads ollama.com's
own lists of its models the same way, when it is opened.
