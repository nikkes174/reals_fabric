# -*- coding: utf-8 -*-
"""Check the editing environment in one command: what is installed, what is missing, how to install it on this OS.

    python scripts/doctor.py [--remotion reels] [--json]

Required (exit code 1 if missing): Python 3.9+, ffmpeg and ffprobe with libx264 and the loudnorm filter.
Recommended: Pillow (contact sheets, covers, logos), Node.js 18+ and a Remotion project (graphics and render).
Optional: numpy (music.py, music composed in code for a no-speech reel).
Optional, per feature: faster-whisper and its model (transcribe.py), OpenCV and the YuNet face model (faces.py),
rembg and its model (matte.py), libvpx-vp9 in ffmpeg (cut-out figure with alpha).
Nothing is installed or downloaded by this script: it only prints the commands.
The Remotion project comes from --remotion, else it-reelsmaker.json -> remotion_dir.
"""
import argparse, importlib.util, json, os, platform, re, shutil, subprocess, sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from kit import KIT, STARTER, kit_version, newer, remotion_fix, remotion_version, script_cmd
from reels_common import (SETTINGS_FILE, editing_json, is_project, load_json, online, project_root, project_settings,
                          local_media_args, local_media_tool, remotion_leftovers, utf8_stdio)

OS = {"Windows": "windows", "Darwin": "macos"}.get(platform.system(), "linux")
PY = Path(sys.executable).name if OS != "windows" else "python"
INSTALL = {
    "ffmpeg": {"windows": "winget install Gyan.FFmpeg", "macos": "brew install ffmpeg", "linux": "sudo apt install ffmpeg"},
    "node": {"windows": "winget install OpenJS.NodeJS.LTS", "macos": "brew install node", "linux": "sudo apt install nodejs npm"},
    "pillow": f"{PY} -m pip install Pillow",
    "numpy": f"{PY} -m pip install numpy",
    "opencv": f"{PY} -m pip install opencv-python-headless",
    "faster-whisper": f"{PY} -m pip install faster-whisper",
    "whisper-model": f"{PY} -c \"from faster_whisper import download_model; download_model('medium')\"",
    "rembg": f"{PY} -m pip install \"rembg[cpu,cli]\"",
    "rembg-model": "rembg d u2net_human_seg",
    "remotion": f"{script_cmd('kit.py')} new reels (a starter project with the kit), then npm install in that folder",
    "face-model": f"download face_detection_yunet_2023mar.onnx ({script_cmd('faces.py')} --help says where) and set "
                  "face_model in it-reelsmaker.json",
}
WHISPER_MODEL = "small"

rows = []


def add(name, level, ok, found="", fix=""):
    """level: required / recommended / optional."""
    if isinstance(fix, dict):
        fix = fix.get(OS, "")
    rows.append({"name": name, "level": level, "ok": bool(ok), "found": found, "fix": "" if ok else fix})


def out(cmd):
    try:
        r = subprocess.run(local_media_args(cmd), capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30)
        return (r.stdout or "") + (r.stderr or "")
    except (OSError, subprocess.SubprocessError):
        return ""


def has_module(name):
    try:
        return importlib.util.find_spec(name) is not None
    except (ImportError, ValueError):
        return False


def check_python():
    v = sys.version_info
    add("Python 3.9+", "required", v >= (3, 9), f"{v.major}.{v.minor}.{v.micro}", "install Python 3.9 or newer from python.org")


def check_ffmpeg():
    ff, fp = local_media_tool("ffmpeg"), local_media_tool("ffprobe")
    have_ff = Path(ff).is_file() if Path(ff).is_absolute() else shutil.which(ff) is not None
    have_fp = Path(fp).is_file() if Path(fp).is_absolute() else shutil.which(fp) is not None
    m = re.search(r"ffmpeg version (\S+)", out([ff, "-hide_banner", "-version"])) if have_ff else None
    add("ffmpeg", "required", have_ff, m.group(1) if m else "", INSTALL["ffmpeg"])
    pm = re.search(r"ffprobe version (\S+)", out([fp, "-hide_banner", "-version"])) if have_fp else None
    add("ffprobe", "required", have_fp, pm.group(1) if pm else "", INSTALL["ffmpeg"])
    if not have_ff:
        return
    enc, flt = out([ff, "-hide_banner", "-encoders"]), out([ff, "-hide_banner", "-filters"])
    add("ffmpeg: libx264", "required", "libx264" in enc, "", "an ffmpeg build with libx264 (the packages above have it)")
    add("ffmpeg: loudnorm, haldclut", "required", "loudnorm" in flt and "haldclut" in flt, "",
        "a full ffmpeg build (the packages above have it)")
    # the option, not the version number (a nightly build says N-117000-g...): frame picks, the cover and the trackers
    # pass -fps_mode, which came in ffmpeg 5.1 (Ubuntu 22.04 has 4.4)
    add("ffmpeg 5.1+ (-fps_mode)", "required", "-fps_mode" in out([ff, "-hide_banner", "-h", "full"]),
        m.group(1) if m else "", "ffmpeg 5.1 or newer: on Ubuntu 22.04 and older the system package is 4.x; take a "
        "static build from ffmpeg.org (johnvansickle.com) or a newer release")
    add("ffmpeg: libvpx-vp9 (figure with alpha)", "optional", "libvpx-vp9" in enc, "", "a full ffmpeg build")


