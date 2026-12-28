"use strict";
// The knights window (Phase K, D113-D114). Knights are off: the person starts one task with several
// knights, which opens a decision card (answered by the sheet in memory.js through memory_decide).
// Each knight's writes ask on the normal approval card, labelled with the knight. Nothing here can
// approve: this file never calls approve, deny, resume, take_over or quit, and no control here names
// a permission or a lease. Every stored, model- or page-derived string is set with `textOf`.
// It redraws only when the view changes (a signature compare), and runs no timers or animation.
(function () {
  var kit = null;
  var view = {};
  var built = false;
  var signature = "";
  var els = {};
  var STATES = {
    queued: "Queued",
    running: "Working",
    waiting_lease: "Waiting for the desktop or microphone",
    waiting_approval: "Waiting for your OK",
    done: "Done",
    failed: "Didn't finish",
    cancelled: "Stopped",
  };
  var MASCOT_STATE = {
    queued: "idle",
    running: "working",
    waiting_lease: "waiting",
    waiting_approval: "waiting",
    done: "done",
    failed: "error",
    cancelled: "error",
  };
  var TASK = {
    running: "Running",
    planning: "Planning",
    done: "Finished",
    incomplete: "Finished, some parts not done",
    stopped_conflict: "Stopped: the helpers disagree",
    cancelled: "Stopped",
    failed: "Didn't finish",
    new: "Starting",
  };

  function el(id) {
    return document.getElementById(id);
  }

  function ask(action, params) {
    var bridge = kit && kit.api();
    if (!bridge || !bridge.knights) {
      return Promise.resolve({ ok: false, error: "This window cannot reach it" });
    }
    return bridge.knights(action, params || {}).then(
      function (answer) {
        return answer && typeof answer === "object" ? answer : { ok: false, error: "No answer" };
      },
      function () {
        return { ok: false, error: "No answer" };
      }
    );
  }

  function text(tag, value, attrs) {
    return kit.textOf(value, kit.h(tag, attrs || {}));
  }

  function build() {
    var root = el("knights-root");
    kit.clear(root);
    els.head = kit.h("header", { class: "memory-head" }, [
      kit.h("h1", { text: "One task, several helpers" }),
      kit.h("p", { class: "empty", id: "knights-note" }),
    ]);
    els.note = els.head.querySelector("#knights-note");
    els.task = kit.h("section", { class: "panel", id: "knights-task", "aria-labelledby": "knights-task-title", "aria-live": "polite" });
    els.goal = kit.h("textarea", { class: "input note", id: "knights-goal", maxlength: "2000", "aria-label": "The task", placeholder: "The whole task…" });
    els.parts = kit.h("textarea", { class: "input note", id: "knights-parts", maxlength: "1900", "aria-label": "Parts, one per line", placeholder: "One part per line, two to six parts…" });
    els.browser = kit.h("input", { type: "checkbox", id: "knights-browser" });
    els.start = kit.h("button", { class: "icon-button", type: "button", id: "knights-start", text: "Start these helpers…", on: { click: start } });
    els.form = kit.h("section", { class: "panel knight-form", "aria-labelledby": "knights-form-title" }, [
      kit.h("h2", { id: "knights-form-title", text: "Start a task" }),
      els.goal,
      els.parts,
      kit.h("label", { class: "check", for: "knights-browser" }, [els.browser, kit.h("span", { text: " These parts need a browser" })]),
      kit.h("div", { class: "task-controls" }, [els.start]),
      kit.h("p", {
        class: "help",
        text: "I ask you before anything starts. Each helper works in its own isolated folder, with its own isolated terminal and, if you tick the box, its own isolated browser. Every change still asks you, and says which helper wants it. Helpers stop when the task ends.",
      }),
    ]);
    root.appendChild(els.head);
    root.appendChild(els.task);
    root.appendChild(els.form);
    built = true;
  }

  function start() {
    var parts = String(els.parts.value || "")
      .split("\n")
      .map(function (line) {
        return line.trim();
      })
      .filter(Boolean);
    var goal = String(els.goal.value || "").trim();
    if (!goal || parts.length < 2 || parts.length > 6) {
      kit.toast("Write the task and two to six parts, one per line");
      return;
    }
    ask("start", { goal: goal, subgoals: parts, browser: !!els.browser.checked }).then(function (answer) {
      if (!answer.ok) {
        kit.toast(answer.error || "That did not work");
      }
    });
  }

  function cancel() {
    ask("cancel", {}).then(function (answer) {
      if (!answer.ok) {
        kit.toast(answer.error || "That did not work");
      }
    });
  }

  function dots(knights) {
    var row = kit.h("div", { class: "knight-dots", role: "img", "aria-label": knights.length + " helpers" });
    knights.forEach(function (k) {
      row.appendChild(kit.h("span", { class: "knight-dot", "data-state": k.state, title: k.name + ": " + (STATES[k.state] || k.state) }));
    });
    return row;
  }

  function budgetLine(budget) {
    if (!budget) {
      return "";
    }
    return (
      "Model calls " + budget.model_calls.used + "/" + budget.model_calls.limit +
      " · tool calls " + budget.tool_calls.used + "/" + budget.tool_calls.limit +
      " · time " + budget.wall_s.used + "/" + budget.wall_s.limit + " s"
    );
  }

  function section(task, knight) {
    var merged = task.merged;
    if (!merged) {
      return null;
    }
    var found = null;
    merged.sections.forEach(function (s) {
      if (s.knight_id === knight.id) {
        found = s;
      }
    });
    if (!found || !found.text) {
      return null;
    }
    // A knight's answer is data: shown as plain escaped text, never Markdown or a sentence of ours.
    return text("p", found.text, { class: "knight-section" });
  }

  function renderTask(task, running) {
    kit.clear(els.task);
    els.task.appendChild(kit.h("h2", { id: "knights-task-title", text: running ? "Now" : "Last task" }));
    if (!task) {
      els.task.appendChild(kit.h("p", { class: "empty", text: "No helpers have run in this session." }));
      return;
    }
    els.task.appendChild(text("p", task.goal, { class: "knight-meta", id: "knights-goal-shown" }));
    var knights = task.knights || [];
    var summary = (TASK[task.state] || task.state) + " · " + task.active + " active of " + knights.length;
    els.task.appendChild(kit.h("p", { class: "knight-meta", id: "knights-summary", text: summary }));
    els.task.appendChild(dots(knights));
    var leases = task.leases || {};
    els.task.appendChild(
      kit.h("p", {
        class: "knight-meta",
        id: "knights-leases",
        text: "Desktop: " + (leases.desktop || "nobody") + " · Microphone: " + (leases.microphone || "nobody"),
      })
    );
    els.task.appendChild(kit.h("p", { class: "knight-meta", id: "knights-budget", text: budgetLine(task.budget) }));
    var list = kit.h("ol", { class: "knight-list" });
    knights.forEach(function (k) {
      var face = kit.h("span", { class: "mark", "data-fixed-state": MASCOT_STATE[k.state] || "idle" });
      var body = kit.h("div", {}, [
        kit.h("h3", { text: k.name + " · " + k.role }),
        kit.h("p", { class: "knight-meta" }, [
          kit.h("span", { class: "knight-state", "data-state": k.state, text: STATES[k.state] || k.state }),
          kit.h("span", { text: k.code ? " (" + k.code + ")" : "" }),
          kit.h("span", { text: k.leases && k.leases.length ? " · holds " + k.leases.join(", ") : "" }),
          kit.h("span", { class: "knight-teardown", text: k.teardown ? " · cleanup failed (" + k.teardown + ")" : "" }),
        ]),
        text("p", k.subgoal, { class: "knight-meta" }),
        kit.h("p", { class: "knight-meta", text: budgetLine(k.budget) }),
      ]);
      var answer = section(task, k);
      if (answer) {
        body.appendChild(answer);
      }
      list.appendChild(kit.h("li", { class: "knight-row", "data-knight": k.name }, [face, body]));
    });
    els.task.appendChild(list);
    var approvals = task.approvals || [];
    if (approvals.length) {
      var queue = kit.h("ul", { id: "knights-approvals", "aria-label": "Waiting for your OK" });
      approvals.forEach(function (a) {
        queue.appendChild(kit.h("li", { text: a.knight + " asks to run " + a.tool }));
      });
      els.task.appendChild(kit.h("h2", { text: "Waiting for your OK, one card at a time" }));
      els.task.appendChild(queue);
    }
    var merged = task.merged;
    if (merged && merged.conflicts && merged.conflicts.length) {
      var conflicts = kit.h("ul", { id: "knights-conflicts" });
      merged.conflicts.forEach(function (c) {
        c.answers.forEach(function (a) {
          conflicts.appendChild(text("li", a[1] + ": " + a[2]));
        });
      });
      els.task.appendChild(kit.h("h2", { text: "The helpers disagree; nothing was picked" }));
      els.task.appendChild(conflicts);
    }
    if (merged && merged.incomplete && merged.incomplete.length) {
      els.task.appendChild(
        kit.h("p", { class: "knight-meta", id: "knights-incomplete", text: "Not done: " + merged.incomplete.length + " part(s)" })
      );
    }
    if (running) {
      els.task.appendChild(
        kit.h("div", { class: "task-controls" }, [
          kit.h("button", { class: "icon-button", type: "button", id: "knights-cancel", text: "Stop every helper", on: { click: cancel } }),
        ])
      );
    }
    window.ZoroMark.mountAll(els.task);
  }

  window.ZoroKnights = {
    init: function (toolkit) {
      kit = toolkit;
      build();
    },
    update: function (next) {
      var mine = (next && next.knights) || { available: false, note: "Helpers aren't available in this window", running: false, task: null };
      view = mine;
      if (!built) {
        return;
      }
      var sig = JSON.stringify(mine);
      if (sig === signature) {
        return;
      }
      signature = sig;
      els.note.textContent = mine.note || "";
      els.form.hidden = !mine.available || !!mine.running;
      renderTask(mine.task, !!mine.running);
    },
    show: function () {
      signature = "";
      this.update({ knights: view });
    },
  };
})();
