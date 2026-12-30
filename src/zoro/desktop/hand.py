"""One window, handed over by a click in Zoro's widget (D231).

The person points at the window in front and says what is to be done there. That click lends this
app to one task: no list has to be edited first. If they also choose "while I'm away", ordinary
steps in that window need no question for a while. What leaves the computer, deletes, pays, signs
in or closes things still asks, and so does every control that Zoro cannot name. Nothing that a
model writes or an app shows reaches this file: it can only make fewer things pass, never more.
"""

import re
from dataclasses import dataclass

from zoro.desktop.keys import NAMED, KeyError_, parse_keys, presses

# Apps whose ordinary clicks already reach other people, other computers or the system itself.
_REACHES_OUT = re.compile(
    r"(?:"
    r"firefox|librewolf|waterfox|zen|chrom\w*|google-chrome\w*|brave\w*|msedge\w*|microsoft-edge\w*|"
    r"vivaldi\w*|opera\w*|epiphany\w*|web|falkon|qutebrowser|floorp|safari|arc|"
    r"alacritty|kitty|foot\w*|ghostty|wezterm\w*|konsole|gnome-terminal\w*|kgx|ptyxis|xterm|st|"
    r"tilix|terminator|cmd|powershell|pwsh|windowsterminal|conhost|xdg-terminal\w*|"
    r"thunderbird\w*|betterbird|geary|evolution|kmail|mailspring|outlook\w*|hxoutlook|protonmail\w*|"
    r"slack|discord|vesktop|webcord|telegram\w*|signal\w*|whatsapp\w*|zapzap|element\w*|teams\w*|"
    r"ms-teams|zoom\w*|skype\w*|mattermost\w*|fractal|dino|pidgin|messages|chatty|instagram|x|"
    r"nautilus|dolphin|thunar|nemo|pcmanfm\w*|explorer|"
    r"gnome-control-center|systemsettings|systemsettings5|control|mmc|regedit|taskmgr|"
    r"electron\d*|java\w*|python[\d.]*|node|wine\w*|steam\w*|"  # The name says nothing.
    r"virt-manager|virtualbox\w*|remmina|anydesk|teamviewer\w*|rustdesk|gparted|gnome-disks"
    r")"
)
# In a button, menu item or switch: words after which a step cannot simply be taken back.
_FINAL = re.compile(
    r"\b(?:send\w*|submit\w*|post|publish\w*|share\w*|repl(?:y|ies)|forward|broadcast|"
    r"upload\w*|sync\w*|push|deploy|release|e-?mail\w*|invite\w*|call|dial|join|"
    r"delet\w*|remov\w*|discard\w*|eras\w*|empty|trash|bin|clear all|reset\w*|wipe|format disk|"
    r"overwrit\w*|replace all|convert\w*|revert|don'?t save|without saving|uninstall\w*|"
    r"install\w*|updat\w*|"
    r"buy|purchas\w*|pay\w*|order(?:s|ing)?|check ?out|(?:un)?subscrib\w*|donat\w*|transfer\w*|"
    r"bid|book|stream\w*|go live|connect\w*|"
    r"sign|sign[ -]?(?:in|out|up|off)|log ?(?:in|out|off|on)|password\w*|account\w*|"
    r"allow\w*|grant\w*|permi\w*|authori[sz]\w*|accept\w*|agree\w*|approv\w*|confirm\w*|"
    r"enable macros?|trust\w*|run|execut\w*|terminal|script\w*|macros?|print\w*|"
    r"extensions?|add-?ons?|plug-?ins?|remote|location|mail|commit|clear(?! format\w*)|signatures?|"
    r"enable editing|console|python\w*|restore\w*|reject all|encrypt\w*|block|disconnect\w*|"
    r"quit|exit|close\w*|shut ?down|restart|preferences|settings|options|"
    # German, French, Spanish, Italian, Portuguese
    r"send?en|absenden|teilen|löschen|entfernen|kaufen|bezahlen|bestellen|bestätigen|erlauben|"
    r"ausführen|beenden|schließen|drucken|anmelden|abmelden|"
    r"envoyer|partager|publier|supprimer|effacer|acheter|payer|commander|confirmer|autoriser|"
    r"exécuter|fermer|imprimer|quitter|"
    r"enviar|compartir|publicar|eliminar|borrar|comprar|pagar|confirmar|permitir|ejecutar|cerrar|"
    r"imprimir|salir|"
    r"inviare?|invia|condividi|pubblica|elimina|cancella|acquista|paga|conferma|consenti|esegui|"
    r"chiudi|stampa|esci|"
    r"compartilhar|excluir|apagar|executar|fechar|sair)\b",
    re.I,
)
# A whole name that only agrees to whatever the dialog asks.
_AGREES = re.compile(
    r"\W*(?:yes(?: to all)?|ok(?:ay)?|continue|proceed|done|apply|next|finish|replace|keep|go|"
    r"start|move|leave|open anyway|ja|oui|s[ií]|sim|weiter|continuer|continuar|continua)\W*",
    re.I,
)
# Shortcuts that write, format, save or move inside a document. Every other one waits.
_SAFE_CHORDS = re.compile(
    r"CTRL\+(?:[ABEIJLRSUYZ0-9]|BACKSPACE|DELETE|SPACE)|CTRL\+SHIFT\+Z|SHIFT\+(?:ENTER|TAB)|"
    r"(?:CTRL\+)?(?:SHIFT\+)?(?:LEFT|RIGHT|UP|DOWN|HOME|END|PAGEUP|PAGEDOWN)"
)
_SAFE_F = frozenset((NAMED["F2"], NAMED["F5"]))
# A cell formula that fetches from, or sends to, another computer or starts a program.
_REACHING_FORMULA = re.compile(
    r"^\s*[=+@-].*(?:WEBSERVICE|FILTERXML|IMPORT\w*|HYPERLINK|IMAGE|DDE|RTD|CALL|EXEC|://|\|)",
    re.I | re.S,
)
_WRITTEN_IN = frozenset({"edit", "document", "table", "dataitem"})
TALL = 64  # Pixels: a field this high holds several lines, so Enter begins a new one.
_LATIN = re.compile(r"[A-Za-z]")
PRESSES = frozenset({"invoke", "select", "toggle", "double_click", "right_click", "expand"})


