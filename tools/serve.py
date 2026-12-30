#!/usr/bin/env python3
"""Local review server for RevyBirdr Bird Tagger (stdlib only). Binds 127.0.0.1."""
import argparse
import csv
import difflib
import importlib.util
import io
import json
import mimetypes
import os
import re
import signal
import subprocess
import sys
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ROOT_DATA = ROOT / "data"
EBIRD_FILE = ROOT_DATA / "ebird.json"
DATA = ROOT_DATA
CACHE = ROOT / "cache"
OUT = ROOT / "output"
SHOTS_DIR = ROOT / "checklist_shots"
APP = ROOT / "app"
BIN = ROOT / "tools" / "bin" / "birdmeta"
PIPELINE = ROOT / "tools" / "pipeline.py"
CONFIG_PATH = ROOT / "config.json"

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

LOCK = threading.RLock()
GEN_LOCK = threading.Lock()


def load_config():
    cfg = dict(DEFAULT_CONFIG)
    if CONFIG_PATH.exists():
        try:
            cfg.update(json.loads(CONFIG_PATH.read_text()))
        except Exception:
            pass
    return cfg


CONFIG = load_config()
SERVER_MTIME = int(os.path.getmtime(__file__))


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


_PIPELINE_MOD = None


def pipeline_module():
    global _PIPELINE_MOD
    if _PIPELINE_MOD is None:
        try:
            spec = importlib.util.spec_from_file_location("bird_pipeline", PIPELINE)
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)
            _PIPELINE_MOD = mod
        except Exception:
            _PIPELINE_MOD = False
    return _PIPELINE_MOD or None


def sync_library_paths():
    global DATA, CACHE, OUT, SHOTS_DIR, SHOT_DATA
    mod = pipeline_module()
    if mod is None:
        return
    DATA = mod.DATA
    CACHE = mod.CACHE
    OUT = mod.OUT
    SHOTS_DIR = mod.SHOTS_DIR
    SHOT_DATA = mod.SHOT_DATA


def library_payload():
    mod = pipeline_module()
    if mod is None:
        return {"active": None, "recent": [], "onboarded": True}
    reg = mod.read_registry()
    meta = mod.current_library()
    active = None
    if meta:
        path = meta.get("path") or ""
        active = {
            "id": meta.get("id") or mod.LIB_ID,
            "name": meta.get("name") or (Path(path).name if path else ""),
            "path": path,
            "exists": bool(path) and Path(path).is_dir(),
            "outputDir": str(OUT),
            "outputCustom": bool(meta.get("outputDir")),
        }
    return {
        "active": active,
        "recent": mod.list_libraries(),
        "onboarded": bool(reg.get("onboarded", False)),
    }


def init_library():
    mod = pipeline_module()
    if mod is not None:
        try:
            mod.ensure_library()
        except Exception as e:
            sys.stderr.write(f"Library init failed: {e}\n")
    sync_library_paths()


class Store:
    def __init__(self):
        self.lock = threading.RLock()
        self.sig = None
        self.photos = []
        self.photos_by_id = {}
        self.work = {"units": []}
        self.scores = {}
        self.review = {"units": {}, "photos": {}}
        self.ebird = {"species": {}}
        self.reload(force=True)

    def _signature(self):
        files = ["photos.json", "work.json", "scores.json", "review.json"]
        sig = []
        for f in files:
            p = DATA / f
            try:
                st = p.stat()
                sig.append((f, st.st_mtime_ns, st.st_size))
            except Exception:
                sig.append((f, None, None))
        try:
            st = EBIRD_FILE.stat()
            sig.append(("ebird.json", st.st_mtime_ns, st.st_size))
        except Exception:
            sig.append(("ebird.json", None, None))
        return tuple(sig)

    def reload(self, force=False):
        with self.lock:
            sig = self._signature()
            if not force and sig == self.sig:
                return
            self.sig = sig
            ph = read_json(DATA / "photos.json", {"photos": []}) or {"photos": []}
            self.photos = ph.get("photos", [])
            self.photos_by_id = {p["id"]: p for p in self.photos}
            self.work = read_json(DATA / "work.json", {"units": []}) or {"units": []}
            self.scores = read_json(DATA / "scores.json", {}) or {}
            rv = read_json(DATA / "review.json", {}) or {}
            rv.setdefault("units", {})
            rv.setdefault("photos", {})
            self.review = rv
            eb = read_json(EBIRD_FILE, {"species": {}}) or {"species": {}}
            self.ebird = eb

    def save_review(self):
        write_json(DATA / "review.json", self.review)
        self.sig = self._signature()


init_library()
STORE = Store()


def location_tagger():
    mod = pipeline_module()
    if not mod:
        return None
    try:
        return mod.LocationTagger(STORE.ebird)
    except Exception:
        return None


SHOT_DATA = DATA / "screenshot_checklists.json"
SHOT_EXTS = {".png", ".jpg", ".jpeg", ".heic", ".heif", ".tif", ".tiff"}


def shot_dir():
    d = SHOTS_DIR
    d.mkdir(parents=True, exist_ok=True)
    return d


def shot_store():
    st = read_json(SHOT_DATA, {"checklists": {}}) or {"checklists": {}}
    if not isinstance(st.get("checklists"), dict):
        st = {"checklists": {}}
    return st


