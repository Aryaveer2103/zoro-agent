"use strict";
// The memory window (Phase 6, D92). It reads and edits the person's own stored data through the
// bridge's single `memory` request and answers decision cards through `memory_decide`. Nothing
// here can approve a task action: those buttons live on the approval card in app.js, and this
// file never calls approve, deny, resume, take_over or quit. All text is set with textContent
// (stored text can come from pages and models, so it goes through the escaping helper `textOf`).
(function () {
  var MAX_ROWS = 500; // The most rows any list keeps in the page; search to narrow it.
  var CAPPED = " Showing the first 500; search to narrow it down.";
  var kit = null;
  var view = {};
  var tab = "facts";
  var token = 0; // Bumped on every render: an answer for an older render is dropped.
  var decisionId = null;
  var decisionShownAt = 0;
  var decisionArming = 600;
  var hadDecision = false;
  var wasRunning = false;
  var state = {
    history: { query: "", rows: [], more: null, detail: null, status: "", focus: null },
    facts: { filter: "all", query: "", rows: [], more: false, detail: null, status: "", focus: null },
    skills: { query: "", rows: [], more: false, detail: null, status: "" },
    projects: { rows: [], detail: null, status: "", report: null },
  };

  function el(id) {
    return document.getElementById(id);
  }

  function ask(action, params) {
    var bridge = kit && kit.api();
    if (!bridge || !bridge.memory) {
      return Promise.resolve({ ok: false, error: "Memory is unavailable in this window" });
    }
    return bridge.memory(action, params || {}).then(
      function (answer) {
        return answer && typeof answer === "object" ? answer : { ok: false, error: "No answer" };
      },
      function () {
        return { ok: false, error: "No answer" };
      }
    );
  }

  function when(iso) {
    var date = new Date(iso);
    if (isNaN(date.getTime())) {
      return "";
    }
    return date.toLocaleString([], { month: "short", day: "numeric", hour: "2-digit", minute: "2-digit" });
  }

  function failed(answer) {
    kit.toast(answer.error || "That did not work");
  }

  function button(text, onClick, extra) {
    return kit.h("button", Object.assign({ class: "icon-button", type: "button", text: text, on: { click: onClick } }, extra || {}));
  }

  // ---------------------------------------------------------------- Tabs

  var TABS = [
    { id: "facts", label: "What I know", render: renderFacts },
    { id: "skills", label: "Skills", render: renderSkills },
    { id: "projects", label: "Projects", render: renderProjects },
    { id: "history", label: "History", render: renderHistory },
    { id: "data", label: "Your data", render: renderData },
  ];

  function renderTabs() {
    var bar = el("memory-tabs");
    kit.clear(bar);
    TABS.forEach(function (item) {
      bar.appendChild(
        kit.h("button", {
          type: "button",
          "aria-pressed": item.id === tab ? "true" : "false",
          text: item.label,
          on: {
            click: function () {
              select(item.id);
            },
          },
        })
      );
    });
  }

  function select(next) {
    tab = next;
    refresh();
  }

  function refresh() {
    var current = view && view.on;
    var off = el("memory-off");
    off.hidden = !!current;
    off.textContent = current ? "" : (view && view.problem) || "Memory is off.";
    renderTabs();
    var scope = el("memory-scope");
    scope.textContent = !current
      ? ""
      : view.project
        ? "Working in the project “" + view.project.name + "”: only its memory, skills and history are used."
        : "No project: only what belongs to no project is used.";
    var body = el("memory-body");
    kit.clear(body);
    token++;
    if (!current) {
      return;
    }
    TABS.forEach(function (item) {
      if (item.id === tab) {
        item.render(body, token);
      }
    });
  }

  // ---------------------------------------------------------------- What I know (profile memory)

  var FILTERS = [
    ["all", "All"],
    ["usable", "In use"],
    ["waiting", "Waiting for you"],
    ["held", "Held back"],
  ];
  var SOURCES = { viewer: "You typed it here", run: "A task", message: "A message", correction: "A correction you made" };

  function statusLabel(item) {
    return item.status === "in_use" ? "in use" : item.status === "waiting" ? "waiting for you" : "held back";
  }

  function renderFacts(body, mine) {
    var s = state.facts;
    var kind = "fact";
    var addBox = kit.h("textarea", { class: "input note", id: "fact-new", maxlength: "300", "aria-label": "Something to remember", placeholder: "Something you want me to remember…" });
    var kindBar = kit.h("div", { class: "segmented", role: "group", "aria-label": "Kind" });
    function paintKind() {
      kit.clear(kindBar);
      [["fact", "A fact"], ["preference", "A preference"]].forEach(function (pair) {
        kindBar.appendChild(
          kit.h("button", {
            type: "button",
            "aria-pressed": kind === pair[0] ? "true" : "false",
            text: pair[1],
            on: {
              click: function () {
                kind = pair[0];
                paintKind();
              },
            },
          })
        );
      });
    }
    paintKind();
    var adder = kit.h("section", { class: "panel" }, [
      kit.h("h2", { text: "Tell me something" }),
      addBox,
      kit.h("div", { class: "task-controls" }, [
        kindBar,
        button("Remember it", function () {
          ask("mem.add", { content: addBox.value, kind: kind }).then(function (answer) {
            if (mine !== token) {
              return;
            }
            if (!answer.ok) {
              return failed(answer);
            }
            addBox.value = "";
            kit.toast("Remembered, as something you told me");
            s.focus = answer.data.id;
            load(true);
          });
        }),
      ]),
      kit.h("p", { class: "help", text: "Passwords, one-time codes and card numbers are never kept. Text that reads like an instruction to me is kept but never used." }),
    ]);
    var filters = kit.h("div", { class: "segmented", role: "group", "aria-label": "Show" });
    FILTERS.forEach(function (pair) {
      filters.appendChild(
        kit.h("button", {
          type: "button",
          "aria-pressed": s.filter === pair[0] ? "true" : "false",
          text: pair[1],
          on: {
            click: function () {
              s.filter = pair[0];
              s.rows = [];
              s.detail = null;
              refresh();
            },
          },
        })
      );
    });
    var search = kit.h("input", { class: "input", id: "fact-query", type: "search", maxlength: "200", placeholder: "Search what I know…", "aria-label": "Search what I know", value: s.query });
    var form = kit.h("form", { class: "toolbar", role: "search" }, [search, button("Search", function () {}, { type: "submit" })]);
    form.addEventListener("submit", function (event) {
      event.preventDefault();
      s.query = search.value.trim();
      load(true);
    });
    var list = kit.h("ul", { class: "mlist", id: "fact-list" });
    var more = button("Show more", function () { load(false); }, { id: "fact-more", hidden: true });
    var status = kit.h("p", { class: "empty", id: "fact-status", role: "status", text: s.status });
    var detail = kit.h("section", { class: "panel mdetail", id: "fact-detail", "aria-label": "Memory" });
    body.appendChild(
      kit.h("div", { class: "memory-grid" }, [
        kit.h("div", {}, [adder, kit.h("div", { class: "toolbar" }, [filters]), form, status, list, more]),
        detail,
      ])
    );
    paintRows();
    paintDetail();

    function load(fresh) {
      if (fresh) {
        s.rows = [];
        s.more = false;
      }
      var searching = s.query !== "";
      var offset = fresh ? 0 : s.rows.length;
      var request = searching
        ? ask("mem.search", { query: s.query, state: s.filter, offset: offset })
        : ask("mem.list", { state: s.filter, offset: offset });
      request.then(function (answer) {
        if (mine !== token) {
          return;
        }
        if (!answer.ok) {
          return failed(answer);
        }
        s.rows = s.rows.concat(answer.data.memories);
        s.more = answer.data.has_more;
        var capped = s.rows.length >= MAX_ROWS;
        if (capped) {
          s.rows = s.rows.slice(0, MAX_ROWS);
          s.more = false;
        }
        s.status = !s.rows.length ? (searching ? "Nothing matches that." : "Nothing here yet.") : "Newest first." + (capped ? CAPPED : "");
        paintRows();
        if (s.focus) {
          var target = s.focus;
          s.focus = null;
          open(target);
        }
      });
    }

    function open(id) {
      ask("mem.get", { id: id }).then(function (answer) {
        if (mine !== token) {
          return;
        }
        if (!answer.ok) {
          return failed(answer);
        }
        s.detail = answer.data;
        paintRows();
        paintDetail();
      });
    }

    function paintRows() {
      kit.clear(list);
      status.textContent = s.status;
      s.rows.forEach(function (item) {
        list.appendChild(
          kit.h("li", {}, [
            kit.h(
              "button",
              {
                class: "mrow",
                type: "button",
                "data-id": item.id,
                "aria-pressed": s.detail && s.detail.id === item.id ? "true" : "false",
                on: {
                  click: function () {
                    open(item.id);
                  },
                },
              },
              [
                kit.textOf(item.content, kit.h("span", { class: "mgoal" })),
                kit.h("span", { class: "mmeta", text: [item.by, statusLabel(item), item.created_at.slice(0, 10)].join(" · ") }),
              ]
            ),
          ])
        );
      });
      more.hidden = !s.more;
    }

    function paintDetail() {
      kit.clear(detail);
      var item = s.detail;
      if (!item) {
        detail.appendChild(kit.h("p", { class: "empty", text: "Pick something to see where it came from." }));
        return;
      }
      detail.appendChild(kit.h("h2", { text: item.kind === "fact" ? "A fact" : "A preference" }));
      var text = kit.h("textarea", { class: "input note", id: "fact-text", maxlength: "300", "aria-label": "What I remember" });
      text.value = item.content;
      detail.appendChild(text);
      detail.appendChild(kit.h("p", { class: "mmeta", text: [item.by, statusLabel(item), "kept " + when(item.created_at)].join(" · ") }));
      if (item.status === "held_back") {
        detail.appendChild(kit.h("p", { class: "restart", text: (item.flag_reason || "") + " Edit it if you meant something else." }));
      } else if (item.status === "waiting") {
        detail.appendChild(kit.h("p", { class: "restart", text: "I worked this out; you didn't say it. I won't use it as a fact about you until you confirm it." }));
      }
      var actions = kit.h("div", { class: "task-controls" }, [
        button("Save change", function () {
          ask("mem.edit", { id: item.id, content: text.value }).then(function (answer) {
            if (!answer.ok) {
              return failed(answer);
            }
            s.detail = answer.data;
            kit.toast(answer.data.status === "waiting" ? "Saved. It needs your confirmation again" : "Saved");
            load(true);
          });
        }),
      ]);
      if (item.status === "waiting") {
        actions.appendChild(
          button("Confirm…", function () {
            ask("mem.confirm", { id: item.id }).then(function (answer) {
              if (!answer.ok) {
                failed(answer);
              }
            });
          })
        );
      }
      actions.appendChild(
        button("Delete…", function () {
          ask("mem.delete", { id: item.id }).then(function (answer) {
            if (!answer.ok) {
              failed(answer);
            }
          });
        })
      );
      detail.appendChild(actions);
      detail.appendChild(kit.h("h3", { text: "Where it came from" }));
      var source = kit.h("dl", { class: "facts", id: "fact-source" });
      [
        ["Source", SOURCES[item.source.kind] || item.source.kind],
        ["Reference", item.source.ref],
        ["Said", item.source.excerpt || "(nothing quoted)"],
        ["Date", when(item.created_at)],
      ].forEach(function (pair) {
        source.appendChild(kit.h("dt", { text: pair[0] }));
        source.appendChild(kit.textOf(pair[1], kit.h("dd")));
      });
      detail.appendChild(source);
      if (item.source.run_id) {
        detail.appendChild(
          item.source.run_available
            ? button("Open that task", function () {
                openRun(item.source.run_id);
              }, { id: "fact-open-run" })
            : kit.h("p", { class: "help", text: "That task is no longer in your history; this memory stays until you delete it." })
        );
      }
      if (item.revisions && item.revisions.length) {
        detail.appendChild(kit.h("h3", { text: "Earlier wordings" }));
        var earlier = kit.h("ul", { class: "mlist", id: "fact-earlier" });
        var shown = 0;
        var total = item.revisions_total || item.revisions.length;
        var moreHolder = kit.h("div", {});
        var addWordings = function (revisions) {
          revisions.forEach(function (revision) {
            earlier.appendChild(
              kit.h("li", {}, [
                kit.textOf(revision.content, kit.h("span", { class: "mgoal" })),
                kit.h("span", { class: "mmeta", text: revision.reason + " · " + when(revision.changed_at) }),
              ])
            );
          });
          shown += revisions.length;
          kit.clear(moreHolder);
          if (shown < total) {
            moreHolder.appendChild(
              button("Show earlier wordings (" + (total - shown) + " more)", function () {
                ask("mem.get", { id: item.id, rev_offset: shown }).then(function (answer) {
                  if (!answer.ok) {
                    return failed(answer);
                  }
                  addWordings(answer.data.revisions || []);
                });
              }, { id: "fact-earlier-more" })
            );
          }
        };
        addWordings(item.revisions);
        detail.appendChild(earlier);
        detail.appendChild(moreHolder);
      }
    }

    if (!s.rows.length) {
      load(true);
    } else if (s.focus) {
      var target = s.focus;
      s.focus = null;
      open(target);
    }
  }

  function openRun(id) {
    tab = "history";
    state.history.focus = id;
    refresh();
  }

  // ---------------------------------------------------------------- History

  function renderHistory(body, mine) {
    var s = state.history;
    var search = kit.h("input", {
      class: "input",
      id: "history-query",
      type: "search",
      maxlength: "200",
      placeholder: "Search what I did…",
      "aria-label": "Search history",
      value: s.query,
    });
    var form = kit.h("form", { class: "toolbar", role: "search" }, [
      search,
      button("Search", function () {}, { type: "submit" }),
      s.query ? button("Clear", function () { s.query = ""; load(true); }) : null,
    ]);
    form.addEventListener("submit", function (event) {
      event.preventDefault();
      s.query = search.value.trim();
      load(true);
    });
    var list = kit.h("ul", { class: "mlist", id: "history-list" });
    var more = button("Show more", function () { load(false); }, { id: "history-more", hidden: true });
    var status = kit.h("p", { class: "empty", id: "history-status", role: "status", text: s.status });
    var detail = kit.h("section", { class: "panel mdetail", id: "history-detail", "aria-label": "Run" });
    body.appendChild(
      kit.h("div", { class: "memory-grid" }, [
        kit.h("div", {}, [form, status, list, more]),
        detail,
      ])
    );
    paintRows();
    paintDetail();

    function load(fresh) {
      if (fresh) {
        s.rows = [];
        s.more = null;
        s.detail = null;
      }
      var searching = s.query !== "";
      var offset = searching && !fresh ? s.rows.length : 0;
      var request = searching
        ? ask("runs.search", { query: s.query, offset: offset })
        : ask("runs.list", s.more && !fresh ? { before: s.more } : {});
      request.then(function (answer) {
        if (mine !== token) {
          return;
        }
        if (!answer.ok) {
          return failed(answer);
        }
        var data = answer.data;
        var rows = searching ? data.results : data.runs;
        s.rows = s.rows.concat(rows);
        s.more = searching ? (data.has_more ? s.rows.length : null) : data.next_before;
        var capped = s.rows.length >= MAX_ROWS;
        if (capped) {
          s.rows = s.rows.slice(0, MAX_ROWS);
          s.more = null;
        }
        s.status = !s.rows.length
          ? searching ? "Nothing matches that." : "No runs kept yet. Finished tasks appear here."
          : (searching ? "Matches, best first." : "Newest first. Zoro keeps the last 2,000 runs.") + (capped ? CAPPED : "");
        paintRows();
      });
    }

    function open(id) {
      ask("runs.get", { id: id }).then(function (answer) {
        if (mine !== token) {
          return;
        }
        if (!answer.ok) {
          return failed(answer);
        }
        s.detail = answer.data;
        paintDetail();
        paintRows();
      });
    }

    function paintRows() {
      kit.clear(list);
      status.textContent = s.status;
      s.rows.forEach(function (row) {
        var meta = [when(row.finished_at), row.status].concat(row.verification === "evidence_bound" ? ["cited"] : []);
        list.appendChild(
          kit.h("li", {}, [
            kit.h(
              "button",
              {
                class: "mrow",
                type: "button",
                "data-id": row.id,
                "aria-pressed": s.detail && s.detail.id === row.id ? "true" : "false",
                on: {
                  click: function () {
                    open(row.id);
                  },
                },
              },
              [
                kit.textOf(row.goal, kit.h("span", { class: "mgoal" })),
                kit.h("span", { class: "mmeta", text: meta.join(" · ") }),
                row.snippet ? kit.textOf(row.snippet, kit.h("span", { class: "msnippet" })) : null,
              ]
            ),
          ])
        );
      });
      more.hidden = !s.more;
    }

    function paintDetail() {
      kit.clear(detail);
      var run = s.detail;
      if (!run) {
        detail.appendChild(kit.h("p", { class: "empty", text: "Pick a run to read it." }));
        return;
      }
      detail.appendChild(kit.h("h2", { text: "Run" }));
      detail.appendChild(kit.textOf(run.goal, kit.h("p", { class: "mtitle" })));
      detail.appendChild(
        kit.h("p", { class: "mmeta", text: [when(run.started_at), run.status, run.verification || "not cited", run.model_calls + " model calls", run.tool_count + " tool calls"].join(" · ") })
      );
      if (run.failure_code) {
        detail.appendChild(kit.h("p", { class: "mmeta", text: "Stopped: " + run.failure_code }));
      }
      if (run.final_result) {
        detail.appendChild(kit.h("h3", { text: "What I said" }));
        detail.appendChild(kit.textOf(run.final_result, kit.h("p", { class: "manswer" })));
      }
      detail.appendChild(kit.h("h3", { text: "Steps" }));
      if (!run.steps.length) {
        detail.appendChild(kit.h("p", { class: "empty", text: "No tools were used." }));
      } else {
        var rows = run.steps.map(function (step) {
          return kit.h("tr", {}, [
            kit.h("td", { text: String(step.ordinal + 1) }),
            kit.h("td", { text: step.tool }),
            kit.textOf(step.args, kit.h("td", { class: "mono" })),
            kit.textOf(step.result, kit.h("td", { class: "mono" })),
            kit.h("td", { text: step.cited ? "cited" : "", title: step.cited ? "Cited as evidence for the answer" : "" }),
          ]);
        });
        detail.appendChild(
          kit.h("div", { class: "scroll-x" }, [
            kit.h("table", { class: "history" }, [
              kit.h("thead", {}, [kit.h("tr", {}, ["#", "Tool", "What", "Result", ""].map(function (t) { return kit.h("th", { text: t }); }))]),
              kit.h("tbody", {}, rows),
            ]),
          ])
        );
        if (run.omitted_steps) {
          detail.appendChild(kit.h("p", { class: "empty", text: run.omitted_steps + " more steps were not kept." }));
        }
      }
      var note = kit.h("textarea", { class: "input note", id: "history-note", maxlength: "500", "aria-label": "Your note", placeholder: "Add a note of your own…" });
      note.value = run.note || "";
      detail.appendChild(kit.h("h3", { text: "Your note" }));
      detail.appendChild(note);
      detail.appendChild(
        kit.h("div", { class: "task-controls" }, [
          button("Save note", function () {
            ask("runs.note", { id: run.id, note: note.value }).then(function (answer) {
              if (!answer.ok) {
                return failed(answer);
              }
              run.note = note.value;
              kit.toast("Note saved");
            });
          }),
          button("Delete this run…", function () {
            ask("runs.delete", { id: run.id }).then(function (answer) {
              if (!answer.ok) {
                failed(answer);
              }
            });
          }),
        ])
      );
      detail.appendChild(kit.h("p", { class: "help", text: "A run's facts can't be edited, so the record stays honest. Notes are yours." }));
    }

    if (!s.rows.length) {
      load(true);
    }
    if (s.focus) {
      var wanted = s.focus;
      s.focus = null;
      open(wanted);
    }
  }

  // ---------------------------------------------------------------- Skills (learned procedures)

  function renderSkills(body, mine) {
    var s = state.skills;
    var offer = view && view.offer;
    var offerBox = null;
    if (offer) {
      offerBox = kit.h("section", { class: "panel", id: "skill-offer" }, [
        kit.h("h2", { text: "I can remember my last task" }),
        kit.textOf(offer.name, kit.h("p", { class: "mtitle" })),
        kit.h("p", { class: "help", text: offer.steps.length + (offer.steps.length === 1 ? " step" : " steps") + ". A skill is a plan I follow, not a permission: every run looks at the page again, finds each target again and asks before every write." }),
        kit.h("div", { class: "task-controls" }, [
          button("Review and save…", function () {
            ask("skill.propose").then(function (answer) {
              if (!answer.ok) {
                failed(answer);
              }
            });
          }, { id: "skill-offer-review" }),
          button("Not now", function () {
            ask("skill.dismiss");
          }),
        ]),
      ]);
    }
    var search = kit.h("input", { class: "input", id: "skill-query", type: "search", maxlength: "200", placeholder: "Search skills…", "aria-label": "Search skills", value: s.query });
    var form = kit.h("form", { class: "toolbar", role: "search" }, [search, button("Search", function () {}, { type: "submit" })]);
    form.addEventListener("submit", function (event) {
      event.preventDefault();
      s.query = search.value.trim();
      load(true);
    });
    var list = kit.h("ul", { class: "mlist", id: "skill-list" });
    var more = button("Show more", function () { load(false); }, { id: "skill-more", hidden: true });
    var status = kit.h("p", { class: "empty", id: "skill-status", role: "status", text: s.status });
    var detail = kit.h("section", { class: "panel mdetail", id: "skill-detail", "aria-label": "Skill" });
    body.appendChild(
      kit.h("div", { class: "memory-grid" }, [kit.h("div", {}, [offerBox, form, status, list, more, appNotes()]), detail])
    );
    paintRows();
    paintDetail();

    function load(fresh) {
      if (fresh) {
        s.rows = [];
        s.more = false;
      }
      var searching = s.query !== "";
      var offset = fresh ? 0 : s.rows.length;
      (searching ? ask("skill.search", { query: s.query, offset: offset }) : ask("skill.list", { offset: offset })).then(function (answer) {
        if (mine !== token) {
          return;
        }
        if (!answer.ok) {
          return failed(answer);
        }
        s.rows = s.rows.concat(answer.data.skills);
        s.more = answer.data.has_more;
        var capped = s.rows.length >= MAX_ROWS;
        if (capped) {
          s.rows = s.rows.slice(0, MAX_ROWS);
          s.more = false;
        }
        s.status = !s.rows.length
          ? searching ? "Nothing matches that." : "No skills yet. After a task with several steps I'll offer to save how I did it."
          : "Newest first." + (capped ? CAPPED : "");
        paintRows();
      });
    }

    function open(id, version) {
      ask("skill.get", version ? { id: id, version: version } : { id: id }).then(function (answer) {
        if (mine !== token) {
          return;
        }
        if (!answer.ok) {
          return failed(answer);
        }
        s.detail = answer.data;
        paintRows();
        paintDetail();
      });
    }

    function paintRows() {
      kit.clear(list);
      status.textContent = s.status;
      s.rows.forEach(function (item) {
        var meta = ["v" + item.current_version, item.scope === "everywhere" ? "everywhere" : "this project", item.enabled ? "on" : "switched off"];
        if (item.flagged) {
          meta.push("held back");
        }
        list.appendChild(
          kit.h("li", {}, [
            kit.h(
              "button",
              {
                class: "mrow",
                type: "button",
                "data-id": item.id,
                "aria-pressed": s.detail && s.detail.id === item.id ? "true" : "false",
                on: {
                  click: function () {
                    open(item.id, null);
                  },
                },
              },
              [kit.textOf(item.name, kit.h("span", { class: "mgoal" })), kit.h("span", { class: "mmeta", text: meta.join(" · ") })]
            ),
          ])
        );
      });
      more.hidden = !s.more;
    }

    // Short notes per app (D179). Only a checked success or the person makes one.
    function appNotes() {
      var box = kit.h("section", { class: "panel", id: "app-notes" }, [kit.h("h2", { text: "Notes about apps" })]);
      var rows = kit.h("ul", { class: "mlist" });
      var app = kit.h("input", { class: "input", id: "note-app", maxlength: "60", placeholder: "App or site", "aria-label": "App or site" });
      var text = kit.h("input", { class: "input", id: "note-text", maxlength: "120", placeholder: "For example: save is Ctrl+S here", "aria-label": "Note" });
      function change(action, params) {
        return ask(action, params).then(function (answer) {
          if (!answer.ok) {
            return failed(answer);
          }
          paint();
          return answer;
        });
      }
      function paint() {
        ask("note.list").then(function (answer) {
          if (!answer.ok) {
            return;
          }
          kit.clear(rows);
          answer.data.notes.forEach(function (note) {
            var field = kit.h("input", { class: "input", maxlength: "120", value: note.note, "aria-label": "Note about " + note.app });
            rows.appendChild(kit.h("li", { class: "field" }, [
              kit.textOf(note.app + (note.by === "task" ? " · learned" : " · yours"), kit.h("span", { class: "mmeta" })),
              field,
              kit.h("div", { class: "task-controls" }, [
                button("Save", function () { change("note.edit", { id: note.id, note: field.value }); }),
                button("Delete", function () { change("note.delete", { id: note.id }); }),
              ]),
            ]));
          });
          if (!answer.data.notes.length) {
            rows.appendChild(kit.h("li", { class: "empty", text: "None yet." }));
          }
        });
      }
      box.appendChild(rows);
      box.appendChild(app);
      box.appendChild(text);
      box.appendChild(button("Add a note", function () {
        change("note.add", { app: app.value, note: text.value }).then(function (answer) {
          if (answer) {
            app.value = text.value = "";
          }
        });
      }, { id: "note-add" }));
      paint();
      return box;
    }

    function paintDetail() {
      kit.clear(detail);
      var skill = s.detail;
      if (!skill) {
        detail.appendChild(kit.h("p", { class: "empty", text: "Pick a skill to read its steps." }));
        return;
      }
      var old = skill.version !== skill.current_version;
      detail.appendChild(kit.h("h2", { text: "Skill · version " + skill.version + (old ? " (an earlier version)" : "") }));
      var name = kit.h("input", { class: "input", id: "skill-name", maxlength: "60", "aria-label": "Skill name", value: skill.name });
      var description = kit.h("textarea", { class: "input note", id: "skill-description", maxlength: "300", "aria-label": "Description", placeholder: "What this skill is for…" });
      description.value = skill.description || "";
      name.disabled = old;
      description.disabled = old;
      detail.appendChild(name);
      detail.appendChild(description);
      if (skill.flagged) {
        detail.appendChild(kit.h("p", { class: "restart", text: (skill.flag_reason || "") + " I won't run it until you change the wording." }));
      }
      if (skill.problem) {
        detail.appendChild(kit.h("p", { class: "restart", text: skill.problem }));
      }
      if (skill.plan) {
        detail.appendChild(kit.h("h3", { text: "Steps" }));
        var steps = kit.h("ol", { class: "steps", id: "skill-steps" });
        skill.plan.steps.forEach(function (step) {
          steps.appendChild(kit.textOf(step.line, kit.h("li", { class: "step" })));
        });
        detail.appendChild(steps);
        detail.appendChild(kit.h("p", { class: "help", text: "Needs: " + (skill.needs || []).join(", ") + ". It has no permissions of its own: every run looks at the page again, finds each target again, stops if anything changed and asks before every write." }));
        var inputs = {};
        if (skill.plan.params.length) {
          detail.appendChild(kit.h("h3", { text: "What to fill in each time" }));
          skill.plan.params.forEach(function (param) {
            var field = kit.h("input", { class: "input", id: "param-" + param.name, maxlength: "1000", "aria-label": param.name + ": " + (param.description || ""), value: param.default || "", placeholder: param.description || param.name });
            inputs[param.name] = field;
            field.disabled = old && false;
            detail.appendChild(kit.h("div", { class: "field" }, [kit.h("label", { for: "param-" + param.name, text: param.name + (param.description ? " — " + param.description : "") }), field]));
          });
        }
        var phrases = kit.h("textarea", { class: "input note", id: "skill-phrases", maxlength: "800", "aria-label": "Sentences that start it, one per line", placeholder: "For example: search {text_1} in the shop" });
        phrases.value = (skill.plan.phrases || []).join("\n");
        phrases.disabled = old;
        detail.appendChild(kit.h("h3", { text: "Starts when I read" }));
        detail.appendChild(phrases);
        detail.appendChild(kit.h("p", { class: "help", text: "One whole sentence per line. A {name} stands for what changes. Then no model is needed." }));
        var actions = kit.h("div", { class: "task-controls" });
        if (!old) {
          actions.appendChild(
            button("Run this skill", function () {
              var values = {};
              Object.keys(inputs).forEach(function (key) {
                values[key] = inputs[key].value;
              });
              ask("skill.run", { id: skill.id, params: values }).then(function (answer) {
                if (!answer.ok) {
                  return failed(answer);
                }
                kit.ranSkill(answer.data.goal);
              });
            }, { id: "skill-run" })
          );
          actions.appendChild(
            button("Save as a new version", function () {
              var defaults = {};
              Object.keys(inputs).forEach(function (key) {
                defaults[key] = inputs[key].value === "" ? null : inputs[key].value;
              });
              ask("skill.edit", { id: skill.id, name: name.value, description: description.value, defaults: defaults, phrases: phrases.value.split("\n").filter(function (line) { return line.trim(); }) }).then(function (answer) {
                if (!answer.ok) {
                  return failed(answer);
                }
                s.detail = answer.data;
                kit.toast("Saved as version " + answer.data.current_version);
                load(true);
              });
            }, { id: "skill-save" })
          );
          actions.appendChild(
            button(skill.enabled ? "Switch off" : "Switch on", function () {
              ask("skill.enable", { id: skill.id, on: !skill.enabled }).then(function (answer) {
                if (!answer.ok) {
                  return failed(answer);
                }
                s.detail = answer.data;
                load(true);
              });
            }, { id: "skill-toggle" })
          );
        } else {
          actions.appendChild(button("Back to the current version", function () { open(skill.id, null); }));
        }
        actions.appendChild(
          button("Delete…", function () {
            ask("skill.delete", { id: skill.id }).then(function (answer) {
              if (!answer.ok) {
                failed(answer);
              }
            });
          }, { id: "skill-delete" })
        );
        detail.appendChild(actions);
      }
      detail.appendChild(kit.h("h3", { text: "Versions" }));
      var versions = kit.h("ul", { class: "mlist" });
      skill.versions.forEach(function (item) {
        versions.appendChild(
          kit.h("li", {}, [
            kit.h("button", {
              class: "mrow",
              type: "button",
              text: "Version " + item.version + " · " + when(item.created_at) + (item.change_note ? " · " + item.change_note : ""),
              "aria-pressed": item.version === skill.version ? "true" : "false",
              on: {
                click: function () {
                  open(skill.id, item.version);
                },
              },
            }),
          ])
        );
      });
      detail.appendChild(versions);
    }

    if (!s.rows.length) {
      load(true);
    }
  }

  // ---------------------------------------------------------------- Projects (named scopes)

  function renderProjects(body, mine) {
    var s = state.projects;
    var nameBox = kit.h("input", { class: "input", id: "project-new-name", maxlength: "60", "aria-label": "Project name", placeholder: "A name, such as Pramaan" });
    var descBox = kit.h("textarea", { class: "input note", id: "project-new-description", maxlength: "300", "aria-label": "What it is", placeholder: "What this project is (optional)" });
    var adder = kit.h("section", { class: "panel" }, [
      kit.h("h2", { text: "A new project" }),
      nameBox,
      descBox,
      button("Create it", function () {
        ask("project.create", { name: nameBox.value, description: descBox.value }).then(function (answer) {
          if (!answer.ok) {
            return failed(answer);
          }
          nameBox.value = "";
          descBox.value = "";
          kit.toast("Created. Use it to keep its memory, skills and history apart from the rest");
          s.detail = answer.data;
          load();
        });
      }, { id: "project-create" }),
      kit.h("p", { class: "help", text: "A project keeps its own memory, skills and history. It does not give me access to any folder." }),
    ]);
    var list = kit.h("ul", { class: "mlist", id: "project-list" });
    var status = kit.h("p", { class: "empty", id: "project-status-line", role: "status", text: s.status });
    var detail = kit.h("section", { class: "panel mdetail", id: "project-detail", "aria-label": "Project" });
    body.appendChild(kit.h("div", { class: "memory-grid" }, [kit.h("div", {}, [adder, status, list]), detail]));
    paintRows();
    paintDetail();

    function load() {
      ask("project.list").then(function (answer) {
        if (mine !== token) {
          return;
        }
        if (!answer.ok) {
          return failed(answer);
        }
        s.rows = answer.data.projects;
        s.status = s.rows.length ? "By name." : "No projects yet.";
        if (s.detail && !s.rows.some(function (p) { return p.id === s.detail.id; })) {
          s.detail = null;
        }
        paintRows();
        paintDetail();
      });
    }

    function open(id) {
      ask("project.get", { id: id }).then(function (answer) {
        if (mine !== token) {
          return;
        }
        if (!answer.ok) {
          return failed(answer);
        }
        s.detail = answer.data;
        s.report = null;
        paintRows();
        paintDetail();
      });
    }

    function paintRows() {
      kit.clear(list);
      status.textContent = s.status;
      s.rows.forEach(function (item) {
        var meta = [item.counts.memories + " remembered", item.counts.skills + " skills", item.counts.runs + " tasks"];
        if (item.active) {
          meta.unshift("in use now");
        }
        list.appendChild(
          kit.h("li", {}, [
            kit.h("button", {
              class: "mrow",
              type: "button",
              "data-id": item.id,
              "aria-pressed": s.detail && s.detail.id === item.id ? "true" : "false",
              on: { click: function () { open(item.id); } },
            }, [kit.textOf(item.name, kit.h("span", { class: "mgoal" })), kit.h("span", { class: "mmeta", text: meta.join(" · ") })]),
          ])
        );
      });
    }

    function paintDetail() {
      kit.clear(detail);
      var project = s.detail;
      if (!project) {
        detail.appendChild(kit.h("p", { class: "empty", text: "Pick a project to see what it holds." }));
        return;
      }
      detail.appendChild(kit.h("h2", { text: project.active ? "Project · in use now" : "Project" }));
      var name = kit.h("input", { class: "input", id: "project-name", maxlength: "60", "aria-label": "Project name", value: project.name });
      var description = kit.h("textarea", { class: "input note", id: "project-description", maxlength: "300", "aria-label": "Description" });
      description.value = project.description || "";
      detail.appendChild(name);
      detail.appendChild(description);
      detail.appendChild(kit.h("p", { class: "mmeta", text: [project.counts.memories + " remembered", project.counts.skills + " skills", project.counts.runs + " tasks in its history", project.counts.folders + " folders noted"].join(" · ") }));
      detail.appendChild(
        kit.h("div", { class: "task-controls" }, [
          button("Save changes", function () {
            ask("project.edit", { id: project.id, name: name.value, description: description.value }).then(function (answer) {
              if (!answer.ok) {
                return failed(answer);
              }
              s.detail = Object.assign({}, project, answer.data);
              kit.toast("Saved");
              load();
            });
          }, { id: "project-save" }),
          button(project.active ? "Stop using it" : "Use this project", function () {
            ask("project.switch", { id: project.active ? null : project.id }).then(function (answer) {
              if (!answer.ok) {
                return failed(answer);
              }
              kit.toast(project.active ? "Back to no project" : "Now working in this project");
              s.detail = null;
              load();
            });
          }, { id: "project-switch" }),
          button("Show its status", function () {
            ask("project.status", { id: project.id }).then(function (answer) {
              if (!answer.ok) {
                return failed(answer);
              }
              s.report = answer.data;
              paintDetail();
            });
          }, { id: "project-report" }),
          button("Delete…", function () {
            ask("project.delete", { id: project.id }).then(function (answer) {
              if (!answer.ok) {
                failed(answer);
              }
            });
          }, { id: "project-delete" }),
        ])
      );
      if (s.report && s.report.id === project.id) {
        var report = kit.h("div", { class: "panel", id: "project-report-box" }, [kit.h("h3", { text: "Status, from this project only" })]);
        var lines = [];
        s.report.memories.forEach(function (m) { lines.push("Remembered: " + m.text + " (" + m.by + ")"); });
        s.report.skills.forEach(function (k) { lines.push("Skill: " + k.name + " v" + k.version); });
        s.report.runs.forEach(function (r) { lines.push("Task: " + r.goal + " — " + r.status); });
        if (!lines.length) {
          lines.push("Nothing is stored for this project yet.");
        }
        var items = kit.h("ul", { class: "mlist" });
        lines.forEach(function (line) {
          items.appendChild(kit.textOf(line, kit.h("li", { class: "mmeta" })));
        });
        report.appendChild(items);
        detail.appendChild(report);
      }
      detail.appendChild(kit.h("h3", { text: "Folders noted with this project" }));
      detail.appendChild(kit.h("p", { class: "help", text: "These are notes, not access. I can only read a folder after you choose it in the folder dialog, and only until you quit." }));
      var folders = kit.h("ul", { class: "mlist", id: "project-folders" });
      (project.folders || []).forEach(function (folder) {
        folders.appendChild(
          kit.h("li", {}, [
            kit.textOf(folder.path, kit.h("span", { class: "mgoal mono" })),
            kit.h("span", { class: "mmeta", text: "reference only — no access" }),
            button("Remove note", function () {
              ask("project.folder.remove", { id: project.id, folder_id: folder.id }).then(function (answer) {
                if (!answer.ok) {
                  return failed(answer);
                }
                open(project.id);
              });
            }),
          ])
        );
      });
      detail.appendChild(folders);
      detail.appendChild(
        kit.h("div", { class: "task-controls" }, [
          button("Note a folder…", function () {
            ask("project.folder.add", { id: project.id }).then(function (answer) {
              if (!answer.ok) {
                return failed(answer);
              }
              kit.toast("Choose the folder to note");
              setTimeout(function () { open(project.id); }, 1500);
            });
          }, { id: "project-folder-add" }),
          button("Let Zoro read a folder…", function () {
            if (kit.api() && kit.api().pick_folder) {
              kit.api().pick_folder();
            }
          }, { id: "project-grant" }),
        ])
      );
    }

    if (!s.rows.length) {
      load();
    }
  }

  // ---------------------------------------------------------------- Your data

  function renderData(body, mine) {
    var box = kit.h("section", { class: "panel", id: "data-panel" }, [kit.h("h2", { text: "Your data" }), kit.h("p", { class: "empty", text: "Loading…" })]);
    body.appendChild(kit.h("div", { class: "narrow" }, [box]));
    ask("data.info").then(function (answer) {
      if (mine !== token) {
        return;
      }
      kit.clear(box);
      box.appendChild(kit.h("h2", { text: "Your data" }));
      if (!answer.ok) {
        return box.appendChild(kit.h("p", { class: "empty", text: answer.error }));
      }
      var counts = answer.data.counts;
      var list = kit.h("dl", { class: "facts" });
      [
        ["Things I know", counts.memories],
        ["Skills", counts.skills],
        ["Runs kept", counts.runs],
        ["Steps kept", counts.steps],
        ["Search entries", counts.search_rows + counts.memory_search_rows + counts.skill_search_rows],
        ["File format", "version " + answer.data.schema_version],
      ].forEach(function (pair) {
        list.appendChild(kit.h("dt", { text: pair[0] }));
        list.appendChild(kit.h("dd", { text: String(pair[1]) }));
      });
      box.appendChild(list);
      box.appendChild(
        kit.h("div", { class: "task-controls" }, [
          button("Export everything…", function () {
            ask("data.export").then(function (reply) {
              if (!reply.ok) {
                return failed(reply);
              }
              kit.toast("Choose where to save it");
            });
          }, { id: "data-export" }),
          button("Delete everything…", function () {
            ask("data.wipe").then(function (reply) {
              if (!reply.ok) {
                failed(reply);
              }
            });
          }, { id: "data-wipe" }),
        ])
      );
      box.appendChild(kit.h("p", { class: "help", text: "Stored only on this computer, in Zoro's data folder. Passwords, one-time codes and card numbers are never kept. The export is a plain file you can read." }));
    });
  }

  // ---------------------------------------------------------------- Decision card

  function showDecision(card) {
    var sheet = el("decision");
    if (!card) {
      if (decisionId !== null) {
        decisionId = null;
        sheet.hidden = true;
      }
      return;
    }
    if (card.decision_id === decisionId) {
      return;
    }
    decisionId = card.decision_id;
    decisionArming = card.arming_ms || 600;
    el("decision-title").textContent = card.title;
    el("decision-line").textContent = card.line;
    el("decision-go").textContent = card.go;
    el("decision-stop").textContent = card.stop;
    var note = el("decision-voice");
    note.textContent = card.voice_note || "";
    note.hidden = !(kit.voiceOn() && card.voice_note);
    var facts = el("decision-facts");
    kit.clear(facts);
    (card.facts || []).forEach(function (fact) {
      facts.appendChild(kit.textOf(fact[0], kit.h("dt")));
      facts.appendChild(kit.textOf(fact[1], kit.h("dd")));
    });
    sheet.hidden = false;
    window.ZoroMark.mountAll(sheet);
    decisionShownAt = performance.now();
    el("decision-stop").focus();
  }

  function armed() {
    return decisionId !== null && performance.now() - decisionShownAt >= decisionArming;
  }

  function answer(yes) {
    if (armed() && kit.api() && kit.api().memory_decide) {
      kit.api().memory_decide(decisionId, yes);
    }
  }

  // ---------------------------------------------------------------- Public

  window.ZoroMemory = {
    init: function (toolkit) {
      kit = toolkit;
      el("decision-go").addEventListener("click", function (event) {
        if (event.detail > 0) {
          answer(true); // A pointer click; a key press on the button is not a click here.
        }
      });
      el("decision-stop").addEventListener("click", function () {
        answer(false);
      });
      renderTabs();
    },
    update: function (next) {
      var memory = (next && next.memory) || { on: false, problem: "Memory is not ready yet.", decision: null };
      var wasOn = view && view.on;
      var before = view && view.project ? view.project.id : null;
      view = memory;
      var now = memory.project ? memory.project.id : null;
      if (before !== now) {
        // A different scope: nothing read under the old one stays on screen.
        state.history = { query: "", rows: [], more: null, detail: null, status: "", focus: null };
        state.facts = { filter: "all", query: "", rows: [], more: false, detail: null, status: "", focus: null };
        state.skills = { query: "", rows: [], more: false, detail: null, status: "" };
        state.projects.rows = [];
        if (kit.mode() === "memory") {
          refresh();
        }
      }
      showDecision(memory.decision);
      var closed = hadDecision && !memory.decision;
      hadDecision = !!memory.decision;
      var finished = wasRunning && !next.running;
      wasRunning = !!next.running;
      if (kit.mode() === "memory" && (closed || finished || wasOn !== memory.on)) {
        if (finished || closed) {
          state.history.rows = [];
          state.history.more = null;
          state.history.detail = closed ? null : state.history.detail;
          state.facts.rows = [];
          state.facts.detail = closed ? null : state.facts.detail;
          state.skills.rows = [];
          state.skills.detail = closed ? null : state.skills.detail;
          state.projects.rows = [];
          state.projects.detail = closed ? null : state.projects.detail;
        }
        refresh();
      }
    },
    show: function () {
      refresh();
    },
    // The home screen's "Where from?": open one remembered item with its source.
    openMemory: function (id) {
      tab = "facts";
      state.facts.filter = "all";
      state.facts.query = "";
      state.facts.rows = [];
      state.facts.focus = id;
      if (kit.mode() === "memory") {
        refresh();
      } else {
        kit.setMode("memory"); // Opening the view renders it.
      }
    },
    decisionOpen: function () {
      return decisionId !== null;
    },
    // Esc is Not now, Ctrl+Enter is Go ahead, plain Enter does nothing (as on the approval card).
    decisionKey: function (event) {
      if (decisionId === null) {
        return false;
      }
      if (event.key === "Enter") {
        event.preventDefault();
        if (event.ctrlKey && !event.altKey && !event.shiftKey && !event.metaKey) {
          answer(true);
        }
      } else if (event.key === "Escape") {
        event.preventDefault();
        answer(false);
      }
      return true;
    },
  };
})();
