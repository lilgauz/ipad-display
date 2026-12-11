"""Profiles and the button deck.

A profile says what the iPad is for right now: a second screen (streamed),
a full-screen button deck with nothing streamed (near-zero cost, e.g. while
gaming), or both (a screen with a strip of buttons). Profiles and their
buttons live in profiles.json next to this file and are edited from the iPad.

A button runs one action:
  {"keys": "ctrl+shift+m"}       press a key combination
  {"medal": "clip"}              save a Medal clip (presses medal_hotkey from settings)
  {"text": "gg wp"}              type text
  {"open": "obs64.exe" | "https://..." | "C:\\path\\app.exe"}   start something
  {"profile": "Gaming"}          switch profile
  {"ha": {"service": "light.toggle", "entity": "light.desk"}}   Home Assistant
  {"steps": [{"keys": ...}, {"wait": 300}, {"open": ...}, ...]}  a macro: several
                                 actions in order, with pauses (ms) between them
  {"obs": {"do": "stream" | "record" | "replay" | "scene" | "mute" | ...,
           "scene": "Game", "input": "Mic/Aux"}}   OBS Studio (see obs.py)
  {"dev": {"project": "Mod", "task": "Build"}}   run a task (see dev.py)
  {"mc": "say Restarting in 5 minutes"}   a Minecraft server command (mc.py)
  {"tile": "cpu" | "gpu" | "ram" | "media" | "clock" | "fps" | "obs" | "chat" | "mc" | "git"}
                                 a live tile that shows numbers from the PC
                                 (see stats.py), what OBS is doing, or your
                                 Twitch chat; tapping the media tile plays or
                                 pauses

A profile can list apps ("apps": ["obs64.exe", "photoshop.exe"]): while one
of them is in front on the PC, the iPad shows that profile's buttons.
"""
import copy
import json
import os
import threading
import time

from apppaths import DATA_DIR as HERE   # (next to this file, or %LOCALAPPDATA% in the app)
PATH = os.path.join(HERE, "profiles.json")

DEFAULT = {
    "active": "Work",
    "profiles": [
        {"name": "Work", "icon": "i:briefcase", "screen": True, "stream": True, "strip": True,
         "cols": 4, "buttons": [
            {"label": "Copy", "icon": "i:copy", "keys": "ctrl+c"},
            {"label": "Paste", "icon": "i:paste", "keys": "ctrl+v"},
            {"label": "Undo", "icon": "i:undo", "keys": "ctrl+z"},
            {"label": "Screenshot", "icon": "i:screenshot", "keys": "win+shift+s"},
            {"label": "Task view", "icon": "i:taskview", "keys": "win+tab"},
            {"label": "Desktop", "icon": "i:monitor", "keys": "win+d"},
            {"label": "Mute mic", "icon": "i:mic-off", "keys": "ctrl+shift+m"},
            {"label": "Play / pause", "icon": "i:playpause", "keys": "playpause"},
            {"label": "Gaming", "icon": "i:gamepad", "profile": "Gaming"},
         ]},
        {"name": "Gaming", "icon": "i:gamepad", "screen": False, "stream": False, "strip": False,
         "cols": 4, "buttons": [
            {"label": "Mute mic", "icon": "i:mic-off", "keys": "ctrl+shift+m"},
            {"label": "Deafen", "icon": "i:headphones-off", "keys": "ctrl+shift+d"},
            {"label": "Save clip (NVIDIA)", "icon": "i:clip", "keys": "alt+f10"},
            {"label": "Screenshot", "icon": "i:screenshot", "keys": "win+alt+printscreen"},
            {"label": "Volume down", "icon": "i:vol-down", "keys": "voldown"},
            {"label": "Volume up", "icon": "i:vol-up", "keys": "volup"},
            {"label": "Play / pause", "icon": "i:playpause", "keys": "playpause"},
            {"label": "Next track", "icon": "i:next", "keys": "next"},
            {"label": "Open Discord", "icon": "i:chat", "open": "discord://"},
            {"label": "Work", "icon": "i:briefcase", "profile": "Work"},
         ]},
    ],
}

# Icons are names from web/icons.svg written as "i:name". Profiles saved
# before the icon set used emoji; the ones the app shipped with are swapped
# for their drawn icon when loaded. Anything else (letters, a custom emoji)
# is shown as typed.
EMOJI_ICONS = {
    "💼": "briefcase", "📋": "copy", "📥": "paste", "↩️": "undo", "↩": "undo", "📸": "screenshot",
    "🗂️": "taskview", "🗂": "taskview", "🖥️": "monitor", "🖥": "monitor", "🎙️": "mic-off", "🎙": "mic-off",
    "⏯️": "playpause", "⏯": "playpause", "🎮": "gamepad", "🎧": "headphones-off", "🎬": "clip",
    "🔉": "vol-down", "🔊": "vol-up", "🔇": "mute", "⏭️": "next", "⏭": "next", "⏮️": "prev", "⏮": "prev",
    "💬": "chat", "🎛️": "sliders", "🎛": "sliders", "⭐": "star", "📁": "folder", "🔗": "link",
    "🏠": "home", "💡": "bulb", "🎵": "music", "⚡": "bolt", "🔒": "lock", "🌙": "moon", "☀️": "sun",
}