def check_python_packages():
    add("Pillow", "required", has_module("PIL"), "", INSTALL["pillow"])
    add("numpy (music.py)", "required", has_module("numpy"), "", INSTALL["numpy"])
    add("psutil", "required", has_module("psutil"), "", f"{PY} -m pip install psutil")
    add("jsonschema", "required", has_module("jsonschema"), "", f"{PY} -m pip install jsonschema")
    add("OpenCV (faces.py; track.py: callouts that follow an object)", "optional", has_module("cv2"), "", INSTALL["opencv"])
    fw = has_module("faster_whisper")
    # The model is checked below by loading its local CPU configuration, not by contacting
    # Hugging Face; transcribe.py deliberately uses local_files_only.
    add("faster-whisper (transcribe.py)", "required", fw,
        "package importable" if fw else "",
        INSTALL["faster-whisper"])
    model_ok = False
    model_found = "not installed"
    if fw:
        try:
            from faster_whisper import WhisperModel
            WhisperModel(WHISPER_MODEL, device="cpu", compute_type="int8", local_files_only=True)
            model_ok, model_found = True, f"{WHISPER_MODEL} (CPU int8, local)"
        except Exception as exc:
            model_found = f"{WHISPER_MODEL}: {type(exc).__name__}"
    add("faster-whisper small model (CPU int8)", "required", model_ok, model_found,
        f"{PY} -c \"from faster_whisper import download_model; download_model('{WHISPER_MODEL}')\"")


def check_node(remotion):
    node = shutil.which("node")
    v = out(["node", "--version"]).strip() if node else ""
    major = int(re.match(r"v(\d+)", v).group(1)) if re.match(r"v(\d+)", v) else 0
    add("Node.js 18+", "required", major >= 18, v, INSTALL["node"])
    if not remotion:
        add("Remotion project", "required", False, "not set", "set remotion_dir in it-reelsmaker.json or give "
            "--remotion; a new one: " + INSTALL["remotion"])
        return
    pkg = Path(remotion) / "package.json"
    try:
        deps = json.loads(pkg.read_text(encoding="utf-8"))
        deps = {**deps.get("dependencies", {}), **deps.get("devDependencies", {})}
    except (OSError, ValueError):
        deps = {}
    ver = deps.get("remotion")
    add("Remotion project", "required", bool(ver), f"{remotion} (remotion {ver})" if ver else str(remotion),
        "no remotion in package.json; a new project: " + INSTALL["remotion"])
    if not ver:
        return
    odd = {k: v for k, v in deps.items() if k.startswith("@remotion/") and v.lstrip("^~") != ver.lstrip("^~")}
    add("@remotion packages = remotion version", "required", not odd and not ver.startswith(("^", "~")),
        ", ".join(f"{k} {v}" for k, v in odd.items()) or ver,
        f"set every @remotion package to exactly {ver.lstrip('^~')}: npm install --save-exact remotion@{ver.lstrip('^~')} "
        f"@remotion/cli@{ver.lstrip('^~')} ...")
    ship = remotion_version(STARTER / "package.json")
    if ship:
        add(f"Remotion {ship}+ (the kit is checked with it)", "required", not newer(ship, ver.lstrip("^~=v ")),
            ver, remotion_fix(ship))
    add("node_modules installed", "required", (Path(remotion) / "node_modules" / "remotion").is_dir(), "",
        f"cd {remotion} && npm install")
    browser_root = Path(remotion) / "node_modules" / ".remotion" / "chrome-headless-shell"
    browser = next((p for p in browser_root.rglob("chrome-headless-shell.exe") if p.is_file()), None)
    add("Remotion headless browser", "required", browser is not None, str(browser) if browser else "not installed",
        f"cd {remotion} && npx remotion browser ensure --browser=chrome")
    have, ship = kit_version(Path(remotion) / "src"), kit_version(KIT)
    # a kit newer than the plugin's: kit.py update refuses to roll it back, so the advice is the plugin's update
    # (review 2026-11-17 #35: doctor sent the person to the command that says no)
    add("ReelKit in the project", "required", have == ship, f"kit {have or 'not found'}, plugin {ship}",
        "update the it-reelsmaker plugin: the project's kit is newer than the plugin's, kit.py update would roll it back"
        if have and newer(have, ship) else
        f"{script_cmd('kit.py')} update --remotion \"{Path(remotion).resolve()}\" (replaced files are backed up first)")


