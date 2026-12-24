// What went wrong with the microphone, in words: the browser's own message is in English
// and names its internals ("Could not start audio source").
import { t } from "./i18n.svelte.js";

export function micProblem(e) {
  switch (e?.name) {
    case "NotAllowedError":
    case "SecurityError":
      return t("voice.denied");
    case "NotReadableError":
    case "AbortError":
      return t("voice.micBusy");
    case "NotFoundError":
    case "OverconstrainedError":
      return t("voice.noMic");
    default:
      return t("voice.micError", { error: e?.message || e });
  }
}
