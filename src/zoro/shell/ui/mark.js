"use strict";
// Zoro itself (PROMPT_6): the living pointer of the film. It shows what Zoro is doing, and its state
// comes only from real state (the view the page pulls). Built with createElementNS; no markup strings.
(function () {
  var NS = "http://www.w3.org/2000/svg";
  var STATES = [
    "idle", "listening", "thinking", "working", "waiting", "done", "error",
    "take_over", "muted", "speaking", "sleeping",
  ];

  function node(name, attrs, parent) {
    var el = document.createElementNS(NS, name);
    Object.keys(attrs).forEach(function (key) {
      el.setAttribute(key, attrs[key]);
    });
    parent.appendChild(el);
    return el;
  }

  var SHAPE = "M17 11V46L26 37.5 32.6 53 42 49 35.4 34 48 33Z";
  var made = 0;

  // A soft body from one path: a fat round outline in the same colour. The light is a gradient whose
  // colours come from the style sheet, so every colour scheme shades it by itself.
  function build(container) {
    var id = "z" + (made += 1);
    var svg = document.createElementNS(NS, "svg");
    svg.setAttribute("viewBox", "0 0 64 64");
    svg.setAttribute("aria-hidden", "true");
    svg.setAttribute("focusable", "false");
    var defs = node("defs", {}, svg);
    var light = node("linearGradient", { id: id, gradientUnits: "userSpaceOnUse", x1: 14, y1: 8, x2: 40, y2: 54 }, defs);
    node("stop", { offset: "0", class: "z-top" }, light);
    node("stop", { offset: "0.45", class: "z-mid" }, light);
    node("stop", { offset: "1", class: "z-low" }, light);
    node("ellipse", { cx: 32, cy: 59.5, rx: 13, ry: 2.6, class: "z-shadow" }, svg);
    node("circle", { cx: 31, cy: 31, r: 27, class: "z-ring" }, svg);
    var body = node("g", { class: "z-body" }, svg);
    var paint = { d: SHAPE, class: "z-shape", fill: "url(#" + id + ")", stroke: "url(#" + id + ")" };
    node("path", paint, body);
    node("path", { d: "M16.4 14.5V32", class: "z-shine" }, body);
    var eyes = node("g", { class: "z-eyes" }, body);
    node("rect", { x: 22, y: 24.5, width: 4.4, height: 9.6, rx: 2.2, class: "z-eye" }, eyes);
    node("rect", { x: 31, y: 24.5, width: 4.4, height: 9.6, rx: 2.2, class: "z-eye" }, eyes);
    var smile = node("g", { class: "z-glad" }, body);
    node("path", { d: "M21.4 31.5Q24.2 26.5 27 31.5", class: "z-line" }, smile);
    node("path", { d: "M30.4 31.5Q33.2 26.5 36 31.5", class: "z-line" }, smile);
    container.appendChild(svg);
  }

  var mounted = [];
  var state = "idle";
  var speechId = -1;
  var envelope = null;
  var speaking = [];
  var away = document.hidden || !document.hasFocus();
  var suspended = false;
  var motionQuery = window.matchMedia ? window.matchMedia("(prefers-reduced-motion: reduce)") : null;

  function live() {
    return mounted.filter(function (el) {
      return el.isConnected;
    });
  }

  function mountAll(root) {
    mounted = live(); // Drop detached copies before adding their replacements.
    (root || document).querySelectorAll(".mark:not([data-built])").forEach(function (el) {
      build(el);
      el.dataset.built = "1";
      el.dataset.state = el.dataset.fixedState || state;
      mounted.push(el);
    });
  }

  function reduced() {
    return motionQuery && motionQuery.matches;
  }

  function setState(next) {
    if (next === state) {
      return;
    }
    state = next;
    cancelSpeech();
    live().forEach(function (el) {
      if (!el.dataset.fixedState) {
        el.dataset.state = next;
      }
    });
    resumeSpeech();
    tick();
  }

  function setLevel(value) {
    var level = Math.max(0, Math.min(1, Number(value) || 0));
    live().forEach(function (el) {
      el.style.setProperty("--level", String(level));
    });
  }

  // Speech: one bounded envelope from the real sound. Its deadline keeps running while the window
  // is away or motion is off; coming back seeks to the right place and never replays.
  function cancelSpeech() {
    speaking.forEach(function (animation) {
      animation.onfinish = null;
      animation.cancel();
    });
    speaking = [];
  }

  function speak(speech) {
    if (!speech) {
      cancelSpeech();
      envelope = null;
      return;
    }
    if (speech.id !== speechId) {
      cancelSpeech();
      envelope = null;
      speechId = speech.id;
      if (!speech.levels || !speech.levels.length) {
        return;
      }
      envelope = {
        started: performance.now(),
        duration: speech.frame_ms * speech.levels.length,
        frames: speech.levels.map(function (level) {
          return { transform: "scale(" + (1 + level * 0.1) + "," + (1 + level * 0.05) + ")" };
        }),
      };
    }
    resumeSpeech();
  }

  function resumeSpeech() {
    if (!envelope || speaking.length || state !== "speaking" || reduced() || away || suspended) {
      return;
    }
    var elapsed = Math.max(0, performance.now() - envelope.started);
    if (elapsed >= envelope.duration) {
      envelope = null;
      return;
    }
    live().forEach(function (el) {
      var dot = el.dataset.fixedState ? null : el.querySelector(".z-shape");
      if (!dot || !dot.animate) {
        return;
      }
      var animation = dot.animate(envelope.frames, { duration: envelope.duration, easing: "linear" });
      animation.currentTime = elapsed;
      speaking.push(animation);
      animation.onfinish = function () {
        animation.onfinish = null;
        speaking = speaking.filter(function (other) { return other !== animation; });
        if (!speaking.length) {
          envelope = null; // An unchanged view cannot replay it.
        }
      };
    });
  }

  // While Zoro works, thinks or waits the mark ticks once a second between four fixed positions.
  // An endless CSS animation cost 12-21 % of a core in the window (measured); a tick costs one
  // small repaint. At rest, away or with reduced motion there is no timer at all.
  var MOVING = ["working", "thinking", "waiting"];
  var beatTimer = null;
  var beat = 0;

  function tick() {
    clearTimeout(beatTimer);
    beatTimer = null;
    if (away || suspended || reduced() || MOVING.indexOf(state) < 0) {
      return;
    }
    beatTimer = setTimeout(function () {
      beat = (beat + 1) % 4;
      live().forEach(function (el) {
        if (!el.dataset.fixedState) {
          el.dataset.beat = String(beat);
        }
      });
      tick();
    }, 900);
  }

  // At rest it only blinks, once in a while, and only in the window the person is looking at.
  var blinkTimer = null;

  function blink() {
    clearTimeout(blinkTimer);
    if (away || suspended || reduced()) {
      return;
    }
    blinkTimer = setTimeout(function () {
      live().forEach(function (el) { el.dataset.blink = "1"; });
      setTimeout(function () {
        live().forEach(function (el) { delete el.dataset.blink; });
      }, 130);
      blink();
    }, 3800 + Math.random() * 4200);
  }

  // The eyes follow the pointer or the words. Only an event moves them; there is no timer.
  var looking = false;

  function lookAt(x, y) {
    if (looking || reduced()) {
      return;
    }
    looking = true;
    requestAnimationFrame(function () {
      looking = false;
      live().forEach(function (el) {
        var box = el.getBoundingClientRect();
        if (!box.width) {
          return;
        }
        var dx = x - (box.left + box.width / 2);
        var dy = y - (box.top + box.height / 2);
        var far = Math.max(Math.hypot(dx, dy), 1);
        var pull = Math.min(far / 220, 1);
        el.style.setProperty("--look-x", (dx / far * pull * 3).toFixed(2) + "px");
        el.style.setProperty("--look-y", (dy / far * pull * 2.4).toFixed(2) + "px");
      });
    });
  }
  document.addEventListener("pointermove", function (event) { lookAt(event.clientX, event.clientY); }, { passive: true });

  function pauseCheck() {
    cancelSpeech();
    resumeSpeech();
    tick();
    blink();
  }
  window.addEventListener("blur", function () { away = true; pauseCheck(); });
  window.addEventListener("focus", function () { away = document.hidden; pauseCheck(); });
  document.addEventListener("visibilitychange", function () {
    away = document.hidden || !document.hasFocus();
    pauseCheck();
  });
  window.addEventListener("pagehide", function () { suspended = true; pauseCheck(); });
  window.addEventListener("pageshow", function () {
    suspended = false;
    away = document.hidden || !document.hasFocus();
    pauseCheck();
  });
  if (motionQuery && motionQuery.addEventListener) {
    motionQuery.addEventListener("change", pauseCheck);
  }

  blink();
  window.ZoroMark = { mountAll: mountAll, lookAt: lookAt, setState: setState, setLevel: setLevel, speak: speak, states: STATES };
})();
