"use strict";
/* Runs only inside /diagram-frame: a page loaded as <iframe sandbox="allow-scripts"> whose own CSP also sandboxes
   it, so it has an opaque origin and no network (connect-src 'none'). It draws the Mermaid source the parent page
   sends and sends back the SVG text and its size. The parent shows that SVG only as an image from a blob URL
   (docs/architecture/diagram-rendering-design.md). Nothing here reads or writes anything else. */
const MAX_SOURCE_CHARS = 200000;

mermaid.initialize({
  startOnLoad: false,
  securityLevel: "strict",          // encodes HTML in labels, no click events, DOMPurify; a diagram cannot lower it
  htmlLabels: false,                // plain SVG <text>, never foreignObject: renders as an image and as a PNG
  flowchart: {htmlLabels: false},
  suppressErrorRendering: true,     // a broken diagram is an error message, not an error drawing
  maxTextSize: MAX_SOURCE_CHARS,
  theme: "default",
});

let queue = Promise.resolve();
let count = 0;

function reply(message) {
  // The parent's origin cannot be named from an opaque origin; frame-ancestors 'self' makes it our own page.
  window.parent.postMessage(message, "*");
}

function size(svg) {
  const box = svg.viewBox && svg.viewBox.baseVal;
  const width = box && box.width ? box.width : svg.getBoundingClientRect().width;
  const height = box && box.height ? box.height : svg.getBoundingClientRect().height;
  return {width: Math.ceil(width) || 800, height: Math.ceil(height) || 600};
}

async function render(id, source) {
  if (source.length > MAX_SOURCE_CHARS) {
    reply({type: "error", id, message: "The diagram source is too large to draw."});
    return;
  }
  const holder = document.createElement("div");
  document.body.append(holder);
  try {
    const result = await mermaid.render("diagram" + (++count), source, holder);
    holder.innerHTML = result.svg;  // inside this sandbox only, to measure it; the parent never inserts SVG
    const svg = holder.querySelector("svg");
    if (!svg) throw new Error("Mermaid produced no drawing.");
    const {width, height} = size(svg);
    // Mermaid writes width="100%" and no height, which gives an image no natural size. Fixed sizes make the
    // image, the SVG download and the PNG come out at the diagram's real size.
    svg.setAttribute("width", String(width));
    svg.setAttribute("height", String(height));
    svg.style.removeProperty("max-width");
    reply({type: "svg", id, svg: new XMLSerializer().serializeToString(svg), width, height});
  } catch (error) {
    const message = error && error.message ? error.message : String(error);
    reply({type: "error", id, message: message.slice(0, 500)});
  } finally {
    holder.remove();
  }
}

window.addEventListener("message", event => {
  if (event.source !== window.parent) return;
  const message = event.data;
  if (!message || message.type !== "render" || typeof message.id !== "string" || typeof message.source !== "string") return;
  queue = queue.then(() => render(message.id, message.source));
});

reply({type: "ready"});