def _migrate_icons(data):
    for p in data.get("profiles", []):
        if p.get("icon") in EMOJI_ICONS:
            p["icon"] = "i:" + EMOJI_ICONS[p["icon"]]
        for b in p.get("buttons", []):
            if isinstance(b, dict) and b.get("icon") in EMOJI_ICONS:
                b["icon"] = "i:" + EMOJI_ICONS[b["icon"]]
    return data


_lock = threading.Lock()


def load():
    try:
        with open(PATH, encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data.get("profiles"), list) and data["profiles"]:
            return _migrate_icons(data)
    except (OSError, ValueError):
        pass
    return copy.deepcopy(DEFAULT)


def save(data):
    if not isinstance(data, dict) or not isinstance(data.get("profiles"), list) or not data["profiles"]:
        raise ValueError("need at least one profile")
    for p in data["profiles"]:
        if not isinstance(p, dict):
            raise ValueError("a profile must be an object")
        if not isinstance(p.get("name"), str) or not p["name"].strip():
            raise ValueError("every profile needs a name")
        p["buttons"] = [b for b in p.get("buttons", []) if isinstance(b, dict)][:60]
        for b in p["buttons"]:
            _check(b)                     # say now if a key name is wrong, not on first tap
            for k, top in (("w", 4), ("h", 3)):          # widget size in grid cells
                if k in b:
                    b[k] = max(1, min(top, int(b[k])))
        p["cols"] = max(2, min(8, int(p.get("cols", 4))))
        enter = p.get("enter")
        if isinstance(enter, list) and enter:
            _check({"steps": enter})          # same rules as a macro
            p["enter"] = enter
        else:
            p.pop("enter", None)
        apps = p.get("apps", [])
        p["apps"] = [str(a).strip()[:80] for a in apps if str(a).strip()][:20] if isinstance(apps, list) else []
    names = [p["name"] for p in data["profiles"]]
    if data.get("active") not in names:
        data["active"] = names[0]
    with _lock:
        tmp = PATH + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=1, ensure_ascii=False)
        os.replace(tmp, PATH)
    return data


STEP_KINDS = ("keys", "medal", "text", "open", "profile", "ha", "obs", "dev", "mc", "study", "capture", "wait")
STUDY_DO = ("start", "stop", "pause", "skip")
CAPTURE_DO = ("screenshot",)
TILES = ("cpu", "gpu", "ram", "media", "clock", "fps", "obs", "chat", "mc", "git", "study", "cal")
MAX_STEPS, MAX_WAIT_MS = 30, 10000


def _check(b, in_macro=False):
    if "tile" in b:
        if in_macro or b["tile"] not in TILES:
            raise ValueError(f"unknown tile '{b['tile']}'")
    if "keys" in b:
        parse_keys(b["keys"])
    if "ha" in b:
        h = b["ha"]
        if not isinstance(h, dict) or not (h.get("service") or h.get("entity")):
            raise ValueError("a Home Assistant button needs an entity or a service")
    if "obs" in b:
        import obs
        obs.check(b["obs"])
    if "dev" in b:
        d = b["dev"]
        if not isinstance(d, dict) or not d.get("project") or not d.get("task"):
            raise ValueError("a task button needs a project and a task")
    if "medal" in b and b["medal"] != "clip":
        raise ValueError("unknown Medal action")
    if "study" in b and b["study"] not in STUDY_DO:
        raise ValueError("the focus timer step must be start, stop, pause or skip")
    if "capture" in b and b["capture"] not in CAPTURE_DO:
        raise ValueError("unknown capture")
    if "mc" in b and not str(b["mc"]).strip():
        raise ValueError("a Minecraft button needs a command")
    if "wait" in b:
        b["wait"] = max(0, min(MAX_WAIT_MS, int(b["wait"])))
    if "steps" in b:
        if in_macro:
            raise ValueError("a macro step can't be another macro")
        steps = b["steps"]
        if not isinstance(steps, list) or not steps:
            raise ValueError("a macro needs at least one step")
        if len(steps) > MAX_STEPS:
            raise ValueError(f"a macro can have at most {MAX_STEPS} steps")
        for st in steps:
            if not isinstance(st, dict) or not any(k in st for k in STEP_KINDS):
                raise ValueError("every macro step needs something to do")
            _check(st, in_macro=True)


def find(data, name):
    return next((p for p in data["profiles"] if p["name"] == name), None)


