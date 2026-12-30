"use strict";
// The background (D230): a quiet scene in the scheme's own colours, or the person's picture or clip.
// It runs only while someone looks at the window, at 24 pictures a second on a small canvas that the
// style sheet stretches; with "still", or when the system asks for less motion, it draws one picture.
(function () {
  var host = document.getElementById("scene");
  var look = { scene: "none" };
  var file = { stamp: "", url: "", kind: "" };
  var canvas = null;
  var frame = 0;
  var last = 0;
  var clock = 40;
  var working = false;
  var home = true;
  var quiet = window.matchMedia("(prefers-reduced-motion: reduce)");
  var SPEED = { still: 0, slow: 0.45, normal: 1, lively: 2 };
  var LONG = 640; // Pixels on the long side; more only costs.

  function colour(name) {
    var text = getComputedStyle(document.documentElement).getPropertyValue(name).trim();
    var n = parseInt(text.slice(1), 16) || 0;
    return [n >> 16 & 255, n >> 8 & 255, n & 255];
  }

  function rgba(c, alpha) {
    return "rgba(" + c[0] + "," + c[1] + "," + c[2] + "," + alpha.toFixed(3) + ")";
  }

  // The same scattered numbers at every start, so a still scene does not jump.
  function spread(i, salt) {
    var v = Math.sin(i * 127.1 + salt * 311.7) * 43758.5453;
    return v - Math.floor(v);
  }

  function blob(g, x, y, r, c, alpha) {
    var light = g.createRadialGradient(x, y, 0, x, y, r);
    light.addColorStop(0, rgba(c, alpha));
    light.addColorStop(0.5, rgba(c, alpha * 0.4));
    light.addColorStop(1, rgba(c, 0));
    g.fillStyle = light;
    g.fillRect(x - r, y - r, r * 2, r * 2);
  }

  var DRAW = {
    aurora: function (g, w, h, t, c) {
      var near = [c.accent, c.second, c.accent, c.third];
      near.forEach(function (one, i) {
        var x = w * (0.5 + 0.42 * Math.sin(t * 0.055 * (1 + i * 0.23) + i * 1.9));
        var y = h * (0.42 + 0.44 * Math.cos(t * 0.047 * (1 + i * 0.17) + i * 2.6));
        blob(g, x, y, w * (0.36 + 0.07 * Math.sin(t * 0.06 + i)), one, c.dark ? 0.5 : 0.42);
      });
    },
    stars: function (g, w, h, t, c) {
      blob(g, w * 0.76, h * 0.1, w * 0.55, c.accent, c.dark ? 0.2 : 0.18);
      for (var i = 0; i < 150; i += 1) {
        var deep = 0.25 + spread(i, 1) * 0.75;
        var x = (spread(i, 2) * w + t * deep * 1.6) % w;
        var y = spread(i, 3) * h;
        var shine = 0.45 + 0.55 * Math.sin(t * (0.5 + spread(i, 4)) + i);
        g.fillStyle = rgba(i % 9 ? c.text : c.accent, deep * (0.35 + 0.65 * Math.max(shine, 0)));
        g.beginPath();
        g.arc(x, y, 0.35 + deep * 0.85, 0, 7);
        g.fill();
      }
    },
    waves: function (g, w, h, t, c) {
      for (var i = 0; i < 5; i += 1) {
        g.beginPath();
        g.moveTo(0, h);
        for (var x = 0; x <= w + 8; x += 8) {
          var y = h * (0.56 + i * 0.095) + Math.sin(x * 0.011 + t * (0.2 + i * 0.05) + i * 1.3) * h * 0.05 +
            Math.sin(x * 0.0047 - t * 0.13 + i * 2.1) * h * 0.055;
          g.lineTo(x, y);
        }
        g.lineTo(w, h);
        g.closePath();
        g.fillStyle = rgba(i % 2 ? c.second : c.accent, c.dark ? 0.16 : 0.2);
        g.fill();
      }
    },
    rain: function (g, w, h, t, c) {
      blob(g, w * 0.5, h * 1.05, w * 0.6, c.accent, 0.28);
      g.lineWidth = 0.8;
      g.lineCap = "round";
      for (var i = 0; i < 120; i += 1) {
        var deep = 0.3 + spread(i, 5) * 0.7;
        var y = (spread(i, 6) * h * 1.2 + t * 95 * deep) % (h * 1.2) - h * 0.1;
        var x = spread(i, 7) * w * 1.1 - y * 0.08;
        g.strokeStyle = rgba(i % 7 ? c.text : c.accent, deep * 0.42);
        g.beginPath();
        g.moveTo(x, y);
        g.lineTo(x - 1.3 * deep, y + 13 * deep);
        g.stroke();
      }
    },
    fireflies: function (g, w, h, t, c) {
      blob(g, w * 0.2, h, w * 0.5, c.second, 0.26);
      for (var i = 0; i < 34; i += 1) {
        var x = w * (spread(i, 8) + 0.06 * Math.sin(t * 0.21 * (0.6 + spread(i, 9)) + i * 2));
        var y = h * (spread(i, 10) + 0.08 * Math.cos(t * 0.17 * (0.6 + spread(i, 11)) + i * 3));
        var glow = Math.max(0, Math.sin(t * (0.35 + spread(i, 12) * 0.6) + i * 1.7));
        blob(g, x, y, 9 + spread(i, 13) * 9, c.accent, glow * 0.85);
        blob(g, x, y, 2.6, c.text, glow * 0.9);
      }
    },
  };

  function paint() {
    draw(canvas, look.scene, clock);
  }

  function draw(sheet, name, when) {
    var g = sheet.getContext("2d");
    var accent = colour("--accent");
    var dark = document.documentElement.dataset.scheme !== "light";
    var turn = function (order) { return order.map(function (i) { return accent[i]; }); };
    var soft = function (one) { return one.map(function (v, i) { return Math.round(v * 0.55 + accent[i] * 0.45); }); };
    g.clearRect(0, 0, sheet.width, sheet.height);
    DRAW[name](g, sheet.width, sheet.height, when, {
      accent: accent, second: soft(turn([2, 0, 1])), third: soft(turn([1, 2, 0])), text: colour("--text"), dark: dark,
    });
  }

  function speed() {
    return quiet.matches ? 0 : SPEED[look.motion] === undefined ? 1 : SPEED[look.motion];
  }

  function seen() {
    return !document.hidden && document.hasFocus();
  }

  function step(now) {
    frame = 0;
    if (!canvas || !seen() || !speed()) {
      return;
    }
    if (now - last >= 41) {
      clock += Math.min((now - last) / 1000, 0.1) * speed() * (working ? 1.7 : 1);
      last = now;
      paint();
    }
    frame = requestAnimationFrame(step);
  }

  function go() {
    var clip = host.querySelector("video");
    if (clip) {
      if (seen() && speed()) {
        clip.playbackRate = speed();
        clip.play().catch(function () {});
      } else {
        clip.pause();
      }
    }
    if (canvas && !frame) {
      last = performance.now();
      frame = requestAnimationFrame(step);
    }
  }

  function size() {
    if (canvas) {
      var most = Math.max(window.innerWidth, window.innerHeight, 1);
      canvas.width = Math.round(window.innerWidth / most * LONG);
      canvas.height = Math.round(window.innerHeight / most * LONG);
      paint();
    }
  }

  function empty() {
    cancelAnimationFrame(frame);
    frame = 0;
    canvas = null;
    host.textContent = "";
  }

  function show() {
    empty();
    document.documentElement.toggleAttribute("data-picture", look.scene === "picture" && !!file.url);
    if (DRAW[look.scene]) {
      canvas = document.createElement("canvas");
      host.appendChild(canvas);
      size();
    } else if (look.scene === "picture" && file.url) {
      var clip = file.kind.indexOf("video/") === 0;
      var view = document.createElement(clip ? "video" : "img");
      if (clip) {
        view.muted = true;
        view.loop = true;
        view.playsInline = true;
      } else {
        view.alt = "";
      }
      view.src = file.url;
      host.appendChild(view);
    }
    go();
  }

  // The page cannot open files; Zoro hands the picture over in pieces.
  async function fetchFile(stamp) {
    file.stamp = stamp;
    var parts = [];
    var kind = "";
    var at = 0;
    for (;;) {
      var piece = await window.pywebview.api.background(at);
      if (file.stamp !== stamp) {
        return; // Another picture was chosen meanwhile.
      }
      if (!piece || !piece.data) {
        break;
      }
      kind = piece.kind;
      parts.push(Uint8Array.from(atob(piece.data), function (c) { return c.charCodeAt(0); }));
      at = piece.next;
      if (at >= piece.size) {
        break;
      }
    }
    if (file.url) {
      URL.revokeObjectURL(file.url);
    }
    file.kind = kind;
    file.url = parts.length ? URL.createObjectURL(new Blob(parts, { type: kind })) : "";
    show();
  }

  function veil() {
    var most = look.scene === "none" ? 0 : look.dim === undefined ? 55 : look.dim;
    // Behind a conversation there is more to read, so the background steps back further.
    host.style.setProperty("--veil", String((home ? most : Math.max(most, 82)) / 100));
    host.style.setProperty("--blur", (look.blur || 0) + "px");
  }

  function update(next, stamp) {
    var change = ["scene", "motion"].some(function (key) { return look[key] !== next[key]; });
    look = next;
    veil();
    if (look.scene === "picture" && stamp && stamp !== file.stamp && window.pywebview) {
      fetchFile(stamp);
    } else if (change) {
      show();
    } else if (canvas) {
      paint();
    }
  }

  window.addEventListener("resize", size);
  window.addEventListener("focus", go);
  window.addEventListener("blur", go);
  document.addEventListener("visibilitychange", go);
  quiet.addEventListener("change", go);

  window.ZoroScene = {
    update: update,
    // It moves a little faster while Zoro works: a sign from the corner of the eye.
    busy: function (on) { working = on; },
    place: function (atHome) {
      if (home !== atHome) {
        home = atHome;
        veil();
      }
    },
    sample: function (sheet, name) { draw(sheet, name, 46); },
  };
})();