def public_shot(e):
    keys = ("id", "sourceFile", "location", "locationId", "lat", "lon", "date", "time",
            "timeMissing", "dateSource", "species", "warnings", "unparsed", "reviewed",
            "createdAt")
    return {k: e.get(k) for k in keys}


def resolve_location(name, eb):
    if not name:
        return "", None, None
    target = re.sub(r"[^a-z0-9]+", "", name.lower())
    best = None
    seen = set()
    for c in (eb.get("checklists") or {}).values():
        loc = c.get("location") or ""
        key = re.sub(r"[^a-z0-9]+", "", loc.lower())
        if not key or key in seen:
            continue
        seen.add(key)
        if key == target:
            return c.get("locationId") or "", c.get("lat"), c.get("lon")
        r = difflib.SequenceMatcher(None, target, key).ratio()
        if r >= 0.86 and (best is None or r > best[0]):
            best = (r, c)
    if best:
        c = best[1]
        return c.get("locationId") or "", c.get("lat"), c.get("lon")
    return "", None, None


def clean_extra_species(value, eb_species):
    out = []
    seen = set()
    if not isinstance(value, list):
        return out
    lookup = {}
    for k, v in (eb_species or {}).items():
        sci = v.get("sci", "") if isinstance(v, dict) else str(v)
        lookup[k.lower()] = (k, sci)
    for item in value:
        if isinstance(item, dict):
            common = str(item.get("common") or "").strip()
            sci = str(item.get("sci") or "").strip()
        else:
            common = str(item or "").strip()
            sci = ""
        if not common:
            continue
        hit = lookup.get(common.lower())
        if hit:
            common = hit[0]
            sci = sci or hit[1]
        key = common.lower()
        if key in seen or len(out) >= 10:
            continue
        seen.add(key)
        out.append({"common": common[:160], "sci": sci[:160]})
    return out


def clean_tags(value):
    if isinstance(value, str):
        value = re.split(r"[,\n;]+", value)
    if not isinstance(value, list):
        return []
    out = []
    seen = set()
    for item in value:
        s = str(item or "")
        s = re.sub(r"^#+", "", s.strip())
        s = re.sub(r"\s+", " ", s).strip().lower()
        if not s or len(s) > 60:
            continue
        if s in seen:
            continue
        seen.add(s)
        out.append(s)
        if len(out) >= 30:
            break
    return out


def review_tags_for(ur, pr):
    out = []
    seen = set()
    for src in ((ur or {}).get("tags"), (pr or {}).get("tags")):
        if isinstance(src, list):
            for t in clean_tags(src):
                if t not in seen:
                    seen.add(t)
                    out.append(t)
    return out