# ---------------------------------------------------------------- key combos
MODS = {"ctrl": "Control", "control": "Control", "shift": "Shift", "alt": "Alt",
        "win": "Win", "meta": "Win", "cmd": "Win", "super": "Win"}
NAMED = {
    "enter": 0x0D, "return": 0x0D, "esc": 0x1B, "escape": 0x1B, "tab": 0x09, "space": 0x20,
    "backspace": 0x08, "delete": 0x2E, "del": 0x2E, "insert": 0x2D, "ins": 0x2D,
    "home": 0x24, "end": 0x23, "pgup": 0x21, "pageup": 0x21, "pgdn": 0x22, "pagedown": 0x22,
    "left": 0x25, "up": 0x26, "right": 0x27, "down": 0x28,
    "printscreen": 0x2C, "prtsc": 0x2C, "pause": 0x13, "capslock": 0x14, "numlock": 0x90,
    "scrolllock": 0x91, "menu": 0x5D,
    "playpause": 0xB3, "play": 0xB3, "next": 0xB0, "prev": 0xB1, "previous": 0xB1,
    "stop": 0xB2, "volup": 0xAF, "volumeup": 0xAF, "voldown": 0xAE, "volumedown": 0xAE,
    "mute": 0xAD, "volmute": 0xAD,
    "-": 0xBD, "=": 0xBB, "[": 0xDB, "]": 0xDD, ";": 0xBA, "'": 0xDE, ",": 0xBC,
    ".": 0xBE, "/": 0xBF, "\\": 0xDC, "`": 0xC0,
}
NAMED.update({f"f{i}": 0x6F + i for i in range(1, 25)})
NAMED.update({f"num{i}": 0x60 + i for i in range(10)})


def parse_keys(combo):
    """'ctrl+shift+m' -> (["Control", "Shift"], vk). Raises ValueError."""
    parts = [p.strip().lower() for p in str(combo).replace(" ", "").split("+") if p.strip()]
    if not parts:
        raise ValueError("empty key combination")
    mods, key = [], None
    for p in parts:
        if p in MODS:
            mods.append(MODS[p])
        elif key is None:
            key = p
        else:
            raise ValueError(f"more than one key in '{combo}'")
    if key is None:                       # e.g. just "win"
        return mods[:-1], {"Control": 0x11, "Shift": 0x10, "Alt": 0x12, "Win": 0x5B}[mods[-1]]
    if key in NAMED:
        return mods, NAMED[key]
    if len(key) == 1 and key.isalnum():
        return mods, ord(key.upper())
    raise ValueError(f"unknown key '{key}'")


def run(button, inp, switch_profile):
    """Run one button's action. inp is the server's Input; switch_profile(name)."""
    if "tile" in button:                  # tiles only show numbers; media plays / pauses
        if button["tile"] == "media":
            inp.combo(NAMED["playpause"], [])
        return
    if "steps" in button:                 # a macro: each step in turn
        for st in button["steps"][:MAX_STEPS]:
            if "wait" in st:
                time.sleep(max(0, min(MAX_WAIT_MS, int(st["wait"]))) / 1000)
            else:
                run(st, inp, switch_profile)
                time.sleep(0.05)          # let the PC catch up between keystrokes and apps
        return
    if "ha" in button:
        import ha
        h = button["ha"]
        entity = str(h.get("entity", "")).strip()
        ha.call(h.get("service") or ha.default_service(entity), entity, h.get("data"))
        return
    if "obs" in button:
        import obs
        obs.do(button["obs"])
        return
    if "dev" in button:                   # run a build / test task (its output shows in Dev on the iPad)
        import dev
        dev.run(str(button["dev"]["project"]), str(button["dev"]["task"]))
        return
    if "study" in button:                 # the focus timer (School)
        import study
        getattr(study, button["study"])()
        return
    if "capture" in button:               # a PC screenshot into the quick-capture inbox
        import capture
        capture.screenshot()
        return
    if "medal" in button:                 # save a Medal clip: press Medal's own hotkey
        import hostsettings
        combo = hostsettings.get("medal_hotkey")
        if not combo:
            raise ValueError("Set Medal's clip hotkey in Settings > Buttons first")
        mods, vk = parse_keys(combo)
        inp.combo(vk, mods)
        return
    if "mc" in button:                    # a Minecraft server console command
        import mc
        mc.command(str(button["mc"]))
        return
    if "keys" in button:
        mods, vk = parse_keys(button["keys"])
        inp.combo(vk, mods)
    elif "text" in button:
        inp.text(str(button["text"]))
    elif "open" in button:
        target = str(button["open"]).strip()
        if target:
            os.startfile(target)          # Windows: apps, files, URLs, discord:// etc.
    elif "profile" in button:
        switch_profile(str(button["profile"]))
