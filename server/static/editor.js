/* The three buttons on the edit page, and nothing else in this file.
 *
 * THERE IS NO AUTOSAVE, and there never will be. A save here is not a convenience that can be
 * repeated until it is right: it writes a file in weeks/, a git commit with the person's name on
 * it and a row in the audit table. Half-typed text saved by a timer is a RECORD of a week nobody
 * finished writing, made by a program, on somebody else's behalf. So Save is a button a human
 * presses, and leaving with unsaved text asks first.
 *
 * Nothing here renders a report. Preview is a real form on the page — see edit.html — because
 * opening a full page in a new tab is what a form does, and week.py's page is not something a
 * script in this file gets to rebuild.
 *
 * Every sentence shown below is the server's, verbatim: errors.py wrote it, week.py wrote it, or
 * services.guards wrote it. This file chooses where a sentence goes, never what it says. */
(function () {
  "use strict";

  var form = document.getElementById("editor");
  if (!form) { return; }
  var box = document.getElementById("content");
  var revision = document.getElementById("revision");
  var panel = document.getElementById("panel");
  var who = form.dataset.who;
  var iso = form.dataset.iso;
  var csrf = form.dataset.csrf;
  var saved = box.value;

  window.addEventListener("beforeunload", function (event) {
    if (box.value === saved) { return; }
    event.preventDefault();
    event.returnValue = "";
  });

  function clear() {
    panel.hidden = false;
    while (panel.firstChild) { panel.removeChild(panel.firstChild); }
  }

  function say(kind, text) {
    var p = document.createElement("p");
    p.className = kind;
    p.textContent = text;
    panel.appendChild(p);
  }

  function group(heading, items) {
    var h = document.createElement("h3");
    h.textContent = heading;
    panel.appendChild(h);
    var ul = document.createElement("ul");
    items.forEach(function (text) {
      var li = document.createElement("li");
      li.textContent = text;
      ul.appendChild(li);
    });
    panel.appendChild(ul);
  }

  /* Findings under their own ITEM_KINDS headings, in the order week.py reported them, then the
   * warnings from the save. Both are read with textContent: a finding quotes the file, and a file
   * is somebody's text, not markup. */
  function report(data) {
    if (data.error) { say("bad", data.error); }
    var order = [];
    var groups = {};
    (data.findings || []).forEach(function (item) {
      if (!groups[item.heading]) { groups[item.heading] = []; order.push(item.heading); }
      groups[item.heading].push(item.text);
    });
    order.forEach(function (heading) { group(heading, groups[heading]); });
    var warnings = data.warnings || [];
    if (warnings.length) { group("Worth looking at again", warnings); }
    if (!data.error && !order.length && !warnings.length) {
      say("ok", "week.py reports nothing about this text.");
    }
  }

  function send(method, url, body, extra) {
    var headers = {
      "X-WR-CSRF": csrf,
      "Accept": "application/json",
      "Content-Type": "text/plain; charset=utf-8"
    };
    Object.keys(extra || {}).forEach(function (key) { headers[key] = extra[key]; });
    return fetch(url, {
      method: method, headers: headers, body: body, credentials: "same-origin"
    }).then(function (response) {
      return response.json().then(function (data) {
        return { ok: response.ok, status: response.status, data: data };
      });
    });
  }

  function unreachable(error) {
    clear();
    say("bad", "The browser could not reach the server (" + error + "). Nothing was written, and "
      + "the text in the box is untouched — leave this page open and try again.");
  }

  document.getElementById("validate").addEventListener("click", function () {
    send("POST", "/api/validate/" + who + "/" + iso, box.value, {}).then(function (result) {
      clear();
      if (!result.ok) { say("bad", result.data.message); return; }
      say("head", "Read by week.py. Nothing was written.");
      report(result.data);
    }).catch(unreachable);
  });

  document.getElementById("save").addEventListener("click", function () {
    var sending = box.value;
    send("PUT", "/api/draft/" + who + "/" + iso, sending, { "If-Match": revision.value })
      .then(function (result) {
        clear();
        if (result.ok) {
          saved = sending;
          revision.value = result.data.revision;
          say("head", "Saved. " + result.data.filename + ", " + result.data.bytes + " bytes, "
            + (result.data.unchanged ? "identical to what was there — no commit."
                                     : "commit " + result.data.commit + "."));
          report(result.data);
          return;
        }
        /* 412 If-Match, 423 locked, 413 too large, 422 not UTF-8 or not a week that exists — one
         * sentence each, from errors.py, shown as it stands. Only the stale revision gets a
         * button, because it is the only one with a next step a browser can take. */
        say("bad", result.data.message);
        if (result.status === 412) { offerReload(); }
      }).catch(unreachable);
  });

  function offerReload() {
    var button = document.createElement("button");
    button.className = "btn";
    button.type = "button";
    button.textContent = "Reload the file";
    button.addEventListener("click", function () {
      /* Replaces the box with what is on disk. It NEVER merges — two versions of somebody's week
       * joined by a program is a report nobody wrote — so the text that is here is lost, and that
       * is worth asking about first. */
      if (box.value !== saved && !window.confirm(
        "Reloading replaces everything in the box with the file on the server. Nothing is merged. "
        + "Copy your text somewhere first if you need it.")) { return; }
      send("GET", "/api/draft/" + who + "/" + iso, null, {}).then(function (result) {
        clear();
        if (!result.ok) { say("bad", result.data.message); return; }
        box.value = result.data.content;
        revision.value = result.data.revision;
        saved = result.data.content;
        say("head", "Reloaded revision " + result.data.revision.slice(0, 12)
          + ". This is the file as it is now — put your changes back into it and save again.");
      }).catch(unreachable);
    });
    panel.appendChild(button);
  }
}());
