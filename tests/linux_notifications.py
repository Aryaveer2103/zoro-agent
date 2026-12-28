"""A notification service for the private test desktop: takes one notification and ends."""

import json
import sys
from pathlib import Path

from jeepney import message_bus, new_method_return
from jeepney.io.blocking import open_dbus_connection

out = Path(sys.argv[1])
with open_dbus_connection(bus="SESSION") as connection:
    connection.send_and_get_reply(message_bus.RequestName("org.freedesktop.Notifications"))
    out.write_text("null", encoding="utf-8")
    while True:
        message = connection.receive(timeout=20)
        if message.header.fields.get(3) == "Notify":  # 3: the member's name.
            name, _, _, title, body, actions, _, _ = message.body
            connection.send(new_method_return(message, "u", (1,)))
            out.write_text(json.dumps([name, title, body, actions]), encoding="utf-8")
            break
