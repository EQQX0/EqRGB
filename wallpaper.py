# Copyright (C) 2026 EQQX2. SPDX-License-Identifier: GPL-3.0-or-later
"""Switch Wallpaper Engine's wallpapers, through the command line it offers other programs.

EqRGB draws nothing itself: it lists what you have subscribed to or made, and asks Wallpaper Engine to show one.
config.json `wallpaper_engine_path` (its folder) overrides looking it up through Steam.
"""
import glob
import hashlib
import json
import os
import re
import subprocess

import applog

log = applog.get("wallpaper")

APP_ID = "431960"
PICTURES = (".jpg", ".jpeg", ".png", ".gif")


def _config_path():
    try:
        with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "config.json"), encoding="utf-8-sig") as f:
            return json.load(f).get("wallpaper_engine_path")
    except Exception:
        return None


_configured = _config_path()


_previews = {}  # id -> preview picture, from the last listing: what the app's web server may hand out


def preview(wid):
    return _previews.get(wid, "")


def steam_dir():
    """Steam's folder from the registry, or None."""
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Valve\Steam") as k:
            return os.path.normpath(winreg.QueryValueEx(k, "SteamPath")[0])
    except (ImportError, OSError):
        return None


def _exe(folder):
    for name in ("wallpaper64.exe", "wallpaper32.exe"):
        if os.path.isfile(os.path.join(folder, name)):
            return os.path.join(folder, name)
    return None


def install_dir():
    """Wallpaper Engine's folder, or None when it isn't installed."""
    if _configured:
        return _configured if _exe(_configured) else None
    steam = steam_dir()
    if not steam:
        return None
    libraries = [steam]
    try:
        with open(os.path.join(steam, "steamapps", "libraryfolders.vdf"), encoding="utf-8", errors="ignore") as f:
            libraries += [p.replace("\\\\", "\\") for p in re.findall(r'"path"\s+"([^"]+)"', f.read())]
    except OSError:
        pass
    for lib in libraries:
        folder = os.path.join(lib, "steamapps", "common", "wallpaper_engine")
        if _exe(folder):
            return folder
    return None


def _inside(folder, name):
    """The picture `name` in folder, or "" (a wallpaper's own files must not point anywhere else)."""
    if not isinstance(name, str) or not name.lower().endswith(PICTURES):
        return ""
    path = os.path.realpath(os.path.join(folder, name))
    ok = path.startswith(os.path.realpath(folder) + os.sep) and os.path.isfile(path)
    return path if ok else ""


def wallpapers():
    """[{id, title, type, preview, project}] for every wallpaper on this PC, sorted by title."""
    app = install_dir()
    if not app:
        return []
    steamapps = os.path.dirname(os.path.dirname(app))
    found = []
    for root in (os.path.join(steamapps, "workshop", "content", APP_ID), os.path.join(app, "projects", "myprojects"),
                 os.path.join(app, "projects", "defaultprojects")):
        for project in glob.glob(os.path.join(glob.escape(root), "*", "project.json")):
            folder = os.path.dirname(project)
            try:
                with open(project, encoding="utf-8-sig") as f:
                    doc = json.load(f)
                if not doc.get("file"):
                    continue
                title = str(doc.get("title") or os.path.basename(folder))[:80]
                found.append({"id": hashlib.sha1(os.path.normcase(project).encode()).hexdigest()[:10], "title": title,
                              "type": str(doc.get("type") or "").lower()[:12], "project": project,
                              "preview": _inside(folder, doc.get("preview"))})
            except (OSError, ValueError, AttributeError) as e:
                log.debug("skipping %s: %s", project, e)
    _previews.clear()
    _previews.update((w["id"], w["preview"]) for w in found if w["preview"])
    return sorted(found, key=lambda w: w["title"].lower())


def current():
    """{screen number: wallpaper id} as Wallpaper Engine has it saved. Screens showing something unlisted are left out."""
    app = install_dir()
    if not app:
        return {}
    try:
        with open(os.path.join(app, "config.json"), encoding="utf-8-sig") as f:
            doc = json.load(f)
    except (OSError, ValueError) as e:
        log.debug("can't read Wallpaper Engine's settings: %s", e)
        return {}
    users = [doc.get(os.environ.get("USERNAME", ""))] + list(doc.values())
    for user in users:
        try:
            shown = user["general"]["wallpaperconfig"]["selectedwallpapers"]
            by_folder = {os.path.normcase(os.path.normpath(os.path.dirname(w["project"]))): w["id"] for w in wallpapers()}
            out = {}
            for screen, entry in shown.items():
                n = re.fullmatch(r"Monitor(\d+)", screen)
                wid = by_folder.get(os.path.normcase(os.path.normpath(os.path.dirname(entry.get("file") or ""))))
                if n and wid:
                    out[int(n.group(1))] = wid
            return out
        except (KeyError, TypeError, AttributeError):
            continue
    return {}


def apply(choice):
    """Show choice = {screen number: wallpaper id}. Raises RuntimeError, before changing anything."""
    app = install_dir()
    if not app:
        raise RuntimeError("Wallpaper Engine isn't installed on this PC.")
    projects = {w["id"]: w["project"] for w in wallpapers()}
    if any(wid not in projects for wid in choice.values()):
        raise RuntimeError("That wallpaper isn't on this PC any more.")
    exe = _exe(app)
    for screen, wid in sorted(choice.items()):
        log.info("screen %d: opening %s", screen, projects[wid])
        subprocess.Popen([exe, "-control", "openWallpaper", "-file", projects[wid], "-monitor", str(int(screen))])
