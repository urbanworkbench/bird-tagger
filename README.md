# RevyBirdr Bird Tagger

![RevyBirdr Bird Tagger](social-preview.png)

A local, non-destructive bird photo workflow for people who use eBird checklists: match bursts of photos to your checklists, confirm species quickly, cull and rank your keepers, then write tagged copies, XMP sidecars and a CSV catalog — leaving the original photos untouched.

Everything runs on your Mac. There is no account, no cloud service and no external package to install: the backend is Python 3 plus one small Swift helper (ImageIO / Vision), and the UI is a local web app bound to `127.0.0.1`.

## Highlights

- **Folder-first libraries** — each photo folder has its own review state, cache and outputs; switch between folders without mixing confirmations or tagged files.
- **eBird checklist matching** — matches bursts of photos to checklists by date, time and GPS, using your eBird `MyEBirdData` export. Import the newest export automatically from `~/Downloads`, upload a CSV/ZIP in the app, or use a checklist screenshot (read locally with macOS Vision OCR).
- **Fast identification** — candidate species from the matched checklist, filename hints, fuzzy species search, confidence, notes, per-photo species overrides for mixed bursts, multiple extra species tags per photo, free-form **photo tags** with autocomplete, and a “not a bird” flag.
- **Culling tools** — star ratings, Pick/Reject, filters, a lightbox with keyboard shortcuts, side-by-side comparison, and a per-species Shortlist scored from technical sharpness/exposure/resolution plus your stars.
- **Non-destructive tagging** — writes JPEG copies with embedded XMP keywords and captions, XMP sidecars and a full `catalog.csv`. Existing ON1/Lightroom keywords, EXIF/IPTC data and ratings are preserved.
- **Rich keywords** — species common and scientific names, extra species, capture date, checklist location, eBird checklist ID, and automatic location tags (country, state/province, region, city).
- **GPS for missing camera location** — if the original photo has no embedded GPS, the tagged copy gets the checklist location's GPS; camera GPS is never overwritten.
- **Tagged status on screen** — green `✓ Tagged` badges, amber update needed markers, `Not written` indicators, a tagged photo count, and Tagged / Not written filters.
- **Local and private** — the server listens only on `127.0.0.1`; photos, checklists and metadata never leave your Mac.

## Screenshots

Screenshots use a small demo library with sample birds, generic places and demo eBird IDs.

| Identify | Burst detail |
| --- | --- |
| ![Identify view](screenshots/identify.jpg) | ![Burst detail](screenshots/burst-detail.jpg) |
| **Lightbox / keywords** | **Rank** |
| ![Lightbox keywords](screenshots/keywords.jpg) | ![Rank view](screenshots/rank.jpg) |

![Shortlist](screenshots/shortlist.jpg)

## Requirements

- macOS (uses ImageIO, Vision and the native folder chooser)
- Python 3
- Xcode command-line tools (`swiftc`) so the small `tools/birdmeta.swift` helper can build on first run

No `pip`, `npm` or Homebrew packages are required.

## Quick start

From this folder in Terminal:

```bash
./start.sh
```

