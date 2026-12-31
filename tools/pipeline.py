#!/usr/bin/env python3
"""RevyBirdr Bird Tagger — offline pipeline (Python 3 stdlib only).

Commands:
  ebird [--source PATH]     import latest eBird CSV/ZIP export -> data/ebird.json
  scan                      read EXIF/GPS/keywords for every image -> data/photos.json
  match                     group bursts + match eBird checklists -> data/work.json
  thumbs [--force]          generate thumbnails + technical scores -> data/scores.json
  tag [--include-suggested] write tagged copies / XMP sidecars / CSV catalog -> output/
  status                    print a summary
"""
import argparse
import csv
import datetime as dt
import difflib
import hashlib
import io
import json
import math
import os
import re
import shutil
import struct
import subprocess
import sys
import threading
import zipfile
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ROOT_DATA = ROOT / "data"
LIBRARIES_DIR = ROOT / "libraries"
REGISTRY_PATH = ROOT_DATA / "libraries.json"
EBIRD_FILE = ROOT_DATA / "ebird.json"
# Active library paths — rebound by use_library()/ensure_library().
LIB = None
LIB_ID = ""
LIB_DIR = ROOT
DATA = ROOT_DATA
CACHE = ROOT / "cache"
OUT = ROOT / "output"
SHOTS_DIR = ROOT / "checklist_shots"
SHOT_DATA = DATA / "screenshot_checklists.json"
BIN = ROOT / "tools" / "bin" / "birdmeta"
SRC_SWIFT = ROOT / "tools" / "birdmeta.swift"
CONFIG_PATH = ROOT / "config.json"
IMAGE_EXT = {".jpg", ".jpeg", ".tif", ".tiff"}

DEFAULT_CONFIG = {
    "incomingDir": "~/Pictures",
    "ebirdDir": "~/Downloads",
    "port": 8765,
    "burstGapSeconds": 120,
    "burstLocationJumpMeters": 800,
    "checklistWindowMinutes": 240,
    "gpsRadiusKm": 8,
    "thumbSize": 480,
    "previewSize": 1600,
}

HINT_STOP = {
    "bird", "birds", "photo", "photos", "image", "images", "copy", "edit", "final",
    "the", "and", "for", "with", "jpg", "jpeg", "tif", "tiff", "png", "topaz",
    "on1", "dxo", "resizeai", "denoise", "sharpen", "upscale", "rawdenoise",
    "crop", "wonder", "lighting", "color", "focus", "resize", "export", "file",
    "framed", "frame", "border", "bordered", "signature", "watermark", "vignette",
    "preset", "noise", "smooth", "hdr", "toned", "straighten", "rotate", "rotated",
    "a", "b", "c", "new", "img", "dsc", "dscf", "p",
}


LAST_THUMBS = None
LAST_TAG_SUMMARY = None
SHOT_EXTS = {".png", ".jpg", ".jpeg", ".heic", ".heif", ".tif", ".tiff"}


def load_config():
    cfg = dict(DEFAULT_CONFIG)
    if CONFIG_PATH.exists():
        try:
            cfg.update(json.loads(CONFIG_PATH.read_text()))
        except Exception as e:
            print(f"warning: could not read config.json: {e}", file=sys.stderr)
    return cfg


def read_json(path, default=None):
    try:
        return json.loads(Path(path).read_text())
    except Exception:
        return default


def write_json(path, obj):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(obj, ensure_ascii=False, separators=(",", ":")))
    tmp.replace(path)


def display_path(path):
    """Path relative to the project root when inside it, otherwise the absolute path (custom output folders)."""
    try:
        return str(Path(path).relative_to(ROOT))
    except ValueError:
        return str(path)


# --------------------------------------------------------------------------- libraries
# Each photo folder is a library with its own data/cache/output/checklist_shots.
# The eBird export and the library registry stay shared under ROOT/data.

def _norm_folder(path):
    p = Path(path).expanduser()
    try:
        p = p.resolve()
    except Exception:
        p = p.absolute()
    return p


def library_id_for(path):
    return hashlib.sha1(str(_norm_folder(path)).encode("utf-8")).hexdigest()[:10]


def _lib_meta_path(lid):
    return LIBRARIES_DIR / lid / "library.json"


def _read_lib_meta(lid):
    meta = read_json(_lib_meta_path(lid), None)
    return meta if isinstance(meta, dict) else None


def _write_lib_meta(meta):
    write_json(_lib_meta_path(meta["id"]), meta)


def _ensure_lib_dirs(lid):
    base = LIBRARIES_DIR / lid
    for sub in ("data", "cache", "output", "checklist_shots"):
        (base / sub).mkdir(parents=True, exist_ok=True)
    return base


def read_registry():
    reg = read_json(REGISTRY_PATH, None)
    if not isinstance(reg, dict):
        reg = {}
    entries = {}
    if isinstance(reg.get("libraries"), dict):
        for lid, e in reg["libraries"].items():
            if isinstance(e, dict) and e:
                e = dict(e)
                e.setdefault("id", lid)
                entries[lid] = e
    elif isinstance(reg.get("libraries"), list):
        for e in reg["libraries"]:
            if isinstance(e, dict) and e.get("id"):
                entries[e["id"]] = e
    if LIBRARIES_DIR.exists():
        for d in LIBRARIES_DIR.iterdir():
            if not d.is_dir():
                continue
            meta = _read_lib_meta(d.name)
            if meta and meta.get("id") and meta["id"] not in entries:
                entries[meta["id"]] = meta
    active = reg.get("active") if isinstance(reg.get("active"), str) else ""
    recent = [x for x in (reg.get("recent") or []) if isinstance(x, str) and x in entries]
    for lid in entries:
        if lid not in recent:
            recent.append(lid)
    recent.sort(key=lambda lid: entries[lid].get("lastOpenedAt") or "", reverse=True)
    return {
        "version": 1,
        "active": active,
        "onboarded": bool(reg.get("onboarded", False)),
        "recent": recent,
        "libraries": entries,
    }


def write_registry(reg):
    write_json(REGISTRY_PATH, reg)


def current_library():
    if not LIB:
        return None
    meta = dict(LIB)
    meta["id"] = LIB_ID
    return meta


def list_libraries():
    reg = read_registry()
    out = []
    for lid in reg.get("recent", []):
        e = reg["libraries"].get(lid)
        if not e:
            continue
        path = e.get("path") or ""
        out.append({
            "id": lid,
            "name": e.get("name") or path,
            "path": path,
            "exists": bool(path) and Path(path).is_dir(),
            "createdAt": e.get("createdAt") or "",
            "lastOpenedAt": e.get("lastOpenedAt") or "",
            "active": lid == reg.get("active"),
        })
    return out


def use_library(lid):
    global LIB, LIB_ID, LIB_DIR, DATA, CACHE, OUT, SHOTS_DIR, SHOT_DATA
    meta = _read_lib_meta(lid)
    if not meta:
        meta = read_registry()["libraries"].get(lid)
    if not meta:
        raise ValueError(f"Unknown library: {lid}")
    meta = dict(meta)
    meta["id"] = lid
    base = _ensure_lib_dirs(lid)
    _write_lib_meta(meta)
    LIB = meta
    LIB_ID = lid
    LIB_DIR = base
    DATA = base / "data"
    CACHE = base / "cache"
    custom_out = (meta.get("outputDir") or "").strip()
    if custom_out:
        OUT = _norm_folder(custom_out)
        try:
            OUT.mkdir(parents=True, exist_ok=True)
        except Exception:
            pass
    else:
        OUT = base / "output"
    SHOTS_DIR = base / "checklist_shots"
    SHOT_DATA = DATA / "screenshot_checklists.json"
    return meta


def activate_library(lid):
    reg = read_registry()
    meta = reg["libraries"].get(lid) or _read_lib_meta(lid)
    if not meta:
        raise ValueError(f"Unknown library: {lid}")
    now = dt.datetime.now().isoformat(timespec="seconds")
    meta = dict(meta)
    meta["id"] = lid
    meta.setdefault("createdAt", now)
    meta["lastOpenedAt"] = now
    _write_lib_meta(meta)
    reg["libraries"][lid] = meta
    reg["active"] = lid
    reg["recent"] = [lid] + [x for x in reg.get("recent", []) if x != lid]
    write_registry(reg)
    use_library(lid)
    return LIB


def _migrate_legacy_state(base):
    for name in ("photos.json", "work.json", "scores.json", "review.json",
                 "last_check.json", "screenshot_checklists.json", "overrides.json"):
        src = ROOT_DATA / name
        dst = base / "data" / name
        if src.exists() and not dst.exists():
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(src), str(dst))
    for sub in ("thumbs", "previews"):
        src = ROOT / "cache" / sub
        dst = base / "cache" / sub
        if src.exists() and not dst.exists():
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(src), str(dst))
    legacy_out = ROOT / "output"
    if legacy_out.exists():
        dst_out = base / "output"
        dst_out.mkdir(parents=True, exist_ok=True)
        for item in list(legacy_out.iterdir()):
            if item.name == ".DS_Store":
                continue
            target = dst_out / item.name
            if not target.exists():
                try:
                    shutil.move(str(item), str(target))
                except Exception:
                    pass
    legacy_shots = ROOT / "checklist_shots"
    if legacy_shots.exists():
        dst_shots = base / "checklist_shots"
        dst_shots.mkdir(parents=True, exist_ok=True)
        for item in list(legacy_shots.iterdir()):
            if item.name == ".gitkeep" or not item.is_file():
                continue
            target = dst_shots / item.name
            if not target.exists():
                try:
                    shutil.move(str(item), str(target))
                except Exception:
                    pass


def bootstrap_default_library():
    cfg = load_config()
    default_path = _norm_folder(cfg.get("incomingDir") or "~/Pictures")
    lid = library_id_for(default_path)
    if _read_lib_meta(lid):
        return activate_library(lid)
    now = dt.datetime.now().isoformat(timespec="seconds")
    meta = {
        "id": lid,
        "name": default_path.name or str(default_path),
        "path": str(default_path),
        "createdAt": now,
        "lastOpenedAt": now,
    }
    _write_lib_meta(meta)
    base = _ensure_lib_dirs(lid)
    _migrate_legacy_state(base)
    reg = read_registry()
    reg["libraries"][lid] = meta
    reg["active"] = lid
    reg["recent"] = [lid] + [x for x in reg.get("recent", []) if x != lid]
    reg["onboarded"] = False
    write_registry(reg)
    use_library(lid)
    return LIB


def open_library_path(folder_path):
    p = _norm_folder(folder_path)
    if not p.exists():
        raise ValueError(f"Folder not found: {p}")
    if not p.is_dir():
        raise ValueError(f"Not a folder: {p}")
    lid = library_id_for(p)
    meta = _read_lib_meta(lid)
    created = False
    if not meta:
        now = dt.datetime.now().isoformat(timespec="seconds")
        meta = {"id": lid, "name": p.name or str(p), "path": str(p),
                "createdAt": now, "lastOpenedAt": now}
        _write_lib_meta(meta)
        created = True
    else:
        meta = dict(meta)
        if not meta.get("path"):
            meta["path"] = str(p)
    _ensure_lib_dirs(lid)
    activate_library(lid)
    return {"meta": LIB, "created": created}


def ensure_library(lib=None):
    if lib:
        if lib in read_registry()["libraries"] or _read_lib_meta(lib):
            return activate_library(lib)
        p = _norm_folder(lib)
        if p.is_dir():
            return open_library_path(p)["meta"]
        raise ValueError(f"Library not found: {lib}")
    reg = read_registry()
    active = reg.get("active")
    if active and active in reg["libraries"]:
        use_library(active)
        return LIB
    if reg.get("recent"):
        return activate_library(reg["recent"][0])
    return bootstrap_default_library()


def set_onboarded(value=True):
    reg = read_registry()
    reg["onboarded"] = bool(value)
    write_registry(reg)


def choose_folder_dialog(default_path=None, prompt="Choose a folder of bird photos to check"):
    script = f'POSIX path of (choose folder with prompt "{prompt}")'
    if default_path and Path(default_path).is_dir():
        escaped = str(default_path).replace("\\", "\\\\").replace('"', '\\"')
        script = (f'POSIX path of (choose folder with prompt "{prompt}" '
                  f'default location (POSIX file "{escaped}"))')
    try:
        r = subprocess.run(["osascript", "-e", script], capture_output=True, text=True, timeout=600)
    except Exception as e:
        return {"ok": False, "error": str(e)}
    if r.returncode != 0:
        err = (r.stderr or "").strip()
        if "User canceled" in err or "-128" in err:
            return {"ok": True, "canceled": True}
        return {"ok": False, "error": err[:300] or "Could not open folder picker"}
    path = (r.stdout or "").strip()
    if not path:
        return {"ok": True, "canceled": True}
    return {"ok": True, "canceled": False, "path": path}


def set_library_output_dir(folder_path):
    """Set (or reset, with an empty path) where the active library writes tagged/, sidecars/ and catalog.csv."""
    reg = read_registry()
    lid = LIB_ID
    meta = reg["libraries"].get(lid) or _read_lib_meta(lid) or LIB
    if not meta or not lid:
        raise ValueError("No active library")
    meta = dict(meta)
    old_out = OUT
    moved = False
    if folder_path:
        p = _norm_folder(folder_path)
        p.mkdir(parents=True, exist_ok=True)
        src_path = meta.get("path") or ""
        if src_path:
            try:
                src_res = Path(src_path).expanduser().resolve()
                if p == src_res or src_res in p.parents:
                    raise ValueError("Choose an output folder outside the photo folder so tagged copies aren't scanned as new photos.")
            except ValueError:
                raise
            except Exception:
                pass
        meta["outputDir"] = str(p)
    else:
        meta.pop("outputDir", None)
    now = dt.datetime.now().isoformat(timespec="seconds")
    meta["id"] = lid
    meta.setdefault("createdAt", now)
    _write_lib_meta(meta)
    reg["libraries"][lid] = meta
    write_registry(reg)
    use_library(lid)
    if old_out and old_out.exists() and old_out.resolve() != OUT.resolve():
        try:
            items = [x for x in old_out.iterdir() if x.name != ".DS_Store"]
            dest_items = [x for x in OUT.iterdir() if x.name != ".DS_Store"] if OUT.exists() else []
            if items and not dest_items:
                for item in items:
                    shutil.move(str(item), str(OUT / item.name))
                moved = True
        except Exception:
            moved = False
    return {"meta": LIB, "moved": moved}


def ensure_binary():
    if BIN.exists() and (not SRC_SWIFT.exists() or SRC_SWIFT.stat().st_mtime <= BIN.stat().st_mtime):
        return
    BIN.parent.mkdir(parents=True, exist_ok=True)
    print("building tools/bin/birdmeta ...", file=sys.stderr)
    subprocess.run(["swiftc", "-O", str(SRC_SWIFT), "-o", str(BIN)], check=True)


def parse_exif_dt(s):
    if not s:
        return None
    s = s.strip()
    for fmt in ("%Y:%m:%d %H:%M:%S", "%Y-%m-%d %H:%M:%S", "%Y:%m:%d %H:%M"):
        try:
            return dt.datetime.strptime(s[:19], fmt)
        except Exception:
            continue
    return None


def parse_offset(s):
    if not s:
        return None
    m = re.match(r"^\s*([+-])(\d{2}):?(\d{2})\s*$", s)
    if not m:
        return None
    sign = -1 if m.group(1) == "-" else 1
    return sign * (int(m.group(2)) * 60 + int(m.group(3)))