def check_temp():
    """Folders that Remotion runs outside this plugin's commands left in the system temp folder (runs through
    kit.py render, board.py, textcheck.py and patch_render.py remove their own)."""
    left = remotion_leftovers(measure=False)  # counted only: their size takes seconds to add up
    add("Remotion temp leftovers", "optional", not left, f"{len(left)} folder(s) older than a day" if left else "none",
        f"{script_cmd('kit.py')} clean-temp shows their size, --yes removes them")


def check_models(settings):
    fm = settings.get("face_model") or ""
    if str(fm).startswith("${"):
        fm = ""
    p = Path(str(fm)).expanduser() if fm else None
    if p and not p.is_absolute():
        p = project_root() / p
    add("YuNet face model", "optional", p and p.is_file(), str(p) if p else "not set", INSTALL["face-model"])
    rb = shutil.which("rembg")
    add("rembg (matte.py)", "optional", rb, "", INSTALL["rembg"])
    m = settings.get("matte")
    home = Path(str((m.get("models") if isinstance(m, dict) else None) or Path.home() / ".u2net")).expanduser()
    add("rembg model u2net_human_seg", "optional", (home / "u2net_human_seg.onnx").is_file(), str(home), INSTALL["rembg-model"])


def main():
    utf8_stdio()
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--remotion", help="the Remotion project folder (default: it-reelsmaker.json -> remotion_dir)")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args()
    project = project_root()
    settings = project_settings(project)
    remotion = a.remotion or settings.get("remotion_dir")
    if remotion and str(remotion).startswith("${"):
        remotion = None
    if remotion and not Path(remotion).is_absolute():
        remotion = str(project / remotion)
    check_python()
    check_ffmpeg()
    check_python_packages()
    check_node(remotion)
    check_temp()
    check_models(settings)
    ext = online()
    add("online add-on (optional)", "optional", ext, str(Path(ext.__file__).parent) if ext else "not linked",
        "only if you want online sources: install it-reelsmaker-online and run its link command")
    missing = [r for r in rows if r["level"] == "required" and not r["ok"]]
    if a.json:
        print(json.dumps({"os": OS, "project": str(project), "checks": rows, "ok": not missing}, ensure_ascii=False, indent=1))
    else:
        print(f"project: {project}   os: {OS}")
        for r in rows:
            mark = "ok  " if r["ok"] else {"required": "MISS", "recommended": "miss", "optional": "--  "}[r["level"]]
            print(f"  {mark} {r['name']:<40} {r['found']}")
            if r["fix"]:
                print(f"       -> {r['fix']}")
        print("required: all present" if not missing else f"required missing: {', '.join(r['name'] for r in missing)}")
    # the start-up check is skipped later on this record, so it needs the render environment too (review 2026-10-18:
    # Node.js, the Remotion project, node_modules and the kit are "recommended" and a success without them hid them)
    remember(project, ok=not [r for r in rows if r["level"] in ("required", "recommended") and not r["ok"]])
    sys.exit(1 if missing else 0)


def remember(project, ok):
    """Everything required and recommended present: it-reelsmaker.json -> doctor_ok {version}, so the skill runs doctor
    again only after
    a plugin update or when a tool fails (review 2026-10-17: doctor, kit check and the other start-up steps ran in every
    run); a failed run removes it (review 2026-10-18), so the next run checks again. Only in an editing project,
    never in a random folder."""
    if not is_project(project):
        return
    meta = load_json(Path(__file__).resolve().parents[3] / ".claude-plugin" / "plugin.json", {}) or {}
    if ok and not meta.get("version"):
        return
    with editing_json(project / SETTINGS_FILE, {}) as cfg:
        if ok:
            cfg["doctor_ok"] = {"version": meta["version"]}
        else:
            cfg.pop("doctor_ok", None)


if __name__ == "__main__":
    main()
