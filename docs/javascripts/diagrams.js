/* Mermaid diagrams with zoom and pan.
   Material for MkDocs draws Mermaid inside a closed shadow root, where nothing can reach the
   drawing, so the fences use the class "diagram" and this script draws them instead: Mermaid
   renders each one, then svg-pan-zoom adds zoom and pan, with a small toolbar for zoom in,
   zoom out, reset and fullscreen. Scrolling the page is left alone until you click a diagram;
   after that the scroll wheel zooms it until the pointer leaves. Pinch (or Ctrl/⌘ + scroll)
   always zooms. */
(function () {
  "use strict";
  var MERMAID = "https://unpkg.com/mermaid@11/dist/mermaid.min.js";
  var loading = null;

  function loadMermaid() {
    if (window.mermaid) return Promise.resolve(window.mermaid);
    if (loading) return loading;
    loading = new Promise(function (resolve, reject) {
      var s = document.createElement("script");
      s.src = MERMAID;
      s.onload = function () { resolve(window.mermaid); };
      s.onerror = reject;
      document.head.appendChild(s);
    });
    return loading;
  }

  // Drawn light in both schemes (light boxes, dark text) so the color-coded classes stay readable.
  var THEME = {
    startOnLoad: false,
    securityLevel: "strict",
    theme: "base",
    fontFamily: '"DM Sans", system-ui, sans-serif',
    flowchart: { htmlLabels: true, useMaxWidth: false },
    themeVariables: {
      fontFamily: '"DM Sans", system-ui, sans-serif',
      fontSize: "14px",
      background: "#f6f5f3",
      primaryColor: "#e6effc",
      primaryBorderColor: "#0063dc",
      primaryTextColor: "#1c1917",
      secondaryColor: "#efede9",
      tertiaryColor: "#ffffff",
      lineColor: "#6f6a65",
      textColor: "#1c1917",
      clusterBkg: "#efede9",
      clusterBorder: "#c9c5bf",
      titleColor: "#1c1917",
      edgeLabelBackground: "#f6f5f3",
      nodeTextColor: "#1c1917"
    }
  };

  var ICONS = {
    in: '<svg viewBox="0 0 24 24"><path d="M19 13h-6v6h-2v-6H5v-2h6V5h2v6h6z"/></svg>',
    out: '<svg viewBox="0 0 24 24"><path d="M19 13H5v-2h14z"/></svg>',
    reset: '<svg viewBox="0 0 24 24"><path d="M12 5V1L7 6l5 5V7a6 6 0 1 1-6 6H4a8 8 0 1 0 8-8z"/></svg>',
    full: '<svg viewBox="0 0 24 24"><path d="M7 14H5v5h5v-2H7zm-2-4h2V7h3V5H5zm12 7h-3v2h5v-5h-2zM14 5v2h3v3h2V5z"/></svg>',
    exit: '<svg viewBox="0 0 24 24"><path d="M5 16h3v3h2v-5H5zm3-8H5v2h5V5H8zm6 11h2v-3h3v-2h-5zm2-11V5h-2v5h5V8z"/></svg>'
  };

  function button(name, title, onClick) {
    var b = document.createElement("button");
    b.type = "button";
    b.className = "diagram-btn";
    b.title = title;
    b.setAttribute("aria-label", title);
    b.innerHTML = ICONS[name];
    b.addEventListener("click", function (e) { e.stopPropagation(); onClick(b); });
    return b;
  }

  function sizeFor(box, vb) {
    // Natural size, never wider than the column; tall diagrams are capped and can be zoomed.
    var w = Math.min(box.clientWidth || vb.width, vb.width);
    var h = w * vb.height / vb.width;
    return { w: w, h: Math.max(160, Math.min(h, window.innerHeight * 0.8)) };
  }

  function attach(box, svg) {
    var vb = svg.viewBox.baseVal;
    var natural = { width: vb.width, height: vb.height };
    svg.removeAttribute("style");
    svg.setAttribute("width", "100%");
    svg.setAttribute("height", "100%");

    var stage = document.createElement("div");
    stage.className = "diagram-stage";
    stage.appendChild(svg);
    box.appendChild(stage);

    function fitStage() {
      if (document.fullscreenElement === box) { stage.style.width = ""; stage.style.height = ""; return; }
      var s = sizeFor(box, natural);
      stage.style.width = s.w + "px";
      stage.style.height = s.h + "px";
    }
    fitStage();

    var pz = window.svgPanZoom(svg, {
      zoomEnabled: true,
      mouseWheelZoomEnabled: true,
      preventMouseEventsDefault: true,
      dblClickZoomEnabled: true,
      fit: true,
      center: true,
      minZoom: 0.5,
      maxZoom: 12,
      zoomScaleSensitivity: 0.25
    });
    function reset() { pz.resize(); pz.fit(); pz.center(); }

    // The wheel zooms only after a click on the diagram (or in fullscreen, or with Ctrl/⌘ for
    // pinch); otherwise it scrolls the page as usual.
    stage.addEventListener("wheel", function (e) {
      if (box.classList.contains("is-active") || document.fullscreenElement === box || e.ctrlKey || e.metaKey) return;
      e.stopImmediatePropagation();
    }, true);
    stage.addEventListener("click", function () { box.classList.add("is-active"); });
    box.addEventListener("mouseleave", function () { box.classList.remove("is-active"); });

    var bar = document.createElement("div");
    bar.className = "diagram-bar";
    bar.appendChild(button("in", "Zoom in", function () { pz.zoomIn(); }));
    bar.appendChild(button("out", "Zoom out", function () { pz.zoomOut(); }));
    bar.appendChild(button("reset", "Reset", reset));
    if (box.requestFullscreen) {
      bar.appendChild(button("full", "Fullscreen", function () {
        if (document.fullscreenElement === box) document.exitFullscreen();
        else box.requestFullscreen();
      }));
    }
    box.appendChild(bar);

    var hint = document.createElement("div");
    hint.className = "diagram-hint";
    hint.textContent = "Click, then scroll to zoom · drag to pan";
    box.appendChild(hint);

    box.addEventListener("fullscreenchange", function () {
      var full = document.fullscreenElement === box;
      var fb = bar.lastChild;
      fb.innerHTML = full ? ICONS.exit : ICONS.full;
      fb.title = full ? "Exit fullscreen" : "Fullscreen";
      fitStage();
      setTimeout(reset, 50);
    });
    var t;
    window.addEventListener("resize", function () {
      clearTimeout(t);
      t = setTimeout(function () { fitStage(); reset(); }, 150);
    });
  }

  var counter = 0;
  function render() {
    var blocks = Array.prototype.slice.call(document.querySelectorAll("pre.diagram:not([data-done])"));
    if (!blocks.length) return;
    loadMermaid().then(function (mermaid) {
      mermaid.initialize(THEME);
      blocks.reduce(function (chain, pre) {
        return chain.then(function () {
          pre.setAttribute("data-done", "1");
          var code = pre.textContent;
          var id = "diagram-" + (++counter);
          return mermaid.render(id, code).then(function (out) {
            var box = document.createElement("div");
            box.className = "diagram";
            var tmp = document.createElement("div");
            tmp.innerHTML = out.svg;
            pre.replaceWith(box);
            attach(box, tmp.querySelector("svg"));
          }).catch(function (err) {
            pre.classList.add("diagram-error");
            console.error("Diagram failed to render", err);
          });
        });
      }, Promise.resolve());
    }).catch(function () { /* Mermaid unavailable: the source stays visible. */ });
  }

  if (window.document$ && window.document$.subscribe) window.document$.subscribe(render);
  else if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", render);
  else render();
})();