def build_payload():
    STORE.reload()
    with STORE.lock:
        tagger = location_tagger()

        def _loc_tags(ck):
            if not tagger or not isinstance(ck, dict):
                return []
            try:
                return tagger.tags_for_checklist(ck)
            except Exception:
                return []

        units_out = []
        for u in STORE.work.get("units", []):
            u2 = u
            if isinstance(u.get("checklist"), dict):
                u2 = dict(u)
                ck2 = dict(u["checklist"])
                ck2["locationTags"] = _loc_tags(ck2)
                u2["checklist"] = ck2
            alts = u.get("alternatives")
            if isinstance(alts, list) and alts:
                u2 = dict(u2)
                alts2 = []
                for a in alts:
                    if isinstance(a, dict):
                        a2 = dict(a)
                        a2["locationTags"] = _loc_tags(a2)
                        alts2.append(a2)
                    else:
                        alts2.append(a)
                u2["alternatives"] = alts2
            units_out.append(u2)
        review_out = {"units": {}, "photos": STORE.review.get("photos", {}),
                      "tagHistory": STORE.review.get("tagHistory", []) if isinstance(STORE.review.get("tagHistory"), list) else []}
        for uid, ent in (STORE.review.get("units") or {}).items():
            if not isinstance(ent, dict):
                continue
            ent2 = dict(ent)
            eck = ent2.get("checklist")
            if isinstance(eck, dict) and (eck.get("id") or eck.get("location")):
                eck2 = dict(eck)
                eck2["locationTags"] = _loc_tags(eck2)
                ent2["checklist"] = eck2
            review_out["units"][uid] = ent2
        unit_of_photo = {}
        for u in STORE.work.get("units", []):
            for pid in u.get("photoIds", []):
                unit_of_photo[pid] = u["id"]
        tagged_root = OUT / "tagged"
        sidecar_root = OUT / "sidecars"
        reviewed_photos = STORE.review.get("photos") or {}
        reviewed_units = STORE.review.get("units") or {}

        def _review_epoch(ent):
            if not isinstance(ent, dict):
                return 0.0
            ts = ent.get("updatedAt")
            if not ts:
                return 0.0
            try:
                return time.mktime(time.strptime(str(ts)[:19], "%Y-%m-%dT%H:%M:%S"))
            except Exception:
                return 0.0

        photos_out = []
        for p in STORE.photos:
            sc = STORE.scores.get(p["id"], {})
            rel = p.get("rel") or ""
            dst = tagged_root / rel if rel else None
            tagged = bool(dst and dst.is_file())
            tagged_stale = False
            if tagged:
                try:
                    dst_mtime = dst.stat().st_mtime
                except OSError:
                    dst_mtime = 0.0
                sidecar = sidecar_root / (os.path.splitext(rel)[0] + ".xmp")
                if not sidecar.is_file():
                    tagged_stale = True
                try:
                    if os.stat(p["path"]).st_mtime > dst_mtime + 1:
                        tagged_stale = True
                except Exception:
                    pass
                uid = unit_of_photo.get(p["id"])
                rev_mtime = max(_review_epoch(reviewed_photos.get(p["id"])),
                                _review_epoch(reviewed_units.get(uid)))
                if rev_mtime > dst_mtime + 1:
                    tagged_stale = True
            photos_out.append({
                "id": p["id"],
                "rel": p["rel"],
                "name": p["name"],
                "width": p.get("width"),
                "height": p.get("height"),
                "date": p.get("effectiveTime"),
                "timeSource": p.get("timeSource"),
                "gps": p.get("gps"),
                "make": p.get("make"),
                "model": p.get("model"),
                "unitId": unit_of_photo.get(p["id"]),
                "techScore": sc.get("techScore"),
                "sharpPct": sc.get("sharpPct"),
                "exposureScore": sc.get("exposureScore"),
                "resolutionScore": sc.get("resolutionScore"),
                "sharpness": sc.get("sharpness"),
                "meanLuma": sc.get("meanLuma"),
                "clipHi": sc.get("clipHi"),
                "tagged": tagged,
                "taggedStale": tagged_stale,
                "taggedPath": ("output/tagged/" + rel) if tagged else "",
            })
        species = {}
        for name, info in (STORE.ebird.get("species") or {}).items():
            species[name] = info.get("sci", "") if isinstance(info, dict) else str(info)
        shots = shot_store().get("checklists", {})
        shot_list = []
        for eid, e in shots.items():
            shot_list.append(public_shot(e))
            for s in e.get("species") or []:
                nm = s.get("common")
                if nm and nm not in species:
                    species[nm] = s.get("sci", "")
        shot_list.sort(key=lambda e: (e.get("date") or "", e.get("sourceFile") or ""), reverse=True)
        eb = STORE.ebird or {}
        eb_dates = [c.get("date") or "" for c in (eb.get("checklists") or {}).values()]
        ebird_meta = {
            "sourceFile": Path(eb.get("source", "")).name if eb.get("source") else "",
            "checklists": len(eb.get("checklists") or {}),
            "latestChecklist": max(eb_dates) if eb_dates else "",
            "locations": sorted({c.get("location") for c in (eb.get("checklists") or {}).values() if c.get("location")}),
        }
        lib = library_payload()
        active_path = (lib.get("active") or {}).get("path") or CONFIG.get("incomingDir")
        return {
            "generatedAt": time.strftime("%Y-%m-%dT%H:%M:%S"),
            "units": units_out,
            "photos": photos_out,
            "review": review_out,
            "species": species,
            "ebirdMeta": ebird_meta,
            "shotChecklists": shot_list,
            "lastCheck": read_json(DATA / "last_check.json"),
            "library": lib,
            "config": {
                "thumbSize": CONFIG.get("thumbSize"),
                "previewSize": CONFIG.get("previewSize"),
                "incomingDir": active_path,
            },
        }


def review_csv():
    with STORE.lock:
        ph = read_json(DATA / "photos.json", {"photos": []}) or {"photos": []}
        work = read_json(DATA / "work.json", {"units": []}) or {"units": []}
        scores = read_json(DATA / "scores.json", {}) or {}
        rv = read_json(DATA / "review.json", {}) or {}
        ru, rp = rv.get("units", {}), rv.get("photos", {})
        eb_species = (STORE.ebird.get("species") or {})
        unit_by_photo = {}
        for u in work.get("units", []):
            for pid in u.get("photoIds", []):
                unit_by_photo[pid] = u
        fields = ["id", "file", "captured", "timeSource", "species", "scientificName",
                  "extraSpecies", "tags", "confidence", "confirmed", "rating", "decision", "notes", "checklistId",
                  "location", "locationTags", "checklistDate", "checklistTime", "lat", "lon", "gpsSource",
                  "matchQuality", "techScore"]
        tagger = location_tagger()
        buf = io.StringIO()
        w = csv.DictWriter(buf, fieldnames=fields)
        w.writeheader()
        for p in ph.get("photos", []):
            unit = unit_by_photo.get(p["id"]) or {}
            ur = ru.get(unit.get("id", ""), {})
            pr = rp.get(p["id"], {})
            ck = ur.get("checklist") or unit.get("checklist") or {}
            sug = unit.get("suggested") or {}
            pr_species = (pr.get("species") or "").strip()
            pr_non_bird = bool(pr.get("nonBird"))
            if pr_non_bird:
                species, sci, conf, confirmed, notes = "Non-bird", "", "", "", pr.get("notes") or ""
            elif pr_species:
                species = pr_species
                info = eb_species.get(pr_species)
                sci = pr.get("sci") or (info.get("sci", "") if isinstance(info, dict) else "")
                conf = pr.get("confidence") or ""
                confirmed = "yes"
                notes = pr.get("notes") or ur.get("notes") or ""
            else:
                species = ur.get("species") or sug.get("common", "")
                sci = ur.get("sci") or sug.get("sci", "")
                conf = ur.get("confidence") or ("" if ur.get("species") else sug.get("confidence", ""))
                confirmed = "yes" if ur.get("species") else ""
                notes = pr.get("notes") or ur.get("notes") or ""
            if p.get("gps"):
                eff_lat, eff_lon = p["gps"][0], p["gps"][1]
                gps_source = "camera" if p.get("gpsEmbedded", True) else "sibling"
            elif isinstance(ck.get("lat"), (int, float)) and isinstance(ck.get("lon"), (int, float)):
                eff_lat, eff_lon, gps_source = ck["lat"], ck["lon"], "checklist"
            else:
                eff_lat, eff_lon, gps_source = "", "", ""
            extra_names = []
            for src in (ur.get("extraSpecies"), pr.get("extraSpecies")):
                if isinstance(src, list):
                    for ex in src:
                        nm = (ex.get("common") if isinstance(ex, dict) else str(ex)) or ""
                        nm = str(nm).strip()
                        if nm and nm.lower() != species.lower() and nm not in extra_names:
                            extra_names.append(nm)
            w.writerow({
                "id": p["id"],
                "file": p["rel"],
                "captured": p.get("effectiveTime") or "",
                "timeSource": p.get("timeSource") or "",
                "species": species,
                "scientificName": sci,
                "extraSpecies": "; ".join(extra_names),
                "tags": "; ".join(review_tags_for(ur, pr)),
                "confidence": conf,
                "confirmed": confirmed,
                "rating": pr.get("rating") or "",
                "decision": pr.get("decision") or "",
                "notes": notes,
                "checklistId": ck.get("id") or "",
                "location": ck.get("location") or "",
                "locationTags": "; ".join(tagger.tags_for_checklist(ck)) if tagger else "",
                "checklistDate": ck.get("date") or "",
                "checklistTime": ck.get("time") or "",
                "lat": eff_lat,
                "lon": eff_lon,
                "gpsSource": gps_source,
                "matchQuality": unit.get("matchQuality", ""),
                "techScore": (scores.get(p["id"]) or {}).get("techScore", ""),
            })
        return buf.getvalue()


