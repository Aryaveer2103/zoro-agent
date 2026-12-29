"use strict";
// Jobs beside the window's own task (D185). This file starts, lists and stops them. It cannot
// answer a card. Goals, answers and folder names are data: they are only set with `textOf`.
(function () {
  var kit = null;
  var signature = "";
  var open = {}; // Jobs whose answer is unfolded.
  var STATES = {
    created: "Starting",
    running: "Working",
    waiting: "Waiting for your OK",
    completed: "Done",
    failed: "Didn't finish",
    timed_out: "Took too long",
    cancelled: "Stopped",
  };

  function button(text, run, label) {
    return kit.h("button", { class: "link-button", type: "button", text: text, "aria-label": label || text, on: { click: run } });
  }

  function row(job, position) {
    var h = kit.h;
    var live = job.status === "running" || job.status === "waiting" || job.status === "created";
    var where = "Job " + position;
    var name = kit.textOf(job.goal, h("span", { class: "job-goal" }));
    var line = h("p", { class: "job-line" });
    line.appendChild(h("b", { text: STATES[job.status] || job.status }));
    var more = [];
    if (job.folder) { more.push("folder " + job.folder); }
    if (job.fuel) { more.push(job.fuel.used.toLocaleString("en") + " tokens"); }
    if (!live && job.status !== "completed" && job.line) { more.push(job.line); }
    if (job.status === "completed" && !job.checked) { more.push("not checked"); }
    line.appendChild(kit.textOf(more.length ? " · " + more.join(" · ") : "", h("span")));
    var actions = h("div", { class: "job-actions" });
    if (live) {
      actions.appendChild(button("Stop", function () { kit.call("job", "stop", job.id); }, "Stop " + where));
    } else {
      if (job.answer) {
        actions.appendChild(button(open[job.id] ? "Hide answer" : "Show answer", function () {
          open[job.id] = !open[job.id];
          signature = "";
          kit.redraw();
        }, (open[job.id] ? "Hide" : "Show") + " the answer of " + where));
      }
      if (job.receipt && job.receipt.can_rewind.length) {
        actions.appendChild(button("Take back", function () { kit.call("rewind", job.id); }, "Take back the changes of " + where));
      }
      actions.appendChild(button("Put away", function () { kit.call("job", "dismiss", job.id); }, "Put away " + where));
    }
    var item = h("li", { class: "job", "data-state": job.status }, [h("div", { class: "job-text" }, [name, line]), actions]);
    if (!live && open[job.id] && job.answer) {
      var answer = h("div", { class: "answer job-answer" });
      window.ZoroMarkdown.render(job.answer, answer);
      item.appendChild(answer);
    }
    return item;
  }

  function update(view) {
    var jobs = view.jobs || { list: [], folder: null, most: 3 };
    var box = document.getElementById("jobs");
    var next = JSON.stringify([jobs, !!view.running, open]);
    if (next === signature) { return; }
    signature = next;
    box.hidden = !view.running && !jobs.list.length;
    if (box.hidden) { return; }
    var focused = document.activeElement && box.contains(document.activeElement) && document.activeElement.getAttribute("aria-label");
    kit.clear(box);
    if (jobs.list.length) {
      box.appendChild(kit.h("ul", { class: "job-list", "aria-label": "Jobs beside this one" }, jobs.list.map(function (job, at) {
        return row(job, at + 1);
      })));
    }
    var live = jobs.list.filter(function (job) { return job.status === "running" || job.status === "waiting" || job.status === "created"; }).length;
    var foot = kit.h("div", { class: "job-foot" });
    if (view.running && live + 1 < jobs.most) {
      foot.appendChild(kit.textOf(jobs.folder ? "The next job may change files in: " + jobs.folder : "You can start another job while this one runs.", kit.h("span", { class: "help" })));
      foot.appendChild(jobs.folder
        ? button("No folder", function () { kit.call("job", "no_folder"); }, "Take the folder from the next job")
        : button("Give it a folder", function () { kit.call("job", "folder", true); }, "Choose a folder for the next job"));
    }
    if (live) {
      foot.appendChild(button("Stop all", function () { kit.call("job", "stop_all"); }, "Stop all jobs"));
    }
    if (foot.firstChild) { box.appendChild(foot); }
    if (focused) {
      var again = Array.prototype.filter.call(box.querySelectorAll("button"), function (one) { return one.getAttribute("aria-label") === focused; })[0];
      if (again) { again.focus(); }
    }
  }

  window.ZoroJobs = { init: function (given) { kit = given; }, update: update };
})();
