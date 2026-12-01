# Layerlog

A self-hosted print history for Klipper printers. Layerlog connects to each printer's
Moonraker and keeps a permanent record of every print: the exact G-code, the slicer
settings, the filament and spool it used, the timelapse, a photo of the finished print,
and the original and edited model files it came from.

![Dashboard](docs/dashboard.jpg)

## What it records

For every print on every printer:

| | |
|---|---|
| **G-code archive** | A compressed copy of the exact file, grabbed from Moonraker as the print starts. Deleting or re-slicing the file later doesn't matter. Identical files are stored once. |
| **Print settings** | The full OrcaSlicer / Bambu Studio / PrusaSlicer / SuperSlicer config embedded in the G-code, plus a readable summary: layer height, walls, infill, speeds, temperatures, supports, brim and profiles. |
| **Compare** | A side-by-side diff of the settings of any two prints, useful for "what did I change between the failed one and the good one?". |
| **Filament** | Material, color, brand and grams used for each extruder, from the slicer. Usage is scaled to what was actually extruded, so a print cancelled at 40% counts 40%. If you use **Spoolman** through Moonraker, the active spool is attached too, with its vendor, color, remaining weight and price. |
| **Cost** | Material cost from the slicer's filament cost or the Spoolman spool price. |
| **Timelapse** | The video and preview frame from [moonraker-timelapse](https://github.com/mainsail-crew/moonraker-timelapse), copied once rendering finishes. |
| **Finish snapshot** | A webcam still taken when the print ends. |
| **Models** | Projects hold the **original** files (STL/3MF/OBJ/STEP as downloaded) and your **edited** versions (saved OrcaSlicer 3MF projects), with version history and a 3D preview in the browser. Prints are linked to the project, and to the version that existed when they started. |
| **Your notes** | Good/failed override, failure reason, 1–5 star rating, tags, free-form notes and photos. |
| **Live status** | Progress, layer, ETA and temperatures for every printer, updated in real time. |
| **Statistics** | Prints per month, success rate, hours, filament by material, the colors you use, when you start prints, why prints fail. |
| **Reprint** | Send the archived G-code back to the same printer or another one, and optionally start it. |

When you add a printer, Layerlog imports everything Moonraker's history already knows. That
includes G-code files and timelapses that still exist on the printer.

| Print detail | Settings diff |
|---|---|
| ![Print](docs/print.jpg) | ![Compare](docs/compare.jpg) |
| **Project with 3D preview** | **Statistics** |
| ![Project](docs/project.jpg) | ![Stats](docs/stats.jpg) |

## Quick start (Docker)

From this folder:

```bash
docker compose up -d --build
```

Open `http://<your-server>:8000`, go to **Printers → Add printer**, and enter the
Moonraker address: `192.168.1.50`, `voron.local` or `http://192.168.1.50:7125`. **Test**
checks the connection and warns you if something is missing.

`docker-compose.yml` mounts two folders:

- `./data` → `/data`. This holds the database and every archived file. **Back it up.**
- `./inbox` → `/inbox` (read-only). Point this at the folder where you save OrcaSlicer
  projects. See [Model files and the inbox](#model-files-and-the-inbox).

The image is built from multi-arch base images with no compiled dependencies, so it should
build on arm64 (for example a Raspberry Pi 4/5 with a 64-bit OS) as well as amd64. So far it
has only been tested on amd64. It doesn't have to run on the printer's own Pi. Any machine
on your network works.

### Printer requirements

- **Moonraker's `[history]` component** must be enabled. It is on every standard
  Mainsail/Fluidd/KIAUH install. Layerlog records prints from it.
- **Authorization:** if `moonraker.conf` has an `[authorization]` section, either add the
  Docker host's IP/subnet to `trusted_clients`, or create an API key (Mainsail →
  Settings → Authorization, or `GET /access/api_key`) and paste it into the printer form.
- **Optional:** `moonraker-timelapse` for timelapses, `[spoolman]` for spool tracking,
  a webcam configured in Moonraker for finish snapshots, and `[exclude_object]` in Klipper
  so object names get recorded.
- **Hostnames:** the container can't usually resolve `.local` (mDNS) names. Use the
  printer's IP, or uncomment `network_mode: host` in the compose file.

## Using it with OrcaSlicer

You don't need to change how you print. Keep sending jobs from OrcaSlicer to Moonraker
the normal way. Layerlog doesn't sit in between. A few settings make the records richer:

1. **Keep the model name in the output filename.** The default filename format,
   `{input_filename_base}…`, is what lets prints be matched to project files.
2. **Turn on "Label objects"** (Process → Others) with `[exclude_object]` in Klipper. Object
   names are stored with each print and also help with matching.
3. **Save your projects into the inbox folder** (below). Each save becomes a new version of
   the "edited" file, and each print links to the version that was current when it started.

Slicer settings come from the G-code itself, which already contains Orca's full config.
That means settings are recorded even if you never save the project.

## Model files and the inbox

Set `LAYERLOG_INBOX_DIR` (the compose file sets `/inbox`) and Layerlog scans that folder
every 30 seconds. Files are never modified or deleted there.

```
inbox/
├── Benchy/                     → project "Benchy"
│   ├── originals/3DBenchy.stl  → original   (folders named originals/, source/, downloads/)
│   └── benchy.3mf              → edited     (3MF projects default to edited)
├── Voron_Cube/
│   ├── cube.stl                → original   (meshes default to original)
│   └── edited/cube_v2.stl      → edited     (folders named edited/, modified/, remix/)
└── clip.3mf                    → project "clip" (loose files get a project of their own)
```

- A changed file with the same name becomes **version 2, 3…**. Older versions are kept.
- You can also create projects and upload files in the web UI, change a file's role, and
  link or unlink prints by hand. Manual links are never overridden.
- **Auto-linking** compares the G-code name with trailing `_PLA_1h2m`-style segments
  removed, plus the object names, against project names, file names and the objects inside
  each 3MF. Use **Printers → Re-match prints to projects** after reorganising.

## Configuration

All optional, set as environment variables:

| Variable | Default | |
|---|---|---|
| `LAYERLOG_DATA_DIR` | `/data` | Database and archived files |
| `LAYERLOG_INBOX_DIR` | (unset) | Folder to watch for model files |
| `LAYERLOG_INBOX_SCAN_INTERVAL` | `30` | Seconds between inbox scans |
| `LAYERLOG_USERNAME` / `LAYERLOG_PASSWORD` | (unset) | Set both to require a login (HTTP basic auth). Put Layerlog behind HTTPS if it's reachable from outside your LAN. |
| `LAYERLOG_TIMELAPSE_WAIT_MINUTES` | `30` | How long to wait for a timelapse to finish rendering after a print |
| `LAYERLOG_PORT` | `8000` | Listen port inside the container |
| `LAYERLOG_LOG_LEVEL` | `INFO` | `DEBUG` for troubleshooting |

Per-printer options (G-code archiving, timelapses, snapshots, a custom snapshot URL) are in
the printer's settings in the UI.

## Data and storage

- Everything lives under the data directory: `layerlog.db` (SQLite) and `blobs/`
  (content-addressed files). Stop the container and copy the folder to back it up.
- G-code is stored gzip-compressed, usually 4–6× smaller. Files are deduplicated by
  content, so reprinting the same file costs nothing.
- Deleting a print, project or file removes stored data that nothing else uses.
- The REST API is documented at `/api/docs`.

## Development

Backend (Python 3.11+, FastAPI, SQLAlchemy/SQLite):

```bash
cd backend
python -m venv .venv && . .venv/bin/activate
pip install -e '.[dev]'
pytest                                   # unit + end-to-end tests against a simulated Moonraker
LAYERLOG_DATA_DIR=./dev-data uvicorn layerlog.main:create_app --factory --reload
```

Frontend (React + Vite + three.js):

```bash
cd frontend
npm install
npm run dev        # proxies /api to http://127.0.0.1:8000
npm run build
```

**Try it without a printer:** `python -m devtools.demo` (from `backend/`, after
`npm run build`) starts three simulated Moonraker printers with a few months of history,
an inbox with sample projects, and one printer mid-print, at http://127.0.0.1:8000.
`devtools/fake_moonraker.py` implements the parts of Moonraker that Layerlog uses, and the
tests use it too.

### How it works

```
Moonraker ──websocket── PrinterConnection ──► JobService ──► SQLite + blob store
 (per printer)           live status,          archive G-code, parse settings & thumbnails,
                         notify_history_changed, filament/Spoolman, snapshot, timelapse,
                         timelapse & spool events auto-link to projects
inbox/ ──scan──► ProjectService (3MF parsing, versions, 3MF→STL preview)
Browser ◄── REST + Server-Sent Events ── FastAPI
```

- One websocket per printer, with automatic reconnects. On every (re)connect Layerlog
  re-syncs Moonraker's history, so prints that finished while it was down are caught up.
- Timelapses are matched by moonraker-timelapse's naming
  (`timelapse_<file>_<date>.mp4`) and the file time. A render-complete event triggers the
  check immediately, and a poll is the fallback.

## Limitations

- Klipper/Moonraker printers only. Bambu Lab, OctoPrint and PrusaLink are not supported yet.
- Cura's settings block isn't fully parsed: you get the basics from its header.
- The cost has no currency. It uses whatever unit your slicer or Spoolman prices are in.