FILENAME_TIME_RE = re.compile(r"(?:^|[^0-9])(\d{2})(\d{2})(\d{2})_(\d{2})(\d{2})(\d{2})(?:[^0-9]|$)")


def parse_filename_time(name):
    m = FILENAME_TIME_RE.search(name)
    if not m:
        return None
    y, mo, d, h, mi, s = (int(x) for x in m.groups())
    try:
        return dt.datetime(2000 + y, mo, d, h, mi, s)
    except Exception:
        return None


def fmt_dt(d):
    return d.strftime("%Y-%m-%d %H:%M:%S") if d else None


def parse_hhmm_12(t):
    if not t:
        return None
    t = t.strip()
    for fmt in ("%I:%M %p", "%H:%M", "%I:%M:%S %p"):
        try:
            return dt.datetime.strptime(t, fmt).time()
        except Exception:
            continue
    return None


def haversine_km(lat1, lon1, lat2, lon2):
    r = 6371.0088
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(min(1.0, math.sqrt(a)))


# --------------------------------------------------------------------------- ebird

def cmd_ebird(args):
    cfg = load_config()
    src = None
    if args.source:
        src = Path(args.source).expanduser()
    else:
        src = find_newest_ebird(cfg)
        if src is None:
            print("No eBird export found. Pass --source <csv|zip>.", file=sys.stderr)
            return 1
    if not src.exists():
        print(f"eBird source not found: {src}", file=sys.stderr)
        return 1

    if src.suffix.lower() == ".zip":
        with zipfile.ZipFile(src) as z:
            names = [n for n in z.namelist() if n.lower().endswith(".csv")]
            if not names:
                print("zip has no CSV", file=sys.stderr)
                return 1
            names.sort(key=lambda n: z.getinfo(n).file_size, reverse=True)
            raw = z.read(names[0])
            inner = names[0]
    else:
        raw = src.read_bytes()
        inner = src.name

    text = raw.decode("utf-8-sig", errors="replace")
    reader = csv.DictReader(io.StringIO(text))
    fields = {(f or "").strip() for f in (reader.fieldnames or [])}
    missing = [f for f in ("Submission ID", "Common Name") if f not in fields]
    if missing:
        print("Not an eBird MyEBirdData export — missing column(s): " + ", ".join(missing), file=sys.stderr)
        return 1
    checklists = {}
    species_index = {}
    row_count = 0
    for r in reader:
        sid = (r.get("Submission ID") or "").strip()
        common = (r.get("Common Name") or "").strip()
        if not sid or not common:
            continue
        row_count += 1
        sci = (r.get("Scientific Name") or "").strip()
        if common not in species_index:
            species_index[common] = {
                "sci": sci,
                "taxon": int(r.get("Taxonomic Order") or 0),
            }
        if sid not in checklists:
            try:
                lat = float(r.get("Latitude") or "")
                lon = float(r.get("Longitude") or "")
            except Exception:
                lat = lon = None
            dur = r.get("Duration (Min)") or ""
            try:
                dur_min = int(float(dur))
            except Exception:
                dur_min = 0
            checklists[sid] = {
                "id": sid,
                "location": (r.get("Location") or "").strip(),
                "locationId": (r.get("Location ID") or "").strip(),
                "lat": lat,
                "lon": lon,
                "state": (r.get("State/Province") or "").strip(),
                "county": (r.get("County") or "").strip(),
                "date": (r.get("Date") or "").strip(),
                "time": (r.get("Time") or "").strip(),
                "protocol": (r.get("Protocol") or "").strip(),
                "durationMin": dur_min,
                "observers": (r.get("Number of Observers") or "").strip(),
                "comments": clean_comment(r.get("Checklist Comments") or ""),
                "species": [],
            }
        cnt = (r.get("Count") or "").strip()
        try:
            cnt_val = int(cnt)
        except Exception:
            cnt_val = cnt
        checklists[sid]["species"].append({
            "common": common,
            "sci": sci,
            "count": cnt_val,
            "taxon": int(r.get("Taxonomic Order") or 0),
        })

    for c in checklists.values():
        c["species"].sort(key=lambda s: s.get("taxon") or 0)

    if not checklists:
        print("No checklist rows found in that eBird export.", file=sys.stderr)
        return 1

    out = {
        "generatedAt": dt.datetime.now().isoformat(timespec="seconds"),
        "source": str(src),
        "sourceMtime": os.path.getmtime(src),
        "innerCsv": inner,
        "rows": row_count,
        "checklists": checklists,
        "species": species_index,
    }
    write_json(EBIRD_FILE, out)
    single = sum(1 for c in checklists.values() if len(c["species"]) == 1)
    print(f"Imported {row_count} rows, {len(checklists)} checklists, {len(species_index)} species "
          f"({single} single-species checklists) from {src.name}")
    return 0


def clean_comment(s):
    s = re.sub(r"&#x[0-9a-fA-F]+;", "", s or "")
    s = re.sub(r"\s+", " ", s).strip()
    return s


def find_newest_ebird(cfg):
    d = Path(cfg["ebirdDir"]).expanduser()
    candidates = []
    if d.exists():
        for p in list(d.glob("ebird_*.zip")) + list(d.glob("MyEBirdData*.csv")):
            try:
                candidates.append((p.stat().st_mtime, p))
            except Exception:
                pass
    if not candidates:
        return None
    candidates.sort(reverse=True)
    return candidates[0][1]


# --------------------------------------------------------------------------- checklist screenshots (OCR)

