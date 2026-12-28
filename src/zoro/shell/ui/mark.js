"use strict";
// Zoro's mark (D165): a Z drawn in one line whose diagonal has a gap. The gap is the idea: Zoro
// stops there and asks before it crosses. The mark also says what Zoro is doing. Its state comes
// only from real state (the view the page pulls). Built with createElementNS; no markup strings.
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

  function build(container) {
    var svg = document.createElementNS(NS, "svg");
    svg.setAttribute("viewBox", "0 0 48 48");
    svg.setAttribute("aria-hidden", "true");
    svg.setAttribute("focusable", "false");
    node("path", { d: "M7 10.5H38L28.2 20.4", class: "k-half k-top" }, svg);
    node("path", { d: "M19.8 27.6L10 37.5H41", class: "k-half k-low" }, svg);
    node("path", { d: "M29.5 19L18.5 29", class: "k-bridge" }, svg);
    node("path", { d: "M7 10.5H38L10 37.5H41", pathLength: "100", class: "k-run" }, svg);
    node("rect", { x: 21, y: 21, width: 6, height: 6, class: "k-dot" }, svg);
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
          return { transform: "scale(" + (0.5 + level * 1.7) + ")" };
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
      var dot = el.dataset.fixedState ? null : el.querySelector(".k-dot");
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

  function pauseCheck() {
    cancelSpeech();
    resumeSpeech();
    tick();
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

  window.ZoroMark = { mountAll: mountAll, setState: setState, setLevel: setLevel, speak: speak, states: STATES };
})();