That builds the Swift helper if needed, performs first-time setup, starts the server in the background (default <http://127.0.0.1:8765/>) and opens the app. Stop it with `./stop.sh`.

You can also double-click **Check Bird Photos.command** in Finder or run `./check.sh` — the one-step checker for the daily workflow.

On first open, the **Photo folders** dialog asks you to choose:

- **Untagged photos folder** — the folder holding your original/exported photos (for example your ON1 export folder). Originals are never modified.
- **Tagged photos & catalog folder** — where `tagged/`, `sidecars/` and `catalog.csv` are written. It defaults to the library's own output folder; **Choose output folder…** sets any folder you like (it must be outside the photos folder).

Recent photo folders are remembered for quick switching. You can reopen this dialog any time from **Change folder…**.

### eBird data

Bird Tagger matches against your own eBird checklists. Provide them in any of these ways:

- Download `MyEBirdData.csv` from eBird (or the `ebird_*.zip` export) into `~/Downloads` and run the checker — the newest file is imported automatically.
- Click **Upload eBird data…** in Identify and pick a `MyEBirdData.csv` or `ebird_*.zip`; it is stored under `data/ebird_uploads/`, imported into the shared cache (`data/ebird.json`), and matching is refreshed.
- Or add a checklist screenshot in Identify (or drop images into the library's `checklist_shots/` folder). macOS OCR reads it locally and you can correct the parsed location, date, time and species before saving.

## Mac app

`mac/` holds a small native Swift wrapper (AppKit + WKWebView) that runs the same web app in its own window and starts the local Python server automatically:

```bash
bash mac/build.sh          # builds mac/build/RevyBirdr Bird Tagger.app
```

Drag the built app to Applications if you like. On first launch it copies the web UI and tools into `~/Library/Application Support/RevyBirdr Bird Tagger` and keeps all app data there (libraries, `config.json`, eBird uploads, tagged outputs and caches), so rebuilding the app doesn't erase your library. It opens the Photo folders dialog for choosing the untagged photos folder and tagged output folder, and supports file pickers for checklist screenshots / eBird uploads and native save panels for CSV/JSON exports.

The Mac app needs macOS 13+, Xcode command-line tools and Python 3 available on the Mac (`/usr/bin/python3` from the command-line tools works). The build is ad-hoc signed for running on this Mac; distributing it to other Macs would need a Developer ID signature and notarisation, and if you want it to work without Python installed you'd need to bundle a Python runtime. The `start.sh` / `check.sh` scripts remain the simplest way to run it from source.

## Everyday workflow

1. Submit your checklist in eBird, cull/edit in your editor, and export keepers to your chosen photos folder.
2. Run **Check Bird Photos.command** / `./check.sh`, or click **Check new photos** in the app. It scans new or changed photos, matches bursts, carries earlier confirmations forward, builds thumbnails for new photos and updates tagged copies.
3. In **Identify**, confirm species. Suggested species come from single-species checklists or filename hints; all checklist candidates are selectable, and mixed bursts can be handled per photo or by selection.
4. In **Rank**, rate, pick/reject and compare photos. **Shortlist** proposes the top photos per species as a starting point.
5. Click **Write tagged copies…** (or let the checker do it) to refresh `tagged/`, `sidecars/` and `catalog.csv`.

### Identify

- Bursts are consecutive photos within 120 seconds and nearby GPS (configurable).
- The checklist match block shows the matched checklist, match quality and — if available — other fitting checklists to switch to.
- Use **Whole burst** or **Selection/This photo only** scope to set species, confidence, notes, extra species tags and the non-bird flag for one photo or many.
- Mixed-species bursts: set per-photo overrides; the burst card lists the species counts (e.g. `Bufflehead ×4`, `Goldeneye ×2`, `Non-bird ×1`).
- **Additional species tags** add extra common and scientific names as keywords for a photo or the whole burst.
- **Photo tags** add free-form keywords such as `river`, `ice`, `mountain`, `lake`, `forest`, `winter` or `snow` — separately from species tags. Type comma-separated words and press Enter/comma (or **Add tags**) to add chips; tags are trimmed, lower-cased and de-duplicated, and suggestions autocomplete from tags you have used before, ranked by how often you use them. They save in Whole burst scope with **Confirm & next**, or in Selection/This photo scope for the ticked photos, and appear in the XMP keywords, sidecar, `catalog.csv` (`tags` column), lightbox preview and Identify/Rank search.
- **Not a bird**: marked non-bird photos are skipped in Shortlist and exported only when they have notes or photo tags (then tagged as `Non-bird`, with any photo tags written as keywords). If notes and tags are both removed, any earlier tagged copy is removed on the next tagging run.

### Rank and Shortlist

- Click a thumbnail for the lightbox: `←`/`→` browse, `1`–`5` stars, `0` clear, `P` pick, `X` reject, `U` clear, `N` not a bird, `C` compare, `Esc` close.
- Technical score `T` is a local sharpness/exposure/resolution heuristic (0–100), not a visual identification.
- Shortlist ranks each species by `0.4 × technical score + 12 × stars + 30 for Pick − 45 for Reject`.

## Output files

In the active library's tagged output folder (by default `libraries/<library-id>/output/`, or your chosen custom folder):

- `tagged/<same relative path>` — JPEG copies with an embedded XMP packet (lossless APP1 insertion; existing EXIF/IPTC/XMP keywords kept, keywords merged, caption/rating/decision updated). TIFFs and other non-JPEG files are copied byte-for-byte and rely on the sidecar.
- `sidecars/<same relative path>.xmp` — XMP sidecar per tagged photo.
- `catalog.csv` — catalog of every photo in the library with captured time, species, scientific name, extra species, photo tags, confidence, checklist ID/location/location tags/date/time, effective GPS (`lat`/`lon` + `gpsSource`), match quality, technical score, rating, decision, notes and output paths.

Keywords written: species common name, scientific name, extra species names, photo tags, checklist date, checklist location, automatic location tags (country, state/province, region, city), and `eBird <Submission ID>` when the checklist comes from eBird. The caption includes species, scientific name, location, date, eBird ID and your notes. Existing ON1/XMP keywords are merged, not replaced.

**GPS:** if the original has no embedded camera GPS and the selected checklist has coordinates, the tagged JPEG copy gets a real EXIF GPS tag for the checklist location (plus XMP GPS fields and the sidecar). Photos with camera GPS are never changed.

**Apple Photos:** in testing with Photos 12, embedded XMP keywords on imported tagged copies were read and kept; the sidecar and CSV remain as fallbacks for other apps.

**Incremental output:** **Write tagged copies** checks every confirmed photo but only rewrites copies whose XMP would change, whose copy is missing or older than the original, or when forced. Unchanged photos are reported as `unchanged`. `catalog.csv` is rebuilt each run.

**On-screen status:** photos with a tagged copy show `✓ Tagged`; stale copies (source newer or review edited since writing) show amber update markers; confirmed photos not yet output show `Not written`. The header counts tagged photos, and Identify/Rank include **Tagged** and **Not written** filters.

## Libraries, storage and settings

Each photo folder is a library stored by default under `libraries/<library-id>/`:

- `library.json` — folder path, name, optional custom `outputDir`
- `data/` — `photos.json`, `work.json`, `scores.json`, `review.json`, `last_check.json`, `screenshot_checklists.json`, optional `overrides.json`
- `cache/` — thumbnails and on-demand previews (safe to delete; rebuilt)
- `checklist_shots/` — checklist screenshots for this library
- `output/` — default tagged outputs (tagged/, sidecars/, catalog.csv)

Shared at the project root:

- `data/ebird.json` — shared eBird checklists/species cache for all libraries
- `data/ebird_uploads/` — files uploaded through **Upload eBird data…**
- `data/libraries.json` — remembered recent folders and the active library
- `data/server.pid`, `data/server.log` — background server state and log

`config.json` holds defaults and matching thresholds: `incomingDir` (default folder for the first library), `ebirdDir` (`~/Downloads`), `port` (8765), `burstGapSeconds` (120), `burstLocationJumpMeters` (800), `checklistWindowMinutes` (240), `gpsRadiusKm` (8), `thumbSize` (480), `previewSize` (1600).

## Matching notes

- **Capture time**: EXIF `DateTimeOriginal` is primary; filenames like `261104_075710__B048209.jpg` (`YYMMDD_HHMMSS`) are used if EXIF is missing, and a filename time over 24 h away from EXIF wins. Edited copies with the same camera code inherit sibling time/GPS when an editor strips or shifts them.
- **Time zones**: camera clock offsets and time-zone hypotheses are tested when matching. Inferred-clock matches are flagged in the UI.
- **Checklists**: eBird and screenshot checklists both compete on date/time/location fit; an exact tie prefers eBird. Other fitting checklists stay selectable in the burst dialog.
- **New days without a checklist match**: bursts get candidates from filename hints and nearby/recent known eBird locations (within 25 km), plus an editable location label. Tags then include species, date and location but no eBird ID until a newer export arrives.
- **Manual overrides**: `libraries/<library-id>/data/overrides.json` can set a photo's `time`, `offsetMinutes` or `gps` if needed; re-run `match` afterwards.
- **Location tags**: country/state come from eBird `State/Province`, region from `County`, and city from curated place names (with county/nearest known place fallback). Unknown cities are omitted rather than guessed.

## Command line

The web UI covers the workflow, but the pipeline can also be run directly. Commands act on the active library unless `--library <id-or-folder>` is given:

```bash
python3 tools/pipeline.py ebird                 # import newest eBird export found in config ebirdDir
python3 tools/pipeline.py ebird --source FILE   # import a specific CSV or ZIP
python3 tools/pipeline.py scan                  # scan the active library's photos folder
python3 tools/pipeline.py match                 # group bursts and match checklists
python3 tools/pipeline.py thumbs                # build thumbnails and technical scores
python3 tools/pipeline.py tag                   # write tagged copies, sidecars and catalog
python3 tools/pipeline.py check                 # eBird + screenshots + scan + match + thumbs + tag
python3 tools/pipeline.py screenshots           # OCR checklist screenshots in the library folder
python3 tools/pipeline.py status                # show counts for the active library
```

Useful flags: `--library "<folder or id>"` (before the command), `tag --include-suggested`, `tag --dry-run`, `tag --force`, `check --ebird <file>`, `check --force-ebird`, `check --no-tag`, `thumbs --jobs N`.

## Troubleshooting

- **Saves fail or photos look blank/missing**: the local server is not running. The page shows an offline banner and queues rating/confirmation changes in browser storage (`bird-review-pending-v1`); start the server with `Check Bird Photos.command` or `./start.sh`, then click **Retry / reload**. `./stop.sh` stops it; `data/server.log` has startup errors.
- **OCR fails on a checklist screenshot**: Vision OCR is used through the local server; run the app/checker from Terminal (not a restricted sandbox) and try a clear, upright screenshot.
- **Leftover tagged copies**: a non-bird photo with neither notes nor photo tags is skipped on tagging and stale copies are removed automatically; confirmed photos keep their tagged copy until re-tagged. Changing the output folder to a non-empty folder leaves older outputs where they are — copy or clear them yourself if needed.
- **Folder not found**: the photos folder may be on a disconnected drive; reconnect it or choose another folder from **Change folder…**.

## Sharing

The project is self-contained apart from macOS/Python/Xcode command-line tools. `.gitignore` excludes personal data (`data/`, `libraries/`, `cache/`, `output/`, `checklist_shots/`, `tools/bin/`, `mac/build/`), so a repository or zip can be shared without your photos or eBird checklists. The first run builds `tools/bin/birdmeta` and asks each user to choose their own photos and tagged-output folders and import their own eBird export.

To build the double-clickable Mac app, run `bash mac/build.sh` (see **Mac app** above). The wrapper runs the same local server and web UI; sharing the built `.app` with other Macs still requires macOS 13+, Python 3, and Developer ID signing + notarisation for a smooth Gatekeeper experience. Windows and Linux would require porting the Swift helpers and folder chooser.

To set the GitHub social preview image, upload [`social-preview.png`](social-preview.png) in the repository's **Settings → Social preview** (it is also shown at the top of this README). The design source is [`social-preview.html`](social-preview.html).

The repository root is also a ready GitHub Pages landing page ([`index.html`](index.html), [`site.css`](site.css)) with links to the Bird Tagger repository, RevyBirdr, Colophon and the GPX heat map. To publish it, open the repository's **Settings → Pages**, choose **Deploy from a branch**, branch `main`, folder `/ (root)`, and save; it will be served at <https://urbanworkbench.github.io/bird-tagger/>.

## Project files

- `app/` — web UI (`index.html`, `app.css`, `app.js`, light/dark RevyBirdr logos)
- `tools/pipeline.py` — eBird import, scanning, burst/checklist matching, thumbnails/scores, tagging/catalog, screenshots OCR, library management
- `tools/birdmeta.swift` + `tools/bin/birdmeta` — Swift/ImageIO metadata reader, thumbnailer/metrics, lossless JPEG XMP writer, Vision OCR (built automatically when needed)
- `tools/serve.py` — local HTTP server and review API (127.0.0.1 only)
- `mac/` — native Mac app wrapper (`build.sh`, `Info.plist`, `Sources/`, icon tools)
- `index.html`, `site.css`, `assets/`, `screenshots/`, `.nojekyll` — GitHub Pages landing page and its images
- `social-preview.png`, `social-preview.html` — GitHub social preview image and its HTML source
- `start.sh` / `check.sh` / `stop.sh` / `Check Bird Photos.command` — background server and one-step checker scripts
- `config.json` — default paths and matching thresholds
- `.freemilk/launch.json` — Run configuration for the FreeMilk app
- `README.md` — this file

## Limits

- macOS only as shipped.
- Matching uses your own eBird export; it does not upload to eBird or fetch checklists from the internet.
- Checklist screenshot OCR is good but not perfect — review the parsed date, location and species before relying on it.
- Technical scores and Shortlist are heuristics, not identification or aesthetic judgement.
- Tagged copies are written alongside the originals; the app never modifies or deletes originals.
