"use strict";
// The window (D165): one conversation, and beside it what Zoro is doing. Python never sends data into the page: it only calls
// window.zoroWake(), and the page pulls events and the view through the bridge. All text is set
// with textContent (model replies go through md.js, which also builds DOM nodes only).
// Approve and deny are reachable only from the card's buttons and keys (D19-D20); voice can
// never approve. Every other control calls one validated bridge function.
(function () {
  var MAX_ITEMS = 500;
  var MAX_TURNS = 50;
  var HISTORY_LIMIT = 50;
  var TOAST_MS = 3200;
  var lastSeq = 0;
  var pulling = false;
  var again = false;
  var view = {};
  var running = false;
  var takeOver = "none";
  var cardId = null;
  var cardShownAt = 0;
  var armingMs = 600;
  var heardId = -1; // -1 until the first view: an old transcript is never submitted.
  var permission = "ask"; // For the next task only; it goes back to asking after every send.
  var rehearse = false;
  var muted = false;
  var wakeOn = false;
  var mode = "chat";
  var companion = { name: "Zoro", palette: "zoro", scene: "none", style: "friendly", language: "en", theme: "system", onboarded: true };
  var turns = [];
  var current = null;
  var resultSignature = "";
  var history = [];
  var historyAt = -1;
  var transientUntil = 0;
  var transientState = "";
  var toastId = 0;
  var toastTimer = null;
  var markTimer = null;
  var onboardingOpen = false;
  var onboardingSeen = false;
  var metrics = { menuOpen: [], firstView: null };
  window.zoroMetrics = metrics;

  function el(id) {
    return document.getElementById(id);
  }

  function api() {
    return window.pywebview && window.pywebview.api;
  }

  function call(name) {
    var bridge = api();
    if (!bridge || !bridge[name]) {
      return null;
    }
    var args = Array.prototype.slice.call(arguments, 1);
    var result = bridge[name].apply(bridge, args);
    if (result && result.then) {
      result.then(pull, function () {});
    }
    return result;
  }

  function h(tag, attrs, children) {
    var node = document.createElement(tag);
    Object.keys(attrs || {}).forEach(function (key) {
      var value = attrs[key];
      if (key === "text") {
        node.textContent = named(value);
      } else if (key === "on") {
        Object.keys(value).forEach(function (event) {
          node.addEventListener(event, value[event]);
        });
      } else if (key === "class") {
        node.className = value;
      } else if (value === true) {
        node.setAttribute(key, "");
      } else if (value !== false && value !== null && value !== undefined) {
        node.setAttribute(key, String(value));
      }
    });
    (children || []).forEach(function (child) {
      if (child) {
        node.appendChild(typeof child === "string" ? document.createTextNode(named(child)) : child);
      }
    });
    return node;
  }

  function clear(node) {
    while (node.firstChild) {
      node.removeChild(node.firstChild);
    }
    return node;
  }

  function textOf(value, node) {
    // Unicode and control escaping for every untrusted string shown outside Markdown.
    clear(node);
    window.ZoroMarkdown.visible(String(value || ""), node);
    return node;
  }

  // Values on a card come as JSON text, so that no character can hide. Where every character is a
  // plain visible one there is nothing to hide, and the value stands there as it is: people must be
  // able to read what they agree to. Anything else keeps its escapes, also a word that mixes
  // alphabets, because then two different letters can look the same.
  var PLAIN = /^[\p{L}\p{M}\p{N}\p{P}\p{S} ]+$/u;
  var ALPHABETS = [/\p{Script=Latin}/u, /\p{Script=Cyrillic}/u, /\p{Script=Greek}/u];
  function readable(value) {
    var text;
    if (typeof value !== "string" || value[0] !== '"') { return value; }
    try { text = JSON.parse(value); } catch (e) { return value; }
    if (typeof text !== "string" || !PLAIN.test(text) || text !== text.trim() || / {2}/.test(text)) { return value; }
    var mixed = text.split(/[^\p{L}\p{M}\p{N}]+/u).some(function (word) {
      return ALPHABETS.filter(function (one) { return one.test(word); }).length > 1;
    });
    return mixed ? value : text;
  }

  // "… " begins the rest of a line that was cut only because it was long (tools/base.py, _PART).
  var PART = 160;
  function wholeLines(lines) {
    var out = [];
    var full = false;
    lines.forEach(function (line) {
      var text = null;
      try { text = JSON.parse(line); } catch (e) { text = null; }
      var goesOn = full && typeof text === "string" && text.slice(0, 2) === "… ";
      if (goesOn) {
        out[out.length - 1] = JSON.stringify(JSON.parse(out[out.length - 1]) + text.slice(2));
      } else {
        out.push(line);
      }
      full = typeof text === "string" && Array.from(text).length === PART + (goesOn ? 2 : 0);
    });
    return out;
  }


  // ---------------------------------------------------------------- Pull and render

  function pull() {
    var bridge = api();
    if (!bridge) {
      return;
    }
    if (pulling) {
      again = true;
      return;
    }
    pulling = true;
    bridge
      .events(lastSeq)
      .then(render, function () {})
      .then(function () {
        pulling = false;
        if (again) {
          again = false;
          pull();
        }
      });
  }

  function render(data) {
    if (!data) {
      return;
    }
    var list = el("activity");
    data.events.forEach(function (event) {
      if (event.seq <= lastSeq) {
        return;
      }
      var previous = list.lastElementChild;
      var waiting = event.kind === "model_rate_limited";
      var item = waiting && previous && previous.dataset.wait ? previous : document.createElement("li");
      if (waiting) item.dataset.wait = "yes";
      item.className = "kind-" + event.kind.replace(/[^a-z]+/g, "-");
      item.textContent = event.time + " " + (waiting ? "" : event.kind + ": ") + event.text;
      if (item !== previous) list.appendChild(item);
      lastSeq = event.seq;
    });
    while (list.childElementCount > MAX_ITEMS) {
      list.removeChild(list.firstElementChild);
    }
    list.scrollTop = list.scrollHeight;
    show(data.view || {});
    if (metrics.firstView === null) {
      metrics.firstView = performance.now();
    }
  }

  function show(next) {
    view = next;
    rename(view.product);
    running = !!view.running;
    el("lesson").hidden = running || !view.memory || !view.memory.on;
    el("teach").textContent = view.teaching ? "Finish teaching" : "Teach me";
    el("lesson-state").textContent = view.teaching
      ? "Watching this page. Finish here before starting another task."
      : "Show me a search or filter on a home page. Skip sign-in and purchases. Typed text stays out of the skill.";
    if (!view.memory || !view.memory.offer) el("lesson-review").hidden = true;
    if (view.companion) {
      applyCompanion(view.companion);
    }
    showModels(view.models, view.switching_model);
    // Before the cards, which move the focus into the dock.
    var open = !!(view.approval || (view.memory && view.memory.decision));
    el("dock").toggleAttribute("data-asking", open);
    el("dock").hidden = mode !== "chat" && !open;
    showCard(view.approval);
    showVoice(view.voice);
    showTakeOver();
    renderOffer();
    showChat();
    showSide();
    showToast(view.toast);
    window.ZoroMemory.update(view);
    window.ZoroAutonomy.update(view);
    window.ZoroKnights.update(view);
    el("tab-knights").hidden = !(view.knights && view.knights.ready);
    window.ZoroJobs.update(view);
    showState();
    if (!open && takeOver !== "active") {
      grown = false;
    } else if (!grown) {
      grown = true; // Once per question: every bridge call pulls a view again.
      leaveQuickBar();
    }
    el("cancel").hidden = !running;
    el("send").hidden = running && !roomForAJob();
    el("send").setAttribute("aria-label", running ? "Start it as another job" : "Send");
    el("command").placeholder = named(running && roomForAJob() ? "Another job to run beside this one" : "Tell me what to do");
    el("take-over").disabled = !running || takeOver !== "none";
    if (settingsOpen) {
      renderSettings();
    }
    if (view.companion && !view.companion.onboarded && !onboardingSeen && view.ready) {
      onboardingSeen = true;
      openOnboarding();
    }
    if (onboardingOpen) {
      refreshOnboarding();
    }
  }

  // The product's name is one constant in Python (zoro.product); the page's own words follow it.
  var product = "Zoro";

  function named(text) {
    return product === "Zoro" ? text : String(text).replace(/\bZoro\b/g, product);
  }

  function rename(next) {
    if (!next || next === product) {
      return;
    }
    product = next;
    document.title = next;
    var walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
    while (walker.nextNode()) {
      walker.currentNode.nodeValue = named(walker.currentNode.nodeValue);
    }
  }

  // ---------------------------------------------------------------- Companion and theme

  var schemeQuery = window.matchMedia ? window.matchMedia("(prefers-color-scheme: dark)") : null;

  function applyScheme() {
    var theme = companion.theme;
    var dark = theme === "dark" || (theme === "system" && schemeQuery && schemeQuery.matches);
    document.documentElement.dataset.scheme = dark ? "dark" : "light";
  }
  if (schemeQuery && schemeQuery.addEventListener) {
    schemeQuery.addEventListener("change", function () { applyCompanion(companion); });
  }

  function applyCompanion(next) {
    companion = next;
    var root = document.documentElement;
    // The computed schemes lie over the basic one, so there is always a complete set of colours.
    root.dataset.palette = next.palette === "own" || next.palette === "desktop" ? "zoro" : next.palette || "zoro";
    root.dataset.font = next.font || "zoro";
    root.style.setProperty("--zoom", String((next.text_size || 100) / 100));
    applyScheme();
    window.ZoroLooks.colours(view.look && view.look.colours);
    window.ZoroScene.update(next, (view.look || {}).background);
    greet();
    el("companion-name").textContent = next.name;
    document.title = next.name;
  }

  // A plain hello by the clock, with the person's name only when they gave one in Settings.
  function greet() {
    var hour = new Date().getHours();
    var part = hour < 5 ? "Still up" : hour < 12 ? "Good morning" : hour < 18 ? "Good afternoon" : "Good evening";
    el("greeting").textContent = part + (companion.person ? ", " + companion.person : "") + (hour < 5 ? "?" : "");
  }

  function asking() {
    return cardId !== null || window.ZoroMemory.decisionOpen();
  }

  function hinglish() {
    return companion.language === "hi-en";
  }

  // ---------------------------------------------------------------- What Zoro is doing (real state only)

  var IDLE_WORDS = "Ready";

  function showState() {
    var voice = view.voice || {};
    var steps = view.steps || [];
    var last = steps.length ? steps[steps.length - 1].text : "";
    var now = performance.now();
    var state;
    var words;
    if (takeOver === "active") {
      state = "take_over";
      words = "You're in control";
    } else if (asking()) {
      state = "waiting";
      words = "Waiting for you";
    } else if (voice.mic === "listening") {
      state = "listening";
      words = "Listening";
    } else if (voice.speaking) {
      state = "speaking";
      words = running ? last : "Speaking. Esc stops it";
    } else if (running) {
      state = view.phase === "working" ? "working" : "thinking";
      words = last || "Working";
    } else if (voice.decoding || view.switching_model || view.signing_in) {
      state = "thinking";
      words = view.signing_in ? "Finish the sign-in in your browser" : view.switching_model ? "Switching model" : "Getting that down";
    } else if (now < transientUntil) {
      state = transientState;
      words = transientState === "done" ? "Done" : "Stopped";
    } else {
      state = voice.muted ? "muted" : "idle";
      words = !view.ready ? "Starting" : voice.muted ? "Ready. The microphone is muted" : IDLE_WORDS;
    }
    window.ZoroMark.setState(state);
    window.ZoroMark.setLevel(voice.mic === "listening" ? voice.level || 0 : 0);
    window.ZoroMark.speak(voice.speaking ? voice.speech : null);
    el("app").toggleAttribute("data-live", running || asking() || takeOver === "active");
    el("app").toggleAttribute("data-home", mode === "chat" && !turns.length && !asking() && !running);
    window.ZoroScene.place(el("app").hasAttribute("data-home"));
    window.ZoroScene.busy(running);
    showSideWhenUseful();
    clear(el("state-text")).appendChild(document.createTextNode(words));
    clearTimeout(markTimer); // "Done" ends by itself, not only on the next view.
    markTimer = !running && now < transientUntil ? setTimeout(showState, transientUntil - now) : null;
  }

  // ---------------------------------------------------------------- Modes

  var MODES = ["chat", "memory", "autonomy", "knights"];

  function setMode(next) {
    if (MODES.indexOf(next) < 0 || next === mode || el("tab-" + next).hidden) {
      return;
    }
    mode = next;
    MODES.forEach(function (name) {
      var panel = el("view-" + name);
      var tab = el("tab-" + name);
      var active = name === next;
      tab.setAttribute("aria-selected", active ? "true" : "false");
      tab.tabIndex = active ? 0 : -1;
      if (active) {
        panel.hidden = false;
        panel.setAttribute("data-entering", "");
        panel.addEventListener(
          "animationend",
          function () {
            panel.removeAttribute("data-entering");
          },
          { once: true }
        );
      } else {
        panel.hidden = true;
      }
    });
    showState();
    el("dock").hidden = next !== "chat" && !asking();
    if (next === "chat") {
      el("command").focus();
    }
    if (next === "memory") {
      window.ZoroMemory.show();
    }
    if (next === "autonomy") {
      window.ZoroAutonomy.show();
    }
    if (next === "knights") {
      window.ZoroKnights.show();
    }
  }

  Array.prototype.forEach.call(document.querySelectorAll(".tab[data-mode]"), function (tab) {
    tab.addEventListener("click", function () {
      setMode(tab.dataset.mode);
    });
    tab.addEventListener("keydown", function (event) {
      var index = MODES.indexOf(tab.dataset.mode);
      if (/^Arrow(Up|Down|Left|Right)$/.test(event.key)) {
        event.preventDefault();
        var step = event.key === "ArrowRight" || event.key === "ArrowDown" ? 1 : MODES.length - 1;
        var target = MODES[(index + step) % MODES.length];
        setMode(target);
        el("tab-" + target).focus();
      }
    });
  });

  // ---------------------------------------------------------------- Nothing said yet

  var SUGGESTIONS = [
    { name: "Tidy my downloads", text: "Sort my Downloads folder by file type", note: "asks for the folder, then asks before moving", icon: "M3 6.500A1.5 1.5 0 0 1 4.5 5H8l1.8 2h5.700A1.5 1.5 0 0 1 17 8.500v6a1.5 1.5 0 0 1-1.5 1.500h-11A1.5 1.5 0 0 1 3 14.500z" },
    { name: "Look something up", text: "Find the opening hours of the British Museum", note: "reads the web", icon: "M9 3.500a5.5 5.5 0 1 0 .01 0zM13 13l4 4" },
    { name: "Show me around", text: "What can you do on this computer?", note: "just an answer", icon: "M10 3l1.7 4.600L16.5 9.300l-4.8 1.700L10 15.700l-1.7-4.700L3.5 9.300l4.8-1.700z" },
  ];

  // Persona may mention only what is really stored, usable and in scope (PERSONA.md rule 4);
  // each line says how Zoro knows it and opens its source.
  function showRemembered() {
    var items = (view.memory && view.memory.remembered) || [];
    var panel = el("remembered-panel");
    panel.hidden = items.length === 0;
    el("remembered-title").textContent = hinglish() ? "Mujhe yaad hai" : "I remember";
    var list = el("remembered-list");
    clear(list);
    items.forEach(function (item) {
      list.appendChild(
        h("li", { "data-id": item.id }, [
          textOf(item.text, h("span", { class: "remembered-text" })),
          h("small", { class: "mmeta", text: item.by + " · " + item.date }),
          h("button", {
            class: "link-button",
            type: "button",
            text: hinglish() ? "Kahan se?" : "Where from?",
            on: {
              click: function () {
                window.ZoroMemory.openMemory(item.id);
              },
            },
          }),
        ])
      );
    });
  }

  function icon(path) {
    var svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
    svg.setAttribute("class", "icon");
    svg.setAttribute("viewBox", "0 0 20 20");
    svg.setAttribute("aria-hidden", "true");
    var line = document.createElementNS("http://www.w3.org/2000/svg", "path");
    line.setAttribute("d", path);
    svg.appendChild(line);
    return svg;
  }

  function renderSuggestions() {
    var box = clear(el("suggestions"));
    SUGGESTIONS.forEach(function (item) {
      box.appendChild(
        h("li", {}, [
          h("button", { class: "start", type: "button", title: item.text, on: { click: function () { fillComposer(item.text); } } }, [
            icon(item.icon),
            h("span", { text: item.name }),
            h("small", { text: item.note }),
          ]),
        ])
      );
    });
  }

  // D231: offered once, on the empty start screen. Zoro stays there only after a yes.
  function renderOffer() {
    var box = el("offer");
    var show = !!(view.pet && view.pet.available) && companion.widget === "ask";
    if (box.hidden !== show) {
      return; // Already as it should be.
    }
    clear(box).hidden = !show;
    if (!show) {
      return;
    }
    var answer = function (text, value, look) {
      return h("button", { class: look, type: "button", text: text, on: { click: function () { call("settings", { widget: value }); } } });
    };
    box.appendChild(h("div", {}, [
      h("strong", { text: "Shall I stay on your desktop too?" }),
      h("p", { class: "help", text: "Click me there, say what to do in the window in front, and leave the rest to me." }),
    ]));
    box.appendChild(h("div", { class: "task-controls" }, [answer("Yes, stay", "on", "primary"), answer("Not now", "off", "icon-button")]));
  }

  // ---------------------------------------------------------------- The conversation

  function stepItem(step, live) {
    var item = h("li", { class: "step", "data-kind": step.kind });
    if (live && running) {
      item.setAttribute("data-live", "");
    }
    item.appendChild(document.createTextNode(step.text));
    return item;
  }

  function startTurn(text) {
    current = { user: text, steps: [], writing: "", result: null };
    turns.push(current);
    if (turns.length > MAX_TURNS) {
      turns.shift();
    }
  }

  function showChat() {
    var result = view.result;
    var signature = result ? JSON.stringify(result) : "";
    if (current && running) {
      current.steps = view.steps || [];
      current.writing = view.writing || "";
    }
    var shown = turns[turns.length - 1];
    if (result && result.rewound && !running && !current && shown && shown.result && signature !== resultSignature &&
        shown.result.receipt && result.receipt && shown.result.receipt.task_id === result.receipt.task_id) {
      resultSignature = signature; // Taken back: the same answer with new facts, not a new one.
      shown.result = result;
    } else if (result && signature !== resultSignature && !running) {
      resultSignature = signature;
      if (!current) {
        startTurn(view.goal || "");
      }
      current.steps = view.steps || [];
      current.writing = "";
      current.result = result;
      current = null;
      transientState = result.status === "completed" ? "done" : result.status === "cancelled" ? "idle" : "error";
      transientUntil = performance.now() + (transientState === "done" ? 2400 : 6000);
      el("announce").textContent = result.line || "";
    }
    renderThread();
  }

  var threadSignature = "";

  function renderThread() {
    var offered = view.memory && view.memory.offer ? view.memory.offer.name : "";
    var canCorrect = !!(view.memory && view.memory.on);
    var signature = JSON.stringify(turns) + running + companion.name + companion.language + offered + canCorrect;
    if (signature === threadSignature) {
      return;
    }
    threadSignature = signature;
    el("open").hidden = turns.length > 0;
    var panel = el("view-chat");
    var follows = panel.scrollHeight - panel.scrollTop - panel.clientHeight < 80;
    var thread = clear(el("thread"));
    turns.forEach(function (turn, index) {
      var last = index === turns.length - 1;
      var block = h("article", { class: "turn", "data-open": turn === current });
      if (turn.user) {
        block.appendChild(textOf(turn.user, h("h2", { class: "said" })));
      }
      if (turn.steps.length) {
        block.appendChild(stepsOf(turn));
      }
      if (turn.writing) {
        var draft = h("div", { class: "answer md", "data-writing": true });
        window.ZoroMarkdown.render(turn.writing, draft);
        block.appendChild(draft);
        block.appendChild(h("p", { class: "not-checked", text: "Still writing. I check it before I finish." }));
      }
      if (turn.result) {
        showResult(turn, block, last, offered, canCorrect);
      }
      thread.appendChild(block);
    });
    if (follows || (current && !current.steps.length)) {
      panel.scrollTop = panel.scrollHeight;
    }
  }

  // While a task runs its last steps are on the line; afterwards they fold into one row.
  function stepsOf(turn) {
    var open = turn === current;
    var list = h("ol", { class: "steps", "aria-label": "Steps" });
    (open ? turn.steps.slice(-4) : turn.steps).forEach(function (step, i, shown) {
      list.appendChild(stepItem(step, open && i === shown.length - 1));
    });
    if (open) {
      return list;
    }
    var did = turn.steps.filter(function (step) { return step.kind === "act"; }).length;
    if (!did) {
      return h("span");
    }
    return h("details", { class: "did" }, [h("summary", { text: did === 1 ? "1 step" : did + " steps" }), list]);
  }

  function showResult(turn, block, last, offered, canCorrect) {
    var result = turn.result;
    var answer = h("div", { class: "answer" });
    if (result.answer) {
      answer.classList.add("md");
      window.ZoroMarkdown.render(result.answer, answer);
      block.appendChild(answer);
      block.appendChild(h("p", { class: "result-line", "data-status": result.status, text: result.line || "" }));
    } else {
      block.appendChild(h("p", { class: "result-line", "data-status": result.status, text: result.line || "" }));
      if (result.status !== "completed") {
        block.appendChild(textOf(result.text, h("p", { class: "empty" })));
      }
    }
    if (result.unchecked && last && !running) {
      block.appendChild(h("button", {
        class: "link-button",
        id: "check-it",
        type: "button",
        text: "Check it",
        on: { click: function () { submitText("Check this with tools and cite what you find: " + turn.goal); } },
      }));
    }
    var allBack = result.rewound && !result.rewound.left.length;
    (allBack ? [] : result.files || []).forEach(function (file) {
      var card = h("div", { class: "file-card" }, [h("p", { text: file.line })]);
      if (file.undoable && last && !result.rewound) {
        card.appendChild(h("button", { class: "link-button", type: "button", text: "Undo", on: { click: undoLast } }));
      }
      block.appendChild(card);
    });
    var offer = view.memory && view.memory.offer;
    if (offered && last && result.status === "completed" && (offer.times === undefined || offer.times >= 3)) {
      block.appendChild(offerCard(view.memory.offer));
    }
    if (canCorrect && !running && last && result.status !== "cancelled") {
      block.appendChild(correctionRow());
    }
  }

  // "No, put invoices in Finance." Typed here, read into one exact change and shown on a card;
  // nothing is stored or re-run until the person answers it (D94).
  function correctionRow() {
    var row = h("div", { class: "correction", id: "correction" });
    var open = h("button", {
      class: "link-button",
      type: "button",
      text: hinglish() ? "Yeh sahi nahi hai…" : "That's not right…",
      on: {
        click: function () {
          clear(row);
          var input = h("input", {
            class: "input",
            id: "correction-text",
            maxlength: "300",
            "aria-label": hinglish() ? "Sudhaar" : "Your correction",
            placeholder: hinglish() ? "Jaise: Invoices ko Finance mein rakho" : "For example: put invoices in Finance",
          });
          var send = function () {
            var text = input.value.trim();
            if (!text) {
              return;
            }
            api().memory("correct", { text: text }).then(function (answer) {
              if (answer && !answer.ok) {
                toast(answer.error || "That did not work");
              } else {
                input.value = "";
              }
            });
          };
          input.addEventListener("keydown", function (event) {
            if (event.key === "Enter") {
              event.preventDefault();
              event.stopPropagation();
              send();
            }
          });
          row.appendChild(input);
          row.appendChild(h("button", { class: "icon-button", type: "button", id: "correction-send", text: hinglish() ? "Bhejo" : "Check it", on: { click: send } }));
          input.focus();
        },
      },
    });
    row.appendChild(open);
    return row;
  }

  // After a successful multi-step task Zoro only *offers* to remember it; saving needs a card.
  function lessonRequest(action, params) {
    return api().memory(action, params).then(function (answer) {
      if (!answer || !answer.ok) {
        toast((answer && answer.error) || "I couldn't learn that step");
        return;
      }
      pull();
      return answer.data;
    });
  }

  el("teach").addEventListener("click", function () {
    lessonRequest(view.teaching ? "skill.finish" : "skill.teach", {}).then(function (draft) {
      if (!draft || !draft.steps) return;
      el("lesson-name").value = draft.name;
      var list = el("lesson-steps");
      list.textContent = "";
      draft.steps.forEach(function (step) {
        list.appendChild(h("li", { text: step }));
      });
      el("lesson-review").hidden = false;
      el("lesson-trim").disabled = list.children.length <= 1;
    });
  });
  el("lesson-trim").addEventListener("click", function () {
    var list = el("lesson-steps");
    if (list.children.length > 1) list.removeChild(list.lastElementChild);
    this.disabled = list.children.length <= 1;
  });
  el("lesson-save").addEventListener("click", function () {
    lessonRequest("skill.review", {
      name: el("lesson-name").value,
      count: el("lesson-steps").children.length
    });
  });
  el("lesson-dismiss").addEventListener("click", function () {
    lessonRequest("skill.dismiss", {});
  });

  function offerCard(offer) {
    return h("div", { class: "file-card", id: "offer-card" }, [
      h("p", {
        text: hinglish()
          ? "Main ise skill ke roop mein yaad rakh sakta hoon. Yeh sirf ek plan hai, permission nahi."
          : (offer.times >= 3 ? "I have done this " + offer.times + " times. " : "") +
            "I can remember how I did this, as a skill you can run again" +
            (offer.phrases && offer.phrases.length ? " by saying the same sentence, without a model" : "") +
            ". It's a plan, not a permission: I'll ask before every write.",
      }),
      h("button", {
        class: "link-button",
        type: "button",
        text: hinglish() ? "Dekho aur save karo…" : "Review and save…",
        on: {
          click: function () {
            api().memory("skill.propose", {}).then(function (answer) {
              if (answer && !answer.ok) {
                toast(answer.error || "That did not work");
              }
            });
          },
        },
      }),
      h("button", {
        class: "link-button",
        type: "button",
        text: hinglish() ? "Abhi nahi" : "Not now",
        on: {
          click: function () {
            api().memory("skill.dismiss", {}).then(pull);
          },
        },
      }),
    ]);
  }

  // ---------------------------------------------------------------- The side: now, receipt, earlier

  var PERMISSIONS = [
    { id: "ask", name: "Asks first", note: "Every change waits for your yes." },
    { id: "autopilot", name: "Files on its own", note: "Changes files in your chosen folder without asking. You can rewind all of it." },
    { id: "full", name: "Files and isolated shell", note: "Web pages can send information as soon as a field changes. I’ll ask before typing, choosing or clicking." },
  ];
  var PLACES = { page: "Page", app: "App", file: "File" };

  function permissionOf(id) {
    return PERMISSIONS.filter(function (item) { return item.id === id; })[0] || PERMISSIONS[0];
  }

  function pair(name, value, extra) {
    return h("div", {}, [h("dt", { text: name }), value, extra || null]);
  }

  function showSide() {
    var task = view.task;
    el("now").hidden = !running;
    el("now-empty").hidden = running;
    if (running) {
      textOf(view.goal || "", el("work-goal"));
      var steps = clear(el("work-steps"));
      (view.steps || []).slice(-10).forEach(function (step, index, list) {
        steps.appendChild(stepItem(step, index === list.length - 1));
      });
      var facts = clear(el("work-facts"));
      if (view.place) {
        facts.appendChild(pair(PLACES[view.place.kind] || "Where", textOf(view.place.text, h("dd", { class: "mono" }))));
      }
      if (task) {
        var words = permissionOf(task.mode).name;
        if (task.mode !== "ask") {
          words += task.left_s !== null ? ", " + Math.max(1, Math.ceil(task.left_s / 60)) + " min left" : "";
          words += task.covered ? ", " + task.covered + " done so far" : "";
        }
        facts.appendChild(pair("Permission", h("dd", { text: words })));
        var fuel = task.fuel;
        var bar = h("i");
        bar.style.transform = "scaleX(" + Math.min(1, fuel.used / Math.max(1, fuel.limit)) + ")";
        facts.appendChild(
          pair("Budget", h("dd", { text: fuel.used.toLocaleString("en") + " of " + fuel.limit.toLocaleString("en") + " tokens, " + fuel.calls + " model calls" }), h("div", { class: "meter" }, [bar]))
        );
      }
    }
    // Phase 9 (D119): the route and the task budget, only when routing was configured.
    var route = el("work-route");
    route.textContent = view.routing ? view.routing.line : "";
    route.hidden = !view.routing;
    el("ask-again").hidden = !running || !task || task.mode === "ask";
    showReceipt();
    showRemembered();
    var done = clear(el("done-list"));
    var recent = view.recent || [];
    el("done-empty").hidden = recent.length > 0;
    el("earlier").hidden = recent.length === 0;
    recent.forEach(function (item) {
      done.appendChild(h("li", { "data-status": item.status }, [h("time", { text: item.time }), textOf(item.goal, h("span"))]));
    });
    var rows = view.history || [];
    el("history").hidden = rows.length === 0;
    el("history-empty").hidden = rows.length > 0;
    el("undo-last").hidden = rows.length === 0;
    var body = clear(el("history-body"));
    rows.slice(0, 12).forEach(function (row) {
      body.appendChild(
        h("tr", {}, [
          h("td", { text: String(row.sequence) }),
          h("td", { text: row.tool }),
          h("td", { text: row.time ? row.time.slice(11, 16) : "" }),
          h("td", { text: row.status }),
        ])
      );
    });
    el("grant-text").textContent = !view.grant
      ? "I can't read any folder yet."
      : view.grant_change
        ? view.grant + ": I can read it and change files, until you quit."
        : view.grant + ": I can read it until you quit. I can't change anything in it.";
    el("read-folder").hidden = !!view.grant;
    el("read-folder").disabled = running;
    el("change-folder").hidden = !!view.grant_change;
    el("change-folder").disabled = running;
    el("change-folder").textContent = view.grant ? "Let me change files here too…" : "Let me change files in a folder…";
  }

  // What was really done, with its proof; what was not; what it cost (D156). Facts from the core.
  function showReceipt() {
    var result = running ? null : view.result;
    var receipt = result && result.receipt;
    el("receipt").hidden = !receipt;
    if (!receipt) {
      return;
    }
    var body = clear(el("receipt-body"));
    var list = h("ul", { class: "proofs" });
    var add = function (kind, text, small) {
      list.appendChild(h("li", { "data-kind": kind }, [h("div", {}, [textOf(text, h("span")), small ? textOf(small, h("small")) : null])]));
    };
    receipt.done.forEach(function (item) { add("done", item[0], item[1]); });
    receipt.refused.forEach(function (item) { add("open", "Not done: " + item); });
    receipt.not_checked.forEach(function (item) { add("open", "Not checked: " + item); });
    receipt.cannot_rewind.forEach(function (item) { add("fixed", "Can't be undone: " + item); });
    receipt.handovers.forEach(function (item) { add("open", "Changed model: " + item); });
    if (!list.childElementCount) {
      add("done", "Nothing was changed", receipt.looked);
    }
    body.appendChild(list);
    var spent = Math.round(receipt.seconds) + " s of work";
    spent += receipt.waited >= 1 ? ", " + Math.round(receipt.waited) + " s waiting for you" : "";
    body.appendChild(h("p", { class: "help", text: spent + ". " + receipt.model_calls + " model calls, " + (receipt.tokens === "UNKNOWN" ? "unknown" : receipt.tokens) + " tokens, " + (receipt.cost === "UNKNOWN" ? "cost not reported" : receipt.cost) + "." }));
    var back = result.rewound;
    if (back) {
      body.appendChild(h("p", { class: "help", text: back.left.length ? back.done.length + " taken back; " + back.left.length + " could not be." : "Everything was taken back." }));
      back.left.forEach(function (item) {
        body.appendChild(textOf(Array.isArray(item) ? item.join(": ") : item, h("p", { class: "help" })));
      });
    } else if (receipt.can_rewind.length) {
      body.appendChild(
        h("button", { class: "icon-button", id: "rewind", type: "button", text: "Take all of it back", on: { click: function () { call("rewind", receipt.task_id); } } })
      );
    }
  }

  function undoLast() {
    if (running) {
      return toast("A task is running; undo when it ends");
    }
    submitText(hinglish() ? "Last file change undo karo" : "Undo the last file change");
  }

  // ---------------------------------------------------------------- Models (pull-up menu)

  var modelChoices = [];

  function showModels(models, switching) {
    var pill = el("model-pill");
    pill.disabled = running || !!switching || !models;
    modelChoices = models ? models.choices : [];
    var selected = models && models.selected;
    var choice = modelChoices.filter(function (c) {
      return c.id === selected;
    })[0];
    el("model-name").textContent = switching ? "Switching…" : selected || "Model";
    var badge = el("model-badge");
    badge.textContent = choice ? choice.status : "";
    badge.dataset.status = choice ? choice.status : "";
    pill.title = running ? "Models switch between tasks" : "Choose a model";
    offerModels(models);
  }

  // A shell started with no model chosen shows the picker once, ready for the first choice
  // (U.2, D78). Closing it leaves it closed; a chosen model never opens it.
  var offeredModels = false;

  function offerModels(models) {
    if (offeredModels || !models || models.selected || !models.choices.length) {
      return;
    }
    if (!view || !view.ready || el("model-pill").disabled) {
      return;
    }
    offeredModels = true;
    openModelMenu();
  }

  function openModelMenu() {
    if (el("model-pill").disabled) {
      return toast(running ? "Models switch between tasks" : "No models yet");
    }
    var started = performance.now();
    var menu = el("model-menu");
    clear(menu);
    var input = h("input", { type: "search", placeholder: "Filter models…", "aria-label": "Filter models" });
    var list = h("div");
    menu.appendChild(input);
    var effort = h("select", { id: "model-effort", "aria-label": "Thinking effort" });
    if (modelChoices.some(function (choice) { return choice.efforts; })) {
      ["Fast", "Balanced", "Deep"].forEach(function (level) {
        effort.appendChild(h("option", { value: level, text: level }));
      });
      effort.value = view.models.effort || "Balanced";
      menu.appendChild(h("label", { text: "Thinking effort ", for: "model-effort" }));
      menu.appendChild(effort);
    }
    menu.appendChild(list);
    function fill() {
      clear(list);
      var query = input.value.toLowerCase();
      var shown = modelChoices.filter(function (c) {
        return fuzzy(query, c.label);
      });
      var group = "";
      shown.slice(0, 80).forEach(function (choice, index) {
        if (choice.group && choice.group !== group) {
          group = choice.group;
          list.appendChild(h("p", { class: "menu-group", text: group }));
        }
        var label = h("span", { class: "label", text: choice.label });
        if (choice.id === "chatgpt:gpt-6.2-sol") {
          label.appendChild(h("small", { class: "model-pilot", text: "Recommended · 12/12 in Zoro’s pilot" }));
        }
        list.appendChild(
          h(
            "button",
            {
              class: "item",
              type: "button",
              role: "option",
              "aria-selected": index === 0 ? "true" : "false",
              on: {
                click: function () {
                  call("select_model", choice.id + (choice.efforts ? "#" + effort.value : ""));
                  closeMenu(menu);
                },
              },
            },
            [label, h("span", { class: "badge", "data-status": choice.status, text: choice.status })]
          )
        );
      });
      if (!shown.length) {
        list.appendChild(h("p", { class: "empty", text: "No model matches." }));
      }
    }
    input.addEventListener("input", fill);
    input.addEventListener("keydown", function (event) {
      menuKeys(event, list, menu);
    });
    fill();
    openMenu(menu, el("model-pill"));
    input.focus();
    measure(started);
  }

  // ---------------------------------------------------------------- Menus

  var openMenus = [];

  function openMenu(menu, owner) {
    menu.hidden = false;
    menu.removeAttribute("data-closing");
    menu.setAttribute("data-open", "");
    if (owner) {
      owner.setAttribute("aria-expanded", "true");
      menu.owner = owner;
    }
    if (openMenus.indexOf(menu) < 0) {
      openMenus.push(menu);
    }
  }

  function closeMenu(menu) {
    if (menu.hidden) {
      return;
    }
    openMenus = openMenus.filter(function (m) {
      return m !== menu;
    });
    if (menu.owner) {
      menu.owner.setAttribute("aria-expanded", "false");
    }
    menu.removeAttribute("data-open");
    menu.setAttribute("data-closing", "");
    var done = function () {
      menu.hidden = true;
      menu.removeAttribute("data-closing");
    };
    if (window.matchMedia("(prefers-reduced-motion: reduce)").matches) {
      done();
    } else {
      menu.addEventListener("animationend", done, { once: true });
    }
  }

  function menuKeys(event, list, menu) {
    var items = Array.prototype.slice.call(list.querySelectorAll(".item"));
    var index = items.findIndex(function (item) {
      return item.getAttribute("aria-selected") === "true";
    });
    if (event.key === "ArrowDown" || event.key === "ArrowUp") {
      event.preventDefault();
      if (!items.length) {
        return;
      }
      var next = (index + (event.key === "ArrowDown" ? 1 : items.length - 1)) % items.length;
      items.forEach(function (item, i) {
        item.setAttribute("aria-selected", i === next ? "true" : "false");
      });
      items[next].scrollIntoView({ block: "nearest" });
    } else if (event.key === "Enter") {
      event.preventDefault();
      if (items[index]) {
        items[index].click();
      }
    } else if (event.key === "Escape") {
      event.preventDefault();
      event.stopPropagation();
      closeMenu(menu);
      el("command").focus();
    }
  }

  function fuzzy(query, text) {
    if (!query) {
      return true;
    }
    var haystack = text.toLowerCase();
    var at = 0;
    for (var i = 0; i < query.length; i++) {
      at = haystack.indexOf(query[i], at);
      if (at < 0) {
        return false;
      }
      at++;
    }
    return true;
  }

  function measure(started) {
    // Menu open latency: input to the frame that shows the menu.
    requestAnimationFrame(function () {
      metrics.menuOpen.push(performance.now() - started);
      if (metrics.menuOpen.length > 50) {
        metrics.menuOpen.shift();
      }
    });
  }

  // ---------------------------------------------------------------- Actions (palette and slash)

  var ACTIONS = [
    { label: "Talk", keys: "Ctrl 1", run: function () { setMode("chat"); } },
    { label: "Memory", keys: "Ctrl 2", run: function () { setMode("memory"); } },
    { label: "Routines", keys: "Ctrl 3", run: function () { setMode("autonomy"); } },
    { label: "Start or stop listening", keys: "Ctrl Space", run: talk },
    { label: "Permission for the next task…", keys: "Ctrl P", run: function () { openPermissions(); } },
    { label: "Rehearse the next task on a copy", keys: "", run: function () { setRehearse(!rehearse); } },
    { label: "Switch model…", keys: "Ctrl M", run: function () { openModelMenu(); } },
    { label: "Stop the task", keys: "Ctrl .", run: function () { call("cancel"); } },
    { label: "Take over", keys: "Ctrl Shift T", run: function () { call("take_over"); } },
    { label: "Let Zoro read a folder…", keys: "", run: function () { call("pick_folder"); } },
    { label: "Let Zoro change files in a folder…", keys: "", run: function () { call("pick_folder", true); } },
    { label: "Undo the last file change", keys: "", run: undoLast },
    { label: "Mute or unmute the microphone", keys: "Ctrl Shift M", run: function () { call("mute", !muted); } },
    { label: "Turn \"Hello Zoro\" on or off", keys: "", run: function () { call("wake_word", !wakeOn); } },
    { label: "Show or hide the details", keys: "Ctrl D", run: toggleSide },
    { label: "Small window", keys: "Ctrl J", run: function () { call("layout", "quick"); } },
    { label: "Settings", keys: "Ctrl ,", run: function () { openSettings(); } },
    { label: "Run the first setup again", keys: "", run: function () { openOnboarding(); } },
    { label: "Theme: light", keys: "", run: function () { call("settings", { theme: "light" }); } },
    { label: "Theme: dark", keys: "", run: function () { call("settings", { theme: "dark" }); } },
    { label: "Theme: match the system", keys: "", run: function () { call("settings", { theme: "system" }); } },
    { label: "Hide this window", keys: "Esc", run: function () { call("hide"); } },
    { label: "Quit Zoro", keys: "", run: quit },
  ];

  var quitAsked = false;
  var grown = false;

  function quit() {
    if (running && !quitAsked) {
      quitAsked = true;
      setTimeout(function () { quitAsked = false; }, 6000);
      return toast("A task is running. Choose Quit again to stop it and quit");
    }
    api().quit();
  }

  function talk() {
    if (!view.voice) {
      return toast("Voice is off in this session");
    }
    if (!view.voice.available) {
      return toast(view.voice.notice || "Voice is still loading");
    }
    call("talk");
  }

  function toggleSide() {
    sideChoice = el("app").hasAttribute("data-side") && el("app").dataset.side !== "auto" ? "closed" : "open";
    if (el("app").dataset.side === "auto" && window.innerWidth > 980) {
      sideChoice = "closed"; // It opened by itself; the person closes it.
    }
    showSideWhenUseful();
  }

  // The side opens by itself while Zoro works or has a receipt to show, in a window with room for it.
  // The person's own choice holds until the next task.
  var sideChoice = "";
  var sideTask = "";

  function showSideWhenUseful() {
    var task = view.task ? view.task.id : "";
    if (task && task !== sideTask) {
      sideTask = task;
      sideChoice = sideChoice === "open" ? "open" : "";
    }
    var useful = mode === "chat" && (running || !!(view.result && view.result.receipt && turns.length));
    var next = sideChoice === "open" ? "open" : sideChoice !== "closed" && useful ? "auto" : "";
    var app = el("app");
    if (next) {
      app.dataset.side = next;
    } else {
      delete app.dataset.side;
    }
    var seen = next === "open" || (next === "auto" && window.innerWidth > 980);
    el("side-toggle").setAttribute("aria-expanded", seen ? "true" : "false");
  }
  window.addEventListener("resize", showSideWhenUseful);

  function leaveQuickBar() {
    if (window.innerHeight <= 260) {
      call("layout", "full");
    }
  }

  // The permission and the rehearsal belong to one task (D151, D153): both go back after it starts.
  function setPermission(next) {
    permission = next;
    el("permission-name").textContent = permissionOf(next).name;
    el("permission-pill").toggleAttribute("data-changed", next !== "ask");
  }

  function setRehearse(on) {
    rehearse = on;
    el("rehearse").setAttribute("aria-pressed", on ? "true" : "false");
  }

  function openPermissions() {
    var menu = clear(el("permission-menu"));
    PERMISSIONS.forEach(function (item) {
      menu.appendChild(
        h("button", { class: "item tall", type: "button", role: "option", "aria-selected": item.id === permission ? "true" : "false", on: { click: function () {
          setPermission(item.id);
          closeMenu(menu);
          el("command").focus();
        } } }, [h("span", { class: "label", text: item.name }), h("small", { text: item.note })])
      );
    });
    openMenu(menu, el("permission-pill"));
    menu.querySelector('[aria-selected="true"]').focus();
  }

  el("permission-menu").addEventListener("keydown", function (event) {
    menuKeys(event, el("permission-menu"), el("permission-menu"));
    var item = el("permission-menu").querySelector('[aria-selected="true"]');
    if (item && /^Arrow/.test(event.key)) {
      item.focus();
    }
  });

  var paletteOpen = false;

  function openPalette() {
    var started = performance.now();
    closeAllMenus();
    paletteOpen = true;
    var overlay = el("palette-overlay");
    overlay.hidden = false;
    overlay.removeAttribute("data-closing");
    var input = el("palette-input");
    input.value = "";
    fillPalette();
    input.focus();
    measure(started);
  }

  function closePalette() {
    if (!paletteOpen) {
      return;
    }
    paletteOpen = false;
    var overlay = el("palette-overlay");
    overlay.setAttribute("data-closing", "");
    var done = function () {
      overlay.hidden = true;
      overlay.removeAttribute("data-closing");
    };
    if (window.matchMedia("(prefers-reduced-motion: reduce)").matches) {
      done();
    } else {
      overlay.addEventListener("animationend", done, { once: true });
    }
    el("command").focus();
  }

  function fillPalette() {
    var list = el("palette-list");
    clear(list);
    var query = el("palette-input").value.toLowerCase();
    var shown = ACTIONS.filter(function (action) {
      return fuzzy(query, action.label);
    });
    shown.forEach(function (action, index) {
      list.appendChild(
        h(
          "button",
          {
            class: "item",
            type: "button",
            role: "option",
            "aria-selected": index === 0 ? "true" : "false",
            on: {
              click: function () {
                closePalette();
                action.run();
              },
            },
          },
          [h("span", { class: "label", text: action.label }), action.keys ? h("kbd", { text: action.keys }) : null]
        )
      );
    });
    if (!shown.length) {
      list.appendChild(h("p", { class: "empty", text: "No action matches." }));
    }
  }

  el("palette-input").addEventListener("input", fillPalette);
  el("palette-input").addEventListener("keydown", function (event) {
    if (event.key === "Escape") {
      event.preventDefault();
      event.stopPropagation();
      closePalette();
      return;
    }
    menuKeys(event, el("palette-list"), el("palette"));
  });
  el("palette-overlay").addEventListener("mousedown", function (event) {
    if (event.target === el("palette-overlay")) {
      closePalette();
    }
  });
  el("open-palette").addEventListener("click", openPalette);
  el("side-toggle").addEventListener("click", toggleSide);
  el("expand").addEventListener("click", function () { call("layout", "full"); });
  el("permission-pill").addEventListener("click", function () {
    if (el("permission-menu").hidden) {
      openPermissions();
    } else {
      closeMenu(el("permission-menu"));
    }
  });
  el("rehearse").addEventListener("click", function () { setRehearse(!rehearse); });

  var SLASH = [
    { cmd: "/memory", label: "What I keep", run: function () { setMode("memory"); } },
    { cmd: "/routines", label: "What I may do on my own", run: function () { setMode("autonomy"); } },
    { cmd: "/model", label: "Switch model", run: function () { openModelMenu(); } },
    { cmd: "/permission", label: "Permission for the next task", run: function () { openPermissions(); } },
    { cmd: "/rehearse", label: "Try the next task on a copy", run: function () { setRehearse(true); } },
    { cmd: "/undo", label: "Undo the last file change", run: undoLast },
    { cmd: "/folder", label: "Let Zoro read a folder", run: function () { call("pick_folder"); } },
    { cmd: "/files", label: "Let Zoro change files in a folder", run: function () { call("pick_folder", true); } },
    { cmd: "/settings", label: "Settings", run: function () { openSettings(); } },
    { cmd: "/help", label: "All actions (Ctrl+K)", run: function () { openPalette(); } },
  ];

  function updateSlash() {
    var text = el("command").value;
    var menu = el("slash-menu");
    if (!/^\/\S*$/.test(text)) {
      closeMenu(menu);
      return;
    }
    var started = performance.now();
    clear(menu);
    var shown = SLASH.filter(function (item) {
      return item.cmd.indexOf(text) === 0;
    });
    if (!shown.length) {
      closeMenu(menu);
      return;
    }
    shown.forEach(function (item, index) {
      menu.appendChild(
        h(
          "button",
          {
            class: "item",
            type: "button",
            role: "option",
            "aria-selected": index === 0 ? "true" : "false",
            on: {
              click: function () {
                el("command").value = "";
                autosize();
                closeMenu(menu);
                item.run();
              },
            },
          },
          [h("span", { class: "label", text: item.cmd }), h("small", { text: item.label })]
        )
      );
    });
    var wasHidden = menu.hidden;
    openMenu(menu, null);
    if (wasHidden) {
      measure(started);
    }
  }

  function closeAllMenus() {
    openMenus.slice().forEach(closeMenu);
  }

  // ---------------------------------------------------------------- Composer

  function autosize() {
    var input = el("command");
    input.style.height = "auto";
    input.style.height = Math.min(input.scrollHeight, 200) + "px";
  }

  function fillComposer(text) {
    var input = el("command");
    input.value = text;
    autosize();
    input.focus();
    input.setSelectionRange(text.length, text.length);
  }

  function roomForAJob() {
    var jobs = view.jobs;
    return !!jobs && jobs.list.filter(function (job) {
      return ["created", "running", "waiting"].indexOf(job.status) >= 0;
    }).length + (running ? 1 : 0) < jobs.most;
  }

  // True when the text was taken. While a task runs it becomes a job beside it, which always asks.
  function submitText(text) {
    if (!text.trim() || !api()) {
      return false;
    }
    if (running) {
      if (!roomForAJob()) {
        toast(hinglish() ? "Teen kaam chal rahe hain" : "Three jobs are running; wait or stop one first");
        return false;
      }
      if (permission !== "ask" || rehearse) {
        toast("A second job always asks first");
        setPermission("ask");
        setRehearse(false);
      }
      call("job", "start", text);
      return true;
    }
    if (permission === "ask" && !rehearse) {
      api().submit(text);
    } else {
      api().submit(text, permission, rehearse);
    }
    setPermission("ask");
    setRehearse(false);
    afterSubmit(text);
    return true;
  }

  function afterSubmit(text) {
    history.push(text);
    if (history.length > HISTORY_LIMIT) {
      history.shift();
    }
    historyAt = -1;
    startTurn(text);
    resultSignature = view.result ? JSON.stringify(view.result) : "";
    renderThread();
    setMode("chat");
  }

  el("bar").addEventListener("submit", function (event) {
    event.preventDefault();
    var input = el("command");
    var text = input.value;
    if (!text.trim()) {
      return;
    }
    if (/^\/\S+$/.test(text)) {
      var match = SLASH.filter(function (item) {
        return item.cmd === text;
      })[0];
      if (match) {
        input.value = "";
        autosize();
        closeMenu(el("slash-menu"));
        match.run();
        return;
      }
    }
    if (submitText(text)) {
      input.value = "";
      autosize();
    }
  });

  el("command").addEventListener("input", function () {
    autosize();
    updateSlash();
  });

  el("command").addEventListener("keydown", function (event) {
    var input = el("command");
    var slash = el("slash-menu");
    // Only an open menu takes keys; one that is animating closed never does.
    if (slash.hasAttribute("data-open") && (event.key === "ArrowDown" || event.key === "ArrowUp" || event.key === "Enter" || event.key === "Escape")) {
      menuKeys(event, slash, slash);
      return;
    }
    if (event.key === "Enter" && !event.shiftKey && !event.ctrlKey && !event.altKey) {
      event.preventDefault();
      el("bar").requestSubmit();
    } else if (event.key === "ArrowUp" && input.selectionStart === 0 && history.length) {
      event.preventDefault();
      historyAt = historyAt < 0 ? history.length - 1 : Math.max(0, historyAt - 1);
      fillComposer(history[historyAt]);
    } else if (event.key === "ArrowDown" && historyAt >= 0) {
      event.preventDefault();
      historyAt = historyAt + 1 < history.length ? historyAt + 1 : -1;
      fillComposer(historyAt < 0 ? "" : history[historyAt]);
    }
  });

  el("model-pill").addEventListener("click", function () {
    if (el("model-menu").hidden) {
      openModelMenu();
    } else {
      closeMenu(el("model-menu"));
    }
  });

  // ---------------------------------------------------------------- Voice
  // Voice (D30, D32, D164). A transcript is text like typed text: a clearly heard one is sent with
  // the same bridge call, an unsure one waits in the message box. During setup nothing is sent.

  var WAVE = 18;
  var wave = [];

  function showVoice(voice) {
    var mic = el("mic");
    mic.hidden = !voice;
    if (!voice) {
      el("heard").hidden = true;
      return;
    }
    var state = voice.mic;
    var hot = state === "listening";
    muted = !!voice.muted;
    wakeOn = !!voice.wake;
    mic.dataset.mic = state;
    mic.setAttribute("aria-label", hot ? "Stop listening" : muted ? "Microphone, muted" : "Talk");
    mic.title = hot ? "Stop listening (Ctrl+Space)" : talkHint();
    var words = "";
    if (hot) {
      words = voice.partial ? "" : "Listening";
    } else if (voice.decoding) {
      words = "Getting that down";
    }
    el("heard").hidden = !hot && !voice.decoding;
    el("voice-status").textContent = words;
    el("transcript").textContent = voice.partial || "";
    showWave(hot ? voice.level || 0 : 0, hot);
    var heard = voice.final;
    var id = heard ? heard.id : 0;
    if (heardId < 0) {
      heardId = id;
    } else if (heard && id > heardId) {
      heardId = id;
      if (onboardingOpen || heard.elsewhere) {
        return; // Setup never sends speech, and the widget sends its own.
      }
      take(heard);
    }
  }

  function talkHint() {
    var key = (view.hotkeys && view.hotkeys.talk) || "";
    var set = view.hotkeys && view.hotkeys.voice_key;
    if (set) {
      return "Talk (" + set + " anywhere, Ctrl+Space here)";
    }
    if (view.platform === "linux") {
      return key ? "Talk (Ctrl+Space here, or bind a key to `" + key + "`)" : "Talk (Ctrl+Space)";
    }
    return key ? "Talk (hold " + key + " anywhere)" : "Talk (Ctrl+Space)";
  }

  // The real level of the microphone, newest on the right.
  function showWave(level, on) {
    var box = el("wave");
    if (!box.childElementCount) {
      for (var i = 0; i < WAVE; i++) {
        box.appendChild(h("i"));
        wave.push(0);
      }
    }
    box.hidden = !on;
    wave.push(level);
    wave.shift();
    wave.forEach(function (value, i) {
      box.children[i].style.transform = "scaleY(" + Math.max(0.08, Math.min(1, value)) + ")";
    });
  }

  function take(heard) {
    setMode("chat");
    // Speech alone never starts a task that may change things without asking.
    if (heard.confident && !heard.cut && !running && !asking() && permission === "ask") {
      submitText(heard.text);
      return;
    }
    var input = el("command");
    fillComposer(heard.text);
    input.select();
    input.classList.add("check");
    toast((heard.cut ? "I stopped listening after 30 seconds. " : "") + "Check what I heard, then press Enter");
  }

  // ---------------------------------------------------------------- Approval card (template layer)

  function showLine(card) {
    var old = document.getElementById("card-more");
    if (old) {
      old.remove();
    }
    var more = (card.waiting || []).length;
    if (card.job && more) {
      el("card-job").appendChild(h("span", { id: "card-more", text: " · " + more + (more === 1 ? " more question after this" : " more questions after this") }));
    }
  }

  function showCard(card) {
    if (!card) {
      if (cardId !== null) {
        cardId = null;
        el("card").hidden = true;
        el("command").focus();
      }
      return;
    }
    if (card.call_id === cardId) {
      showGate(card.gate); // The write check's view can land after the card is shown.
      showLine(card);
      return;
    }
    closeAllMenus();
    closePalette();
    cardId = card.call_id;
    armingMs = card.arming_ms;
    el("card-title").textContent = card.title || "Before I do this";
    el("card-line").textContent = card.line || "";
    el("approve").textContent = card.go || "Go ahead";
    el("deny").textContent = card.stop || "Not now";
    var note = el("card-voice");
    note.textContent = card.voice_note || "";
    note.hidden = !(view.voice && card.voice_note);
    // Phase K: which knight is asking. Template text; the knight's name is a roster word.
    var chip = el("card-knight");
    chip.textContent = card.knight ? card.knight.line || "" : "";
    chip.hidden = !card.knight;
    // D185: with several jobs, whose question this is and who waits after it. Goals are data.
    var whose = clear(el("card-job"));
    whose.hidden = !card.job;
    if (card.job) {
      whose.appendChild(h("b", { text: "For the job: " }));
      whose.appendChild(textOf(card.job, h("span")));
    }
    showLine(card);
    var facts = clear(el("card-facts"));
    var action = clear(el("card-action"));
    var technical = el("card-technical");
    technical.open = false;
    (card.facts || card.fields || []).forEach(function (fact) {
      // Code names go under Details. What will happen, to what and with which words stays in
      // sight: "Arguments" may be folded only because each value has a line of its own.
      var row = function (box, value) {
        box.appendChild(textOf(fact[0], h("dt")));
        box.appendChild(textOf(readable(value), h("dd")));
      };
      var element = fact[0] === "Target" && / \(element [\w:.-]+\)$/.exec(fact[1]);
      if (["Tool", "Risk", "Arguments", "Plan", "Limits"].indexOf(fact[0]) >= 0) {
        row(facts, fact[1]);
      } else if (element) {
        row(action, fact[1].slice(0, element.index));
        row(facts, fact[1]);
      } else {
        row(action, fact[1]);
      }
    });
    technical.hidden = !facts.childElementCount;
    action.hidden = !action.childElementCount;
    var details = el("card-details");
    clear(details);
    details.classList.toggle("told", card.tool === "desktop.steps");
    wholeLines(card.details || []).forEach(function (line) {
      details.appendChild(textOf(readable(line), h("span", { class: "row" })));
    });
    details.hidden = !(card.details && card.details.length);
    showPicture(card.picture);
    showGate(card.gate);
    el("card").hidden = false;
    cardShownAt = performance.now();
    el("deny").focus();
  }

  // D195: a click on a point is only approved with the point in sight. Until the picture is drawn,
  // and if it cannot be, the button stays off. The bytes are drawn, never loaded from an address.
  var pictureCard = null;
  function showPicture(data) {
    var canvas = el("card-picture");
    canvas.hidden = true;
    pictureCard = data ? { drawn: false } : null;
    if (!data) { return; }
    var mine = pictureCard;
    var bytes = Uint8Array.from(atob(data), function (c) { return c.charCodeAt(0); });
    createImageBitmap(new Blob([bytes], { type: "image/png" })).then(function (image) {
      if (pictureCard !== mine) { return; }
      canvas.width = image.width;
      canvas.height = image.height;
      canvas.getContext("2d").drawImage(image, 0, 0);
      canvas.hidden = false;
      mine.drawn = true;
      cardShownAt = performance.now(); // Time to look at it, before a yes counts.
    }).catch(function () { return undefined; });
  }

  // The write check (D99): one sentence from the template layer, and the check's own words only
  // as the exact quoted value (data). It sits beside the facts and changes nothing about the buttons.
  function showGate(gate) {
    var box = el("card-gate");
    if (!gate) {
      box.hidden = true;
      return;
    }
    box.hidden = false;
    box.dataset.state = gate.state || "checking";
    el("card-gate-line").textContent = gate.line || "";
    var reason = el("card-gate-reason");
    // Why it could not run is the same each time and nothing about this step: only on request.
    var idle = gate.state === "unavailable";
    box.title = idle && gate.reason ? "Why: " + readable(gate.reason) : "";
    reason.textContent = gate.reason && !idle ? "The check said: " + readable(gate.reason) : "";
    reason.hidden = !gate.reason || idle;
  }

  // Input within the arming delay is ignored here and again in Python.
  function armed() {
    return cardId !== null && performance.now() - cardShownAt >= armingMs;
  }

  function approve() {
    if (armed() && !(pictureCard && !pictureCard.drawn)) {
      api().approve(cardId);
    }
  }

  function deny() {
    if (armed()) {
      api().deny(cardId);
    }
  }

  el("approve").addEventListener("click", function (event) {
    if (event.detail > 0) {
      approve(); // A pointer click; a key press on the button is not a click here.
    }
  });
  el("deny").addEventListener("click", deny);

  el("mic").addEventListener("click", talk);

  // ---------------------------------------------------------------- Take over

  function showTakeOver() {
    var wasActive = takeOver === "active";
    takeOver = view.take_over || "none";
    el("takeover").hidden = takeOver !== "active";
    el("takeover-text").textContent = view.take_over_text || "";
    if (takeOver === "active" && !wasActive) {
      el("resume").focus();
    }
  }

  el("cancel").addEventListener("click", function () {
    call("quiet");
    call("cancel");
  });
  el("take-over").addEventListener("click", function () {
    call("take_over");
  });
  el("resume").addEventListener("click", function () {
    call("resume");
  });
  el("undo-last").addEventListener("click", undoLast);
  el("read-folder").addEventListener("click", function () {
    call("pick_folder");
  });
  el("change-folder").addEventListener("click", function () {
    call("pick_folder", true);
  });
  el("ask-again").addEventListener("click", function () {
    call("ask_again");
  });

  // ---------------------------------------------------------------- Toast (auto-dismiss HUD)

  function toast(text) {
    var box = el("toast");
    box.textContent = text;
    box.hidden = false;
    box.removeAttribute("data-closing");
    if (toastTimer !== null) {
      clearTimeout(toastTimer);
    }
    toastTimer = setTimeout(function () {
      toastTimer = null;
      box.setAttribute("data-closing", "");
      box.addEventListener(
        "animationend",
        function () {
          box.hidden = true;
        },
        { once: true }
      );
      if (window.matchMedia("(prefers-reduced-motion: reduce)").matches) {
        box.hidden = true;
      }
    }, TOAST_MS);
  }

  function showToast(item) {
    if (item && item.id > toastId) {
      toastId = item.id;
      toast(item.text);
    }
  }

  // ---------------------------------------------------------------- Settings

  var settingsOpen = false;
  var settingsSignature = "";

  function openSettings() {
    closePalette();
    closeAllMenus();
    settingsOpen = true;
    settingsSignature = "";
    var drawer = el("settings");
    drawer.hidden = false;
    drawer.removeAttribute("data-closing");
    renderSettings();
    el("settings-close").focus();
  }

  function closeSettings() {
    if (!settingsOpen) {
      return;
    }
    settingsOpen = false;
    var drawer = el("settings");
    drawer.setAttribute("data-closing", "");
    var done = function () {
      drawer.hidden = true;
      drawer.removeAttribute("data-closing");
    };
    if (window.matchMedia("(prefers-reduced-motion: reduce)").matches) {
      done();
    } else {
      drawer.addEventListener("animationend", done, { once: true });
    }
    el("command").focus();
  }

  el("open-settings").addEventListener("click", openSettings);
  el("settings-close").addEventListener("click", closeSettings);

  function segmented(name, options, value, labels) {
    return h(
      "div",
      { class: "segmented", role: "group", "aria-label": name },
      options.map(function (option, i) {
        return h("button", {
          type: "button",
          "aria-pressed": option === value ? "true" : "false",
          text: labels ? labels[i] : option,
          on: {
            click: function () {
              var change = {};
              change[name] = option;
              call("settings", change);
            },
          },
        });
      })
    );
  }


  function nameField() {
    var input = h("input", { class: "input", id: "set-name", maxlength: "24", value: companion.name, "aria-describedby": "set-name-help" });
    input.addEventListener("change", function () {
      call("settings", { name: input.value.trim() });
    });
    return h("div", { class: "field" }, [
      h("label", { for: "set-name", text: "Name" }),
      input,
      h("p", { class: "help", id: "set-name-help", text: "Letters, digits, spaces and . ' - (up to 24)." }),
    ]);
  }

  var PROVIDER_LABELS = { openai: "OpenAI", anthropic: "Anthropic", xai: "xAI", google: "Google", groq: "Groq", openrouter: "OpenRouter" };

  // D146: OpenAI's own words for this button and state.
  function chatgptRow(signedIn) {
    var act = function (what) {
      return function () { call("chatgpt", what); };
    };
    return h("div", { class: "keyrow" }, [
      h("span", { class: "name" }, ["ChatGPT", h("small", { text: signedIn ? "Using ChatGPT plan" : "Use the plan you already pay for" })]),
      signedIn
        ? h("button", { class: "link-button", type: "button", text: "Manage usage", on: { click: function () { call("chatgpt", "usage"); } } })
        : null,
      h("button", { class: "icon-button", type: "button", id: "chatgpt", disabled: !!view.signing_in || running, text: view.signing_in ? "Waiting for your browser…" : signedIn ? "Sign out" : "Continue with ChatGPT", on: { click: act(signedIn ? "sign out" : "sign in") } }),
    ]);
  }

  function keysSection() {
    var rows = h("div");
    var keys = view.keys || {};
    rows.appendChild(chatgptRow(!!keys.chatgpt));
    ((view.models && view.models.engines) || []).forEach(function (engine) {
      rows.appendChild(engineRow(engine));
    });
    var locals = localModels();
    rows.appendChild(h("div", { class: "keyrow" }, [
      h("span", { class: "name" }, ["On this computer", h("small", { text: "Free and private. Needs Ollama or LM Studio" })]),
      h("span", { class: locals.length ? "state-ok" : "help", text: locals.length ? locals.length + " found" : "None found" }),
    ]));
    Object.keys(PROVIDER_LABELS).forEach(function (provider) {
      var present = !!keys[provider];
      var row = h("div", { class: "keyrow" }, [
        h("span", { class: "name", text: PROVIDER_LABELS[provider] }),
        present ? h("span", { class: "state-ok", text: "Key stored" }) : h("span", { class: "empty", text: "No key" }),
      ]);
      if (present) {
        row.appendChild(
          h("button", { class: "icon-button", type: "button", text: "Remove", on: { click: function () { call("remove_key", provider); } } })
        );
      } else {
        row.appendChild(
          h("button", { class: "icon-button", type: "button", text: "Add key", on: { click: function () { keyEntry(provider, row); } } })
        );
      }
      rows.appendChild(row);
    });
    return rows;
  }

  // The person's own agent program (D173). Zoro only starts the vendor's sign-in; it sees nothing.
  function engineRow(engine) {
    var ready = engine.installed && engine.signed_in && !engine.next;
    var note = ready
      ? "Version " + (engine.version || "unknown") + ". Uses your own plan; Zoro asks before changes as always"
      : engine.next;
    var row = h("div", { class: "keyrow", "data-engine": engine.id }, [
      h("span", { class: "name" }, [engine.name, h("small", { text: note })]),
      h("span", {
        class: ready ? "state-ok" : "help",
        text: ready ? "Ready" : (engine.left || []).length ? "Off" : engine.installed ? "Not signed in" : "Not ready",
      }),
    ]);
    if ((engine.left || []).length) {
      row.appendChild(h("button", {
        class: "icon-button",
        type: "button",
        text: "I know it, turn on",
        on: { click: function () { call("engine_allow", engine.id); } },
      }));
      return row;
    }
    if (engine.installed && !engine.signed_in) {
      row.appendChild(h("button", {
        class: "icon-button",
        type: "button",
        text: "Sign in",
        on: { click: function () { call("engine_sign_in", engine.id); } },
      }));
    }
    return row;
  }

  function keyEntry(provider, row) {
    var input = h("input", { class: "input", type: "password", autocomplete: "off", "aria-label": PROVIDER_LABELS[provider] + " API key", placeholder: "Paste the key" });
    var save = h("button", {
      class: "icon-button",
      type: "button",
      text: "Save",
      on: {
        click: function () {
          var key = input.value.trim();
          input.value = ""; // The page keeps no copy.
          if (key) {
            call("store_key", provider, key);
          }
        },
      },
    });
    row.appendChild(input);
    row.appendChild(save);
    input.focus();
    settingsSignature = "editing";
  }

  function localModels() {
    return modelChoices.filter(function (c) {
      return /^(ollama|lmstudio):/.test(c.id);
    });
  }

  function renderSettings() {
    var signature = JSON.stringify([companion, view.look, view.pet, view.keys, view.restart_needed, view.hotkey_check, view.hotkeys, modelChoices.length, view.models && view.models.engines, view.signing_in, running, view.models && view.models.selected, view.voice && view.voice.available, view.voice && view.voice.muted, view.voice && view.voice.wake, view.powers]);
    if (signature === settingsSignature || settingsSignature === "editing") {
      return;
    }
    settingsSignature = signature;
    var body = el("settings-body");
    clear(body);
    var restart = view.restart_needed || [];
    if (restart.length) {
      body.appendChild(h("p", { class: "restart", text: "Applies at the next start: " + restart.map(function (name) { return RESTART[name] || name; }).join(", ") }));
    }
    var field = function (label, control, help) {
      body.appendChild(h("div", { class: "field" }, [h("span", { class: "label", text: label }), control, help ? h("p", { class: "help", text: help }) : null]));
    };
    var button = function (text, run) {
      return h("button", { class: "icon-button", type: "button", text: text, on: { click: run } });
    };

    window.ZoroLooks.render(body, { h: h, call: call, segmented: segmented, field: field, button: button, companion: companion, look: view.look || {} });
    if (view.pet && (view.pet.available || companion.widget === "on")) {
      body.appendChild(h("h3", { text: "On your desktop" }));
      field("Zoro beside your windows", segmentedSwitch(view.pet.on, function (on) { call("settings", { widget: on ? "on" : "off" }); }, "Zoro beside your windows"),
        "Click it, or press the talk key while this window is hidden, and say what to do in the window in front. \"While I'm away\" lets it work there for up to 30 minutes. Sending, deleting and paying still wait for you. Drag it where you like.");
    }
    body.appendChild(h("h3", { text: "Model" }));
    body.appendChild(h("p", { class: "help", text: "Zoro thinks with the model you choose. Now: " + ((view.models && view.models.selected) || "none yet") + ". Change it in the message box." }));
    body.appendChild(keysSection());
    body.appendChild(h("p", { class: "help", text: "Keys are kept in " + (view.key_store || (view.platform === "linux" ? "your keyring" : "Windows Credential Manager")) + " and never shown again." }));
    body.appendChild(h("h3", { text: "Voice" }));
    if (view.voice) {
      field("Microphone", button(muted ? "Unmute" : "Mute", function () { call("mute", !muted); }), talkHint());
      if (view.voice.wake_available) {
        field("Say \"Hello Zoro\"", segmentedSwitch(wakeOn, function (on) { call("wake_word", on); }), "Off unless you turn it on. Listening for it happens on this computer; nothing is stored or sent.");
      }
      if (!view.voice.available) {
        body.appendChild(h("p", { class: "help", text: view.voice.notice || "Voice is still loading." }));
      }
    } else {
      body.appendChild(h("p", { class: "help", text: "Voice is off in this session." }));
    }

    if ((view.powers || []).length) {
      body.appendChild(h("h3", { text: "What Zoro can use" }));
      body.appendChild(h("p", { class: "help", text: "A switch only makes something possible. Changes still ask you first. Applies at the next start." }));
      view.powers.forEach(function (item) {
        var name = POWERS[item.name] || item.name;
        body.appendChild(
          h("div", { class: "keyrow" }, [
            h("span", { class: "name" }, [name, h("small", { text: item.words.charAt(0).toUpperCase() + item.words.slice(1) })]),
            segmentedSwitch(item.on, function (on) { call("power", item.name, on); }, name),
          ])
        );
      });
    }

    body.appendChild(h("h3", { text: "How Zoro talks" }));
    field("Tone", segmented("style", ["friendly", "calm", "professional"], companion.style, ["Friendly", "Calm", "Professional"]));
    field("Language", segmented("language", ["en", "hi-en"], companion.language, ["English", "Hindi-English"]));
    body.appendChild(nameField());

    body.appendChild(h("h3", { text: "Keys" }));
    var hotkeys = view.hotkeys || {};
    if (view.platform === "linux") {
      var words = [["Talk", "voice"], ["The window", "toggle"], ["The small bar", "quick"], ["Stop everything", "stop"]];
      var own = words.some(function (row) { return hotkeys[row[1] + "_key"]; });
      body.appendChild(h("p", { class: "help", text: own ? "These keys work everywhere while Zoro runs. Press the talk key again when you have finished." : "Bind these commands to keys in your desktop's settings:" }));
      words.forEach(function (row) {
        var key = hotkeys[row[1] + "_key"] || "zoro-shell --" + row[1];
        body.appendChild(h("div", { class: "keyrow" }, [h("span", { class: "name", text: row[0] }), h("span", { class: "mono", text: key })]));
      });
    } else {
      body.appendChild(hotkeyField("hotkey", "Open Zoro", hotkeys.main));
      body.appendChild(hotkeyField("talk_hotkey", "Hold to talk", hotkeys.talk));
    }

    body.appendChild(h("h3", { text: "Files and apps" }));
    var size = h("input", { class: "input", id: "set-undo", type: "number", min: "1", max: "1000", value: String(companion.undo_history) });
    size.addEventListener("change", function () {
      var value = parseInt(size.value, 10);
      if (value >= 1 && value <= 1000) {
        call("settings", { undo_history: value });
      }
    });
    body.appendChild(h("div", { class: "field" }, [
      h("label", { for: "set-undo", text: "File changes to keep for undo" }),
      size,
      h("p", { class: "help", text: "The oldest finished ones go first. Applies at the next start." }),
    ]));
    var apps = h("textarea", { class: "input", id: "set-apps", spellcheck: "false", "aria-describedby": "set-apps-help" });
    apps.value = view.apps_text || '{"apps": []}';
    apps.addEventListener("focus", function () {
      settingsSignature = "editing";
    });
    body.appendChild(h("details", {}, [
      h("summary", { text: "Apps Zoro may use (for experts)" }),
      h("p"),
      h("div", { class: "field" }, [
        h("label", { for: "set-apps", text: "App list, as JSON" }),
        apps,
        h("p", { class: "help", id: "set-apps-help", text: 'For example {"apps": [{"name": "Notepad", "process": "notepad.exe", "exe": "C:\\\\Windows\\\\notepad.exe"}]}. Applies at the next start.' }),
        button("Save the list", function () { settingsSignature = ""; call("save_apps", apps.value); }),
      ]),
    ]));

    body.appendChild(h("h3", { text: "Zoro" }));
    body.appendChild(h("div", { class: "task-controls" }, [
      button("Run the first setup again", function () { closeSettings(); openOnboarding(); }),
      button("Quit Zoro", quit),
    ]));
  }

  var RESTART = { hotkey: "the key that opens Zoro", talk_hotkey: "the key to talk", undo_history: "how many changes are kept", desktop_apps: "the app list", powers: "what Zoro can use" };
  var POWERS = {
    web: "Web pages",
    documents: "Documents",
    pictures: "Pictures of a page or window",
    clipboard: "Clipboard",
    own_browser: "Its own browser profile",
    tool_servers: "Tool servers and plugins",
    notifications: "Notifications",
  };

  function segmentedSwitch(on, change, name) {
    return h("div", { class: "segmented", role: "group", "aria-label": name || null }, [false, true].map(function (value) {
      return h("button", { type: "button", "aria-pressed": value === on ? "true" : "false", text: value ? "On" : "Off", on: { click: function () { change(value); } } });
    }));
  }

  function hotkeyField(name, label, currentValue) {
    var input = h("input", { class: "input", id: "set-" + name, placeholder: "ctrl+alt+z", value: companion[name] || currentValue || "" });
    var check = view.hotkey_check;
    var status = "";
    if (check && check.combo === input.value) {
      status = check.free ? "Free to use." : "Taken by another program (or by Zoro itself).";
    }
    return h("div", { class: "field" }, [
      h("label", { for: "set-" + name, text: label + (currentValue ? " (now " + currentValue + ")" : "") }),
      input,
      h("div", { class: "task-controls" }, [
        h("button", { class: "icon-button", type: "button", text: "Check", on: { click: function () { settingsSignature = ""; call("check_hotkey", input.value.trim().toLowerCase()); } } }),
        h("button", { class: "icon-button", type: "button", text: "Use this", on: { click: function () { var change = {}; change[name] = input.value.trim().toLowerCase(); call("settings", change); } } }),
      ]),
      status ? h("p", { class: "help", text: status }) : null,
    ]);
  }

  // ---------------------------------------------------------------- Onboarding (grants nothing)

  // Three steps: a model, the three promises, one safe task. Nothing is granted here.

  var obStep = 0;
  var TRY = "Explain in three short sentences what you can do on this computer";
  var OB = [
    {
      title: "Choose what Zoro thinks with",
      lead: "One of these is enough. You can change it at any time.",
      body: function () {
        return h("div", {}, [
          h("p", { class: "help", id: "ob-model", text: "Now: " + ((view.models && view.models.selected) || "nothing chosen yet") }),
          keysSection(),
        ]);
      },
    },
    {
      title: "Three things that are always true",
      lead: "",
      body: function () {
        return h("ol", { class: "rules" }, [
          ["It asks first.", "Before a file, a page or an app changes, you see exactly what will happen, and you say yes or no. A voice can never say yes. Only you can loosen that, for one task at a time."],
          ["You can stop it.", "The Stop button ends a task at once. Take over pauses it and gives you the page or app."],
          ["You can go back.", "File changes can be undone, one by one or all of a task together. What can't be undone is said before."],
        ].map(function (rule) {
          return h("li", {}, [h("b", { text: rule[0] }), h("p", { text: rule[1] })]);
        }));
      },
    },
    {
      title: "Try one thing",
      lead: "This only writes an answer. It reads and changes nothing on your computer.",
      body: function () {
        return h("p", { class: "goal", text: TRY });
      },
    },
  ];

  function openOnboarding() {
    closePalette();
    obStep = 0;
    onboardingOpen = true;
    el("onboarding-overlay").hidden = false;
    paintOnboarding();
    el("ob-next").focus();
  }

  function closeOnboarding() {
    onboardingOpen = false;
    el("onboarding-overlay").hidden = true;
    call("settings", { onboarded: true });
    el("command").focus();
  }

  var obSignature = "";

  function refreshOnboarding() {
    var signature = JSON.stringify([obStep, companion, view.keys, view.signing_in, view.models && view.models.selected, modelChoices.length]);
    if (signature !== obSignature) {
      paintOnboarding();
    }
  }

  function paintOnboarding() {
    obSignature = JSON.stringify([obStep, companion, view.keys, view.signing_in, view.models && view.models.selected, modelChoices.length]);
    var step = OB[obStep];
    el("ob-title").textContent = step.title;
    el("ob-lead").textContent = step.lead;
    var body = el("ob-body");
    var focused = document.activeElement && body.contains(document.activeElement) ? document.activeElement.id : "";
    clear(body);
    var content = step.body();
    if (content) {
      body.appendChild(content);
    }
    if (focused && el(focused)) {
      el(focused).focus();
    }
    el("ob-count").textContent = obStep + 1 + " of " + OB.length;
    el("ob-back").hidden = obStep === 0;
    el("ob-next").textContent = obStep === OB.length - 1 ? "Try it" : "Next";
    el("ob-skip").textContent = obStep === OB.length - 1 ? "Start without it" : "Skip setup";
  }

  el("ob-next").addEventListener("click", function () {
    if (obStep < OB.length - 1) {
      obStep++;
      return paintOnboarding();
    }
    closeOnboarding();
    if (view.models && view.models.selected) {
      submitText(TRY); // The person pressed "Try it": a typed command like any other.
    } else {
      fillComposer(TRY);
      openModelMenu();
    }
  });
  el("ob-back").addEventListener("click", function () {
    obStep = Math.max(0, obStep - 1);
    paintOnboarding();
  });
  el("ob-skip").addEventListener("click", closeOnboarding);

  // ---------------------------------------------------------------- Drag and drop (read grant)
  // A browser page never sees a dropped item's path. A drop therefore opens the system folder
  // dialog; the person's choice there is the confirmation (D77). Nothing is read before that.

  var dragDepth = 0;
  document.addEventListener("dragenter", function (event) {
    event.preventDefault();
    dragDepth++;
    el("drop").hidden = false;
  });
  document.addEventListener("dragover", function (event) {
    event.preventDefault();
  });
  document.addEventListener("dragleave", function () {
    dragDepth = Math.max(0, dragDepth - 1);
    if (!dragDepth) {
      el("drop").hidden = true;
    }
  });
  document.addEventListener("drop", function (event) {
    event.preventDefault();
    dragDepth = 0;
    el("drop").hidden = true;
    if (view.grant) {
      return toast("A folder is already readable in this session");
    }
    toast("Choose the folder in the dialog to let me read it");
    call("pick_folder");
  });

  // ---------------------------------------------------------------- Keyboard

  document.addEventListener("keydown", function (event) {
    if (event.key === "Escape" && api()) {
      api().quiet(); // Esc always stops speech (D31).
    }
    el("command").classList.remove("check");
    if (cardId !== null) {
      if (event.key === "Enter") {
        event.preventDefault(); // Plain Enter does nothing on the card.
        if (event.ctrlKey && !event.altKey && !event.shiftKey && !event.metaKey) {
          approve();
        }
      } else if (event.key === "Escape") {
        event.preventDefault();
        deny();
      }
      return;
    }
    if (window.ZoroMemory.decisionKey(event)) {
      return; // A memory card is open: Esc is Not now, Ctrl+Enter is Go ahead.
    }
    var ctrl = event.ctrlKey && !event.altKey && !event.metaKey;
    if (ctrl && !event.shiftKey && event.key.toLowerCase() === "k") {
      event.preventDefault();
      if (paletteOpen) {
        closePalette();
      } else {
        openPalette();
      }
      return;
    }
    if (event.key === "Escape") {
      // Esc closes one level; with nothing open it hides the window (never cancels).
      event.preventDefault();
      if (paletteOpen) {
        closePalette();
      } else if (openMenus.length) {
        closeMenu(openMenus[openMenus.length - 1]);
        el("command").focus();
      } else if (settingsOpen) {
        closeSettings();
      } else if (onboardingOpen) {
        closeOnboarding();
      } else if (api()) {
        api().hide();
      }
      return;
    }
    if (ctrl && !event.shiftKey && /^[1-4]$/.test(event.key)) {
      event.preventDefault();
      setMode(MODES[Number(event.key) - 1]);
    } else if (ctrl && !event.shiftKey && event.key.toLowerCase() === "m") {
      event.preventDefault();
      openModelMenu();
    } else if (ctrl && !event.shiftKey && event.code === "Space") {
      event.preventDefault();
      talk();
    } else if (ctrl && !event.shiftKey && event.key.toLowerCase() === "p") {
      event.preventDefault();
      openPermissions();
    } else if (ctrl && !event.shiftKey && event.key.toLowerCase() === "d") {
      event.preventDefault();
      toggleSide();
    } else if (ctrl && !event.shiftKey && event.key.toLowerCase() === "j") {
      event.preventDefault();
      call("layout", window.innerHeight <= 260 ? "full" : "quick");
    } else if (ctrl && event.shiftKey && event.key.toLowerCase() === "m") {
      event.preventDefault();
      call("mute", !muted);
    } else if (ctrl && event.shiftKey && event.key.toLowerCase() === "t") {
      event.preventDefault();
      call("take_over");
    } else if (ctrl && !event.shiftKey && event.key === ".") {
      event.preventDefault();
      call("cancel");
    } else if (ctrl && !event.shiftKey && event.key === ",") {
      event.preventDefault();
      openSettings();
    }
  });

  document.addEventListener(
    "mousedown",
    function (event) {
        openMenus.slice().forEach(function (menu) {
        if (!menu.contains(event.target) && (!menu.owner || !menu.owner.contains(event.target))) {
          closeMenu(menu);
        }
      });
    },
    true
  );

  window.addEventListener("focus", function () {
    if (cardId === null && !window.ZoroMemory.decisionOpen() && takeOver !== "active" && !paletteOpen && !settingsOpen && !onboardingOpen) {
      el("command").focus();
    }
  });

  // ---------------------------------------------------------------- Start

  var toolkit = {
    // For scheduled tasks: every model that is not a subscription program.
    models: function () {
      var programs = ((view.models && view.models.engines) || []).map(function (engine) { return engine.id + ":"; });
      return modelChoices.filter(function (choice) {
        return !programs.some(function (start) { return choice.id.indexOf(start) === 0; });
      });
    },
    api: api,
    h: h,
    clear: clear,
    textOf: textOf,
    toast: toast,
    mode: function () { return mode; },
    setMode: setMode,
    // A skill run started from the memory window shows up in the chat like any task.
    ranSkill: function (text) {
      startTurn(text);
      resultSignature = view.result ? JSON.stringify(view.result) : "";
      renderThread();
      setMode("chat");
    },
    voiceOn: function () { return !!view.voice; },
  };
  window.ZoroMemory.init(toolkit);
  window.ZoroAutonomy.init(toolkit);
  window.ZoroKnights.init(toolkit);
  window.ZoroJobs.init({ h: h, textOf: textOf, clear: clear, call: call, redraw: function () { window.ZoroJobs.update(view); } });
  window.ZoroMark.mountAll(document);
  renderSuggestions();
  renderThread();
  window.zoroWake = function () {
    pull();
    return true;
  };
  window.addEventListener("pywebviewready", pull);
  pull();
})();
