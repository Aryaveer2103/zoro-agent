"use strict";
// A safe Markdown subset for untrusted text (model replies). It never parses HTML: every piece
// becomes a DOM node with textContent. Supported: paragraphs, ### headings, **bold**, *italic*,
// `code`, fenced code blocks with a copy button, - and 1. lists, > quotes, [text](address)
// and bare web addresses (http and https only). A link shows its domain and opens in the system browser through the
// bridge (open_link); nothing navigates this page. Control and direction characters are shown
// as visible markers, never applied.
(function () {
  var LIMIT = 20000;
  var CONTROL = /[\u0000-\u0008\u000b\u000c\u000e-\u001f\u007f-\u009f؜‎‏‪-‮⁦-⁩]/;

  function visible(text, parent) {
    // Split around controls so each one becomes a small visible marker.
    var rest = text;
    while (rest.length) {
      var match = CONTROL.exec(rest);
      if (!match) {
        parent.appendChild(document.createTextNode(rest));
        return;
      }
      if (match.index) {
        parent.appendChild(document.createTextNode(rest.slice(0, match.index)));
      }
      var code = match[0].charCodeAt(0).toString(16).toUpperCase();
      var marker = document.createElement("span");
      marker.className = "ctl";
      marker.title = "Hidden character U+" + ("000" + code).slice(-4);
      marker.textContent = "U+" + ("000" + code).slice(-4);
      parent.appendChild(marker);
      rest = rest.slice(match.index + 1);
    }
  }

  function domain(url) {
    var match = /^https?:\/\/([^/?#:]+)/i.exec(url);
    return match ? match[1].toLowerCase() : "";
  }

  function link(label, url, parent) {
    var button = document.createElement("button");
    button.type = "button";
    button.className = "link-button";
    visible(label, button);
    var host = document.createElement("span");
    host.className = "link-domain";
    host.textContent = domain(url);
    button.appendChild(host);
    button.title = "Opens in your browser: " + url;
    button.addEventListener("click", function () {
      var api = window.pywebview && window.pywebview.api;
      if (api && api.open_link) {
        api.open_link(url);
      }
    });
    parent.appendChild(button);
  }

  var INLINE = /(`[^`\n]+`)|(\*\*[^*\n]+\*\*)|(\*[^*\n]+\*)|(\[[^\]\n]{1,300}\]\(https?:\/\/[^\s)]{1,2000}\))|(https?:\/\/[^\s<>()]{1,2000})/;

  function inline(text, parent) {
    var rest = text;
    while (rest.length) {
      var match = INLINE.exec(rest);
      if (!match) {
        visible(rest, parent);
        return;
      }
      if (match.index) {
        visible(rest.slice(0, match.index), parent);
      }
      var token = match[0];
      if (match[1]) {
        var code = document.createElement("code");
        visible(token.slice(1, -1), code);
        parent.appendChild(code);
      } else if (match[2]) {
        var strong = document.createElement("strong");
        visible(token.slice(2, -2), strong);
        parent.appendChild(strong);
      } else if (match[3]) {
        var em = document.createElement("em");
        visible(token.slice(1, -1), em);
        parent.appendChild(em);
      } else if (match[4]) {
        var split = token.indexOf("](");
        link(token.slice(1, split), token.slice(split + 2, -1), parent);
      } else {
        var url = token.replace(/[.,;:!?]+$/, "");
        link(url, url, parent);
        rest = token.slice(url.length) + rest.slice(match.index + token.length);
        continue;
      }
      rest = rest.slice(match.index + token.length);
    }
  }

  function codeBlock(lines, parent) {
    var wrap = document.createElement("div");
    wrap.className = "code";
    var pre = document.createElement("pre");
    var text = lines.join("\n");
    visible(text, pre);
    var copy = document.createElement("button");
    copy.type = "button";
    copy.className = "icon-button copy";
    copy.textContent = "Copy";
    copy.addEventListener("click", function () {
      if (navigator.clipboard) {
        navigator.clipboard.writeText(text).then(function () {
          copy.textContent = "Copied";
          setTimeout(function () {
            copy.textContent = "Copy";
          }, 1400);
        });
      }
    });
    wrap.appendChild(pre);
    wrap.appendChild(copy);
    parent.appendChild(wrap);
  }

  function render(source, parent) {
    var text = String(source || "").slice(0, LIMIT).replace(/\r\n?/g, "\n");
    var lines = text.split("\n");
    var root = document.createElement("div");
    root.className = "md";
    var paragraph = [];
    var list = null;

    function flush() {
      if (paragraph.length) {
        var p = document.createElement("p");
        inline(paragraph.join(" "), p);
        root.appendChild(p);
        paragraph = [];
      }
    }

    for (var i = 0; i < lines.length; i++) {
      var line = lines[i];
      if (/^```/.test(line)) {
        flush();
        list = null;
        var block = [];
        i++;
        while (i < lines.length && !/^```/.test(lines[i])) {
          block.push(lines[i]);
          i++;
        }
        codeBlock(block, root);
        continue;
      }
      var heading = /^(#{1,3})\s+(.*)$/.exec(line);
      var bullet = /^\s*[-*]\s+(.*)$/.exec(line);
      var number = /^\s*\d{1,3}[.)]\s+(.*)$/.exec(line);
      var quote = /^>\s?(.*)$/.exec(line);
      if (heading) {
        flush();
        list = null;
        var h = document.createElement("h" + (heading[1].length + 2));
        inline(heading[2], h);
        root.appendChild(h);
      } else if (bullet || number) {
        flush();
        var kind = bullet ? "UL" : "OL";
        if (!list || list.tagName !== kind) {
          list = document.createElement(kind.toLowerCase());
          root.appendChild(list);
        }
        var item = document.createElement("li");
        inline((bullet || number)[1], item);
        list.appendChild(item);
      } else if (quote) {
        flush();
        list = null;
        var q = document.createElement("blockquote");
        inline(quote[1], q);
        root.appendChild(q);
      } else if (!line.trim()) {
        flush();
        list = null;
      } else {
        list = null;
        paragraph.push(line.trim());
      }
    }
    flush();
    parent.appendChild(root);
    return root;
  }

  window.ZoroMarkdown = { render: render, visible: visible, domain: domain };
})();
