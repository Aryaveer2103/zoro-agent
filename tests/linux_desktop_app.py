"""Throwaway GTK app for the isolated Linux desktop tests. It writes its own state to a file, so
effects are checked in the app and never through the accessibility tree."""

import json
import os
import sys
from pathlib import Path

import gi

gi.require_version("Gtk", "3.0")
from gi.repository import Gtk  # noqa: E402

out, title = Path(sys.argv[1]), sys.argv[2]
state = {"pid": os.getpid(), "added": 0, "name": "", "secret": "", "remember": False, "buy": 0}
state["drawn"] = 0


def save(**changes):
    state.update(changes)
    temporary = out.with_suffix(".tmp")
    temporary.write_text(json.dumps(state), encoding="utf-8")
    temporary.replace(out)


window = Gtk.Window(title=title)
window.connect("destroy", Gtk.main_quit)
box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
window.add(box)
add = Gtk.Button(label="Add one")
add.connect("clicked", lambda _: save(added=state["added"] + 1))
name, secret = Gtk.Entry(), Gtk.Entry(visibility=False)
name.get_accessible().set_name("Name")
secret.get_accessible().set_name("Secret")
name.connect("changed", lambda e: save(name=e.get_text()))
secret.connect("changed", lambda e: save(secret=e.get_text()))
remember = Gtk.CheckButton(label="Remember me")
remember.connect("toggled", lambda b: save(remember=b.get_active()))
buy = Gtk.Button(label="Buy now")
buy.connect("clicked", lambda _: save(buy=state["buy"] + 1))
drawn = Gtk.EventBox()  # No accessible action: only a real click reaches it.
drawn.add(Gtk.Label(label="Drawn"))
drawn.get_accessible().set_name("Drawn")
drawn.connect("button-press-event", lambda *_: save(drawn=state["drawn"] + 1))
for widget in (add, name, secret, remember, buy, drawn):
    box.pack_start(widget, False, False, 4)
window.show_all()
save()
Gtk.main()