class Handler(BaseHTTPRequestHandler):
    server_version = "BirdPhotoReview/1.0"

    def log_message(self, fmt, *args):
        if "/api/thumb" in self.path or "/api/preview" in self.path:
            return
        sys.stderr.write("%s - %s\n" % (self.address_string(), fmt % args))

    def send_json(self, obj, status=200):
        data = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def send_bytes(self, data, ctype, status=200, cache=False, extra_headers=None):
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "public, max-age=86400" if cache else "no-store")
        if extra_headers:
            for k, v in extra_headers.items():
                self.send_header(k, v)
        self.end_headers()
        self.wfile.write(data)

    def send_file(self, path):
        try:
            data = Path(path).read_bytes()
        except Exception:
            self.send_json({"error": "not found"}, 404)
            return
        ctype = mimetypes.guess_type(str(path))[0] or "application/octet-stream"
        if ctype.startswith("text/") or ctype in ("application/javascript",):
            ctype += "; charset=utf-8"
        self.send_bytes(data, ctype, cache=False)

    def read_body(self):
        try:
            n = int(self.headers.get("Content-Length") or 0)
        except Exception:
            n = 0
        raw = self.rfile.read(n) if n > 0 else b"{}"
        try:
            return json.loads(raw.decode("utf-8"))
        except Exception:
            return {}

    # ---- image serving
    def serve_image(self, kind, pid):
        STORE.reload()
        p = STORE.photos_by_id.get(pid)
        if not p:
            self.send_json({"error": "unknown photo"}, 404)
            return
        size = CONFIG.get("thumbSize", 480) if kind == "thumb" else CONFIG.get("previewSize", 1600)
        sub = "thumbs" if kind == "thumb" else "previews"
        dst = CACHE / sub / f"{pid}.jpg"
        if kind == "preview" and not dst.exists():
            dst.parent.mkdir(parents=True, exist_ok=True)
            if not BIN.exists():
                self.send_json({"error": "birdmeta binary missing; run pipeline.py scan"}, 500)
                return
            with GEN_LOCK:
                if not dst.exists():
                    tmp = dst.with_suffix(".tmp.jpg")
                    subprocess.run([str(BIN), "thumb", p["path"], str(tmp), str(size)],
                                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                    if tmp.exists():
                        tmp.replace(dst)
        if not dst.exists():
            self.send_json({"error": "image not generated"}, 404)
            return
        try:
            data = dst.read_bytes()
        except Exception:
            self.send_json({"error": "read failed"}, 500)
            return
        self.send_bytes(data, "image/jpeg", cache=True)

    def do_GET(self):
        try:
            parsed = urllib.parse.urlparse(self.path)
            path = urllib.parse.unquote(parsed.path)
            if path == "/api/data":
                self.send_json(build_payload())
                return
            if path.startswith("/api/thumb/"):
                self.serve_image("thumb", path.split("/api/thumb/", 1)[1])
                return
            if path.startswith("/api/preview/"):
                self.serve_image("preview", path.split("/api/preview/", 1)[1])
                return
            if path == "/api/shot/image":
                q = urllib.parse.parse_qs(parsed.query)
                fname = Path((q.get("file") or [""])[0]).name
                f = shot_dir() / fname
                if not fname or not f.is_file():
                    self.send_json({"error": "screenshot not found"}, 404)
                    return
                self.send_file(f)
                return
            if path == "/api/export":
                q = urllib.parse.parse_qs(parsed.query)
                fmt = (q.get("format") or ["json"])[0]
                if fmt == "csv":
                    data = review_csv().encode("utf-8")
                    self.send_bytes(data, "text/csv; charset=utf-8",
                                    extra_headers={"Content-Disposition": 'attachment; filename="bird-review.csv"'})
                else:
                    STORE.reload()
                    with STORE.lock:
                        data = json.dumps(STORE.review, ensure_ascii=False, indent=1).encode("utf-8")
                    self.send_bytes(data, "application/json; charset=utf-8",
                                    extra_headers={"Content-Disposition": 'attachment; filename="bird-review.json"'})
                return
            if path == "/api/status":
                STORE.reload()
                self.send_json({"photos": len(STORE.photos), "units": len(STORE.work.get("units", [])),
                                "loadedScriptMtime": SERVER_MTIME, "review": STORE.review})
                return
            # static app files
            if path == "/" or path == "":
                path = "/index.html"
            rel = path.lstrip("/")
            f = (APP / rel).resolve()
            if not str(f).startswith(str(APP.resolve())) or not f.is_file():
                self.send_json({"error": "not found"}, 404)
                return
            self.send_file(f)
        except Exception as e:
            self.send_json({"error": str(e)}, 500)

    def do_POST(self):
        try:
            parsed = urllib.parse.urlparse(self.path)
            path = urllib.parse.unquote(parsed.path)
            if path == "/api/library/choose":
                self.handle_library_choose(self.read_body())
                return
            if path == "/api/library/open":
                self.handle_library_open(self.read_body())
                return
            if path == "/api/library/output/choose":
                self.handle_library_output_choose(self.read_body())
                return
            if path == "/api/library/onboarded":
                body = self.read_body()
                mod = pipeline_module()
                if mod is not None:
                    mod.set_onboarded(True if body.get("value", True) else False)
                self.send_json({"ok": True})
                return
            if path == "/api/review":
                body = self.read_body()
                self.handle_review(body)
                return
            if path == "/api/import":
                body = self.read_body()
                self.handle_import(body)
                return
            if path == "/api/ebird":
                self.handle_ebird_upload(parsed.query)
                return
            if path == "/api/tag":
                body = self.read_body()
                self.handle_tag(body)
                return
            if path == "/api/check":
                self.handle_check()
                return
            if path == "/api/shot":
                self.handle_shot_upload(parsed.query)
                return
            if path == "/api/shot/save":
                self.handle_shot_save(self.read_body())
                return
            if path == "/api/shot/delete":
                self.handle_shot_delete(self.read_body())
                return
            self.send_json({"error": "not found"}, 404)
        except Exception as e:
            self.send_json({"ok": False, "error": str(e)}, 500)

    def _activate_library_result(self, out):
        sync_library_paths()
        STORE.reload(force=True)
        self.send_json({
            "ok": True,
            "created": bool(out.get("created")) if isinstance(out, dict) else False,
            "library": library_payload(),
        })

    def handle_library_choose(self, _body):
        mod = pipeline_module()
        if mod is None:
            self.send_json({"ok": False, "error": "Pipeline unavailable"}, 500)
            return
        active = mod.current_library() or {}
        res = mod.choose_folder_dialog(active.get("path"))
        if not res.get("ok"):
            self.send_json({"ok": False, "error": res.get("error") or "Could not open folder picker"}, 400)
            return
        if res.get("canceled"):
            self.send_json({"ok": True, "canceled": True})
            return
        with STORE.lock:
            try:
                out = mod.open_library_path(res["path"])
            except Exception as e:
                self.send_json({"ok": False, "error": str(e)}, 400)
                return
            self._activate_library_result(out)

    def handle_library_open(self, body):
        mod = pipeline_module()
        if mod is None:
            self.send_json({"ok": False, "error": "Pipeline unavailable"}, 500)
            return
        lib_id = str(body.get("id") or "").strip()
        path = str(body.get("path") or "").strip()
        with STORE.lock:
            try:
                if path:
                    out = mod.open_library_path(path)
                elif lib_id:
                    mod.activate_library(lib_id)
                    out = {"created": False}
                else:
                    self.send_json({"ok": False, "error": "Choose a folder or a recent library."}, 400)
                    return
            except Exception as e:
                self.send_json({"ok": False, "error": str(e)}, 400)
                return
            self._activate_library_result(out)

    def handle_library_output_choose(self, _body):
        mod = pipeline_module()
        if mod is None:
            self.send_json({"ok": False, "error": "Pipeline unavailable"}, 500)
            return
        res = mod.choose_folder_dialog(str(OUT), prompt="Choose where tagged photos and the catalog are saved")
        if not res.get("ok"):
            self.send_json({"ok": False, "error": res.get("error") or "Could not open folder picker"}, 400)
            return
        if res.get("canceled"):
            self.send_json({"ok": True, "canceled": True})
            return
        with STORE.lock:
            try:
                out = mod.set_library_output_dir(res["path"])
            except Exception as e:
                self.send_json({"ok": False, "error": str(e)}, 400)
                return
            sync_library_paths()
            STORE.reload(force=True)
            self.send_json({
                "ok": True,
                "moved": bool(out.get("moved")),
                "library": library_payload(),
            })

    def handle_review(self, body):
        with STORE.lock:
            STORE.reload()
            now = time.strftime("%Y-%m-%dT%H:%M:%S")
            changed = False

            def remember_tags(values):
                vals = clean_tags(values)
                if not vals:
                    return
                hist = STORE.review.get("tagHistory")
                if not isinstance(hist, list):
                    hist = []
                hist = [str(x) for x in hist if isinstance(x, str)]
                for t in vals:
                    if t in hist:
                        hist.remove(t)
                STORE.review["tagHistory"] = (vals + hist)[:300]

            unit_id = body.get("unitId")
            if unit_id:
                patch = body.get("patch") or {}
                u = dict(STORE.review["units"].get(unit_id, {}))
                wu = next((x for x in STORE.work.get("units", []) if x.get("id") == unit_id), None)
                if wu:
                    u["photoIds"] = list(wu.get("photoIds") or [])
                if "species" in patch:
                    sp = str(patch.get("species") or "").strip()
                    if sp:
                        u["species"] = sp[:160]
                        u["sci"] = str(patch.get("sci") or "")[:160]
                        u["confirmed"] = bool(patch.get("confirmed", True))
                    else:
                        u.pop("species", None)
                        u.pop("sci", None)
                        u["confirmed"] = False
                for k in ("confidence", "notes", "checklistId"):
                    if k in patch:
                        u[k] = str(patch.get(k) or "")[:20000 if k == "notes" else 160]
                if "confirmed" in patch and patch.get("confirmed") is not None and u.get("species"):
                    u["confirmed"] = bool(patch.get("confirmed"))
                if "extraSpecies" in patch:
                    ex = clean_extra_species(patch.get("extraSpecies"), STORE.ebird.get("species") or {})
                    if ex:
                        u["extraSpecies"] = ex
                    else:
                        u.pop("extraSpecies", None)
                if "tags" in patch:
                    tg = clean_tags(patch.get("tags"))
                    if tg:
                        u["tags"] = tg
                        remember_tags(tg)
                    else:
                        u.pop("tags", None)
                if "checklist" in patch:
                    ck = patch.get("checklist")
                    if isinstance(ck, dict) and (ck.get("id") or ck.get("location")):
                        u["checklist"] = {
                            k: ck.get(k) for k in ("id", "location", "locationId", "state", "county",
                                                   "locationTags", "date", "time", "lat", "lon", "protocol")
                        }
                        u["checklistId"] = ck.get("id") or ""
                    elif ck is None:
                        u.pop("checklist", None)
                        u.pop("checklistId", None)
                u["updatedAt"] = now
                if u.get("species") or u.get("notes") or u.get("checklist") or u.get("checklistId") or u.get("extraSpecies") or u.get("tags"):
                    STORE.review["units"][unit_id] = u
                else:
                    STORE.review["units"].pop(unit_id, None)
                changed = True
            def apply_photo_patch(photo_id, patch):
                p = dict(STORE.review["photos"].get(photo_id, {}))
                if "rating" in patch:
                    try:
                        r = int(patch.get("rating") or 0)
                    except Exception:
                        r = 0
                    p["rating"] = max(0, min(5, r))
                if "decision" in patch:
                    d = str(patch.get("decision") or "")
                    if d not in ("", "pick", "reject"):
                        d = ""
                    p["decision"] = d
                for k in ("species", "sci", "confidence"):
                    if k in patch:
                        val = str(patch.get(k) or "").strip()[:160]
                        if val:
                            p[k] = val
                        else:
                            p.pop(k, None)
                if "notes" in patch:
                    val = str(patch.get("notes") or "")[:5000]
                    if val:
                        p["notes"] = val
                    else:
                        p.pop("notes", None)
                if "extraSpecies" in patch:
                    ex = clean_extra_species(patch.get("extraSpecies"), STORE.ebird.get("species") or {})
                    if ex:
                        p["extraSpecies"] = ex
                    else:
                        p.pop("extraSpecies", None)
                if "tags" in patch:
                    tg = clean_tags(patch.get("tags"))
                    if tg:
                        p["tags"] = tg
                        remember_tags(tg)
                    else:
                        p.pop("tags", None)
                if "nonBird" in patch:
                    if patch.get("nonBird"):
                        p["nonBird"] = True
                        for k in ("species", "sci", "confidence"):
                            p.pop(k, None)
                    else:
                        p.pop("nonBird", None)
                if any(k != "updatedAt" for k in p):
                    p["updatedAt"] = now
                    STORE.review["photos"][photo_id] = p
                else:
                    STORE.review["photos"].pop(photo_id, None)

            photo_id = body.get("photoId")
            if photo_id:
                apply_photo_patch(photo_id, body.get("patch") or {})
                changed = True
            batch = body.get("photos")
            if isinstance(batch, list):
                for item in batch:
                    if isinstance(item, dict) and item.get("photoId"):
                        apply_photo_patch(item["photoId"], item.get("patch") or {})
                        changed = True
            if changed:
                STORE.save_review()
            self.send_json({"ok": True})

    def handle_import(self, body):
        with STORE.lock:
            STORE.reload()
            incoming = body if isinstance(body, dict) else {}
            inc_u = incoming.get("units") if isinstance(incoming.get("units"), dict) else {}
            inc_p = incoming.get("photos") if isinstance(incoming.get("photos"), dict) else {}
            STORE.review["units"].update(inc_u)
            STORE.review["photos"].update(inc_p)
            STORE.save_review()
            self.send_json({"ok": True, "unitsImported": len(inc_u), "photosImported": len(inc_p)})

    def handle_ebird_upload(self, query):
        q = urllib.parse.parse_qs(query)
        name = Path((q.get("name") or ["MyEBirdData.csv"])[0]).name
        ext = os.path.splitext(name)[1].lower()
        if ext not in (".csv", ".zip"):
            self.send_json({"ok": False, "error": "Upload the eBird MyEBirdData .csv or an ebird_*.zip export."}, 400)
            return
        try:
            n = int(self.headers.get("Content-Length") or 0)
        except Exception:
            n = 0
        raw = self.rfile.read(n) if n > 0 else b""
        if not raw:
            self.send_json({"ok": False, "error": "Empty file."}, 400)
            return
        if len(raw) > 80_000_000:
            self.send_json({"ok": False, "error": "File larger than 80 MB."}, 400)
            return
        safe = re.sub(r"[^A-Za-z0-9._ -]+", "_", name).strip(" ._-") or ("MyEBirdData" + ext)
        upload_dir = ROOT_DATA / "ebird_uploads"
        upload_dir.mkdir(parents=True, exist_ok=True)
        dst = upload_dir / safe
        dst.write_bytes(raw)
        r = subprocess.run([sys.executable, str(PIPELINE), "ebird", "--source", str(dst)],
                           capture_output=True, text=True)
        if r.returncode != 0:
            try:
                dst.unlink()
            except OSError:
                pass
            self.send_json({
                "ok": False,
                "error": (r.stderr or r.stdout or "Could not import that eBird file").strip()[-400:],
            }, 400)
            return
        subprocess.run([sys.executable, str(PIPELINE), "match"], capture_output=True, text=True)
        subprocess.run([sys.executable, str(PIPELINE), "tag"], capture_output=True, text=True)
        STORE.reload(force=True)
        eb = read_json(EBIRD_FILE, {}) or {}
        checklists = eb.get("checklists") or {}
        latest = max((c.get("date") or "" for c in checklists.values()), default="")
        self.send_json({
            "ok": True,
            "source": safe,
            "rows": eb.get("rows", 0),
            "checklists": len(checklists),
            "species": len(eb.get("species") or {}),
            "latestChecklist": latest,
            "units": len(STORE.work.get("units", [])),
            "output": (r.stdout or "").strip()[-1000:],
        })

    def handle_tag(self, body):
        args = [sys.executable, str(PIPELINE), "tag"]
        if body.get("includeSuggested"):
            args.append("--include-suggested")
        r = subprocess.run(args, capture_output=True, text=True)
        out = (r.stdout or "").strip()
        err = (r.stderr or "").strip()
        summary = None
        try:
            summary = json.loads(out[out.index("{"):])
        except Exception:
            summary = None
        self.send_json({
            "ok": r.returncode == 0,
            "summary": summary,
            "output": out[-4000:],
            "stderr": err[-2000:],
        })

    def handle_shot_upload(self, query):
        q = urllib.parse.parse_qs(query)
        name = Path((q.get("name") or ["checklist.png"])[0]).name
        ext = os.path.splitext(name)[1].lower()
        if ext not in SHOT_EXTS:
            self.send_json({"ok": False, "error": "Unsupported image type (use PNG, JPEG, HEIC or TIFF)"}, 400)
            return
        try:
            n = int(self.headers.get("Content-Length") or 0)
        except Exception:
            n = 0
        raw = self.rfile.read(n) if n > 0 else b""
        if not raw:
            self.send_json({"ok": False, "error": "Empty image"}, 400)
            return
        if len(raw) > 40_000_000:
            self.send_json({"ok": False, "error": "Image larger than 40 MB"}, 400)
            return
        safe = re.sub(r"[^A-Za-z0-9._-]+", "_", name).strip("_") or ("checklist" + ext)
        saved = time.strftime("%Y%m%d-%H%M%S") + "_" + safe
        dst = shot_dir() / saved
        dst.write_bytes(raw)
        r = subprocess.run([sys.executable, str(PIPELINE), "screenshots", "--quiet"],
                           capture_output=True, text=True)
        entry = None
        for e in shot_store().get("checklists", {}).values():
            if e.get("sourceFile") == saved:
                entry = e
                break
        if not entry:
            try:
                dst.unlink()
            except OSError:
                pass
            self.send_json({"ok": False, "error": "OCR failed to read the screenshot",
                            "detail": (r.stderr or r.stdout or "")[-400:]}, 500)
            return
        self.send_json({"ok": True, "entry": public_shot(entry)})

    def handle_shot_save(self, body):
        st = shot_store()
        entries = st["checklists"]
        src = body.get("file") or body.get("id") or ""
        eid = None
        entry = None
        for k, e in entries.items():
            if k == src or e.get("sourceFile") == src:
                eid, entry = k, e
                break
        if entry is None:
            self.send_json({"ok": False, "error": "Screenshot checklist not found"}, 404)
            return
        loc = str(body.get("location") or "").strip()
        date = str(body.get("date") or "").strip()
        time_str = str(body.get("time") or "").strip()
        if not re.match(r"^20\d{2}-\d{2}-\d{2}$", date):
            self.send_json({"ok": False, "error": "Enter a date (YYYY-MM-DD)"}, 400)
            return
        try:
            time.strptime(date, "%Y-%m-%d")
        except Exception:
            self.send_json({"ok": False, "error": "Invalid date"}, 400)
            return
        if time_str:
            m = re.match(r"^([01]?\d|2[0-3]):([0-5]\d)$", time_str)
            if not m:
                self.send_json({"ok": False, "error": "Time must be HH:MM (24h) or blank"}, 400)
                return
            time_str = "%02d:%s" % (int(m.group(1)), m.group(2))
        eb = read_json(EBIRD_FILE, {"species": {}, "checklists": {}}) or {}
        known = {}
        for nm, info in (eb.get("species") or {}).items():
            known[nm.lower()] = (nm, info.get("sci", "") if isinstance(info, dict) else str(info),
                                 info.get("taxon", 0) if isinstance(info, dict) else 0)
        old_species = {}
        for s in entry.get("species") or []:
            old_species[(s.get("common") or "").lower()] = s
        sp_out = []
        seen = set()
        for s in (body.get("species") or []):
            if isinstance(s, dict):
                common = str(s.get("common") or "").strip()
                count = s.get("count")
            else:
                common = str(s).strip()
                count = None
            if not common or common.lower() in seen:
                continue
            seen.add(common.lower())
            if isinstance(count, str):
                count = count.strip()
                if count.isdigit():
                    count = int(count)
                elif count.lower() == "x":
                    count = "X"
                elif count == "":
                    count = None
                else:
                    count = None
            k = known.get(common.lower())
            if k:
                disp, sci, taxon = k
                common = disp
            else:
                old = old_species.get(common.lower(), {})
                sci = old.get("sci", "")
                taxon = old.get("taxon", 0) or 0
            sp_out.append({"common": common, "sci": sci, "count": count, "taxon": taxon})
        if not sp_out:
            self.send_json({"ok": False, "error": "Add at least one species (one per line)"}, 400)
            return
        sp_out.sort(key=lambda s: (s.get("taxon") or 0, s["common"].lower()))
        loc_id, lat, lon = resolve_location(loc, eb)
        entry.update({
            "location": loc, "locationId": loc_id, "lat": lat, "lon": lon,
            "date": date, "time": time_str, "timeMissing": not bool(time_str),
            "species": sp_out, "warnings": [], "unparsed": [], "reviewed": True,
            "dateSource": "edited", "updatedAt": time.strftime("%Y-%m-%dT%H:%M:%S"),
        })
        write_json(SHOT_DATA, st)
        subprocess.run([sys.executable, str(PIPELINE), "match"], capture_output=True, text=True)
        subprocess.run([sys.executable, str(PIPELINE), "tag"], capture_output=True, text=True)
        STORE.reload(force=True)
        matched = sum(1 for u in STORE.work.get("units", []) if (u.get("checklist") or {}).get("id") == eid)
        self.send_json({"ok": True, "entry": public_shot(entry), "matchedUnits": matched})

    def handle_shot_delete(self, body):
        st = shot_store()
        entries = st["checklists"]
        src = body.get("file") or body.get("id") or ""
        removed = None
        for k, e in list(entries.items()):
            if k == src or e.get("sourceFile") == src:
                removed = entries.pop(k)
                break
        if removed is None:
            self.send_json({"ok": False, "error": "Not found"}, 404)
            return
        write_json(SHOT_DATA, st)
        fname = Path(removed.get("sourceFile") or "").name
        f = shot_dir() / fname
        if fname and f.is_file():
            try:
                f.unlink()
            except OSError:
                pass
        subprocess.run([sys.executable, str(PIPELINE), "match"], capture_output=True, text=True)
        subprocess.run([sys.executable, str(PIPELINE), "tag"], capture_output=True, text=True)
        STORE.reload(force=True)
        self.send_json({"ok": True})

    def handle_check(self):
        r = subprocess.run([sys.executable, str(PIPELINE), "check"], capture_output=True, text=True)
        out = (r.stdout or "").strip()
        err = (r.stderr or "").strip()
        summary = read_json(DATA / "last_check.json")
        STORE.reload(force=True)
        self.send_json({
            "ok": r.returncode == 0,
            "summary": summary,
            "output": out[-4000:],
            "stderr": err[-2000:],
        })


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=CONFIG.get("port", 8765))
    ap.add_argument("--host", default="127.0.0.1")
    args = ap.parse_args()
    if not (DATA / "work.json").exists():
        print("No data yet. Run: python3 tools/pipeline.py ebird && python3 tools/pipeline.py scan "
              "&& python3 tools/pipeline.py match && python3 tools/pipeline.py thumbs", file=sys.stderr)
    httpd = ThreadingHTTPServer((args.host, args.port), Handler)
    actual_port = httpd.server_address[1]
    url = f"http://{args.host}:{actual_port}/"
    pid_path = ROOT_DATA / "server.pid"
    try:
        ROOT_DATA.mkdir(parents=True, exist_ok=True)
        pid_path.write_text(str(os.getpid()))
    except Exception:
        pid_path = None

    def _stop(_signum, _frame):
        raise KeyboardInterrupt()

    try:
        signal.signal(signal.SIGTERM, _stop)
    except Exception:
        pass
    print(f"RevyBirdr Bird Tagger running at {url}  (Ctrl+C or ./stop.sh to stop)", flush=True)
    if (DATA != ROOT_DATA):
        print(f"Active library: {(pipeline_module().current_library() or {}).get('path', str(DATA))}", flush=True)
    if args.port == 0:
        print(f"READY {url}", flush=True)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\nstopped")
    finally:
        if pid_path is not None:
            try:
                if pid_path.exists() and pid_path.read_text().strip() == str(os.getpid()):
                    pid_path.unlink()
            except Exception:
                pass


if __name__ == "__main__":
    main()