@dataclass(frozen=True)
class Hand:
    """The window the person pointed at. `pid` is what every later step is compared with."""

    window_id: str
    pid: int
    process: str
    title: str

    @property
    def alone(self) -> bool:
        """Whether ordinary steps in this app may go on without the person."""
        return not reaches_out(self.process)


def reaches_out(process: str) -> bool:
    name = process.casefold().removesuffix(".exe")
    parts = (name, name.rsplit(".", 1)[-1], name.split("-")[0])
    return not name or any(_REACHES_OUT.fullmatch(part) for part in parts)


def is_final(
    action: str, name: str, value: object = None, *, role: str = "document", height: int = TALL
) -> bool:
    """Whether a step waits for the person although the window was handed over. In doubt: yes."""
    if action == "send_keys":
        return _keys_final(name, str(value), role, height)
    if action == "set_text":
        return _REACHING_FORMULA.search(str(value)) is not None
    if action in PRESSES:
        # Without a name, or in a script these words do not cover, nobody can tell what it does.
        named = name.replace("\u2019", "'").replace("_", "").replace("&", "").strip()
        if not named or _LATIN.search(named) is None or not named.isprintable():
            return True
        return _FINAL.search(named) is not None or _AGREES.fullmatch(named) is not None
    return action not in {"scroll", "drag"}


def _keys_final(name: str, keys: str, role: str, height: int) -> bool:
    if _REACHING_FORMULA.search(keys):
        return True
    try:
        strokes = parse_keys(keys)
    except KeyError_:
        return True
    for kind, value in strokes:
        if kind == "chord" and _SAFE_CHORDS.fullmatch(str(value)) is None:
            return True
        if kind == "vk" and int(value) >= NAMED["F1"] and value not in _SAFE_F:
            return True
        if (kind, value) == ("vk", NAMED["DELETE"]) and role not in _WRITTEN_IN:
            return True  # In a list this could be a file, a mail or a photo.
    if not presses(strokes):
        return False
    if role == "edit":  # In a small field Enter answers the dialog around it.
        return height < TALL and presses(tuple(s for s in strokes if s != ("char", " ")))
    return role not in _WRITTEN_IN and is_final("invoke", name)
