# Rendering Mermaid diagrams in the viewer (design, not built)

Status: **decided 2026-11-17 and built.** The owner chose to ship it with Mermaid **11.17.2**, in both the control center and `taskweave-viewer`. What the build added beyond this note: the frame stamps the diagram's real width and height on the SVG (Mermaid writes `width="100%"` and no height, which gives an image no natural size), and `static/mermaid-THIRD-PARTY-NOTICES.txt` lists the licences of the packages Mermaid's bundle includes. Checked in real Chrome and Edge with a flowchart, a sequence diagram, a diagram whose `init` asks for `loose` (it stays strict: no `onerror`, `javascript:` or raw `<img>` in the output) and a broken diagram (falls back to source with Mermaid's error).

## The problem

Claude returns diagrams as `.mmd` artifacts. The viewer and control center show them as source text, because
`viewer_page.js` never renders artifact HTML or SVG and the page's CSP is
`default-src 'none'; style-src 'unsafe-inline'; script-src 'self'; connect-src 'self'`. People want to see the
diagram. The rule they rely on must hold: **no artifact content runs, renders as markup, or loads anything.**

## Proposal in one paragraph

Serve a pinned copy of Mermaid from the package (no CDN). Run it **only inside a sandboxed frame** that has its own
route, its own strict CSP and an opaque origin, so it can reach neither the page token nor any API. The page sends
the `.mmd` text to the frame with `postMessage`. The frame renders it with `securityLevel: "strict"` and sends back an
SVG string. The page never inserts that SVG into the DOM. It wraps the SVG in a `Blob` (`image/svg+xml`) and shows it
as `<img src="blob:...">`. An SVG loaded as an image runs no script and loads no external resource. On any error
the source view stays. SVG and PNG downloads come from the same blob.

## 1. Mermaid from a locally served bundle

- **Vendored file:** `src/taskweave_mcp/static/mermaid.min.js` (the single-file IIFE build, `dist/mermaid.min.js`) plus
  its MIT licence text, served at `/static/mermaid.min.js` with `script-src 'self'`. Never a CDN: the page must work
  offline, and a CDN would add a third party to every page load.
- **Pinning:** a script `scripts/vendor_mermaid.py` downloads one exact version and checks it against a SHA-256 kept
  in the script. A test checks that the file in the tree has that hash, so an update is always a deliberate commit.
- **Measured sizes (jsDelivr, 2026-11-16):**

  | Version | `mermaid.min.js` | gzip | Notes |
  |---|---|---|---|
  | 11.17.2 | 3.57 MB | 0.98 MB | last 11.x |
  | 12.3.0 | 5.54 MB | 1.59 MB | latest |

  The 0.3.0rc3.dev2 wheel is about 0.29 MB, and a wheel compresses about as well as gzip. **Vendoring Mermaid makes
  the wheel 4 to 6 times larger** (about 1.3 MB with 11.17.2, about 1.9 MB with 12.3.0). The sdist, the bundles and
  the `.mcpb` grow by the same amount. I recommend **11.17.2**: it is a third smaller and has all the diagram types
  Claude produces (flowchart, sequence, class, state, ER, gantt, pie, mindmap). Move to 12.x only when a diagram
  needs it.
- The ESM build (`mermaid.esm.min.mjs`, about 30 KB) is only a loader that pulls in dozens of chunk files. Vendoring
  it means shipping and serving the whole chunk tree, so the IIFE file is simpler.
- **What the bundle does (checked in 12.3.0):** no `eval` and no `new Function`, so the frame needs no `unsafe-eval`.
  DOMPurify is bundled. There are `fetch(` calls (icon packs, loaded only when configured), and the frame's
  `connect-src 'none'` blocks them anyway. The bundle contains no CDN or font URLs.
- **`securityLevel`:** `"strict"` (Mermaid's default; set explicitly and asserted in a test). It encodes HTML tags in
  labels, turns off click events and `javascript:` links, and sanitises with DOMPurify. `"sandbox"` (Mermaid's own
  iframe mode) is not needed, because our frame is the sandbox, and it makes Mermaid return an `<iframe>` instead of
  SVG, which cannot become an image. `"loose"` and `"antiscript"` are never used. The config also sets
  `startOnLoad: false`, `htmlLabels: false` (plain SVG `<text>` instead of `foreignObject`, which renders more reliably
  as an image and keeps PNG export working) and `maxTextSize` (Mermaid's limit, matched to the 2 MB viewer read cap).
  The diagram's own `%%{init}%%` directive cannot lower `securityLevel`: Mermaid treats `securityLevel` as a secure
  key that a diagram cannot override. A test renders a diagram that tries to set `"loose"` and checks that it fails.

## 2. Showing the SVG without weakening the CSP or the rule

**The frame (renders, holds nothing).** A new route, `GET /diagram-frame`, serves a small HTML page that loads only
`/static/mermaid.min.js` and `/static/diagram_frame.js`. Its response headers:

```
Content-Security-Policy: sandbox allow-scripts; default-src 'none'; script-src 'self';
                         style-src 'unsafe-inline'; img-src data:; font-src 'none'; connect-src 'none';
                         frame-ancestors 'self'
X-Content-Type-Options: nosniff
Cache-Control: no-store
```

The page embeds it as `<iframe sandbox="allow-scripts" src="/diagram-frame">`. With `allow-scripts` and without
`allow-same-origin`, the frame has an opaque origin. It cannot read the parent's DOM, the boot block, the token,
cookies or storage. With `connect-src 'none'` it can make no request at all. The route has the Host guard and no
token: it serves only a fixed page and holds no job data. The frame takes one message type
(`{type: "render", id, source}`). It renders off-screen and replies with `{type: "svg", id, svg}` or
`{type: "error", id, message}`. Mermaid renders and measures text inside the frame's own DOM, so the main page
never runs Mermaid.

**The main page (shows only an image).** It accepts a reply only when `event.source === frame.contentWindow`, the `id`
matches a pending request, and `svg` is a string under a size cap (for example 5 MB). It then does:

```js
const url = URL.createObjectURL(new Blob([svg], {type: "image/svg+xml"}));
img.src = url;  // shown as an image: no script, no external loads, no DOM insertion of the SVG
```

The SVG string is never assigned to `innerHTML`, never parsed into the page, and never put in an `<object>`,
`<embed>` or `<iframe>`. That keeps the rule as it is today: **artifact SVG (`.svg` files) is still shown only as
source.** The only SVG that becomes visible is Mermaid's output, and only as an inert image.

**CSP changes on the main page** (viewer and control center share `_headers()`), and nothing else:

| Directive | Today | After |
|---|---|---|
| `img-src` | (none, from `default-src 'none'`) | `blob:` |
| `frame-src` | (none) | `'self'` |

`script-src 'self'` and `connect-src 'self'` stay the same, and still no inline script and no `unsafe-eval`. The
main page gets no `data:` images and no remote origins.

## 3. Fallback, and SVG and PNG downloads

- **Fallback:** a render error, a timeout (for example 10 s with no reply), a frame that fails to load, or an
  oversized reply all leave the **source view** in place, with one line saying the diagram could not be drawn, plus
  Mermaid's error text (as `textContent`). A **Diagram / Source** toggle (like the CSV Raw/Table toggle) is always
  there. Rendering starts only when the person opens the artifact, and at most one render runs at a time.
- **SVG download:** the same blob, saved through a temporary `<a download="name.svg">`, the way PR 3's artifact
  downloads work. The file name is the artifact's name with `.svg` in place of `.mmd`.
- **PNG download:** the `<img>` is drawn onto a `<canvas>` at 2× scale, then `canvas.toBlob("image/png")` gives the
  PNG. A `blob:` image from the page's own origin does not taint the canvas, and with `htmlLabels: false` there is
  no `foreignObject` to taint it either. Both downloads work in the plain viewer too: they need no server route and
  no token, because the bytes already exist in the page.
- `.mmd` stays a text artifact over MCP. Nothing changes for clients.

## 4. What `tests/test_viewer_page_script.py` must also guard

1. **No eval route:** the page script and `diagram_frame.js` contain no `innerHTML` assignment of a frame reply, no
   `insertAdjacentHTML`, `outerHTML`, `document.write`, `DOMParser`, `eval(` or `new Function`. A test pulls the
   diagram functions out with the same `function_source` helper that PR 3 added.
2. **Only as an image:** the diagram view builds the SVG into `new Blob([...], {type: "image/svg+xml"})` and sets it
   only as `img.src`. No `<object>`, `<embed>` or `<iframe srcdoc>` uses it.
3. **Message checks:** the `message` handler checks `event.source === frame.contentWindow`, the pending `id` and the
   size cap before it uses a reply. A test reads the handler's source for all three.
4. **Sandbox attributes:** the iframe is created with exactly `sandbox="allow-scripts"`, never with
   `allow-same-origin`, `allow-top-navigation`, `allow-popups` or `allow-forms`.
5. **Mermaid config:** `securityLevel: "strict"`, `startOnLoad: false` and `htmlLabels: false` are set, and
   `"loose"`, `"antiscript"` and `"sandbox"` appear nowhere in the page script or the frame script.
6. **`.svg` and `.html` artifacts stay source-only:** the renderer is chosen only for `.mmd` (or
   `text/vnd.mermaid`). A test feeds an `.svg` artifact through the view selection and expects a `<pre>`.
7. **Fallback:** under node with a stub frame that replies with an error or never replies, the view keeps the
   source `<pre>` and shows the error as text.
8. **The page still loads no inline script,** and `/static/mermaid.min.js` is the only new script source.

Server-side tests (in `tests/test_viewer.py` and `tests/test_control.py`, not the page-script file) cover the rest:
`/diagram-frame` returns the sandbox CSP above, `connect-src 'none'` and the Host guard. The main page's CSP gains
only `img-src blob:` and `frame-src 'self'`. `/static/mermaid.min.js` matches the pinned SHA-256 and is in the wheel
(`scripts/check_dist.py`) with its licence. Real rendering is checked by hand in the control center (a flowchart, a
sequence diagram, a diagram with an `init` directive asking for `loose`, and a broken diagram), because the suite has
no browser.

## Choices for the owner

1. **Ship it at all?** The cost is a wheel 4 to 6 times larger, plus a third-party bundle to keep up to date. The
   alternative is no rendering: keep source view, and add a **Copy source** button with a pointer to any Mermaid
   editor the person trusts.
2. **Version:** 11.17.2 (smaller, recommended) or 12.3.0.
3. **Plain viewer too?** The design works in `taskweave-viewer` and in the control center alike. Limiting it to the
   control center saves nothing in size, because the bundle ships either way.
4. **Item 5 (export a job as one HTML file)** depends on this. With rendering, the export can embed each diagram as
   an `<img src="data:image/svg+xml;base64,...">` taken from the same render, so the exported file needs no script.
   Without it, the export carries the diagram source as a code block.
