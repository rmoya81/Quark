// Svelte action: puts a popup right under the header button that opens it, lined up with its
// right edge. On a phone (or without that button) it stays where the overlay centers it.
export function under(node, selector) {
  const place = () => {
    const button = document.querySelector(selector);
    const narrow = document.documentElement.hasAttribute("data-narrow");
    if (!button || narrow) {
      node.style.cssText = "";
      return;
    }
    const box = button.getBoundingClientRect();
    const right = Math.max(8, Math.min(innerWidth - box.right, innerWidth - node.offsetWidth - 8));
    node.style.cssText = `position: absolute; top: ${box.bottom + 6}px; right: ${right}px`;
  };
  place();
  window.addEventListener("resize", place);
  return { destroy: () => window.removeEventListener("resize", place) };
}
