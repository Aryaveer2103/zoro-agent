"use strict";
// Settings, "Look" (D230): colours, type and background. Everything shows at once in the window
// behind the settings; every value is checked again in Python.
(function () {
  var SCHEMES = [
    ["zoro", "Zoro"], ["ember", "Ember"], ["ocean", "Ocean"], ["forest", "Forest"], ["plum", "Plum"], ["rose", "Rose"],
    ["sand", "Sand"], ["slate", "Slate"], ["midnight", "Midnight"], ["carbon", "Carbon"],
  ];
  var SCENES = [
    ["none", "None"], ["aurora", "Aurora"], ["stars", "Stars"], ["waves", "Waves"], ["rain", "Rain"], ["fireflies", "Fireflies"],
  ];
  var TOKEN = /^[a-z0-9-]{2,20}$/;
  var COLOUR = /^#[0-9a-f]{6}$/;
  var painted = [];

  // The colours Zoro computed for the person's own scheme or for their desktop's.
  function colours(sets) {
    var root = document.documentElement;
    painted.forEach(function (name) { root.style.removeProperty(name); });
    painted = [];
    var set = sets && sets[root.dataset.scheme === "light" ? "light" : "dark"];
    Object.keys(set || {}).forEach(function (name) {
      if (TOKEN.test(name) && COLOUR.test(set[name])) {
        root.style.setProperty("--" + name, set[name]);
        painted.push("--" + name);
      }
    });
  }

  function render(body, kit) {
    var h = kit.h;
    var now = kit.companion;
    var set = function (key, value) {
      return function () {
        var change = {};
        change[key] = value;
        kit.call("settings", change);
      };
    };
    var card = function (key, value, name, sample, chosen) {
      return h("button", { class: "look", type: "button", "aria-pressed": chosen ? "true" : "false", on: { click: set(key, value) } }, [
        sample, h("span", { text: name }),
      ]);
    };
    var dots = function (attrs, pair) {
      var sample = h("span", Object.assign({ class: "sample", "aria-hidden": "true" }, attrs), [h("i", {}), h("b", {})]);
      if (pair) {
        sample.style.setProperty("--bg", pair[0]);
        sample.style.setProperty("--accent", pair[1]);
        sample.style.setProperty("--surface-3", pair[0]);
      }
      return sample;
    };
    var slider = function (key, least, most, step, unit, label) {
      var words = h("output", { class: "help", text: now[key] + unit });
      var input = h("input", { class: "slider", type: "range", min: least, max: most, step: step, value: now[key], "aria-label": label });
      input.addEventListener("input", function () { words.textContent = input.value + unit; });
      input.addEventListener("change", function () { set(key, Number(input.value))(); });
      return h("div", { class: "slide" }, [input, words]);
    };

    body.appendChild(h("h3", { text: "Look" }));
    var schemes = SCHEMES.map(function (one) {
      return card("palette", one[0], one[1], dots({ "data-sample": one[0] }), now.palette === one[0]);
    });
    if (kit.look.desktop) {
      schemes.push(card("palette", "desktop", "My desktop", dots({}, kit.look.desktop), now.palette === "desktop"));
    }
    schemes.push(card("palette", "own", "My own", dots({}, [now.own_base, now.own_accent]), now.palette === "own"));
    kit.field("Colours", h("div", { class: "looks", role: "group", "aria-label": "Colours" }, schemes));
    if (now.palette === "own") {
      var pick = function (key, name) {
        var input = h("input", { type: "color", class: "well", value: now[key], id: "look-" + key });
        input.addEventListener("change", function () { set(key, input.value.toLowerCase())(); });
        return h("label", { class: "pickcolour", for: "look-" + key }, [input, h("span", { text: name })]);
      };
      kit.field("Your two colours", h("div", { class: "pickcolours" }, [pick("own_base", "Background"), pick("own_accent", "Accent")]),
        "Zoro works out all the other shades, so every word stays readable.");
    }
    kit.field("Light or dark", kit.segmented("theme", ["system", "light", "dark"], now.theme, ["Like the system", "Light", "Dark"]));

    var scenes = SCENES.map(function (one) {
      var sample = one[0] === "none" ? h("span", { class: "sample", "aria-hidden": "true" }) : h("canvas", { class: "sample", width: 168, height: 104, "data-scene": one[0], "aria-hidden": "true" });
      return card("scene", one[0], one[1], sample, now.scene === one[0]);
    });
    if (kit.look.background) {
      scenes.push(card("scene", "picture", "My picture", h("span", { class: "sample", "aria-hidden": "true", text: "★" }), now.scene === "picture"));
    }
    kit.field("Background", h("div", { class: "looks", role: "group", "aria-label": "Background" }, scenes));
    var act = function (text, action) {
      return kit.button(text, function () { kit.call("look", action); });
    };
    body.appendChild(h("div", { class: "field" }, [
      h("div", { class: "task-controls" }, [
        act("Choose a picture or clip…", "picture"),
        kit.look.wallpaper ? act("Use my wallpaper", "wallpaper") : null,
        kit.look.background ? act("Remove it", "no_picture") : null,
      ]),
      h("p", { class: "help", text: "PNG, JPG, WebP, GIF, MP4 or WebM, up to 60 MB. It stays on this computer." }),
    ]));
    if (now.scene !== "none") {
      kit.field("Movement", kit.segmented("motion", ["still", "slow", "normal", "lively"], now.motion, ["Still", "Slow", "Normal", "Lively"]), "It rests whenever you are in another window.");
      kit.field("How far it steps back", slider("dim", 20, 95, 5, " %", "How far the background steps back"));
      kit.field("Blur", slider("blur", 0, 40, 2, " px", "Blur of the background"));
    }

    kit.field("Type", kit.segmented("font", ["zoro", "crisp", "friendly", "system"], now.font, ["Warm", "Crisp", "Friendly", "My system's"]));
    kit.field("Size of the words", slider("text_size", 85, 130, 5, " %", "Size of the words"));
    var person = h("input", { class: "input", id: "set-person", maxlength: "24", value: now.person, placeholder: "Your first name" });
    person.addEventListener("change", function () { set("person", person.value.trim())(); });
    kit.field("What Zoro calls you", person, "Only for the greeting. Leave it empty for none.");
    body.appendChild(h("div", { class: "field" }, [
      h("span", { class: "label", text: "Share this look" }),
      h("div", { class: "task-controls" }, [act("Save as a file…", "save"), act("Open a look…", "open")]),
      h("p", { class: "help", text: "A look is a small file with colours and choices, nothing else." }),
    ]));
    samples(body);
  }

  // The little pictures show the real scenes in the colours of the moment.
  function samples(body) {
    Array.prototype.forEach.call(body.querySelectorAll("canvas[data-scene]"), function (canvas) {
      window.ZoroScene.sample(canvas, canvas.dataset.scene);
    });
  }

  window.ZoroLooks = { render: render, colours: colours };
})();
