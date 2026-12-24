// The microphone, shared by the voice note button (Mic.svelte) and the spoken conversation
// (Talk.svelte): one of them at a time, and errors told in words that say what to do
// (micerror.js).
import { t } from "./i18n.svelte.js";
import { micProblem } from "./micerror.js";

let owner = null;
const RETRY = new Set(["NotReadableError", "TrackStartError", "AbortError", "OverconstrainedError", "ConstraintNotSatisfiedError"]);

/** A microphone stream for `who` ("note" or "talk"). Throws an Error whose message is for the user. */
export async function openMic(who, audio) {
  if (owner && owner !== who) throw new Error(t("voice.inUse"));
  let stream;
  try {
    stream = await navigator.mediaDevices.getUserMedia({ audio });
  } catch (first) {
    if (!RETRY.has(first?.name)) throw new Error(micProblem(first));
    // Some phones can't apply echo cancellation and the rest: the plain microphone may still open.
    try {
      stream = await navigator.mediaDevices.getUserMedia({ audio: true });
    } catch (second) {
      throw new Error(micProblem(second));
    }
  }
  owner = who;
  return stream;
}

export function releaseMic(who, stream) {
  stream?.getTracks().forEach((track) => track.stop());
  if (owner === who) owner = null;
}