OCR_SKIP_LINES = {
    "checklist", "checklists", "species", "observed", "comments", "share", "edit", "submit",
    "save", "cancel", "back", "done", "add species", "add details", "show more", "show less",
    "show more species", "breeding code", "age", "sex", "count", "number", "notes", "location",
    "date", "time", "protocol", "duration", "map", "directions", "distance", "traveling",
    "stationary", "casual", "incidental", "complete", "incomplete", "all species reported",
    "yes", "no", "are you reporting all species", "add comments", "details", "edit checklist",
    "delete", "checklist comments", "observers", "submitted by", "print", "download", "export",
    "menu", "close", "next", "previous", "species seen", "species list", "reported", "personal",
    "life", "year", "region", "hotspot", "info", "start", "end", "total", "submit observations",
    "save checklist", "discard", "continue", "select", "search", "identify", "my checklist",
    "checklist id", "submission id", "share checklist", "link", "copy link", "ebird", "bird",
    "birds", "photo", "photos", "audio", "video", "x", "more", "less", "options", "sort",
    "filter", "history", "my ebird", "explore", "submit", "sightings", "targets", "alerts",
}
MONTHS = {m: i + 1 for i, m in enumerate(
    ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"])}


def norm_name(s):
    return re.sub(r"[^a-z0-9]+", "", (s or "").lower())


def known_species_map(eb):
    out = {}
    for common, info in (eb.get("species") or {}).items():
        sci = info.get("sci", "") if isinstance(info, dict) else str(info)
        taxon = info.get("taxon", 0) if isinstance(info, dict) else 0
        out[norm_name(common)] = (common, sci, taxon)
    return out


def known_locations(eb):
    locs = {}
    for c in (eb.get("checklists") or {}).values():
        name = c.get("location")
        if not name:
            continue
        key = norm_name(name)
        if key not in locs or (c.get("date") or "") >= (locs[key].get("lastDate") or ""):
            locs[key] = {
                "location": name, "locationId": c.get("locationId"),
                "lat": c.get("lat"), "lon": c.get("lon"), "lastDate": c.get("date"),
            }
    return locs


def parse_month_name(tok):
    t = re.sub(r"[^a-z]", "", tok.lower())[:3]
    return MONTHS.get(t)


def find_date_in_text(text):
    m = re.search(r"\b([A-Za-z]{3,9})\.?\s+(\d{1,2}),?\s+(20\d{2})\b", text)
    if m:
        mo = parse_month_name(m.group(1))
        if mo:
            try:
                return dt.date(int(m.group(3)), mo, int(m.group(2))).isoformat(), m.group(0)
            except ValueError:
                pass
    m = re.search(r"\b(\d{1,2})\s+([A-Za-z]{3,9})\.?,?\s+(20\d{2})\b", text)
    if m:
        mo = parse_month_name(m.group(2))
        if mo:
            try:
                return dt.date(int(m.group(3)), mo, int(m.group(1))).isoformat(), m.group(0)
            except ValueError:
                pass
    m = re.search(r"\b(20\d{2})[-/.](\d{1,2})[-/.](\d{1,2})\b", text)
    if m:
        try:
            return dt.date(int(m.group(1)), int(m.group(2)), int(m.group(3))).isoformat(), m.group(0)
        except ValueError:
            pass
    m = re.search(r"\b(\d{1,2})/(\d{1,2})/(20\d{2})\b", text)
    if m:
        a, b = int(m.group(1)), int(m.group(2))
        mo, d = (a, b) if a <= 12 else (b, a)
        try:
            return dt.date(int(m.group(3)), mo, d).isoformat(), m.group(0)
        except ValueError:
            pass
    return None, None


def find_time_in_text(text):
    m = re.search(r"\b(\d{1,2}):(\d{2})\s*(AM|PM|am|pm)\b", text)
    if m:
        hh = int(m.group(1)) % 12
        if m.group(3).lower() == "pm":
            hh += 12
        return f"{hh:02d}:{m.group(2)}"
    m = re.search(r"\b([01]?\d|2[0-3]):([0-5]\d)\b", text)
    if m:
        return f"{int(m.group(1)):02d}:{m.group(2)}"
    return None


COUNT_TAIL_RE = re.compile(r"^[\s\(\)\[\]xX×*·•\-:]*([0-9]{1,4}|[xX])?[\s\)\]]*$")


def parse_screenshot_ocr(lines, image_path, eb):
    """Turn OCR lines from an eBird-like checklist screenshot into a local checklist."""
    path = Path(image_path)
    try:
        st = path.stat()
        mtime_ns, fsize = st.st_mtime_ns, st.st_size
    except OSError:
        mtime_ns, fsize = 0, 0
    sp_map = known_species_map(eb)
    loc_map = known_locations(eb)
    sp_keys = sorted(sp_map.keys(), key=len, reverse=True)
    cleaned = []
    for ln in lines or []:
        text = re.sub(r"\s+", " ", (ln.get("text") or "")).strip()
        if not text:
            continue
        y = ln.get("yTop")
        y = float(y) if isinstance(y, (int, float)) else 0.0
        if y < 0.025:  # phone status bar (clock, battery)
            continue
        cleaned.append({"text": text, "y": y})
    full_text = "\n".join(x["text"] for x in cleaned)
    flat = re.sub(r"\s+", " ", full_text)

    # date (prefer text, then filename, then file mtime)
    date_iso, date_line = find_date_in_text(flat)
    date_source = "screenshot"
    if not date_iso:
        m = re.search(r"(20\d{2})[-_.](\d{2})[-_.](\d{2})", path.name)
        if m:
            try:
                date_iso = dt.date(int(m.group(1)), int(m.group(2)), int(m.group(3))).isoformat()
                date_source = "filename"
            except ValueError:
                date_iso = None
        if not date_iso and mtime_ns:
            date_iso = dt.datetime.fromtimestamp(mtime_ns / 1e9).date().isoformat()
            date_source = "file date"

    # time (skip status bar; prefer a line near the date/time header)
    time_str = None
    for x in cleaned:
        if time_str:
            break
        if x["y"] < 0.04:
            continue
        low = x["text"].lower()
        if "duration" in low or "min" in low or "distance" in low or "km" in low:
            continue
        if date_line and date_line in x["text"]:
            pass
        time_str = find_time_in_text(x["text"])
    time_missing = not bool(time_str)

    # location: longest known eBird location mentioned in the OCR text
    best_loc = None
    for key, info in loc_map.items():
        if len(key) >= 4 and key in norm_name(flat):
            if best_loc is None or len(key) > len(norm_name(best_loc["location"])):
                best_loc = info
    if not best_loc:
        # fallback: line after an explicit Location label
        for i, x in enumerate(cleaned):
            if re.match(r"(?i)^location\b", x["text"]) and i + 1 < len(cleaned):
                cand = re.sub(r"(?i)^location\s*:?\s*", "", x["text"]).strip()
                if not cand and i + 1 < len(cleaned):
                    cand = cleaned[i + 1]["text"].strip()
                if cand and len(cand) >= 3 and not find_date_in_text(cand)[0]:
                    best_loc = {"location": cand, "locationId": "", "lat": None, "lon": None}
                    break
    loc_name = best_loc["location"] if best_loc else ""
    loc_id = best_loc.get("locationId") if best_loc else ""
    loc_lat = best_loc.get("lat") if best_loc else None
    loc_lon = best_loc.get("lon") if best_loc else None

    species = []
    seen = set()
    unparsed = []
    used_lines = set()
    if date_line:
        for x in cleaned:
            if date_line in x["text"]:
                used_lines.add(x["text"])
    if best_loc:
        for x in cleaned:
            if norm_name(best_loc["location"]) and norm_name(best_loc["location"]) in norm_name(x["text"]):
                used_lines.add(x["text"])

    def add_species(common, sci, taxon, count):
        if common in seen:
            return
        seen.add(common)
        species.append({"common": common, "sci": sci, "count": count, "taxon": taxon})

    for x in cleaned:
        text = x["text"].strip()
        if text in used_lines:
            continue
        low = text.lower().strip(" .,;:•-–—")
        if not low or low in OCR_SKIP_LINES:
            continue
        if re.fullmatch(r"[\d\s%.:/xX•\-–—()\[\]]+", text):
            continue
        if re.search(r"(?i)\b(checklist|species|observed|comments|submit|share|edit|ebird)\b", low) and len(low.split()) <= 4:
            continue
        # exact known species name (possibly followed by a count)
        nline = norm_name(text)
        matched = None
        count = None
        if nline in sp_map:
            matched = sp_map[nline]
        else:
            for key in sp_keys:
                if not key or len(key) < 4:
                    continue
                if nline.startswith(key):
                    rem = text[len(text) - (len(nline) - len(key)):] if len(nline) > len(key) else ""
                    # simpler: match count pattern on text after the species length in normalized space
                    suffix_norm = nline[len(key):]
                    if re.fullmatch(r"(?:[0-9]{1,4}|[xX])?", suffix_norm):
                        matched = sp_map[key]
                        if suffix_norm.isdigit():
                            count = int(suffix_norm)
                        elif suffix_norm.lower() == "x":
                            count = "X"
                        break
        if not matched:
            # try removing a trailing count token, then fuzzy match
            core = re.sub(r"\s+(\d{1,4}|[xX])\s*$", "", text)
            rem = text[len(core):].strip()
            cn = norm_name(core)
            if cn in sp_map:
                matched = sp_map[cn]
                if rem.isdigit():
                    count = int(rem)
                elif rem.lower() == "x":
                    count = "X"
            else:
                best = None
                for key in sp_map:
                    if abs(len(key) - len(cn)) > 10:
                        continue
                    r = difflib.SequenceMatcher(None, cn, key).ratio()
                    if r >= 0.88 and (best is None or r > best[0]):
                        best = (r, key)
                if best and len(cn) >= 6:
                    matched = sp_map[best[1]]
                    if rem.isdigit():
                        count = int(rem)
                    elif rem.lower() == "x":
                        count = "X"
        if matched:
            add_species(matched[0], matched[1], matched[2], count)
            continue
        # collect plausible unknown species names for the review dialog (e.g. a new lifer)
        core = re.sub(r"\s+(\d{1,4}|[xX])\s*$", "", text).strip()
        words = core.split()
        if (len(words) >= 2 and re.fullmatch(r"[A-Za-z][A-Za-z'\- ]+", core) and
                core[0].isupper() and not any(w in OCR_SKIP_LINES for w in [core.lower()]) and
                len(core) <= 60 and not re.search(r"(?i)\b(nov|dec|jan|feb|mar|apr|may|jun|jul|aug|sep|oct)\b", core)):
            unparsed.append(core)

    warnings = []
    if not date_iso:
        warnings.append("No date found in the screenshot.")
    if not loc_name:
        warnings.append("Location not recognised — enter or pick it below so tags get the right place.")
    if time_missing:
        warnings.append("Checklist time not found — matching uses the whole day.")
    if not species:
        warnings.append("No species recognised — type or correct the species list below.")
    if unparsed:
        warnings.append("Unrecognised lines (add any missed bird species): " + "; ".join(unparsed[:8]))

    species.sort(key=lambda s: (s.get("taxon") or 0, s["common"].lower()))
    entry_id = "SHOT-" + hashlib.sha1(
        (path.name + "|" + str(mtime_ns) + "|" + str(fsize)).encode()
    ).hexdigest()[:6].upper()
    return {
        "id": entry_id,
        "sourceFile": path.name,
        "location": loc_name,
        "locationId": loc_id,
        "lat": loc_lat,
        "lon": loc_lon,
        "date": date_iso or "",
        "time": time_str or "",
        "timeMissing": time_missing,
        "dateSource": date_source,
        "species": species,
        "warnings": warnings,
        "unparsed": unparsed,
        "ocrText": flat[:4000],
        "reviewed": False,
        "createdAt": dt.datetime.now().isoformat(timespec="seconds"),
        "fileMtime": mtime_ns,
        "fileSize": fsize,
    }


def cmd_screenshots(args):
    ensure_binary()
    shots_dir = SHOTS_DIR
    shots_dir.mkdir(parents=True, exist_ok=True)
    eb = read_json(EBIRD_FILE, {"species": {}, "checklists": {}}) or {"species": {}, "checklists": {}}
    store = read_json(SHOT_DATA, {"checklists": {}}) or {"checklists": {}}
    entries = store.get("checklists", {}) if isinstance(store, dict) else {}
    by_file = {e.get("sourceFile"): e for e in entries.values() if isinstance(e, dict)}
    files = sorted([p for p in shots_dir.iterdir() if p.is_file() and p.suffix.lower() in SHOT_EXTS])
    known_files = {p.name for p in files}
    # drop entries whose screenshot file was removed
    removed = 0
    for eid in list(entries.keys()):
        if entries[eid].get("sourceFile") not in known_files:
            entries.pop(eid, None)
            removed += 1
    processed = 0
    skipped = 0
    errors = 0
    for p in files:
        try:
            st = p.stat()
        except OSError:
            continue
        old = by_file.get(p.name)
        if old and not getattr(args, "force", False) and old.get("fileMtime") == st.st_mtime_ns and old.get("fileSize") == st.st_size:
            skipped += 1
            continue
        r = subprocess.run([str(BIN), "ocr", str(p)], capture_output=True, text=True)
        if r.returncode != 0 or not r.stdout.strip():
            errors += 1
            print(f"Screenshot OCR failed: {p.name}: {(r.stderr or '').strip()[:120]}", file=sys.stderr)
            continue
        try:
            ocr = json.loads(r.stdout.strip().splitlines()[-1])
        except Exception:
            errors += 1
            continue
        if not ocr.get("ok"):
            errors += 1
            continue
        entry = parse_screenshot_ocr(ocr.get("lines", []), p, eb)
        if old:
            entries.pop(old.get("id"), None)
        entries[entry["id"]] = entry
        processed += 1
        print(f"Checklist screenshot: {p.name} -> {entry['date'] or '?'} · {entry['location'] or 'location?'} · {len(entry['species'])} species")
    write_json(SHOT_DATA, {"generatedAt": dt.datetime.now().isoformat(timespec="seconds"), "checklists": entries})
    global LAST_SCREENSHOTS
    LAST_SCREENSHOTS = {"processed": processed, "skipped": skipped, "errors": errors, "removed": removed,
                        "total": len(entries), "dir": str(shots_dir)}
    if not getattr(args, "quiet", False):
        if processed or skipped or errors:
            print(f"Checklist screenshots: {processed} new/updated, {skipped} unchanged, {errors} errors ({len(entries)} total) in {shots_dir}")
        else:
            print(f"Checklist screenshots: none in {shots_dir}")
    return 0


LAST_SCREENSHOTS = None


def load_local_checklists():
    store = read_json(SHOT_DATA, {"checklists": {}}) or {"checklists": {}}
    eb = read_json(EBIRD_FILE, {"species": {}}) or {"species": {}}
    eb_by_loc_id = {}
    eb_by_loc_name = {}
    for c in (eb.get("checklists") or {}).values():
        lid2 = c.get("locationId") or ""
        if lid2:
            eb_by_loc_id.setdefault(lid2, c)
        nm2 = norm_name(c.get("location") or "")
        if nm2:
            eb_by_loc_name.setdefault(nm2, c)
    out = {}
    for eid, e in (store.get("checklists") or {}).items():
        if e.get("ignored"):
            continue
        if not e.get("date") or not e.get("species"):
            continue
        sp_list = []
        for s in e["species"]:
            common = (s.get("common") or "").strip()
            if not common:
                continue
            sci = s.get("sci") or ""
            taxon = s.get("taxon") or 0
            if not sci:
                info = (eb.get("species") or {}).get(common)
                if isinstance(info, dict):
                    sci = info.get("sci", "")
                    taxon = taxon or info.get("taxon", 0)
            sp_list.append({"common": common, "sci": sci, "count": s.get("count"), "taxon": taxon})
        if not sp_list:
            continue
        sp_list.sort(key=lambda s: (s.get("taxon") or 0, s["common"].lower()))
        ec = eb_by_loc_id.get(e.get("locationId") or "") or eb_by_loc_name.get(norm_name(e.get("location") or "")) or {}
        out[eid] = {
            "id": eid,
            "location": e.get("location") or "Screenshot checklist",
            "locationId": e.get("locationId") or ec.get("locationId") or "",
            "lat": e.get("lat") if e.get("lat") is not None else ec.get("lat"),
            "lon": e.get("lon") if e.get("lon") is not None else ec.get("lon"),
            "state": ec.get("state") or "",
            "county": ec.get("county") or "",
            "date": e["date"],
            "time": e.get("time") or "",
            "timeMissing": bool(e.get("timeMissing") or not e.get("time")),
            "protocol": "Screenshot",
            "durationMin": 0,
            "observers": "",
            "comments": "",
            "sourceFile": e.get("sourceFile") or "",
            "species": sp_list,
        }
    return out


# --------------------------------------------------------------------------- scan

def collect_images(folder):
    folder = Path(folder).expanduser()
    files = []
    for p in folder.rglob("*"):
        if p.is_file() and p.suffix.lower() in IMAGE_EXT and not p.name.startswith("."):
            files.append(p)
    files.sort(key=lambda p: str(p).lower())
    return files


def cmd_scan(_args):
    cfg = load_config()
    ensure_binary()
    src_dir = _norm_folder((LIB or {}).get("path") or cfg["incomingDir"])
    if not src_dir.exists():
        print(f"Incoming folder not found: {src_dir}", file=sys.stderr)
        return 1
    files = collect_images(src_dir)
    print(f"Scanning {len(files)} images in {src_dir} ...", file=sys.stderr)
    res = subprocess.run(
        [str(BIN), "scan"],
        input="\n".join(str(p) for p in files) + "\n",
        capture_output=True,
        text=True,
    )
    if res.returncode != 0:
        print(f"scanner failed: {res.stderr[:300]}", file=sys.stderr)
        return 1

    photos = []
    errs = 0
    for line in res.stdout.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            m = json.loads(line)
        except Exception:
            continue
        path = Path(m.get("path", ""))
        if not path or not m.get("ok"):
            errs += 1
            continue
        try:
            rel = str(path.relative_to(src_dir))
        except Exception:
            rel = path.name
        pid = hashlib.sha1(rel.encode("utf-8")).hexdigest()[:10]
        exif_dt = parse_exif_dt(m.get("dateTimeOriginal"))
        fname_dt = parse_filename_time(path.name)
        offset_min = parse_offset(m.get("offsetTimeOriginal"))

        time_source = None
        eff = None
        if exif_dt and fname_dt:
            delta_h = abs((exif_dt - fname_dt).total_seconds()) / 3600.0
            if delta_h > 24:
                eff, time_source = fname_dt, f"filename (EXIF differed by {delta_h:.1f}h)"
            else:
                eff, time_source = exif_dt, "exif"
        elif exif_dt:
            eff, time_source = exif_dt, "exif"
        elif fname_dt:
            eff, time_source = fname_dt, "filename"
        else:
            st = path.stat()
            eff = dt.datetime.fromtimestamp(st.st_mtime).replace(microsecond=0)
            time_source = "file-mtime (check manually)"

        gps = m.get("gps")
        gps_ok = isinstance(gps, list) and len(gps) == 2
        try:
            st = path.stat()
            file_size, file_mtime = st.st_size, st.st_mtime_ns
        except OSError:
            file_size, file_mtime = 0, 0
        rec = {
            "id": pid,
            "rel": rel,
            "path": str(path),
            "name": path.name,
            "size": file_size,
            "mtime": file_mtime,
            "width": m.get("width"),
            "height": m.get("height"),
            "make": m.get("make"),
            "model": m.get("model"),
            "lens": m.get("lens"),
            "exifTime": fmt_dt(exif_dt),
            "filenameTime": fmt_dt(fname_dt),
            "offsetMinutes": offset_min,
            "offsetRaw": m.get("offsetTimeOriginal"),
            "effectiveTime": fmt_dt(eff),
            "timeSource": time_source,
            "gps": gps if gps_ok else None,
            "gpsEmbedded": gps_ok,
            "keywords": m.get("keywords") or [],
            "caption": m.get("caption") or "",
            "hint": filename_hint(path.name),
        }
        photos.append(rec)
    photos.sort(key=lambda p: (p["effectiveTime"] or "", p["rel"].lower()))
    fixed = apply_sibling_consensus(photos)
    photos.sort(key=lambda p: (p["effectiveTime"] or "", p["rel"].lower()))
    out = {
        "generatedAt": dt.datetime.now().isoformat(timespec="seconds"),
        "sourceDir": str(src_dir),
        "photos": photos,
        "errors": errs,
    }
    write_json(DATA / "photos.json", out)
    src_counts = defaultdict(int)
    for p in photos:
        src_counts[p["timeSource"].split(" ")[0]] += 1
    print(f"Scanned {len(photos)} photos ({errs} errors). Time sources: {dict(src_counts)}")
    if fixed:
        print(f"Sibling-time consensus corrected {fixed} edited copies (e.g. ON1 12h shift)")
    print(f"GPS present: {sum(1 for p in photos if p['gps'])} / {len(photos)}")
    return 0


CAMERA_CODE_RE = re.compile(r"([A-Za-z])(\d{6})")


def apply_sibling_consensus(photos):
    """Edited copies of the same shot share a camera code (e.g. B114385). If an
    editor shifted a copy's EXIF time by hours, adopt the majority time."""
    groups = defaultdict(list)
    for p in photos:
        m = CAMERA_CODE_RE.search(p["name"])
        if m:
            groups[m.group(1).upper() + m.group(2)].append(p)
    fixed = 0
    for _code, grp in groups.items():
        if len(grp) < 2:
            continue
        votes = defaultdict(int)
        for p in grp:
            if p.get("exifTime"):
                votes[p["exifTime"]] += 1
            if p.get("filenameTime"):
                votes[p["filenameTime"]] += 1
        if not votes:
            continue

        def vote_key(t):
            hh = int(t[11:13])
            daytime = 1 if 6 <= hh <= 20 else 0
            return (votes[t], daytime, -hh)

        consensus = max(votes.keys(), key=vote_key)
        con_dt = parse_exif_or_iso(consensus)
        sib_gps = None
        sib_offset = None
        for p in grp:
            if sib_gps is None and p.get("gps"):
                sib_gps = p["gps"]
            if sib_offset is None and p.get("offsetMinutes") is not None:
                sib_offset = p.get("offsetMinutes")
        for p in grp:
            # an edited copy (e.g. ON1 "-framed" export) lost GPS or all EXIF time: borrow from the same shot
            if not p.get("gps") and sib_gps:
                p["gps"] = list(sib_gps)
                p["gpsEmbedded"] = False
            if p.get("offsetMinutes") is None and sib_offset is not None and p.get("exifTime"):
                p["offsetMinutes"] = sib_offset
            et = p.get("exifTime")
            if not et:
                if not p.get("filenameTime") and con_dt and p.get("timeSource", "").startswith("file-mtime"):
                    p["effectiveTime"] = consensus
                    p["timeSource"] = f"sibling code {_code} (EXIF missing)"
                    fixed += 1
                continue
            et_dt = parse_exif_or_iso(et)
            if not et_dt or not con_dt:
                continue
            hrs = abs((et_dt - con_dt).total_seconds()) / 3600.0
            if hrs >= 6:
                p["effectiveTime"] = consensus
                p["timeSource"] = f"sibling consensus (EXIF differed {hrs:.0f}h)"
                fixed += 1
    return fixed


def filename_hint(name):
    s = os.path.splitext(name)[0]
    s = re.sub(r"(?i)\d{6}_\d{6}", " ", s)
    s = re.sub(r"(?i)\b(topaz|on1|dxo|resizeai|denoise|sharpen|upscale|rawdenoise|crop|wonder|lighting|color|focus|edit|final|copy|resize|export|photo|raw)\b", " ", s)
    s = re.sub(r"(?i)\b\d+(\.\d+)?x\b", " ", s)
    s = re.sub(r"(?i)(?:^|[_\-\s])[A-Za-z]?\d{5,}(?=$|[_\-\s.])", " ", s)
    s = re.sub(r"[^A-Za-z]+", " ", s)
    words = [w for w in s.split() if len(w) >= 3 and w.lower() not in HINT_STOP]
    return " ".join(words).strip()


# --------------------------------------------------------------------------- matching

def normalize(s):
    return re.sub(r"[^a-z0-9]+", "", (s or "").lower())


def token_match(a, b):
    a = a.lower().strip("s")
    b = b.lower().strip("s")
    if not a or not b:
        return False
    if a == b or a.startswith(b) or b.startswith(a):
        return True
    if len(a) >= 3 and len(b) >= 3 and (a in b or b in a):
        return True
    return difflib.SequenceMatcher(None, a, b).ratio() >= 0.86


def hint_match_species(hint, names):
    """Return [(common_name, score)] for species names that fit a filename hint."""
    if not hint:
        return []
    hnorm = normalize(hint)
    htoks = [normalize(t) for t in hint.split() if len(normalize(t)) >= 3]
    if not htoks:
        return []
    results = []
    for name in names:
        ntoks = [normalize(t) for t in re.split(r"[^A-Za-z]+", name) if len(normalize(t)) >= 2]
        if not ntoks:
            continue
        matched = 0
        for ht in htoks:
            if any(token_match(ht, nt) for nt in ntoks):
                matched += 1
        coverage = matched / len(htoks)
        if coverage < 0.66:
            continue
        nnorm = normalize(name)
        char_ratio = difflib.SequenceMatcher(None, hnorm, nnorm).ratio()
        results.append((name, coverage * 0.8 + char_ratio * 0.2))
    results.sort(key=lambda x: (-x[1], x[0]))
    return results


def parse_checklist_dt(c):
    d = c.get("date") or ""
    t = parse_hhmm_12(c.get("time") or "")
    try:
        day = dt.datetime.strptime(d, "%Y-%m-%d")
    except Exception:
        return None, None
    if t is None:
        if c.get("timeMissing") or c.get("protocol") == "Screenshot":
            return day - dt.timedelta(minutes=15), day + dt.timedelta(hours=23, minutes=59)
        return day.replace(hour=12), day.replace(hour=12) + dt.timedelta(minutes=60)
    start = day.replace(hour=t.hour, minute=t.minute)
    dur = c.get("durationMin") or 0
    if dur <= 0:
        dur = 60
    start_w = start - dt.timedelta(minutes=15)
    end_w = start + dt.timedelta(minutes=dur + 30)
    return start_w, end_w


def time_hypotheses(photo, checklist_lon, extra_cam_offsets=None):
    """Possible local wall-clock times of a photo at the checklist location."""
    eff = parse_exif_or_iso(photo.get("effectiveTime"))
    if eff is None:
        return []
    hyps = [(eff, "camera clock")]
    off = photo.get("offsetMinutes")
    if checklist_lon is None:
        return hyps
    lon_off_h = round(checklist_lon / 15.0)
    if off is not None:
        utc = eff - dt.timedelta(minutes=off)
        for adj_h in (0, 1, -1):
            total = lon_off_h + adj_h
            local = utc + dt.timedelta(hours=total)
            label = f"offset UTC{off / 60:+.1f} clock -> local UTC{total:+d}"
            hyps.append((local, label))
    if extra_cam_offsets:
        for cam_off in extra_cam_offsets:
            utc = eff - dt.timedelta(minutes=cam_off)
            for adj_h in (0, 1, -1):
                total = lon_off_h + adj_h
                local = utc + dt.timedelta(hours=total)
                label = f"assumed camera clock UTC{cam_off / 60:+.1f} -> local UTC{total:+d}"
                hyps.append((local, label))
    return hyps


def parse_exif_or_iso(s):
    if not s:
        return None
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S"):
        try:
            return dt.datetime.strptime(s[:19], fmt)
        except Exception:
            continue
    return None


def apply_overrides(photos, overrides):
    ph_ov = (overrides or {}).get("photos", {})
    changed = 0
    for p in photos:
        ov = ph_ov.get(p["id"])
        if not ov:
            continue
        if ov.get("time"):
            t = parse_exif_or_iso(ov["time"])
            if t:
                p["effectiveTime"] = fmt_dt(t)
                p["timeSource"] = "manual override"
                changed += 1
        if "offsetMinutes" in ov:
            p["offsetMinutes"] = ov["offsetMinutes"]
        if "gps" in ov:
            p["gps"] = ov["gps"]
    return changed


def match_score_unit(unit, checklist, c_index, extra_cam_offsets=None):
    """Return (score, timeDiffMin, distKm, dateDelta, assumption) or None if GPS rejects."""
    lat, lon = c_index["lat"], c_index["lon"]
    gps = unit["gps"]
    dist = None
    if gps and lat is not None and lon is not None:
        dist = haversine_km(gps[0], gps[1], lat, lon)
    start_w, end_w = c_index["start"], c_index["end"]
    if start_w is None:
        return None
    best = None
    start_raw = c_index.get("startRaw") or start_w
    for p in unit["photos"]:
        for hyp_dt, label in time_hypotheses(p, lon, extra_cam_offsets):
            if hyp_dt < start_w:
                td = (start_w - hyp_dt).total_seconds() / 60.0
            elif hyp_dt > end_w:
                td = (hyp_dt - end_w).total_seconds() / 60.0
            else:
                td = 0.0
            date_delta = abs((hyp_dt.date() - start_w.date()).days)
            # when several checklists cover the same moment, prefer the one whose start is closest
            start_gap = min(abs((hyp_dt - start_raw).total_seconds()) / 60.0, 720.0)
            key = td + date_delta * 1440 + start_gap * 0.02
            if best is None or key < best[0]:
                best = (key, td, date_delta, label)
    if best is None:
        return None
    total, td, date_delta, label = best
    score = total + (dist * 8.0 if dist is not None else 0.0)
    return score, td, dist, date_delta, label


def cmd_match(_args):
    cfg = load_config()
    eb = read_json(EBIRD_FILE)
    ph = read_json(DATA / "photos.json")
    if not eb or not ph:
        print("Run 'ebird' and 'scan' first.", file=sys.stderr)
        return 1
    photos = ph["photos"]
    loc_tagger = LocationTagger(eb)
    overrides = read_json(DATA / "overrides.json", {}) or {}
    changed = apply_overrides(photos, overrides)
    if changed:
        write_json(DATA / "photos.json", ph)
        print(f"Applied manual time overrides to {changed} photos")

    # ---- group bursts
    def sort_key(p):
        t = parse_exif_or_iso(p["effectiveTime"])
        off = p.get("offsetMinutes")
        if t and off is not None:
            return t - dt.timedelta(minutes=off)
        return t or dt.datetime.min

    ordered = sorted(photos, key=lambda p: (sort_key(p), p["rel"].lower()))
    burst_gap = cfg["burstGapSeconds"]
    jump_m = cfg["burstLocationJumpMeters"]
    units = []
    cur = []
    cur_end_dt = None
    cur_end_gps = None
    for p in ordered:
        t = parse_exif_or_iso(p["effectiveTime"])
        gps = p["gps"]
        new_unit = False
        if not cur:
            new_unit = True
        else:
            gap = abs((sort_key(p) - cur_end_dt).total_seconds()) if t and cur_end_dt else 999999
            if gap > burst_gap:
                new_unit = True
            elif gps and cur_end_gps:
                if haversine_km(gps[0], gps[1], cur_end_gps[0], cur_end_gps[1]) * 1000 > jump_m:
                    new_unit = True
        if new_unit and cur:
            units.append(cur)
            cur = []
        cur.append(p)
        if sort_key(p) is not None:
            cur_end_dt = sort_key(p)
        if gps:
            cur_end_gps = gps
        elif new_unit:
            cur_end_gps = None
    if cur:
        units.append(cur)

    # ---- checklist index (eBird export + local screenshot checklists)
    checklists = dict(eb["checklists"])
    local_checklists = load_local_checklists()
    if local_checklists:
        checklists.update(local_checklists)
    c_index = {}
    by_date = defaultdict(list)
    for cid, c in checklists.items():
        st, en = parse_checklist_dt(c)
        if st is None:
            continue
        idx = {
            "id": cid,
            "checklist": c,
            "start": st,
            "end": en,
            "startRaw": st + dt.timedelta(minutes=15),
            "lat": c.get("lat"),
            "lon": c.get("lon"),
            "species_count": len(c["species"]),
        }
        c_index[cid] = idx
        by_date[c["date"]].append(idx)

    species_sci = {}
    for nm, info in (eb.get("species") or {}).items():
        species_sci[nm] = info.get("sci", "") if isinstance(info, dict) else str(info)
    for c in checklists.values():
        if c.get("protocol") == "Screenshot":
            for s in c.get("species", []):
                species_sci.setdefault(s["common"], s.get("sci", ""))
    species_names = list(species_sci.keys())
    gps_radius = cfg["gpsRadiusKm"]
    window = cfg["checklistWindowMinutes"]
    explicit_offsets = {p["offsetMinutes"] for p in photos if p.get("offsetMinutes") is not None}
    extra_cam_offsets = sorted(explicit_offsets | {-480, -420})

    # location lookup for fallback suggestions
    by_loc = defaultdict(list)
    for idx in c_index.values():
        c = idx["checklist"]
        if c.get("locationId"):
            by_loc[c["locationId"]].append(idx)

    # most recent checklist per known location (used when today's checklist isn't in the cached export yet)
    loc_index = {}
    for idx in c_index.values():
        c = idx["checklist"]
        lat, lon = c.get("lat"), c.get("lon")
        if lat is None or lon is None:
            continue
        key = c.get("locationId") or c.get("location")
        if not key:
            continue
        cur = loc_index.get(key)
        if cur is None or (c.get("date") or "") >= (cur.get("date") or ""):
            loc_index[key] = {
                "location": c.get("location"), "locationId": c.get("locationId"),
                "lat": lat, "lon": lon, "date": c.get("date"), "species": c["species"],
            }
    loc_list = list(loc_index.values())

    # carry earlier confirmations across re-matches: map photo -> previously confirmed unit id
    old_work = read_json(DATA / "work.json", {"units": []}) or {"units": []}
    review = read_json(DATA / "review.json", {}) or {}
    review.setdefault("units", {})
    review.setdefault("photos", {})
    old_unit_photos = {}
    for ou in old_work.get("units", []):
        old_unit_photos[ou["id"]] = set(ou.get("photoIds") or [])
    for ouid, entry in review["units"].items():
        if entry.get("photoIds"):
            old_unit_photos[ouid] = set(entry["photoIds"])
    confirmed_photo_map = defaultdict(list)
    for ouid, entry in review["units"].items():
        if not entry.get("species"):
            continue
        for opid in old_unit_photos.get(ouid, []):
            confirmed_photo_map[opid].append(ouid)
    used_uids = set()
    review_changed = False
    inherited_units = 0

    out_units = []
    stats = defaultdict(int)
    for ui, up in enumerate(units):
        # median/mean GPS from photos that have it
        gps_points = [p["gps"] for p in up if p["gps"]]
        gps = None
        if gps_points:
            gps = (sum(g[0] for g in gps_points) / len(gps_points),
                   sum(g[1] for g in gps_points) / len(gps_points))
        start_dt = min((parse_exif_or_iso(p["effectiveTime"]) for p in up if p["effectiveTime"]), default=None)
        end_dt = max((parse_exif_or_iso(p["effectiveTime"]) for p in up if p["effectiveTime"]), default=None)

        unit = {"photos": [p for p in up], "gps": gps}
        fallback_location = None
        # candidate checklists: dates within +-1 day of any photo hypothesis
        cand_ids = set()
        for p in up:
            t = parse_exif_or_iso(p["effectiveTime"])
            if not t:
                continue
            dates = {t.date()}
            off = p.get("offsetMinutes")
            if off is not None:
                utc = t - dt.timedelta(minutes=off)
                for h in range(-14, 15, 2):
                    dates.add((utc + dt.timedelta(hours=h)).date())
            for d in list(dates):
                for dd in (-1, 0, 1):
                    day = (d + dt.timedelta(days=dd)).strftime("%Y-%m-%d")
                    for idx in by_date.get(day, []):
                        cand_ids.add(idx["id"])

        scored = []
        for cid in cand_ids:
            idx = c_index[cid]
            res = match_score_unit(unit, idx["checklist"], idx)
            if res is None:
                continue
            score, td, dist, date_delta, label = res
            scored.append({
                "cid": cid, "score": score, "td": td, "dist": dist,
                "dateDelta": date_delta, "assumption": label,
                "isShot": idx["checklist"].get("protocol") == "Screenshot",
            })
        # strict filter first, then relax; eBird and screenshot checklists compete
        strict = []
        for s in scored:
            if gps and s["dist"] is not None and s["dist"] > gps_radius:
                continue
            if s["td"] > window:
                continue
            strict.append(s)
        pool = strict
        relaxed = False
        clock_assumed = False
        if not pool and gps:
            ext = []
            for cid in cand_ids:
                idx = c_index[cid]
                clat, clon = idx["lat"], idx["lon"]
                if clat is None or clon is None:
                    continue
                if haversine_km(gps[0], gps[1], clat, clon) > gps_radius * 1.5:
                    continue
                res = match_score_unit(unit, idx["checklist"], idx, extra_cam_offsets)
                if res is None:
                    continue
                score, td, dist, date_delta, label = res
                if td > window or (dist is not None and dist > gps_radius * 1.5):
                    continue
                ext.append({
                    "cid": cid, "score": score, "td": td, "dist": dist,
                    "dateDelta": date_delta, "assumption": label,
                    "isShot": idx["checklist"].get("protocol") == "Screenshot",
                })
            if ext:
                pool = ext
                clock_assumed = True
        if not pool:
            pool = [s for s in scored if (s["dist"] is None or s["dist"] <= max(40, gps_radius * 4)) and s["td"] <= window * 3]
            relaxed = bool(pool)
        if not pool:
            pool = sorted(scored, key=lambda s: s["score"])[:5]
            relaxed = True
        # best fit wins; on an exact tie the eBird export is preferred over a screenshot
        pool.sort(key=lambda s: (round(s["score"], 4), round(s["td"], 3), 1 if s["isShot"] else 0, s["cid"]))
        best = pool[0] if pool else None

        checklist_obj = None
        alternatives = []
        match_quality = "none"
        match_info = {}
        if best:
            idx = c_index[best["cid"]]
            c = idx["checklist"]
            checklist_obj = {
                "id": c["id"],
                "location": c["location"],
                "locationId": c["locationId"],
                "lat": c["lat"],
                "lon": c["lon"],
                "state": c.get("state") or "",
                "county": c.get("county") or "",
                "date": c["date"],
                "time": c["time"],
                "protocol": c["protocol"],
                "durationMin": c["durationMin"],
                "comments": c["comments"],
                "speciesCount": len(c["species"]),
                "source": "screenshot" if c.get("protocol") == "Screenshot" else "ebird",
                "timeMissing": bool(c.get("timeMissing")),
                "sourceFile": c.get("sourceFile", ""),
            }
            checklist_obj["locationTags"] = loc_tagger.tags_for_checklist(checklist_obj)
            if best["td"] <= 45 and not relaxed and (best["dist"] is None or best["dist"] <= 2):
                match_quality = "strong"
            elif best["td"] <= 120 and not relaxed and (best["dist"] is None or best["dist"] <= gps_radius):
                match_quality = "likely"
            elif not relaxed:
                match_quality = "weak"
            else:
                match_quality = "loose"
            if checklist_obj.get("timeMissing") and match_quality == "strong":
                match_quality = "likely"
            match_info = {
                "score": round(best["score"], 1),
                "timeDiffMin": round(best["td"], 1),
                "distKm": round(best["dist"], 2) if best["dist"] is not None else None,
                "dateDelta": best["dateDelta"],
                "assumption": best["assumption"],
                "gpsUsed": bool(gps),
                "relaxed": relaxed,
                "clockAssumed": clock_assumed,
            }
            for s in pool[1:5]:
                if s["score"] - best["score"] > 300:
                    continue
                ac = c_index[s["cid"]]["checklist"]
                alternatives.append({
                    "id": ac["id"], "location": ac["location"], "date": ac["date"], "time": ac["time"],
                    "lat": ac.get("lat"), "lon": ac.get("lon"),
                    "locationId": ac.get("locationId") or "",
                    "state": ac.get("state") or "",
                    "county": ac.get("county") or "",
                    "locationTags": loc_tagger.tags_for_checklist(ac),
                    "timeDiffMin": round(s["td"], 1),
                    "distKm": round(s["dist"], 2) if s["dist"] is not None else None,
                    "score": round(s["score"], 1),
                })
        stats[f"match_{match_quality}"] += 1

        # ---- hints
        hints = sorted({p["hint"] for p in up if p.get("hint")}, key=lambda h: -len(h))
        hint = hints[0] if hints else ""

        # ---- candidate species
        candidates = []
        suggested = None
        checklist_species = []
        if checklist_obj and best:
            c = checklists[best["cid"]]
            checklist_species = c["species"]
            # filename hint matches within checklist species (all photo hints in this burst)
            hint_hits = {}
            hint_src = {}
            for h in hints:
                hits = hint_match_species(h, [s["common"] for s in checklist_species])
                for nm, sc in hits[:3]:
                    if nm not in hint_hits or sc > hint_hits[nm]:
                        hint_hits[nm] = sc
                        hint_src[nm] = h
            # global hint matches (used if checklist doesn't have it)
            global_hint_hits = []
            seen_gh = set()
            for h in hints:
                for nm, sc in hint_match_species(h, species_names)[:5]:
                    if nm not in seen_gh:
                        seen_gh.add(nm)
                        global_hint_hits.append((nm, sc))
            global_hint_hits = global_hint_hits[:8]
            for s in checklist_species:
                candidates.append({
                    "common": s["common"], "sci": s["sci"], "count": s["count"],
                    "hint": s["common"] in hint_hits,
                    "source": "checklist",
                })
            candidates.sort(key=lambda x: (not x["hint"], 0))
            # add global hint candidates not already present
            existing = {x["common"] for x in candidates}
            for nm, sc in global_hint_hits:
                if nm not in existing:
                    candidates.append({
                        "common": nm, "sci": species_sci.get(nm, ""), "count": None,
                        "hint": True, "source": "filename hint (not on matched checklist)",
                    })
            if len(checklist_species) == 1:
                s0 = checklist_species[0]
                if match_quality in ("strong", "likely") and match_info.get("dateDelta", 0) == 0:
                    conf = "high"
                else:
                    conf = "medium"
                suggested = {
                    "common": s0["common"], "sci": s0["sci"],
                    "confidence": conf,
                    "reason": f"single-species eBird checklist ({checklist_obj['location']}, {checklist_obj['date']})",
                }
            elif hint_hits:
                nm = max(hint_hits.items(), key=lambda kv: kv[1])[0]
                sci = next((s["sci"] for s in checklist_species if s["common"] == nm),
                           species_sci.get(nm, ""))
                conf = "medium" if (match_quality in ("strong", "likely") and match_info.get("dateDelta", 0) == 0) else "low"
                suggested = {
                    "common": nm, "sci": sci, "confidence": conf,
                    "reason": f"filename hint '{hint_src.get(nm, hint)}' matches checklist species",
                }
            elif global_hint_hits and len(global_hint_hits) == 1:
                nm = global_hint_hits[0][0]
                src_hint = next((h for h in hints if hint_match_species(h, [nm])), hint)
                suggested = {
                    "common": nm, "sci": species_sci.get(nm, ""), "confidence": "low",
                    "reason": f"filename hint '{src_hint or hint}' (not on matched checklist)",
                }
        else:
            gh = []
            gh_src = {}
            seen_gh = set()
            for h in hints:
                for nm, sc in hint_match_species(h, species_names)[:8]:
                    if nm not in seen_gh:
                        seen_gh.add(nm)
                        gh.append((nm, sc))
                        gh_src[nm] = h
            gh = gh[:12]
            for nm, sc in gh:
                candidates.append({
                    "common": nm, "sci": species_sci.get(nm, ""), "count": None,
                    "hint": True, "source": "filename hint",
                })
            if len(gh) == 1:
                nm = gh[0][0]
                suggested = {
                    "common": nm, "sci": species_sci.get(nm, ""), "confidence": "medium",
                    "reason": f"filename hint '{gh_src.get(nm, hint)}'",
                }
            # nearest known eBird location for new days not in the cached export yet
            if gps and loc_list:
                nearest = min(loc_list, key=lambda l: haversine_km(gps[0], gps[1], l["lat"], l["lon"]))
                nd = haversine_km(gps[0], gps[1], nearest["lat"], nearest["lon"])
                if nd <= 25:
                    fallback_location = {
                        "location": nearest["location"],
                        "locationId": nearest.get("locationId"),
                        "lat": nearest["lat"], "lon": nearest["lon"],
                        "distKm": round(nd, 2),
                        "lastChecklistDate": nearest.get("date"),
                        "lastSpeciesCount": len(nearest["species"]),
                    }
                    if len(candidates) < 12:
                        seen_fb = {c["common"] for c in candidates}
                        for s in nearest["species"]:
                            if s["common"] in seen_fb:
                                continue
                            seen_fb.add(s["common"])
                            candidates.append({
                                "common": s["common"], "sci": s["sci"], "count": None,
                                "hint": False,
                                "source": f"last seen at {nearest['location']} ({nearest.get('date')})",
                            })
                            if len(candidates) >= 40:
                                break
            # nearby observed species as fallback candidates
            if not candidates and gps:
                near = []
                for idx in c_index.values():
                    c = idx["checklist"]
                    if not c.get("lat") or not c.get("lon"):
                        continue
                    try:
                        cd = dt.datetime.strptime(c["date"], "%Y-%m-%d").date()
                    except Exception:
                        continue
                    ref = start_dt.date() if start_dt else None
                    if ref and abs((cd - ref).days) > 3:
                        continue
                    if haversine_km(gps[0], gps[1], c["lat"], c["lon"]) <= 10:
                        for s in c["species"]:
                            near.append(s)
                seen = set()
                near.sort(key=lambda s: (s.get("taxon") or 0))
                for s in near:
                    if s["common"] in seen:
                        continue
                    seen.add(s["common"])
                    candidates.append({
                        "common": s["common"], "sci": s["sci"], "count": None,
                        "hint": False, "source": "seen nearby within 3 days",
                    })
                    if len(candidates) >= 40:
                        break

        uid = "u-" + hashlib.sha1(
            (up[0]["id"] + "|" + (start_dt.isoformat() if start_dt else "")).encode()
        ).hexdigest()[:8]
        inherit_from = None
        if confirmed_photo_map:
            overlap = defaultdict(int)
            for p in up:
                for ouid in confirmed_photo_map.get(p["id"], []):
                    overlap[ouid] += 1
            if overlap:
                best_old = max(overlap.items(), key=lambda kv: (kv[1], kv[0]))[0]
                inherit_from = best_old
                if best_old not in used_uids:
                    uid = best_old
        used_uids.add(uid)
        new_pids = [p["id"] for p in up]
        if inherit_from:
            inherited_units += 1
            if uid == inherit_from:
                ent = review["units"].get(uid)
                if ent is not None and ent.get("photoIds") != new_pids:
                    ent["photoIds"] = new_pids
                    review_changed = True
            else:
                # burst split/merged into another unit: copy the confirmation to the new unit id
                src_ent = review["units"].get(inherit_from)
                if src_ent and uid not in review["units"]:
                    ent = json.loads(json.dumps(src_ent))
                    ent["photoIds"] = new_pids
                    review["units"][uid] = ent
                    review_changed = True
        unit_out = {
            "id": uid,
            "photoIds": new_pids,
            "start": fmt_dt(start_dt),
            "end": fmt_dt(end_dt),
            "date": start_dt.strftime("%Y-%m-%d") if start_dt else None,
            "time": start_dt.strftime("%H:%M") if start_dt else None,
            "gps": [round(gps[0], 5), round(gps[1], 5)] if gps else None,
            "hint": hint,
            "matchQuality": match_quality,
            "match": match_info,
            "checklist": checklist_obj,
            "fallbackLocation": fallback_location,
            "alternatives": alternatives,
            "candidates": candidates,
            "suggested": suggested,
        }
        out_units.append(unit_out)
        if suggested:
            stats["suggested"] += 1
            stats[f"suggested_{suggested['confidence']}"] += 1
        if checklist_obj:
            stats["checklist_matched"] += 1
        if not up[0]["gps"]:
            stats["no_gps_units"] += 1

    if review_changed:
        write_json(DATA / "review.json", review)
    stats["confirmations_carried"] = inherited_units
    out = {
        "generatedAt": dt.datetime.now().isoformat(timespec="seconds"),
        "units": out_units,
        "stats": {
            "photos": len(photos),
            "units": len(out_units),
            **{k: v for k, v in stats.items()},
        },
    }
    write_json(DATA / "work.json", out)
    print(f"Units: {len(out_units)} from {len(photos)} photos")
    print("Match quality:", {k.replace('match_', ''): v for k, v in stats.items() if k.startswith('match_')})
    print("Suggested:", stats["suggested"],
          {k.replace('suggested_', ''): v for k, v in stats.items() if k.startswith('suggested_')})
    if inherited_units:
        print(f"Carried {inherited_units} earlier confirmation(s) onto matching bursts")
    return 0


# --------------------------------------------------------------------------- thumbs & scores

def cmd_thumbs(args):
    cfg = load_config()
    ensure_binary()
    ph = read_json(DATA / "photos.json")
    if not ph:
        print("Run 'scan' first.", file=sys.stderr)
        return 1
    photos = ph["photos"]
    size = args.size or cfg["thumbSize"]
    thumbs_dir = CACHE / "thumbs"
    thumbs_dir.mkdir(parents=True, exist_ok=True)
    scores = read_json(DATA / "scores.json", {}) or {}

    def work(p):
        dst = thumbs_dir / f"{p['id']}.jpg"
        sc = scores.get(p["id"])
        if (dst.exists() and not args.force and sc and not sc.get("error")
                and sc.get("sourceMtime") == p.get("mtime") and sc.get("sourceSize") == p.get("size")):
            return p["id"], sc, True
        prev = CACHE / "previews" / f"{p['id']}.jpg"
        if prev.exists():
            try:
                prev.unlink()
            except OSError:
                pass
        r = subprocess.run(
            [str(BIN), "thumb", p["path"], str(dst), str(size), "--metrics"],
            capture_output=True, text=True,
        )
        if r.returncode != 0 or not r.stdout.strip():
            return p["id"], {"error": (r.stderr or "failed").strip()[:120]}, False
        try:
            m = json.loads(r.stdout.strip().splitlines()[-1])
        except Exception:
            return p["id"], {"error": "bad metrics"}, False
        if not m.get("ok"):
            return p["id"], {"error": m.get("error", "failed")}, False
        return p["id"], m, False

    todo = [p for p in photos]
    results = {}
    done = 0
    fresh = 0
    errors = 0
    workers = args.jobs or min(8, (os.cpu_count() or 4))
    with ThreadPoolExecutor(max_workers=workers) as ex:
        for pid, m, was_cached in ex.map(work, todo):
            done += 1
            if m.get("error"):
                errors += 1
            else:
                results[pid] = m
                if not was_cached:
                    fresh += 1
            if done % 100 == 0 or done == len(todo):
                print(f"thumbs {done}/{len(todo)} (generated {fresh}, errors {errors})", file=sys.stderr)

    # composite technical score
    sharp_vals = sorted(v["sharpness"] for v in results.values() if v.get("sharpness") is not None)
    n = len(sharp_vals)
    out_scores = {}
    ph_by_id = {p["id"]: p for p in photos}
    for pid, m in results.items():
        sh = m.get("sharpness") or 0.0
        # percentile rank of sharpness
        lo, hi = 0, n
        while lo < hi:
            mid = (lo + hi) // 2
            if sharp_vals[mid] < sh:
                lo = mid + 1
            else:
                hi = mid
        sharp_pct = (lo / max(1, n - 1)) * 100.0 if n > 1 else 50.0
        mean = m.get("meanLuma", 0.45)
        clip = (m.get("clipHi", 0.0) + m.get("clipLo", 0.0))
        exposure = max(0.0, min(100.0, 100.0 - abs(mean - 0.45) * 220.0 - clip * 450.0))
        contrast = max(0.0, min(100.0, 100.0 - abs(m.get("contrast", 0.16) - 0.16) * 300.0))
        p = ph_by_id.get(pid, {})
        px = (p.get("width") or 0) * (p.get("height") or 0)
        resolution = max(0.0, min(100.0, math.sqrt(px / 24_000_000.0) * 100.0)) if px else 0.0
        tech = 0.55 * sharp_pct + 0.20 * exposure + 0.10 * contrast + 0.15 * resolution
        out_scores[pid] = {
            "sharpness": round(sh, 2),
            "sharpPct": round(sharp_pct, 1),
            "exposureScore": round(exposure, 1),
            "contrastScore": round(contrast, 1),
            "resolutionScore": round(resolution, 1),
            "techScore": round(tech, 1),
            "meanLuma": round(mean, 3),
            "clipHi": round(m.get("clipHi", 0.0), 4),
            "clipLo": round(m.get("clipLo", 0.0), 4),
            "width": p.get("width"),
            "height": p.get("height"),
            "sourceMtime": p.get("mtime"),
            "sourceSize": p.get("size"),
        }
    write_json(DATA / "scores.json", out_scores)
    global LAST_THUMBS
    LAST_THUMBS = {"generated": fresh, "cached": len(out_scores) - fresh, "errors": errors}
    print(f"Thumbnails + scores: {len(out_scores)} scored, {fresh} generated, {errors} errors. Cache: {thumbs_dir}")
    return 0


# --------------------------------------------------------------------------- tagging

def xml_escape(s):
    return (str(s or "").replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
            .replace('"', "&quot;").replace("'", "&apos;"))


def xmp_gps_coord(value, pos_ref, neg_ref):
    ref = pos_ref if value >= 0 else neg_ref
    v = abs(float(value))
    deg = int(v)
    minutes = (v - deg) * 60.0
    if minutes >= 59.9999995:
        deg += 1
        minutes = 0.0
    return f"{deg},{minutes:.6f}{ref}"


def add_jpeg_exif_gps(path, lat, lon):
    """Add an EXIF GPS IFD to a JPEG without touching image data or existing EXIF fields.
    Appends a new GPS IFD + new IFD0 (copy of existing entries plus GPSInfo pointer) at
    the end of the existing TIFF block. Returns True on success."""
    try:
        raw = bytearray(open(path, "rb").read())
        if raw[0:2] != b"\xff\xd8":
            return False
        i = 2
        exif_seg = None
        while i + 4 <= len(raw):
            if raw[i] != 0xFF:
                return False
            m = raw[i + 1]
            if m == 0xDA:
                break
            if m in (0xD8, 0x01) or 0xD0 <= m <= 0xD7:
                i += 2
                continue
            ln = struct.unpack(">H", raw[i + 2:i + 4])[0]
            seg_end = i + 2 + ln
            if m == 0xE1 and raw[i + 4:i + 10] == b"Exif\x00\x00":
                exif_seg = (i, seg_end)
                break
            i = seg_end
        if not exif_seg:
            return False
        seg_i, seg_end = exif_seg
        tiff = bytes(raw[seg_i + 10:seg_end])
        bo = tiff[0:2]
        if bo == b"II":
            end = "<"
        elif bo == b"MM":
            end = ">"
        else:
            return False
        magic = struct.unpack(end + "H", tiff[2:4])[0]
        ifd0_off = struct.unpack(end + "I", tiff[4:8])[0]
        if magic != 42 or ifd0_off + 2 > len(tiff):
            return False
        n0 = struct.unpack(end + "H", tiff[ifd0_off:ifd0_off + 2])[0]
        if ifd0_off + 2 + n0 * 12 + 4 > len(tiff):
            return False
        entries = [tiff[ifd0_off + 2 + k * 12:ifd0_off + 2 + (k + 1) * 12] for k in range(n0)]
        nxt = struct.unpack(end + "I", tiff[ifd0_off + 2 + n0 * 12:ifd0_off + 2 + n0 * 12 + 4])[0]

        def align2(n):
            return n + (n & 1)

        buf = bytearray(tiff)
        if len(buf) & 1:
            buf += b"\x00"
        gps_ifd_off = len(buf)

        def dms(v):
            v = abs(float(v))
            d = int(v)
            rem = (v - d) * 60.0
            m = int(rem)
            s = (rem - m) * 60.0
            return [(d, 1), (m, 1), (int(round(s * 10000)), 10000)]

        lat_ref = b"N\x00" if lat >= 0 else b"S\x00"
        lon_ref = b"E\x00" if lon >= 0 else b"W\x00"
        lat_r, lon_r = dms(lat), dms(lon)
        gps_ifd_size = 2 + 5 * 12 + 4
        lat_data_off = gps_ifd_off + gps_ifd_size
        lon_data_off = lat_data_off + 24
        gps_all = [
            (0x0000, 1, 4, bytes([2, 3, 0, 0])),
            (0x0001, 2, 2, lat_ref + b"\x00\x00"),
            (0x0002, 5, 3, struct.pack(end + "I", lat_data_off)),
            (0x0003, 2, 2, lon_ref + b"\x00\x00"),
            (0x0004, 5, 3, struct.pack(end + "I", lon_data_off)),
        ]
        gps_block = bytearray(struct.pack(end + "H", len(gps_all)))
        for tag, typ, cnt, val in gps_all:
            gps_block += struct.pack(end + "HHI", tag, typ, cnt) + val
        gps_block += struct.pack(end + "I", 0)
        lat_bytes = b"".join(struct.pack(end + "II", n, d) for n, d in lat_r)
        lon_bytes = b"".join(struct.pack(end + "II", n, d) for n, d in lon_r)
        buf += gps_block + lat_bytes + lon_bytes
        ifd0_new_off = align2(len(buf))
        if ifd0_new_off > len(buf):
            buf += b"\x00"
        raw_entries = [e for e in entries if struct.unpack(end + "H", e[0:2])[0] != 0x8825]
        raw_entries.append(struct.pack(end + "HHI", 0x8825, 4, 1) + struct.pack(end + "I", gps_ifd_off))
        raw_entries.sort(key=lambda e: struct.unpack(end + "H", e[0:2])[0])
        ifd0_block = bytearray(struct.pack(end + "H", len(raw_entries)))
        for e in raw_entries:
            ifd0_block += e
        ifd0_block += struct.pack(end + "I", nxt if nxt else 0)
        buf += ifd0_block
        buf[4:8] = struct.pack(end + "I", ifd0_new_off)
        payload = b"Exif\x00\x00" + bytes(buf)
        if len(payload) + 2 > 65535:
            return False
        new_seg = b"\xff\xe1" + struct.pack(">H", len(payload) + 2) + payload
        open(path, "wb").write(bytes(raw[:seg_i]) + new_seg + bytes(raw[seg_end:]))
        return True
    except Exception:
        return False


COUNTRY_NAMES = {
    "AU": "Australia", "CA": "Canada", "US": "United States", "FJ": "Fiji", "NZ": "New Zealand",
    "GB": "United Kingdom", "MX": "Mexico", "CR": "Costa Rica", "EC": "Ecuador", "PE": "Peru",
    "CO": "Colombia", "BR": "Brazil", "AR": "Argentina", "ZA": "South Africa", "IN": "India",
    "TH": "Thailand", "MY": "Malaysia", "ID": "Indonesia", "JP": "Japan", "KR": "South Korea",
    "CN": "China", "PH": "Philippines", "ES": "Spain", "FR": "France", "DE": "Germany",
    "IT": "Italy", "PT": "Portugal", "NL": "Netherlands", "SE": "Sweden", "NO": "Norway",
    "FI": "Finland", "IS": "Iceland", "IE": "Ireland", "CH": "Switzerland", "AT": "Austria",
    "BE": "Belgium", "PL": "Poland", "CZ": "Czechia", "GR": "Greece", "TR": "Turkey",
    "IL": "Israel", "AE": "United Arab Emirates",
}
STATE_NAMES = {
    "CA-BC": "British Columbia", "CA-AB": "Alberta", "CA-SK": "Saskatchewan", "CA-MB": "Manitoba",
    "CA-ON": "Ontario", "CA-QC": "Quebec", "CA-NB": "New Brunswick", "CA-NS": "Nova Scotia",
    "CA-PE": "Prince Edward Island", "CA-NL": "Newfoundland and Labrador", "CA-YT": "Yukon",
    "CA-NT": "Northwest Territories", "CA-NU": "Nunavut",
    "AU-NSW": "New South Wales", "AU-VIC": "Victoria", "AU-QLD": "Queensland",
    "AU-WA": "Western Australia", "AU-SA": "South Australia", "AU-TAS": "Tasmania",
    "AU-ACT": "Australian Capital Territory", "AU-NT": "Northern Territory",
    "FJ-C": "Central Division", "FJ-W": "Western Division", "FJ-N": "Northern Division", "FJ-E": "Eastern Division",
    "US-AL": "Alabama", "US-AK": "Alaska", "US-AZ": "Arizona", "US-AR": "Arkansas", "US-CA": "California",
    "US-CO": "Colorado", "US-CT": "Connecticut", "US-DE": "Delaware", "US-FL": "Florida", "US-GA": "Georgia",
    "US-HI": "Hawaii", "US-ID": "Idaho", "US-IL": "Illinois", "US-IN": "Indiana", "US-IA": "Iowa",
    "US-KS": "Kansas", "US-KY": "Kentucky", "US-LA": "Louisiana", "US-ME": "Maine", "US-MD": "Maryland",
    "US-MA": "Massachusetts", "US-MI": "Michigan", "US-MN": "Minnesota", "US-MS": "Mississippi",
    "US-MO": "Missouri", "US-MT": "Montana", "US-NE": "Nebraska", "US-NV": "Nevada", "US-NH": "New Hampshire",
    "US-NJ": "New Jersey", "US-NM": "New Mexico", "US-NY": "New York", "US-NC": "North Carolina",
    "US-ND": "North Dakota", "US-OH": "Ohio", "US-OK": "Oklahoma", "US-OR": "Oregon", "US-PA": "Pennsylvania",
    "US-RI": "Rhode Island", "US-SC": "South Carolina", "US-SD": "South Dakota", "US-TN": "Tennessee",
    "US-TX": "Texas", "US-UT": "Utah", "US-VT": "Vermont", "US-VA": "Virginia", "US-WA": "Washington",
    "US-WV": "West Virginia", "US-WI": "Wisconsin", "US-WY": "Wyoming", "US-DC": "District of Columbia",
}
# Curated city/town names paired with the eBird State/Province code they belong to, so a
# generic place word (e.g. "Trail") only matches a checklist in the right state.
CITY_NAMES = [
    # British Columbia / Alberta
    ("Revelstoke", "CA-BC"), ("Golden", "CA-BC"), ("Salmon Arm", "CA-BC"), ("Sicamous", "CA-BC"),
    ("Malakwa", "CA-BC"), ("Kamloops", "CA-BC"), ("Kelowna", "CA-BC"), ("Vernon", "CA-BC"),
    ("Penticton", "CA-BC"), ("Nanaimo", "CA-BC"), ("Parksville", "CA-BC"), ("Qualicum Beach", "CA-BC"),
    ("Victoria", "CA-BC"), ("Saanich", "CA-BC"), ("Langford", "CA-BC"), ("Duncan", "CA-BC"),
    ("Vancouver", "CA-BC"), ("Richmond", "CA-BC"), ("Surrey", "CA-BC"), ("Burnaby", "CA-BC"),
    ("Coquitlam", "CA-BC"), ("Delta", "CA-BC"), ("Langley", "CA-BC"), ("Abbotsford", "CA-BC"),
    ("Chilliwack", "CA-BC"), ("Merritt", "CA-BC"), ("Nelson", "CA-BC"), ("Castlegar", "CA-BC"),
    ("Trail", "CA-BC"), ("Rossland", "CA-BC"), ("Cranbrook", "CA-BC"), ("Kimberley", "CA-BC"),
    ("Prince George", "CA-BC"), ("Williams Lake", "CA-BC"), ("Quesnel", "CA-BC"),
    ("Whistler", "CA-BC"), ("Squamish", "CA-BC"), ("North Vancouver", "CA-BC"),
    ("West Vancouver", "CA-BC"), ("Port Coquitlam", "CA-BC"), ("Port Moody", "CA-BC"),
    ("Maple Ridge", "CA-BC"), ("Pitt Meadows", "CA-BC"), ("New Westminster", "CA-BC"),
    ("White Rock", "CA-BC"), ("Ladner", "CA-BC"), ("Tsawwassen", "CA-BC"), ("Sechelt", "CA-BC"),
    ("Gibsons", "CA-BC"), ("Powell River", "CA-BC"), ("Courtenay", "CA-BC"), ("Comox", "CA-BC"),
    ("Campbell River", "CA-BC"), ("Port Alberni", "CA-BC"), ("Tofino", "CA-BC"),
    ("Ucluelet", "CA-BC"), ("Galena Bay", "CA-BC"), ("Shelter Bay", "CA-BC"),
    ("Calgary", "CA-AB"), ("Banff", "CA-AB"), ("Canmore", "CA-AB"), ("Lake Louise", "CA-AB"),
    ("Airdrie", "CA-AB"), ("Cochrane", "CA-AB"), ("Okotoks", "CA-AB"), ("High River", "CA-AB"),
    ("Strathmore", "CA-AB"), ("Red Deer", "CA-AB"), ("Edmonton", "CA-AB"), ("St. Albert", "CA-AB"),
    ("Lethbridge", "CA-AB"), ("Medicine Hat", "CA-AB"), ("Grande Prairie", "CA-AB"),
    ("Jasper", "CA-AB"), ("Hinton", "CA-AB"), ("Fort McMurray", "CA-AB"),
    # Australia
    ("Gold Coast", "AU-QLD"), ("Brisbane", "AU-QLD"), ("Cairns", "AU-QLD"), ("Townsville", "AU-QLD"),
    ("Currumbin", "AU-QLD"), ("Burleigh Heads", "AU-QLD"), ("Coolangatta", "AU-QLD"),
    ("Palm Beach", "AU-QLD"), ("Broadbeach", "AU-QLD"), ("Southport", "AU-QLD"),
    ("Surfers Paradise", "AU-QLD"), ("Nerang", "AU-QLD"), ("Coomera", "AU-QLD"),
    ("Helensvale", "AU-QLD"), ("Robina", "AU-QLD"), ("Varsity Lakes", "AU-QLD"),
    ("Mudgeeraba", "AU-QLD"), ("Oxenford", "AU-QLD"), ("Tallebudgera", "AU-QLD"),
    ("Pimpama", "AU-QLD"), ("Numinbah Valley", "AU-QLD"), ("Springbrook", "AU-QLD"),
    ("Sydney", "AU-NSW"), ("Newcastle", "AU-NSW"), ("North Sydney", "AU-NSW"), ("Manly", "AU-NSW"),
    ("Mosman", "AU-NSW"), ("Waverton", "AU-NSW"), ("Fairlight", "AU-NSW"), ("Balmoral", "AU-NSW"),
    ("Palm Beach", "AU-NSW"), ("Lake Macquarie", "AU-NSW"), ("Wyong", "AU-NSW"),
    ("Shoalhaven", "AU-NSW"), ("Swansea", "AU-NSW"),
    ("Melbourne", "AU-VIC"), ("Perth", "AU-WA"), ("Adelaide", "AU-SA"), ("Canberra", "AU-ACT"),
    ("Darwin", "AU-NT"), ("Hobart", "AU-TAS"), ("Launceston", "AU-TAS"), ("Salamanca", "AU-TAS"),
    ("Port Arthur", "AU-TAS"), ("Coles Bay", "AU-TAS"), ("Freycinet", "AU-TAS"),
    ("Bicheno", "AU-TAS"), ("Sorell", "AU-TAS"), ("Richmond", "AU-TAS"), ("Kingston", "AU-TAS"),
    ("Eaglehawk Neck", "AU-TAS"), ("Lunawanna", "AU-TAS"), ("Alonnah", "AU-TAS"),
    ("Adventure Bay", "AU-TAS"), ("Kettering", "AU-TAS"), ("Woodbridge", "AU-TAS"),
    ("Margate", "AU-TAS"), ("Snug", "AU-TAS"), ("Howden", "AU-TAS"), ("Blackmans Bay", "AU-TAS"),
    ("Taranna", "AU-TAS"), ("Nubeena", "AU-TAS"), ("Dunalley", "AU-TAS"), ("Orford", "AU-TAS"),
    ("Triabunna", "AU-TAS"), ("Swansea", "AU-TAS"), ("Kingborough", "AU-TAS"), ("Tasman", "AU-TAS"),
    ("Glamorgan/Spring Bay", "AU-TAS"), ("Clarence", "AU-TAS"),
    # Fiji
    ("Nadi", "FJ-W"), ("Denarau", "FJ-W"), ("Sigatoka", "FJ-W"), ("Momi", "FJ-W"),
    ("Natadola", "FJ-W"), ("Lautoka", "FJ-W"), ("Ba", "FJ-W"), ("Tavua", "FJ-W"),
    ("Rakiraki", "FJ-W"), ("Korolevu", "FJ-W"),
    ("Suva", "FJ-C"), ("Pacific Harbour", "FJ-C"),
    # US
    ("Bellingham", "US-WA"), ("Seattle", "US-WA"),
]
CITY_NAME_LOOKUP = {}
CITY_NAME_STATES = {}
for _cn, _cstate in CITY_NAMES:
    _k = re.sub(r"[^a-z0-9]+", " ", _cn.lower()).strip()
    if not _k:
        continue
    CITY_NAME_LOOKUP.setdefault(_k, _cn)
    CITY_NAME_STATES.setdefault(_cn, set()).add(_cstate)
CITY_PATTERNS = sorted(
    (((" " + _k + " "), _cn) for _k, _cn in CITY_NAME_LOOKUP.items()),
    key=lambda kv: -len(kv[0]),
)


class LocationTagger:
    """Builds location hierarchy tags (country, state/province, region, city) from eBird location metadata."""

    def __init__(self, eb):
        self.checklists = (eb or {}).get("checklists") or {}
        self.by_loc_id = {}
        self.by_ck_id = {}
        self.by_loc_name = {}
        self.city_locations = []
        self.cache = {}
        seen_names = set()
        for c in self.checklists.values():
            loc = (c.get("location") or "").strip()
            if not loc:
                continue
            meta = {
                "state": (c.get("state") or "").strip(),
                "county": (c.get("county") or "").strip(),
                "location": loc,
                "locationId": (c.get("locationId") or "").strip(),
                "lat": c.get("lat"), "lon": c.get("lon"),
            }
            lid = meta["locationId"]
            if lid and lid not in self.by_loc_id:
                self.by_loc_id[lid] = meta
            cid = str(c.get("id") or "").strip()
            if cid and cid not in self.by_ck_id:
                self.by_ck_id[cid] = meta
            key = norm_name(loc)
            if key and key not in self.by_loc_name:
                self.by_loc_name[key] = meta
            if key not in seen_names:
                seen_names.add(key)
                city = self._city_from_text(loc, meta["county"], meta["state"])
                if city and isinstance(meta["lat"], (int, float)) and isinstance(meta["lon"], (int, float)):
                    self.city_locations.append((float(meta["lat"]), float(meta["lon"]), city))

    def _city_from_text(self, location, county, state=""):
        st = (state or "").strip().upper()
        norm_loc = " " + re.sub(r"[^a-z0-9/]+", " ", (location or "").lower()).strip() + " "
        for pat, canonical in CITY_PATTERNS:
            if pat not in norm_loc:
                continue
            states = CITY_NAME_STATES.get(canonical) or set()
            if st:
                if states and st not in states:
                    continue
            elif not norm_loc.startswith(pat):
                continue
            return canonical
        ck = re.sub(r"[^a-z0-9]+", " ", (county or "").lower()).strip()
        if ck and ck in CITY_NAME_LOOKUP:
            canonical = CITY_NAME_LOOKUP[ck]
            states = CITY_NAME_STATES.get(canonical) or set()
            if not st or not states or st in states:
                return canonical
        return ""

    def tags_for_checklist(self, ck):
        if not isinstance(ck, dict):
            return []
        key = (ck.get("id"), ck.get("locationId"), ck.get("location"), ck.get("county"), ck.get("state"))
        if key in self.cache:
            return self.cache[key]
        meta = None
        lid = (ck.get("locationId") or "").strip()
        if lid and lid in self.by_loc_id:
            meta = self.by_loc_id[lid]
        if not meta:
            cid = str(ck.get("id") or "").strip()
            if cid and cid in self.by_ck_id:
                meta = self.by_ck_id[cid]
        if not meta:
            loc_norm = norm_name(ck.get("location") or "")
            if loc_norm:
                meta = self.by_loc_name.get(loc_norm)
        state = (ck.get("state") or (meta or {}).get("state") or "").strip()
        county = (ck.get("county") or (meta or {}).get("county") or "").strip()
        location = (ck.get("location") or (meta or {}).get("location") or "").strip()
        lat = ck.get("lat") if isinstance(ck.get("lat"), (int, float)) else (meta or {}).get("lat")
        lon = ck.get("lon") if isinstance(ck.get("lon"), (int, float)) else (meta or {}).get("lon")
        st = state.upper()
        cc = st.split("-")[0] if "-" in st else ""
        country = COUNTRY_NAMES.get(cc, cc)
        state_name = STATE_NAMES.get(st, state)
        region = county
        city = self._city_from_text(location, county, st)
        if not city and isinstance(lat, (int, float)) and isinstance(lon, (int, float)):
            best = None
            for clat, clon, cn in self.city_locations:
                cstates = CITY_NAME_STATES.get(cn) or set()
                if st and cstates and st not in cstates:
                    continue
                d = haversine_km(float(lat), float(lon), clat, clon)
                if d <= 30.0 and (best is None or d < best[0]):
                    best = (d, cn)
            if best:
                city = best[1]
        tags = []
        seen = set()
        for v in (country, state_name, region, city):
            v = (v or "").strip()
            if not v:
                continue
            k = v.lower()
            if k in seen:
                continue
            seen.add(k)
            tags.append(v)
        self.cache[key] = tags
        return tags


def build_xmp(keywords, caption, rating=0, decision="", confidence="", checklist_id="", notes="", headline="", gps=None):
    kw_xml = "\n".join(f"     <rdf:li>{xml_escape(k)}</rdf:li>" for k in keywords)
    hier_xml = "\n".join(f"     <rdf:li>{xml_escape(k)}</rdf:li>" for k in keywords if k)
    attrs = [
        'xmlns:dc="http://purl.org/dc/elements/1.1/"',
        'xmlns:photoshop="http://ns.adobe.com/photoshop/1.0/"',
        'xmlns:xmp="http://ns.adobe.com/xap/1.0/"',
        'xmlns:xmpMM="http://ns.adobe.com/xap/1.0/mm/"',
        'xmlns:exif="http://ns.adobe.com/exif/1.0/"',
        'xmlns:lr="http://ns.adobe.com/lightroom/1.0/"',
        'xmlns:bird="https://bird-photo-review.local/ns/1.0/"',
        'rdf:about=""',
    ]
    if gps is not None:
        try:
            glat, glon = float(gps[0]), float(gps[1])
            attrs.append(f'exif:GPSLatitude="{xmp_gps_coord(glat, "N", "S")}"')
            attrs.append(f'exif:GPSLongitude="{xmp_gps_coord(glon, "E", "W")}"')
        except Exception:
            pass
    if int(rating or 0) > 0:
        attrs.append(f'xmp:Rating="{int(rating)}"')
    if headline:
        attrs.append(f'photoshop:Headline="{xml_escape(headline)}"')
    if decision:
        attrs.append(f'xmp:Label="{xml_escape(decision)}"')
        attrs.append(f'bird:Decision="{xml_escape(decision)}"')
    if confidence:
        attrs.append(f'bird:Confidence="{xml_escape(confidence)}"')
    if checklist_id:
        attrs.append(f'bird:ChecklistID="{xml_escape(checklist_id)}"')
    if notes:
        attrs.append(f'bird:Notes="{xml_escape(notes)}"')
    desc = ""
    if caption:
        desc = (f'   <dc:description><rdf:Alt><rdf:li xml:lang="x-default">{xml_escape(caption)}'
                f'</rdf:li></rdf:Alt></dc:description>\n')
    packet = (
        '<?xpacket begin="\ufeff" id="W5M0MpCehiHzreSzNTczkc9d"?>\n'
        '<x:xmpmeta xmlns:x="adobe:ns:meta/">\n'
        ' <rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">\n'
        f'  <rdf:Description {" ".join(attrs)}>\n'
        '   <dc:subject><rdf:Bag>\n'
        f'{kw_xml}\n'
        '   </rdf:Bag></dc:subject>\n'
        f'{desc}'
        '   <lr:hierarchicalSubject><rdf:Bag>\n'
        f'{hier_xml}\n'
        '   </rdf:Bag></lr:hierarchicalSubject>\n'
        '  </rdf:Description>\n'
        ' </rdf:RDF>\n'
        '</x:xmpmeta>\n'
        '<?xpacket end="w"?>\n'
    )
    return packet.encode("utf-8")


def cmd_tag(args):
    cfg = load_config()
    ensure_binary()
    ph = read_json(DATA / "photos.json")
    work = read_json(DATA / "work.json")
    review = read_json(DATA / "review.json", {}) or {}
    if not ph or not work:
        print("Run scan and match first.", file=sys.stderr)
        return 1
    photos = {p["id"]: p for p in ph["photos"]}
    scores = read_json(DATA / "scores.json", {}) or {}
    eb = read_json(EBIRD_FILE, {"species": {}, "checklists": {}}) or {"species": {}, "checklists": {}}
    loc_tagger = LocationTagger(eb)
    rv_units = review.get("units", {})
    rv_photos = review.get("photos", {})

    tagged_dir = OUT / "tagged"
    sidecar_dir = OUT / "sidecars"
    tagged_dir.mkdir(parents=True, exist_ok=True)
    sidecar_dir.mkdir(parents=True, exist_ok=True)

    plan = []
    for unit in work["units"]:
        ur = rv_units.get(unit["id"], {})
        species_common = (ur.get("species") or "").strip()
        species_sci = (ur.get("sci") or "").strip()
        confidence = ur.get("confidence") or ""
        notes = ur.get("notes") or ""
        confirmed = bool(species_common) and ur.get("confirmed", True)
        if not species_common and args.include_suggested and unit.get("suggested"):
            s = unit["suggested"]
            if s.get("confidence") in ("high", "medium"):
                species_common = s["common"]
                species_sci = s.get("sci", "")
                confidence = s.get("confidence", "")
                notes = ""
                confirmed = False
        photo_actions = any(
            (rv_photos.get(pid) or {}).get("species") or (rv_photos.get(pid) or {}).get("nonBird")
            or (rv_photos.get(pid) or {}).get("extraSpecies") or (rv_photos.get(pid) or {}).get("tags")
            for pid in unit["photoIds"]
        )
        if not species_common and not photo_actions:
            continue
        if not species_sci:
            for c in unit.get("candidates", []):
                if c["common"] == species_common and c.get("sci"):
                    species_sci = c.get("sci", "")
                    break
            if not species_sci:
                si = (eb.get("species") or {}).get(species_common)
                species_sci = si.get("sci", "") if isinstance(si, dict) else ""
        ck = unit.get("checklist") or {}
        if isinstance(ur.get("checklist"), dict) and (ur["checklist"].get("id") or ur["checklist"].get("location")):
            ck = ur["checklist"]
            base = unit.get("checklist") or {}
            if base and (not ck.get("id") or ck.get("id") == base.get("id")) and not ck.get("locationId"):
                ck = dict(ck)
                for _k in ("locationId", "state", "county", "lat", "lon"):
                    if ck.get(_k) in (None, "") and base.get(_k) not in (None, ""):
                        ck[_k] = base[_k]
        elif ur.get("checklistId") and ur["checklistId"] in (eb.get("checklists") or {}):
            ec = eb["checklists"][ur["checklistId"]]
            ck = {"id": ec["id"], "location": ec["location"], "locationId": ec.get("locationId", ""),
                  "date": ec["date"], "time": ec["time"], "lat": ec.get("lat"), "lon": ec.get("lon"),
                  "state": ec.get("state", ""), "county": ec.get("county", "")}
        plan.append((unit, species_common, species_sci, confidence, notes, confirmed, ck))

    if args.limit:
        # limit number of photos for a quick test
        limited = []
        count = 0
        for item in plan:
            if count >= args.limit:
                break
            limited.append(item)
            count += len(item[0]["photoIds"])
        plan = limited

    catalog_rows = []
    tagged_photos = {}
    written = 0
    skipped = 0
    embedded = 0
    errors = 0
    non_bird = 0
    non_bird_exported = 0
    gps_added = 0
    force = getattr(args, "force", False)
    for unit, common, sci, confidence, notes, confirmed, ck in plan:
        ur = rv_units.get(unit["id"], {})
        cl_date = ck.get("date") or unit.get("date") or ""
        cl_loc = ck.get("location") or ""
        cl_id = ck.get("id") or ""
        cl_lat = ck.get("lat")
        cl_lon = ck.get("lon")
        loc_tags = loc_tagger.tags_for_checklist(ck)
        for pid in unit["photoIds"]:
            p = photos.get(pid)
            if not p:
                continue
            pr = rv_photos.get(pid, {})
            rating = int(pr.get("rating") or 0)
            decision = pr.get("decision") or ""
            rel_noext = os.path.splitext(p["rel"])[0]
            sidecar = sidecar_dir / (rel_noext + ".xmp")
            dst = tagged_dir / p["rel"]
            is_non_bird = bool(pr.get("nonBird"))
            nb_notes = (pr.get("notes") or "") if is_non_bird else ""
            photo_tags = []
            seen_ptags = set()
            for src in (ur.get("tags"), pr.get("tags")):
                if isinstance(src, list):
                    for t in src:
                        t = re.sub(r"^#+", "", str(t or "").strip())
                        t = re.sub(r"\s+", " ", t).strip().lower()
                        if not t or t in seen_ptags:
                            continue
                        seen_ptags.add(t)
                        photo_tags.append(t)
            if is_non_bird and not nb_notes.strip() and not photo_tags:
                # not a bird without notes or photo tags: leave untagged and remove any earlier tagged outputs for it
                for stale in (sidecar, dst):
                    try:
                        if stale.exists():
                            stale.unlink()
                    except OSError:
                        pass
                tagged_photos[pid] = {
                    "species": "Non-bird", "sci": "", "confidence": "", "confirmed": False,
                    "checklistId": cl_id, "location": cl_loc, "checklistDate": cl_date,
                    "locationTags": [], "notes": "", "rating": rating, "decision": decision,
                    "extraSpecies": [], "tags": [], "nonBird": True, "taggedPath": "", "sidecar": "", "mode": "non-bird",
                }
                non_bird += 1
                continue
            extras = []
            if is_non_bird:
                p_common, p_sci, p_conf, p_notes, p_confirmed = "Non-bird", "", "", nb_notes, False
                override = False
            else:
                p_common = (pr.get("species") or "").strip() or common
                if not p_common:
                    continue
                override = bool((pr.get("species") or "").strip())
                p_sci = ((pr.get("sci") or "").strip() if override else sci)
                if not p_sci:
                    for c in unit.get("candidates", []):
                        if c["common"] == p_common and c.get("sci"):
                            p_sci = c.get("sci", "")
                            break
                if not p_sci:
                    si = (eb.get("species") or {}).get(p_common)
                    p_sci = si.get("sci", "") if isinstance(si, dict) else ""
                p_conf = (pr.get("confidence") or "") if override else confidence
                p_notes = pr.get("notes") or ("" if override else notes)
                p_confirmed = True if override else confirmed
                seen_ex = {p_common.lower()}
                unit_ex = ur.get("extraSpecies") if isinstance(ur.get("extraSpecies"), list) else []
                photo_ex = pr.get("extraSpecies") if isinstance(pr.get("extraSpecies"), list) else []
                for ex in list(unit_ex) + list(photo_ex):
                    if isinstance(ex, dict):
                        ex_common = (ex.get("common") or "").strip()
                        ex_sci = (ex.get("sci") or "").strip()
                    else:
                        ex_common = str(ex or "").strip()
                        ex_sci = ""
                    if not ex_common or ex_common.lower() in seen_ex:
                        continue
                    seen_ex.add(ex_common.lower())
                    if not ex_sci:
                        si = (eb.get("species") or {}).get(ex_common)
                        ex_sci = si.get("sci", "") if isinstance(si, dict) else ""
                    extras.append({"common": ex_common, "sci": ex_sci})
            # GPS: add checklist GPS only when the original file has no embedded GPS
            has_embedded_gps = p.get("gpsEmbedded") if "gpsEmbedded" in p else bool(p.get("gps"))
            geo = None
            if not has_embedded_gps and isinstance(cl_lat, (int, float)) and isinstance(cl_lon, (int, float)):
                geo = (float(cl_lat), float(cl_lon))
            kw = [p_common]
            if p_sci:
                kw.append(p_sci)
            for ex in extras:
                kw.append(ex["common"])
                if ex.get("sci"):
                    kw.append(ex["sci"])
            for t in photo_tags:
                if t and all(t != k.lower() for k in kw):
                    kw.append(t)
            if cl_date:
                kw.append(cl_date)
            if cl_loc:
                kw.append(cl_loc)
            for tag in loc_tags:
                if tag and all(tag.lower() != k.lower() for k in kw):
                    kw.append(tag)
            if cl_id:
                kw.append("eBird " + cl_id)
            caption = f"{p_common}"
            if p_sci:
                caption += f" ({p_sci})"
            if extras:
                caption += " + " + "; ".join(
                    e["common"] + (f" ({e['sci']})" if e.get("sci") else "") for e in extras
                )
            if cl_loc or cl_date:
                caption += f" — {cl_loc}, {cl_date}"
            if cl_id:
                caption += f" [eBird {cl_id}]"
            if p_notes:
                caption += f" — {p_notes}"
            xmp = build_xmp(
                keywords=kw,
                caption=caption,
                rating=rating,
                decision=decision,
                confidence=p_conf,
                checklist_id=cl_id,
                notes=p_notes,
                headline=f"{p_common} — {cl_loc}, {cl_date}" if p_common else "",
                gps=geo,
            )
            sidecar.parent.mkdir(parents=True, exist_ok=True)
            existing_xmp = sidecar.read_bytes() if sidecar.exists() else None
            try:
                src_mtime = os.stat(p["path"]).st_mtime
                dst_fresh = dst.exists() and dst.stat().st_mtime >= src_mtime
            except OSError:
                dst_fresh = False
            is_jpeg = p["path"].lower().endswith((".jpg", ".jpeg"))
            if args.dry_run:
                mode = "dry-run"
                sidecar.write_bytes(xmp)
                written += 1
            elif not force and dst_fresh and existing_xmp == xmp:
                mode = "embedded-xmp" if is_jpeg else "copied"
                skipped += 1
            else:
                sidecar.write_bytes(xmp)
                r = subprocess.run([str(BIN), "tag", p["path"], str(dst), str(sidecar)],
                                   capture_output=True, text=True)
                mode = "error"
                if r.returncode == 0 and r.stdout.strip():
                    try:
                        res = json.loads(r.stdout.strip().splitlines()[-1])
                        if res.get("ok"):
                            mode = res.get("mode")
                        else:
                            errors += 1
                    except Exception:
                        errors += 1
                else:
                    errors += 1
                if geo is not None and is_jpeg and mode == "embedded-xmp" and dst.exists():
                    if add_jpeg_exif_gps(str(dst), geo[0], geo[1]):
                        gps_added += 1
                written += 1
                if mode == "embedded-xmp":
                    embedded += 1
            if is_non_bird:
                non_bird += 1
                non_bird_exported += 1
            tagged_photos[pid] = {
                "species": p_common, "sci": p_sci, "confidence": p_conf, "confirmed": p_confirmed,
                "checklistId": cl_id, "location": cl_loc, "checklistDate": cl_date,
                "locationTags": loc_tags,
                "notes": p_notes, "rating": rating, "decision": decision, "nonBird": is_non_bird,
                "extraSpecies": extras, "tags": photo_tags,
                "gpsWritten": geo, "gpsSource": "checklist" if geo is not None else ("camera" if p.get("gps") else ""),
                "taggedPath": display_path(dst) if mode != "dry-run" else "",
                "sidecar": display_path(sidecar),
                "mode": mode,
            }

    # full catalog CSV
    cat_path = OUT / "catalog.csv"
    fields = ["id", "file", "captured", "timeSource", "species", "scientificName", "extraSpecies", "tags", "confidence",
              "confirmed", "rating", "decision", "notes", "checklistId", "location", "locationTags",
              "checklistDate", "checklistTime", "lat", "lon", "gpsSource", "matchQuality", "techScore",
              "taggedCopy", "sidecar", "mode"]
    unit_by_photo = {}
    for unit in work["units"]:
        for pid in unit["photoIds"]:
            unit_by_photo[pid] = unit
    with open(cat_path, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=fields)
        w.writeheader()
        for p in ph["photos"]:
            unit = unit_by_photo.get(p["id"])
            ur = rv_units.get(unit["id"], {}) if unit else {}
            pr = rv_photos.get(p["id"], {})
            tp = tagged_photos.get(p["id"], {})
            ck2 = ur.get("checklist") if isinstance(ur.get("checklist"), dict) else None
            ck = ck2 or (unit or {}).get("checklist") or {}
            sug = ((unit or {}).get("suggested") or {})
            pr_species = (pr.get("species") or "").strip()
            pr_non_bird = bool(pr.get("nonBird"))
            eb_species = eb.get("species") or {}
            if pr_non_bird:
                row_species, row_sci, row_conf, row_confirmed = "Non-bird", "", "", ""
                row_notes = pr.get("notes") or ""
            elif pr_species:
                row_species = pr_species
                row_sci = pr.get("sci") or ((eb_species.get(pr_species) or {}).get("sci", "") if isinstance(eb_species.get(pr_species), dict) else "")
                row_conf = pr.get("confidence") or ""
                row_confirmed = "yes"
                row_notes = pr.get("notes") or ur.get("notes") or ""
            else:
                row_species = ur.get("species") or sug.get("common", "") or ""
                row_sci = ur.get("sci") or sug.get("sci", "") or ""
                row_conf = ur.get("confidence") or ("" if ur.get("species") else sug.get("confidence", ""))
                row_confirmed = "yes" if ur.get("species") else ""
                row_notes = pr.get("notes") or ur.get("notes") or ""
            extra_names = []
            for src in (ur.get("extraSpecies"), pr.get("extraSpecies")):
                if isinstance(src, list):
                    for ex in src:
                        nm = (ex.get("common") if isinstance(ex, dict) else str(ex)) or ""
                        nm = str(nm).strip()
                        if nm and nm.lower() != row_species.lower() and nm not in extra_names:
                            extra_names.append(nm)
            tag_names = []
            for src in (ur.get("tags"), pr.get("tags")):
                if isinstance(src, list):
                    for t in src:
                        t = re.sub(r"^#+", "", str(t or "").strip())
                        t = re.sub(r"\s+", " ", t).strip().lower()
                        if t and t not in tag_names:
                            tag_names.append(t)
            tp_geo = tp.get("gpsWritten") if tp else None
            if tp_geo:
                row_lat, row_lon, row_gps_source = tp_geo[0], tp_geo[1], "checklist"
            elif p.get("gps"):
                row_lat, row_lon = p["gps"][0], p["gps"][1]
                row_gps_source = "camera" if p.get("gpsEmbedded", True) else "sibling"
            else:
                row_lat, row_lon, row_gps_source = "", "", ""
            w.writerow({
                "id": p["id"],
                "file": p["rel"],
                "captured": p["effectiveTime"] or "",
                "timeSource": p["timeSource"] or "",
                "species": row_species,
                "scientificName": row_sci,
                "extraSpecies": "; ".join(extra_names),
                "tags": "; ".join(tag_names),
                "confidence": row_conf,
                "confirmed": row_confirmed,
                "rating": pr.get("rating") or "",
                "decision": pr.get("decision") or "",
                "notes": row_notes,
                "checklistId": ck.get("id") or "",
                "location": ck.get("location") or "",
                "locationTags": "; ".join(tp.get("locationTags") or []),
                "checklistDate": ck.get("date") or "",
                "checklistTime": ck.get("time") or "",
                "lat": row_lat,
                "lon": row_lon,
                "gpsSource": row_gps_source,
                "matchQuality": (unit or {}).get("matchQuality", ""),
                "techScore": (scores.get(p["id"]) or {}).get("techScore", ""),
                "taggedCopy": tp.get("taggedPath", ""),
                "sidecar": tp.get("sidecar", ""),
                "mode": tp.get("mode", ""),
            })

    summary = {
        "units": len(plan),
        "photosTagged": written,
        "photosUnchanged": skipped,
        "photosProcessed": written + skipped,
        "photosNonBird": non_bird,
        "photosNonBirdExported": non_bird_exported,
        "gpsAdded": gps_added,
        "embeddedXmp": embedded,
        "errors": errors,
        "dryRun": bool(args.dry_run),
        "outputDir": str(OUT),
        "catalog": str(cat_path),
    }
    global LAST_TAG_SUMMARY
    LAST_TAG_SUMMARY = summary
    if getattr(args, "quiet", False):
        if not plan:
            print("Tagging: no confirmed species yet — nothing to tag")
        else:
            print(f"Tagging: {written} updated ({embedded} embedded XMP), {skipped} unchanged, {non_bird} non-bird ({non_bird_exported} exported), {gps_added} GPS added, {errors} errors -> {OUT}")
    else:
        print(json.dumps(summary, indent=2))
    return 0 if errors == 0 else 0


def cmd_check(args):
    cfg = load_config()
    ensure_binary()
    if LIB:
        print(f"Library: {LIB.get('name', '')} — {LIB.get('path', '')}")
    prev_ph = read_json(DATA / "photos.json", {"photos": []}) or {"photos": []}
    prev_photos = {p["id"]: (p.get("mtime"), p.get("size")) for p in prev_ph.get("photos", [])}
    prev_work = read_json(DATA / "work.json", {"units": []}) or {"units": []}
    prev_unit_count = len(prev_work.get("units", []))

    # 1) eBird: import only if forced or a newer export exists; otherwise reuse cached data.
    eb = read_json(EBIRD_FILE)
    newest = Path(args.ebird).expanduser() if args.ebird else find_newest_ebird(cfg)
    imported = False
    if args.ebird or not eb:
        if newest is not None:
            imported = cmd_ebird(argparse.Namespace(source=str(newest))) == 0
        else:
            print("eBird: no export found; continuing without eBird checklist matching")
    elif args.force_ebird and newest is not None:
        imported = cmd_ebird(argparse.Namespace(source=str(newest))) == 0
    elif newest is not None and newest.exists():
        try:
            stored = eb.get("sourceMtime")
            if stored is None or newest.stat().st_mtime > float(stored) + 1:
                print(f"eBird: newer export found ({newest.name}); importing")
                imported = cmd_ebird(argparse.Namespace(source=str(newest))) == 0
            else:
                print(f"eBird: using cached export {Path(eb.get('source', '')).name} ({len(eb.get('checklists', {}))} checklists); no newer export in {Path(cfg['ebirdDir']).name}")
        except Exception:
            pass
    else:
        print(f"eBird: using cached export {Path(eb.get('source', '')).name} ({len(eb.get('checklists', {}))} checklists); no export file found to refresh")
    eb = read_json(EBIRD_FILE) or {"checklists": {}, "species": {}, "source": ""}
    latest_date = max((c.get("date") or "" for c in eb.get("checklists", {}).values()), default="")
    if not imported:
        print(f"eBird cached data latest checklist date: {latest_date or 'unknown'}")

    # 1b) optional checklist screenshots dropped into checklist_shots/
    cmd_screenshots(argparse.Namespace(force=False, quiet=True))

    # 2) scan for new / changed ON1 exports
    cmd_scan(None)
    ph = read_json(DATA / "photos.json", {"photos": []}) or {"photos": []}
    cur = {p["id"]: (p.get("mtime"), p.get("size")) for p in ph.get("photos", [])}
    new_photos = [pid for pid in cur if pid not in prev_photos]
    changed_photos = [pid for pid in cur if pid in prev_photos and prev_photos[pid] != cur[pid]]
    removed_photos = [pid for pid in prev_photos if pid not in cur]
    print(f"Photos: {len(new_photos)} new, {len(changed_photos)} changed, {len(removed_photos)} removed, {len(cur)} total")

    # 3) match bursts (earlier species confirmations are carried onto matching bursts)
    cmd_match(None)
    work = read_json(DATA / "work.json", {"units": [], "stats": {}}) or {"units": [], "stats": {}}
    units = work.get("units", [])
    new_bursts = max(0, len(units) - prev_unit_count)

    # 4) thumbnails + technical scores (incremental)
    global LAST_THUMBS
    LAST_THUMBS = None
    cmd_thumbs(argparse.Namespace(force=False, size=None, jobs=None))

    # 5) update tagged copies / sidecars / catalog for confirmed species (incremental)
    global LAST_TAG_SUMMARY
    LAST_TAG_SUMMARY = None
    review = read_json(DATA / "review.json", {}) or {}
    confirmed = sum(1 for u in review.get("units", {}).values() if u.get("species"))
    if not getattr(args, "no_tag", False):
        cmd_tag(argparse.Namespace(include_suggested=False, limit=None, dry_run=False, force=False, quiet=True))
    else:
        print("Tagging: skipped (--no-tag)")

    summary = {
        "at": dt.datetime.now().isoformat(timespec="seconds"),
        "ebirdImported": imported,
        "ebirdSource": Path(eb.get("source", "")).name if eb.get("source") else "",
        "ebirdLatestChecklist": latest_date,
        "photosTotal": len(cur),
        "newPhotos": len(new_photos),
        "changedPhotos": len(changed_photos),
        "removedPhotos": len(removed_photos),
        "units": len(units),
        "newBursts": new_bursts,
        "confirmedBursts": confirmed,
        "suggested": sum(1 for u2 in units if u2.get("suggested")),
        "fallbackUnits": sum(1 for u2 in units if not u2.get("checklist") and u2.get("fallbackLocation")),
        "thumbs": LAST_THUMBS or {"generated": 0, "errors": 0},
        "tag": LAST_TAG_SUMMARY or {"photosTagged": 0, "photosUnchanged": 0, "errors": 0},
        "screenshots": LAST_SCREENSHOTS or {"processed": 0, "total": 0},
        "outputDir": str(OUT),
    }
    write_json(DATA / "last_check.json", summary)
    shot_info = summary["screenshots"]
    print(f"Checklist screenshots: {shot_info.get('processed', 0)} new/updated, {shot_info.get('total', 0)} saved in {shot_info.get('dir', 'checklist_shots')}")
    print(f"Summary: {summary['newPhotos']} new photos, {summary['newBursts']} new bursts, "
          f"{summary['confirmedBursts']} confirmed bursts, {summary['suggested']} suggestions, "
          f"{summary['tag'].get('photosTagged', 0)} tagged updated, {summary['tag'].get('photosUnchanged', 0)} unchanged")
    return 0


# --------------------------------------------------------------------------- status

def cmd_status(_args):
    if LIB:
        print("Library:", f"{LIB.get('name', '')} ({LIB.get('path', '')})")
    eb = read_json(EBIRD_FILE)
    ph = read_json(DATA / "photos.json")
    work = read_json(DATA / "work.json")
    review = read_json(DATA / "review.json", {}) or {}
    scores = read_json(DATA / "scores.json", {}) or {}
    print("eBird:", "not imported" if not eb else
          f"{len(eb['checklists'])} checklists, {len(eb['species'])} species, {eb['rows']} rows ({eb['source']})")
    print("Photos:", "not scanned" if not ph else f"{len(ph['photos'])} images from {ph['sourceDir']}")
    print("Units:", "not matched" if not work else f"{len(work['units'])} bursts; {work.get('stats')}")
    print("Scores:", f"{len(scores)} scored")
    shots = read_json(SHOT_DATA, {"checklists": {}}) or {"checklists": {}}
    print("Screenshot checklists:", len(shots.get("checklists", {})))
    ru = review.get("units", {})
    confirmed = sum(1 for u in ru.values() if u.get("species"))
    print("Review:", f"{confirmed} bursts with a species, {len(review.get('photos', {}))} photos rated/marked")
    if OUT.exists():
        n = sum(1 for _ in (OUT / "tagged").rglob("*") if _.is_file()) if (OUT / "tagged").exists() else 0
        print("Output:", f"{n} tagged files in output/tagged")
    return 0


def main():
    ap = argparse.ArgumentParser(description="RevyBirdr Bird Tagger pipeline")
    ap.add_argument("--library", help="Library id or folder path (default: active library)")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("ebird")
    p.add_argument("--source")
    p.set_defaults(func=cmd_ebird)
    p = sub.add_parser("scan")
    p.set_defaults(func=cmd_scan)
    p = sub.add_parser("match")
    p.set_defaults(func=cmd_match)
    p = sub.add_parser("thumbs")
    p.add_argument("--force", action="store_true")
    p.add_argument("--size", type=int)
    p.add_argument("--jobs", type=int)
    p.set_defaults(func=cmd_thumbs)
    p = sub.add_parser("tag")
    p.add_argument("--include-suggested", action="store_true")
    p.add_argument("--limit", type=int)
    p.add_argument("--dry-run", action="store_true")
    p.add_argument("--force", action="store_true")
    p.set_defaults(func=cmd_tag)
    p = sub.add_parser("check")
    p.add_argument("--ebird", help="force import of this eBird CSV/ZIP export")
    p.add_argument("--force-ebird", action="store_true", help="re-import the newest export even if unchanged")
    p.add_argument("--no-tag", action="store_true", help="do not update tagged copies automatically")
    p.set_defaults(func=cmd_check)
    p = sub.add_parser("screenshots")
    p.add_argument("--force", action="store_true")
    p.add_argument("--quiet", action="store_true")
    p.set_defaults(func=cmd_screenshots)
    p = sub.add_parser("status")
    p.set_defaults(func=cmd_status)
    args = ap.parse_args()
    try:
        ensure_library(getattr(args, "library", None))
    except Exception as e:
        print(f"Library error: {e}", file=sys.stderr)
        sys.exit(1)
    sys.exit(args.func(args) or 0)


if __name__ == "__main__":
    main()
