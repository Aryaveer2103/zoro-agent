"use strict";
// The autonomy window (Phase 7, D98-D102). It reads and edits Zoro's own settings and records through
// the bridge's single `autonomy` request; every change that widens what Zoro may do opens a decision
// card, answered by the sheet in memory.js through `memory_decide`. Nothing here can approve a task
// action: this file never calls approve, deny, resume, take_over or quit, and it has no control that
// names a permission. All stored or page-derived text is set with the escaping helper `textOf`.
(function () {
  var kit = null;
  var view = {};
  var built = false;
  var signatures = {};
  var dirty = { rules: false };
  var els = {};

  function el(id) {
    return document.getElementById(id);
  }

  function ask(action, params) {
    var bridge = kit && kit.api();
    if (!bridge || !bridge.autonomy) {
      return Promise.resolve({ ok: false, error: "This window cannot reach it" });
    }
    return bridge.autonomy(action, params || {}).then(
      function (answer) {
        return answer && typeof answer === "object" ? answer : { ok: false, error: "No answer" };
      },
      function () {
        return { ok: false, error: "No answer" };
      }
    );
  }

  function act(action, params, then) {
    return ask(action, params).then(function (answer) {
      if (!answer.ok) {
        kit.toast(answer.error || "That did not work");
      } else if (then) {
        then(answer);
      }
      return answer;
    });
  }

  function button(text, onClick, extra) {
    return kit.h("button", Object.assign({ class: "icon-button", type: "button", text: text, on: { click: onClick } }, extra || {}));
  }

  function section(title, id) {
    var box = kit.h("section", { class: "panel", "aria-labelledby": id + "-title" });
    box.appendChild(kit.h("h2", { id: id + "-title", text: title }));
    return box;
  }

  function field(label, control, help) {
    var box = kit.h("div", { class: "field" });
    var id = control.id || "";
    box.appendChild(kit.h("label", { for: id, text: label }));
    box.appendChild(control);
    if (help) {
      box.appendChild(kit.h("p", { class: "help", text: help }));
    }
    return box;
  }

  function input(id, extra) {
    return kit.h("input", Object.assign({ id: id, class: "input", type: "text", autocomplete: "off", spellcheck: "false" }, extra || {}));
  }

  function lines(text) {
    return String(text || "")
      .split(/[\n,]/)
      .map(function (s) {
        return s.trim();
      })
      .filter(Boolean);
  }

  function changed(key, value) {
    var sig = JSON.stringify(value);
    if (signatures[key] === sig) {
      return false;
    }
    signatures[key] = sig;
    return true;
  }

  // ---------------------------------------------------------------- Skeleton (built once)

  function build() {
    var root = el("autonomy-root");
    kit.clear(root);
    var head = kit.h("header", { class: "memory-head" }, [
      kit.h("h1", { id: "autonomy-title", text: "What I may do on my own" }),
      kit.h("p", { class: "empty", text: "Nothing here lets me change anything without your yes. These settings only make me more careful, or let me read and suggest while you are away or busy." }),
    ]);
    root.appendChild(head);
    els.off = kit.h("p", { class: "restart", role: "status", hidden: true });
    root.appendChild(els.off);

    // Write check
    var gate = section("Write check", "au-gate");
    els.gateText = kit.h("p", { class: "mmeta" });
    els.gateModes = kit.h("div", { class: "segmented", role: "group", "aria-label": "Write check mode" });
    gate.appendChild(els.gateText);
    gate.appendChild(els.gateModes);
    gate.appendChild(kit.h("p", { class: "help", text: "A second look at each change before you are asked. It can only refuse, never approve. Strict has not been measured yet, so it stays off until you choose it." }));
    els.ruleTools = input("au-rule-tools");
    els.rulePaths = input("au-rule-paths");
    els.ruleWords = input("au-rule-words");
    els.ruleSites = input("au-rule-sites");
    els.ruleMax = input("au-rule-max", { type: "number", min: "0", max: "1000" });
    ["ruleTools", "rulePaths", "ruleWords", "ruleSites", "ruleMax"].forEach(function (key) {
      els[key].addEventListener("input", function () {
        dirty.rules = true;
      });
    });
    gate.appendChild(kit.h("h3", { class: "mmeta", text: "Your own rules (they apply in every mode, and can only stop things)" }));
    gate.appendChild(field("Never use these tools", els.ruleTools, "Separate with commas, for example workspace.organise"));
    gate.appendChild(field("Never touch paths that start with", els.rulePaths, "For example Finance/"));
    gate.appendChild(field("Never act on a target whose name has these words", els.ruleWords, "For example delete, pay"));
    gate.appendChild(field("Never act on these sites", els.ruleSites, "For example bank.example.com"));
    gate.appendChild(field("At most this many changes in one task", els.ruleMax, "Leave empty for no limit"));
    gate.appendChild(button("Save rules", saveRules, { id: "au-save-rules" }));
    root.appendChild(gate);

    // Unfinished tasks
    var unfinished = section("Unfinished tasks", "au-unfinished");
    els.unfinished = kit.h("ul", { class: "mlist", "aria-live": "polite" });
    unfinished.appendChild(kit.h("p", { class: "help", text: "Tasks that were interrupted: Zoro closed, or the network stayed away. Nothing runs again until you say so, and every step asks for your yes again." }));
    unfinished.appendChild(els.unfinished);
    root.appendChild(unfinished);

    // Waiting for you
    var waiting = section("Waiting for you", "au-waiting");
    els.waiting = kit.h("ul", { class: "mlist", "aria-live": "polite" });
    waiting.appendChild(kit.h("p", { class: "help", text: "Steps a scheduled task wanted to do while you were away. It could not do them. Opening one shows the usual approval card." }));
    waiting.appendChild(els.waiting);
    root.appendChild(waiting);

    // Scheduled tasks
    var scheduled = section("Scheduled tasks", "au-scheduled");
    els.unattended = kit.h("input", { id: "au-unattended", type: "checkbox" });
    els.unattended.addEventListener("change", function () {
      var want = els.unattended.checked;
      els.unattended.checked = !want; // The card decides; the page follows the real state.
      act("unattended.set", { on: want });
    });
    scheduled.appendChild(
      kit.h("div", { class: "field" }, [
        kit.h("label", { for: "au-unattended", text: "Run my scheduled tasks while I'm away" }),
        els.unattended,
        kit.h("p", { class: "help", text: "Off until you turn it on. They can only read; anything that would change something waits for you as a card." }),
      ])
    );
    els.background = kit.h("input", { id: "au-background", type: "checkbox" });
    els.background.addEventListener("change", function () {
      var want = els.background.checked;
      els.background.checked = !want;
      act("background.set", { on: want });
    });
    els.backgroundField = kit.h("div", { class: "field" }, [
      kit.h("label", { for: "au-background", text: "Also when my window is closed" }),
      els.background,
      kit.h("p", { class: "help", text: "A small program waits for your timers, downloads and scheduled tasks. It uses about 20 MB, no model and no key." }),
    ]);
    scheduled.appendChild(els.backgroundField);
    els.rModel = kit.h("select", { id: "au-r-model", class: "input" });
    els.rTokens = input("au-r-tokens", { type: "number", min: "1000", max: "10000000", step: "1000" });
    [els.rModel, els.rTokens].forEach(function (control) {
      control.addEventListener("change", function () {
        act("unattended.model", { model: els.rModel.value, daily_tokens: Number(els.rTokens.value) || 200000 });
      });
    });
    scheduled.appendChild(field("Model for scheduled tasks", els.rModel, "A subscription program is not used while you are away."));
    scheduled.appendChild(field("At most this many tokens a day", els.rTokens));
    els.schedules = kit.h("ul", { class: "mlist", "aria-live": "polite" });
    scheduled.appendChild(els.schedules);
    els.reports = kit.h("ul", { class: "mlist", id: "au-reports", "aria-label": "What they found" });
    scheduled.appendChild(els.reports);
    scheduled.appendChild(buildScheduleForm());
    root.appendChild(scheduled);

    // Watching and suggestions
    var watch = section("Watching and suggestions", "au-watch");
    els.watchLine = kit.h("p", { class: "mmeta", role: "status" });
    els.watchButtons = kit.h("div", { class: "task-controls" });
    els.records = kit.h("ul", { class: "mlist", "aria-label": "What was noted" });
    watch.appendChild(els.watchLine);
    watch.appendChild(els.watchButtons);
    watch.appendChild(els.records);
    watch.appendChild(buildWatchForm());
    els.suggestOn = kit.h("input", { id: "au-suggest-on", type: "checkbox" });
    els.suggestOn.addEventListener("change", function () {
      var want = els.suggestOn.checked;
      els.suggestOn.checked = !want;
      act("suggestions.set", { on: want });
    });
    watch.appendChild(
      kit.h("div", { class: "field" }, [
        kit.h("label", { for: "au-suggest-on", text: "Offer suggestions while I'm being watched" }),
        els.suggestOn,
        kit.h("p", { class: "help", text: "A suggestion is a sentence. If you tap it, it becomes an ordinary task and every change still asks you." }),
      ])
    );
    els.suggestions = kit.h("ul", { class: "mlist", "aria-live": "polite" });
    watch.appendChild(els.suggestions);
    root.appendChild(watch);

    // Notices
    var notices = section("Notices", "au-notices");
    els.notices = kit.h("ul", { class: "mlist", "aria-live": "polite" });
    notices.appendChild(els.notices);
    notices.appendChild(button("Clear notices", function () {
      act("notices.clear");
    }));
    notices.appendChild(button("Forget everything on this page…", function () {
      act("data.wipe");
    }, { id: "au-wipe" }));
    root.appendChild(notices);
    built = true;
  }

  function renderBackground(mine) {
    var back = mine.background || {};
    els.backgroundField.hidden = !back.possible;
    els.background.checked = !!back.on;
    var models = kit.models();
    var wanted = JSON.stringify([models.map(function (m) { return m.id; }), back.model]);
    if (els.rModel.dataset.shown !== wanted) {
      els.rModel.dataset.shown = wanted;
      els.rModel.textContent = "";
      els.rModel.appendChild(kit.h("option", { value: "", text: "The model of the window" }));
      models.forEach(function (m) {
        els.rModel.appendChild(kit.h("option", { value: m.id, text: m.label || m.id }));
      });
      els.rModel.value = back.model || "";
    }
    if (document.activeElement !== els.rTokens) {
      els.rTokens.value = back.daily_tokens || 200000;
    }
    els.reports.textContent = "";
    (mine.reports || []).forEach(function (report) {
      var words = { done: "Done", failed: "Did not finish", refused: "Did not run", limit: "Did not run", paused: "Paused", missed: "Missed" };
      els.reports.appendChild(kit.h("li", { class: "mrow" }, [
        kit.h("p", { class: "mtext", text: report.at + "  " + report.name + ": " + (words[report.status] || report.status) }),
        kit.h("p", { class: "mmeta", text: report.text }),
      ]));
    });
  }

  function saveRules() {
    var rules = {
      block_tools: lines(els.ruleTools.value),
      block_paths: lines(els.rulePaths.value),
      block_words: lines(els.ruleWords.value),
      block_sites: lines(els.ruleSites.value),
      max_writes_per_task: els.ruleMax.value === "" ? null : Number(els.ruleMax.value),
    };
    act("gate.rules", { rules: rules }, function (answer) {
      if (!answer.decision) {
        dirty.rules = false;
      }
    });
  }

  function buildScheduleForm() {
    var box = kit.h("form", { id: "au-schedule-form", class: "field", autocomplete: "off" });
    box.addEventListener("submit", function (event) {
      event.preventDefault();
      createSchedule();
    });
    box.appendChild(kit.h("h3", { class: "mmeta", text: "Add a scheduled task" }));
    els.sName = input("au-s-name", { maxlength: "60" });
    els.sGoal = kit.h("textarea", { id: "au-s-goal", class: "input note", maxlength: "1000", rows: "3" });
    els.sKind = kit.h("select", { id: "au-s-kind", class: "input" }, [
      kit.h("option", { value: "interval", text: "Every so often" }),
      kit.h("option", { value: "daily", text: "Every day at a time" }),
      kit.h("option", { value: "once", text: "Once (a follow-up)" }),
      kit.h("option", { value: "trigger", text: "When a new file appears" }),
    ]);
    els.sEvery = input("au-s-every", { type: "number", min: "5", max: "10080", value: "60" });
    els.sAt = input("au-s-at", { value: "09:00", maxlength: "5" });
    els.sWhen = input("au-s-when", { type: "datetime-local" });
    els.sFolder = input("au-s-folder", { placeholder: "C:\\Reports" });
    els.sExt = input("au-s-ext", { placeholder: ".pdf, .docx" });
    els.sMissed = kit.h("select", { id: "au-s-missed", class: "input" }, [
      kit.h("option", { value: "skip", text: "Skip it" }),
      kit.h("option", { value: "run_once", text: "Run it once when I'm back (within an hour)" }),
    ]);
    els.sTools = kit.h("div", { id: "au-s-tools", role: "group", "aria-label": "Tools this task may use" });
    els.sProject = kit.h("select", { id: "au-s-project", class: "input" }, [kit.h("option", { value: "", text: "No project" })]);
    box.appendChild(field("Name", els.sName));
    box.appendChild(field("What should it do?", els.sGoal, "It reads; it cannot change anything while you are away."));
    box.appendChild(field("When", els.sKind));
    els.sEveryField = field("Every (minutes)", els.sEvery);
    els.sAtField = field("At (24-hour time, every day)", els.sAt);
    els.sWhenField = field("On", els.sWhen);
    els.sFolderField = field("Watch this folder", els.sFolder, "Only names, sizes and times are looked at.");
    els.sExtField = field("Only these kinds of file", els.sExt, "Leave empty for all files");
    [els.sEveryField, els.sAtField, els.sWhenField, els.sFolderField, els.sExtField].forEach(function (node) {
      box.appendChild(node);
    });
    els.sPage = input("au-s-page", { placeholder: "The full web address" });
    els.sRead = input("au-s-read", { placeholder: "A full folder path" });
    box.appendChild(field("Only when this page changes", els.sPage, "I compare the page without a model. Leave empty to run every time."));
    box.appendChild(field("Folder it may read when the window is closed", els.sRead, "Leave empty for none."));
    box.appendChild(field("If I miss it", els.sMissed));
    box.appendChild(field("Project", els.sProject, "In a project it reads only that project's memory and is kept in its history."));
    box.appendChild(kit.h("div", { class: "label", text: "Tools it may use" }));
    box.appendChild(els.sTools);
    box.appendChild(kit.h("button", { class: "icon-button", type: "submit", id: "au-s-add", text: "Add scheduled task…" }));
    els.sKind.addEventListener("change", syncKind);
    syncKind();
    return box;
  }

  function syncKind() {
    var kind = els.sKind.value;
    els.sEveryField.hidden = kind !== "interval";
    els.sAtField.hidden = kind !== "daily";
    els.sWhenField.hidden = kind !== "once";
    els.sFolderField.hidden = kind !== "trigger";
    els.sExtField.hidden = kind !== "trigger";
  }

  function scopeName(name) {
    var cleaned = String(name || "scheduled").replace(/[^A-Za-z0-9 ._-]/g, "-").replace(/^[^A-Za-z0-9]+/, "");
    return (cleaned || "scheduled").slice(0, 40);
  }

  function createSchedule() {
    var tools = [];
    Array.prototype.forEach.call(els.sTools.querySelectorAll("input[type=checkbox]"), function (box) {
      if (box.checked) {
        tools.push(box.value);
      }
    });
    var params = {
      name: els.sName.value.trim(),
      goal: els.sGoal.value.trim(),
      scope: { name: scopeName(els.sName.value), tools: tools },
      kind: els.sKind.value,
      missed: els.sMissed.value,
    };
    if (els.sPage.value.trim()) {
      params.page = els.sPage.value.trim();
    }
    if (els.sRead.value.trim()) {
      params.folder = els.sRead.value.trim();
    }
    if (els.sProject.value) {
      params.project_id = els.sProject.value;
    }
    if (params.kind === "interval") {
      params.every_s = Math.round(Number(els.sEvery.value) * 60);
    } else if (params.kind === "daily") {
      params.at = els.sAt.value.trim();
    } else if (params.kind === "once") {
      params.when = els.sWhen.value ? els.sWhen.value + ":00" : "";
    } else {
      params.trigger = { kind: "folder", path: els.sFolder.value.trim(), extensions: lines(els.sExt.value) };
    }
    act("schedule.create", params);
  }

  function buildWatchForm() {
    var box = kit.h("form", { id: "au-watch-form", class: "field", autocomplete: "off" });
    box.addEventListener("submit", function (event) {
      event.preventDefault();
      act("observe.start", { folders: lines(els.wFolders.value), apps: lines(els.wApps.value) });
    });
    els.wFolders = kit.h("textarea", { id: "au-w-folders", class: "input note", rows: "3", placeholder: "C:\\Users\\me\\Downloads" });
    els.wApps = input("au-w-apps", { placeholder: "excel.exe, code.exe" });
    box.appendChild(kit.h("h3", { class: "mmeta", text: "Watch and help (this session only)" }));
    box.appendChild(field("Folders to watch (one per line)", els.wFolders, "I note only new file names there. Never contents, window titles or anything on screen."));
    box.appendChild(field("Apps to watch (program names)", els.wApps, "I note only when one of them comes to the front."));
    els.wStart = kit.h("button", { class: "icon-button", type: "submit", id: "au-w-start", text: "Start watching…" });
    box.appendChild(els.wStart);
    return box;
  }

  // ---------------------------------------------------------------- Dynamic parts

  var MODE_LABEL = [["off", "Off"], ["advisory", "Advisory"], ["enforcing", "Strict"]];
  var STATUS = {
    ready: "Ready to finish",
    needs_decision: "A step may or may not have happened",
    cannot_redo: "Your model does the open step again",
    nothing_left: "Interrupted; the finished steps are kept",
    damaged: "The record is damaged",
  };
  var STATE = { pending: "not done yet", uncertain: "may have happened", done: "done", dropped: "given up" };

  function renderGate(gate) {
    els.gateText.textContent = gate.text || "";
    kit.clear(els.gateModes);
    MODE_LABEL.forEach(function (pair) {
      els.gateModes.appendChild(
        kit.h("button", {
          type: "button",
          "aria-pressed": gate.mode === pair[0] ? "true" : "false",
          text: pair[1],
          on: {
            click: function () {
              act("gate.set", { mode: pair[0] });
            },
          },
        })
      );
    });
    if (!dirty.rules) {
      var rules = gate.rules || {};
      els.ruleTools.value = (rules.block_tools || []).join(", ");
      els.rulePaths.value = (rules.block_paths || []).join(", ");
      els.ruleWords.value = (rules.block_words || []).join(", ");
      els.ruleSites.value = (rules.block_sites || []).join(", ");
      els.ruleMax.value = rules.max_writes_per_task === null || rules.max_writes_per_task === undefined ? "" : String(rules.max_writes_per_task);
    }
  }

  function renderUnfinished(rows) {
    kit.clear(els.unfinished);
    if (!rows.length) {
      els.unfinished.appendChild(kit.h("li", { class: "empty", text: "Nothing was left unfinished." }));
      return;
    }
    rows.forEach(function (row) {
      var item = kit.h("li", { class: "mrow-static" });
      item.appendChild(kit.textOf(row.goal || "(damaged record)", kit.h("p", { class: "mgoal" })));
      item.appendChild(kit.h("p", { class: "mmeta", text: (STATUS[row.status] || row.status) + (row.started ? " · started " + row.started : "") }));
      if (row.damaged) {
        item.appendChild(kit.textOf(row.damaged, kit.h("p", { class: "help" })));
      }
      (row.steps || []).forEach(function (step) {
        var line = kit.h("p", { class: "help" });
        line.appendChild(kit.textOf((STATE[step.state] || step.state) + ": " + step.text + (step.redo || step.state !== "pending" ? "" : " (" + (step.why || "can't be redone") + ")"), kit.h("span")));
        item.appendChild(line);
        if (step.state === "uncertain") {
          var pair = kit.h("div", { class: "task-controls" });
          pair.appendChild(button("It happened", function () {
            act("unfinished.resolve", { id: row.id, step: step.id, choice: "done" });
          }));
          pair.appendChild(button("It did not happen", function () {
            act("unfinished.resolve", { id: row.id, step: step.id, choice: "not_done" }); // Asks me again.
          }));
          item.appendChild(pair);
        }
      });
      var controls = kit.h("div", { class: "task-controls" });
      if (["ready", "nothing_left", "cannot_redo"].indexOf(row.status) >= 0) {
        controls.appendChild(button("Go on with it", function () {
          act("unfinished.resume", { id: row.id });
        }));
      }
      controls.appendChild(button("Forget this task…", function () {
        act("unfinished.discard", { id: row.id });
      }));
      item.appendChild(controls);
      els.unfinished.appendChild(item);
    });
  }

  function renderWaiting(rows) {
    kit.clear(els.waiting);
    if (!rows.length) {
      els.waiting.appendChild(kit.h("li", { class: "empty", text: "Nothing is waiting for you." }));
      return;
    }
    rows.forEach(function (row) {
      var item = kit.h("li", { class: "mrow-static" });
      item.appendChild(kit.textOf("From " + row.from + ": " + row.text, kit.h("p", { class: "mgoal" })));
      item.appendChild(kit.h("p", { class: "mmeta", text: (row.page ? row.page + " · " : "") + row.created }));
      if (!row.redo) {
        item.appendChild(kit.textOf(row.why || "I can't redo this kind of step.", kit.h("p", { class: "help" })));
      }
      var controls = kit.h("div", { class: "task-controls" });
      if (row.state === "uncertain") {
        controls.appendChild(button("It happened", function () {
          act("queue.resolve", { id: row.id, choice: "done" });
        }));
        controls.appendChild(button("It did not happen", function () {
          act("queue.resolve", { id: row.id, choice: "not_done" });
        }));
      } else {
        controls.appendChild(button("Open it", function () {
          act("queue.open", { id: row.id });
        }, { disabled: !row.redo }));
      }
      controls.appendChild(button("Drop it…", function () {
        act("queue.dismiss", { id: row.id });
      }));
      item.appendChild(controls);
      els.waiting.appendChild(item);
    });
  }

  function renderSchedules(rows) {
    kit.clear(els.schedules);
    if (!rows.length) {
      els.schedules.appendChild(kit.h("li", { class: "empty", text: "No scheduled tasks." }));
      return;
    }
    rows.forEach(function (row) {
      var item = kit.h("li", { class: "mrow-static" });
      item.appendChild(kit.textOf(row.name, kit.h("p", { class: "mgoal" })));
      item.appendChild(kit.h("p", { class: "mmeta", text: row.when + " · " + (row.enabled ? "on" : "off") }));
      item.appendChild(kit.textOf(row.goal, kit.h("p", { class: "help" })));
      item.appendChild(kit.textOf("Tools: " + (row.tools.join(", ") || "none"), kit.h("p", { class: "help" })));
      var controls = kit.h("div", { class: "task-controls" });
      controls.appendChild(button(row.enabled ? "Turn off" : "Turn on…", function () {
        act("schedule.enable", { id: row.id, on: !row.enabled });
      }));
      controls.appendChild(button("Remove…", function () {
        act("schedule.remove", { id: row.id });
      }));
      item.appendChild(controls);
      els.schedules.appendChild(item);
    });
  }

  function renderTools(tools) {
    kit.clear(els.sTools);
    (tools || []).forEach(function (tool, index) {
      var id = "au-tool-" + index;
      els.sTools.appendChild(
        kit.h("div", { class: "tool-choice" }, [
          kit.h("input", { id: id, type: "checkbox", value: tool.name }),
          kit.h("label", { for: id, text: tool.name + (tool.write ? " (waits for you)" : "") }),
        ])
      );
    });
  }

  function renderProjects(projects) {
    var keep = els.sProject.value;
    kit.clear(els.sProject);
    els.sProject.appendChild(kit.h("option", { value: "", text: "No project" }));
    projects.forEach(function (project) {
      els.sProject.appendChild(kit.textOf(project.name, kit.h("option", { value: project.id })));
    });
    els.sProject.value = keep;
  }

  function renderWatch(observe, suggestions) {
    var state = observe.state || "off";
    els.watchLine.textContent =
      state === "off"
        ? "Not watching. Watching is off at every start and I never keep it between sessions."
        : observe.line + (state === "on" ? " Press " + (observe.pause_key || "the pause key") + " to pause." : "");
    kit.clear(els.watchButtons);
    if (state === "on") {
      els.watchButtons.appendChild(button("Pause", function () {
        act("observe.pause");
      }, { id: "au-w-pause" }));
    }
    if (state === "paused") {
      els.watchButtons.appendChild(button("Resume", function () {
        act("observe.resume");
      }, { id: "au-w-resume" }));
    }
    if (state !== "off") {
      els.watchButtons.appendChild(button("Stop and forget", function () {
        act("observe.stop");
      }, { id: "au-w-stop" }));
      els.watchButtons.appendChild(button("Clear what was noted", function () {
        act("observe.clear");
      }));
    }
    els.wStart.disabled = state !== "off";
    kit.clear(els.records);
    (observe.records || []).forEach(function (record) {
      els.records.appendChild(kit.textOf(record.time + " · " + (record.kind === "app" ? "came to the front: " : "new file in " + record.where + ": ") + record.name, kit.h("li", { class: "mmeta" })));
    });
    els.suggestOn.checked = !!suggestions.on;
    kit.clear(els.suggestions);
    (suggestions.live || []).forEach(function (suggestion) {
      var item = kit.h("li", { class: "mrow-static" });
      item.appendChild(kit.textOf(suggestion.text, kit.h("p", { class: "mgoal" })));
      var controls = kit.h("div", { class: "task-controls" });
      controls.appendChild(button("Do it", function () {
        act("suggestion.accept", { id: suggestion.id }, function () {
          kit.setMode("chat");
        });
      }));
      controls.appendChild(button("Not now", function () {
        act("suggestion.dismiss", { id: suggestion.id });
      }));
      item.appendChild(controls);
      els.suggestions.appendChild(item);
    });
  }

  function renderNotices(rows) {
    kit.clear(els.notices);
    if (!rows.length) {
      els.notices.appendChild(kit.h("li", { class: "empty", text: "Nothing new." }));
      return;
    }
    rows.forEach(function (row) {
      els.notices.appendChild(kit.textOf(row.text, kit.h("li", { class: "mmeta" })));
    });
  }

  // The home screen's "Scheduled" panel lists the names and times; nothing more.
  function renderHome(rows) {
    var list = el("scheduled-list");
    if (!list) {
      return;
    }
    kit.clear(list);
    el("scheduled-empty").hidden = rows.length > 0;
    el("scheduled").hidden = rows.length === 0;
    rows.forEach(function (row) {
      list.appendChild(kit.textOf(row.name + " · " + row.when + (row.enabled ? "" : " (off)"), kit.h("li")));
    });
  }

  // ---------------------------------------------------------------- Watch bar (always visible)

  function renderBar(observe) {
    var bar = el("watchbar");
    var state = observe && observe.state ? observe.state : "off";
    bar.hidden = state === "off";
    if (state === "off") {
      return;
    }
    var places = (observe.places || []).join(", ");
    el("watchbar-text").textContent =
      state === "paused" ? "Watching is paused. Nothing is being looked at." : "Watching " + places + " only. I never act on my own.";
    el("watchbar-pause").hidden = state !== "on";
    el("watchbar-resume").hidden = state !== "paused";
  }

  // ---------------------------------------------------------------- Public

  window.ZoroAutonomy = {
    init: function (toolkit) {
      kit = toolkit;
      build();
      el("watchbar-pause").addEventListener("click", function () {
        act("observe.pause");
      });
      el("watchbar-resume").addEventListener("click", function () {
        act("observe.resume");
      });
      el("watchbar-stop").addEventListener("click", function () {
        act("observe.stop");
      });
    },
    update: function (next) {
      var mine = (next && next.autonomy) || { on: false, problem: "Not ready yet." };
      view = mine;
      renderBar(mine.on ? mine.observe : null);
      if (changed("home", mine.schedules)) {
        renderHome(mine.schedules || []);
      }
      if (!built) {
        return;
      }
      els.off.hidden = !!mine.on;
      els.off.textContent = mine.on ? "" : mine.problem || "Autonomy is off.";
      if (!mine.on) {
        return;
      }
      els.unattended.checked = !!mine.unattended;
      renderBackground(mine);
      if (changed("gate", mine.gate)) {
        renderGate(mine.gate);
      }
      if (changed("unfinished", mine.unfinished)) {
        renderUnfinished(mine.unfinished || []);
      }
      if (changed("waiting", mine.waiting)) {
        renderWaiting(mine.waiting || []);
      }
      if (changed("schedules", mine.schedules)) {
        renderSchedules(mine.schedules || []);
      }
      if (changed("tools", mine.tools)) {
        renderTools(mine.tools || []);
      }
      if (changed("projects", mine.projects)) {
        renderProjects(mine.projects || []);
      }
      if (changed("watch", [mine.observe, mine.suggestions])) {
        renderWatch(mine.observe || {}, mine.suggestions || {});
      }
      if (changed("notices", mine.notices)) {
        renderNotices(mine.notices || []);
      }
    },
    show: function () {
      signatures = {};
      this.update({ autonomy: view });
    },
  };
})();
