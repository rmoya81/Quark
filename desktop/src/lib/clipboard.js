// Copying text from the page. Inside Quark for Android the WebView refuses the async clipboard
// ("NotAllowedError: Write permission denied"), so every Copy button did nothing there and a
// long press on the box where you write then offered no Paste. The old way (a hidden textarea
// and execCommand) still works in the WebView; the app's own clipboard (android.js) is the last
// resort. Resolves true when the text reached the clipboard.
import { android, tellAndroid } from "./android.js";

function copyBySelection(text) {
  const box = document.createElement("textarea");
  box.value = text;
  box.setAttribute("readonly", "");
  box.style.cssText = "position:fixed;top:0;left:0;width:1px;height:1px;opacity:0;pointer-events:none";
  const active = document.activeElement;
  document.body.appendChild(box);
  box.select();
  box.setSelectionRange(0, text.length);
  let ok = false;
  try {
    ok = document.execCommand("copy");
  } catch {
    ok = false;
  }
  box.remove();
  // Nothing selected is left behind, and the keyboard doesn't jump to another field.
  window.getSelection()?.removeAllRanges();
  if (active instanceof HTMLElement && active !== document.body) active.focus({ preventScroll: true });
  return ok;
}

// Which way the last copy went (async, selection, app), on <html data-copied-by>: the Android
// device test (PasteTest.kt) reads it.
function went(way) {
  document.documentElement.dataset.copiedBy = way;
  return true;
}

export async function copyText(text) {
  if (navigator.clipboard?.writeText) {
    try {
      await navigator.clipboard.writeText(text);
      return went("async");
    } catch {
      // Refused (the Android app's WebView, an http:// address): the old way below.
    }
  }
  if (copyBySelection(text)) return went("selection");
  if (android) {
    tellAndroid("copy", { text });
    return went("app");
  }
  return false;
}
