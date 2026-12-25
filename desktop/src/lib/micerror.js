// What went wrong with the microphone, in words: the browser's own message is in English
// and names its internals ("Could not start audio source").
//
// NotReadableError means the browser had permission but the phone wouldn't give it the
// microphone: another app holds it (a call, a recorder, a voice assistant), Android's
// microphone access switch is off, or, inside Quark for Android builds made before it declared
// MODIFY_AUDIO_SETTINGS, the WebView couldn't open any audio input at all. Fixed builds add
// QuarkMic/ to the user agent (MainActivity), so older ones are told to update.
import { android } from "./android.js";
import { t } from "./i18n.svelte.js";

const ua = () => (typeof navigator !== "undefined" && navigator.userAgent) || "";
const inApp = () => !!android || /\bQuarkAndroid\//.test(ua());
const appMicOk = () => /\bQuarkMic\//.test(ua());
// The app's version from its user agent ("QuarkAndroid/0.10.0-debug"), so a phone with two Quark
// apps installed shows which one can't open the microphone.
const appVersion = () => ua().match(/\bQuarkAndroid\/(\S+)/)?.[1] || "";

function oldApp() {
  const version = appVersion();
  return version ? t("voice.oldAppVersion", { version }) : t("voice.oldApp");
}

export function micProblem(e) {
  switch (e?.name) {
    case "NotAllowedError":
    case "PermissionDeniedError":
    case "SecurityError":
      return inApp() ? t("voice.deniedApp") : t("voice.denied");
    case "NotReadableError":
    case "TrackStartError":
    case "AbortError":
      return inApp() && !appMicOk() ? oldApp() : t("voice.micBusy");
    case "NotFoundError":
    case "DevicesNotFoundError":
    case "OverconstrainedError":
    case "ConstraintNotSatisfiedError":
      return t("voice.noMic");
    default:
      return t("voice.micError", { error: e?.message || e });
  }
}
