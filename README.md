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
| **History across edits** | Every print of a model is kept in one timeline, split into **revisions**. Reprinting the same slice adds to the current revision; editing anything and slicing again starts a new one, which lists what changed: settings (layer height 0.2 → 0.16 mm, walls 2 → 3), the model (scaled to 110%, resized, taller, objects added or removed, a new version of the 3MF project), estimated time and filament, and which printer and spool were used. Each print page also shows the changes since the previous print of that model. See [History across edits](#history-across-edits). |
| **Compare** | A side-by-side diff of the full settings of any two prints, useful for "what did I change between the failed one and the good one?". |
| **Filament** | Material, color, brand and grams used for each extruder, from the slicer. Usage is scaled to what was actually extruded, so a print cancelled at 40% counts 40%. If you use **Spoolman** through Moonraker, the active spool is attached too, with its vendor, color, remaining weight and price. |
| **Cost** | Material cost from the slicer's filament cost or the Spoolman spool price. |
| **Timelapse** | The video and preview frame from [moonraker-timelapse](https://github.com/mainsail-crew/moonraker-timelapse), copied once rendering finishes. |
| **Finish snapshot** | A webcam still taken when the print ends. |
| **Models** | Projects hold the **original** files (STL/3MF/OBJ/STEP as downloaded) and your **edited** versions (saved OrcaSlicer 3MF projects), with version history and a 3D preview in the browser. Prints are linked to the project, and to the version that existed when they started. |
| **The 3MF behind each print, automatically** | With the [OrcaSlicer plugin](#the-orcaslicer-plugin), every slice sends the project you sliced from, and the print it produces is linked to that exact version, matched by the G-code's fingerprint. A 3MF with many objects is **stored once**: its objects are listed beneath it like files in a folder, and each one can be previewed or downloaded as an STL that's generated from the 3MF when you ask for it. |
| **Multi-part models** | A parts checklist per model, with quantities, groups and color roles. Combine separately printed pieces (a box, its lid, the hinges) into one project from the Library. Successful prints tick parts off automatically, counting every copy on the plate. A "Builds in progress" card on the dashboard shows what's left. See [Multi-part models](#multi-part-models). |
| **Auto-organize** | Suggests a folder and tags for each new model, from your keyword rules, from how you've filed similar models, and optionally from Claude reviewing its thumbnail and names (which can also propose new folders and spot duplicates). Suggestions wait for you, or confident ones are filed automatically. See [Auto-organize](#auto-organize). |
| **Library** | A file browser for everything you've printed. Folders nest as deep as you like (Functional › Electronics), and models open like folders to show their prints. Drag items onto folders or select several and move or tag them at once. Filing a model files all its prints, including future reprints, and single prints can be filed somewhere else. Tags work on prints and models and can be renamed, merged or deleted everywhere at once. See [Library](#library). |
| **Your notes** | Good/failed override, failure reason, 1–5 star rating, tags, free-form notes and photos. |
| **Live status** | Progress, layer, ETA and temperatures for every printer, updated in real time. |
| **Statistics** | Prints per month, success rate, hours, filament by material, the colors you use, when you start prints, why prints fail. |
| **Reprint** | Send the archived G-code back to the same printer or another one, and optionally start it. |

When you add a printer, Layerlog imports everything Moonraker's history already knows. That
includes G-code files and timelapses that still exist on the printer.

![Revision history of a model](docs/history.jpg)

| Library | Parts checklist |
|---|---|
| ![Library](docs/library.jpg) | ![Parts](docs/parts.jpg) |

| Print detail | Settings diff |
|---|---|
| ![Print](docs/print.jpg) | ![Compare](docs/compare.jpg) |
| **Project with 3D preview** | **Statistics** |
| ![Project](docs/project.jpg) | ![Stats](docs/stats.jpg) |

## Quick start (Docker)

Layerlog ships as a ready-made image, `ghcr.io/myst1crule/layerlog`, for regular PCs and
servers (amd64) and for ARM boards such as a Raspberry Pi 4/5 on a 64-bit OS (arm64). It
doesn't have to run on the printer's own Pi. Any machine on your network works.

1. Make a folder for it and save [`docker-compose.yml`](docker-compose.yml) there, or
   paste its contents into Portainer, Dockge or Unraid's compose manager.
2. Adjust the two volume paths if you like, and your timezone.
3. Start it:

   ```bash
   docker compose up -d
   ```

Open `http://<your-server>:8000`, go to **Printers → Add printer**, and enter the
Moonraker address: `192.168.1.50`, `voron.local` or `http://192.168.1.50:7125`. **Test**
checks the connection and warns you if something is missing.

The compose file mounts two folders:

- `./data` → `/data`. This holds the database and every archived file. **Back it up.**
- `./inbox` → `/inbox` (read-only). Point this at the folder where you save OrcaSlicer
  projects. See [Model files and the inbox](#model-files-and-the-inbox).

**Updating:** run `docker compose pull && docker compose up -d`. The database upgrades
itself on start.

**Image tags:**
- `latest` follows the newest code on `main`.
- Version tags such as `0.2.0` or `0.2` stay fixed. Publish one with
  `git tag v0.2.0 && git push --tags`.
- `sha-abc1234` is a specific commit.

**If the repository is private,** its image is private too, so Docker needs permission to
download it. Either:

- **make the image public:** GitHub → your profile → **Packages** → *layerlog* → **Package
  settings** → **Change visibility**, or
- **log in once on the server:** create a token at GitHub → Settings → Developer settings →
  Personal access tokens (classic), with only the `read:packages` scope, then run
  `docker login ghcr.io -u <your-github-username>` and paste the token as the password.

**Building it yourself** instead of downloading: clone the repository, then run
`docker compose -f docker-compose.yml -f compose.build.yaml up -d --build`.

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

1. **Install the [Layerlog plugin](#the-orcaslicer-plugin)** (OrcaSlicer 2.5+). It saves
   the project file behind every slice, so you don't have to.
2. **Turn on "Label objects"** (Process → Others) with `[exclude_object]` in Klipper. Object
   names are stored with each print, show which objects of a project were on each plate, and
   drive the parts checklist.
3. **Keep the model name in the output filename.** The default filename format,
   `{input_filename_base}…`, lets prints be matched to projects even without the plugin.
4. **No plugin?** Save your projects into the [inbox folder](#model-files-and-the-inbox)
   instead. Each save becomes a new version of the "edited" file, and each print links to the
   version that was current when it started.

Slicer settings come from the G-code itself, which already contains Orca's full config.
That means settings are recorded even if you never save the project.

### The OrcaSlicer plugin

The plugin runs inside OrcaSlicer 2.5 or newer (which added Python plugins). After each
slice it fingerprints the G-code (SHA-256) and sends that, the output file name and the
project 3MF to Layerlog. When the G-code starts on a printer, Layerlog archives it, finds
the slice with the same fingerprint, and attaches that 3MF to the print.

**Install**

1. In Layerlog, open **Printers → OrcaSlicer plugin → Download plugin**. The file
   (`layerlog_sync.py`) is already set to the address you opened Layerlog at.
2. In OrcaSlicer, open the Plugins dialog and install `layerlog_sync.py` as a local plugin.
3. If OrcaSlicer runs on another computer and can't reach that address, or your Layerlog
   needs a login, set `layerlog_url`, `username` and `password` in the plugin's Config tab.
4. Run **Layerlog: test connection** once, and allow network access when OrcaSlicer asks.
   The same Printers panel then lists every slice received and the print it was linked to.

**How the files are kept**

- The 3MF is stored once per distinct content. Slicing plate 2, 3 and 4 of the same saved
  project adds nothing; saving a change and slicing again stores **version 2**.
- The project page shows the 3MF with its objects nested beneath it. Click an object to see
  it on its own in 3D, or download it as an STL. Those STLs are generated from the 3MF on
  request and never stored. A print's page lists the same objects, with the ones that were
  on that plate flagged.
- If a print started before its slice arrived (say OrcaSlicer was offline), it's linked as
  soon as the slice comes in. If Moonraker or a post-processor changed the file on the way,
  it falls back to matching by file name, and the print page says so.
- If the 3MF's objects and the print's objects have nothing in common, the 3MF isn't
  attached and the slice is marked *Not linked*. This catches a wrong or stale project.

**Things to know**

- **Save before you slice.** Plugins can't export the project, so the plugin sends the
  project as it was last saved. A print sliced from unsaved changes gets a warning on its
  page. OrcaSlicer asks once per project file whether the plugin may read it.
- Slicing is never slowed down or failed by the plugin: sending happens on a background
  thread. If Layerlog is unreachable, slices wait in a queue in the plugin's own folder and
  are sent when it's back.
- Prints you link to a project by hand are never re-linked by the plugin.

## History across edits

Every print is filed under a **project**, one per thing you print. When a print doesn't
match an existing project, Layerlog creates one, named after the G-code with the slicer's
suffixes removed: `Benchy_PLA_1h2m.gcode`, `Benchy_PETG_58m.gcode` and
`Benchy_0.2mm_PLA_MK4_1h2m.gcode` all go into "Benchy". When the file name is generic
(`plate_1.gcode`), the object names inside the G-code are used instead. These projects are
marked *auto*. Rename them, merge two that belong together (**Merge into…**), or add model
files. Renamed and merged projects keep matching future prints under their old names.

Inside a project:

- **Revisions:** two prints are the same revision when they were sliced from identical
  settings and geometry. The slice timestamp and where objects sat on the plate are
  ignored, so re-slicing without edits or reprinting the same file doesn't create a new
  revision.
- **What changed:** each new revision lists the differences from the one before:
  - setting changes, with readable labels and units
  - model edits detected from the G-code itself: object footprints, height, uniform
    scaling, objects or copies added or removed, a model re-exported as `part_v2.stl`
  - the new version of your saved 3MF project, with its mesh size and triangle count
  - a geometry change inferred from filament use when nothing else differs
  - different printer or spool between prints of the same revision
- **Tracks:** a multi-plate project (a printer build, say) keeps a separate timeline per
  plate, since plates with no objects in common aren't edits of each other.
- On a print's page, **Model history** shows "print 5 of 7, revision 3 of 4", the changes
  since the previous print, and links to step through the prints or compare with the
  previous revision.

Set `LAYERLOG_AUTO_PROJECTS=false` to group only prints that match a project you created
or an inbox folder.

## Library

**Library** in the sidebar is a file browser for all your prints:

- **Folders** (categories) nest as deep as you need, for example *Functional › Electronics*
  or *Printer parts › Voron*. Each folder shows how many models and prints it holds, counting
  its sub-folders, with a preview of the latest prints. Give a folder a color to spot it in
  the tree.
- **Models open like folders.** Put a model in a folder and all of its prints, past and
  future, are filed there too. A single print can be moved somewhere else on its own;
  moving it back to its model's folder makes it follow the model again. New models land in
  **Uncategorized**, which works as a to-sort pile.
- **Tags** go on prints and models. A print counts as tagged when its model is. Rename a
  tag (renaming onto an existing tag merges the two) or delete it from the tag list in the
  sidebar.
- **Browsing:** grid or list view, sorting, *Models* or *Prints* mode, search across
  everything, **All prints** for a flat list, and a details pane for the selected item.
- **Organising:** drag items onto a folder (in the grid, the tree or the breadcrumbs). Or
  select several items (Ctrl/⌘-click, Shift-click, or the checkboxes) and use **Move to…**,
  **Tags…** or **Combine…** (see [Multi-part models](#multi-part-models)). Folders can be
  dragged into other folders.
- **Keyboard:** arrow keys move the selection, Enter opens, Backspace goes up a level,
  Ctrl/⌘-A selects everything.

The folder and tags of a print or model can also be changed from its own page, and **Print
history** can be filtered by folder (sub-folders included) or tag.

**Hide failed** and **Hide cancelled** in the Library and Print history toolbars leave those
prints out of the list, like a file browser's view options. Your choice is remembered in the
browser and applies to both pages. Nothing is deleted.

## Auto-organize

New models land in **Uncategorized**. Auto-organize suggests a folder (and tags) for each
one, from three sources, cheapest first. Configure it under **Settings**:

1. **Keyword rules** you write: "voron, stealthburner → Printer parts", or "clip\*, hook →
   Clips & hooks + #workshop". A rule looks at the model's name, file names and object
   names, and always wins.
2. **Learning from your filing.** Layerlog compares the words in a new model's names with
   the models you've already put in each folder. It only learns from models you filed
   yourself (or whose suggestion you accepted). It runs on your server, instantly, with no
   AI service involved.
3. **Claude** (optional). With your Anthropic API key, Claude looks at each model's slicer
   thumbnail and names next to your folder tree, example models and a few example pictures
   per folder. It picks a folder, can **propose a new folder** (created only when you
   accept), suggests tags, and points out models you **already have** under another name,
   with a one-click merge. By default it's only asked when rules and learning aren't sure.

Suggestions wait in **Library › Uncategorized** (Accept, Dismiss, or Accept all) and on each
model's page. Switch to **File it automatically** to have confident suggestions (85% and
up by default) filed straight away. **Suggest folders** works through everything in
Uncategorized at once.

**Adding a subfolder re-checks its parent.** Create *Printer parts › Voron* and the models
directly in *Printer parts* are looked at again. Ones that fit the new subfolder better get
a **suggested move**, shown in that folder and on the model's page. Models you've filed are
never moved without you, even in *File it automatically* mode.

**Duplicates, for free.** Layerlog spots models you have twice, without any AI service. It
uses the mesh (same triangle count and size), the thumbnail (a picture fingerprint that
ignores filament color), and the names. **Library › possible duplicates** lists the pairs:
keep one (the other is merged into it, prints and files included) or mark them as *not
duplicates*. A new model that's a copy of one you've already filed is suggested for the same
folder.

**Claude and costs.** Set the key in Settings (stored on your server, never shown again) or
as `ANTHROPIC_API_KEY` in the compose file. The default model is **Claude Sonnet 5.5**, about
half the price of Opus 5.5 and nearly as good at this. Opus 5.5 (most careful) and Haiku 5.5
(cheapest) can be chosen in Settings. Models are sent in batches of up to 12. The library part
of each request (folders, example models and pictures) is cached between batches, so later
batches cost less. Settings shows the estimated spend this month, and a **monthly limit**
(default $5) stops requests when it's reached. **Test key** checks the key without spending
tokens. Once Claude is on, models already in Uncategorized are worked through in the
background too, a batch every few seconds, until they're done or the limit is reached; each
model is sent only once. What's sent: model, file, object and G-code names, tags, folder
names and thumbnails. Nothing else from your library leaves the server.

## Multi-part models

For anything printed in pieces (a printer toolhead, an articulated figure, a case with a
lid), a project can hold a **parts list**:

- **Link pieces you printed separately.** Printed a jewelry box, then its lid, then the hinge
  pins, and each became its own model? Select them in the Library (models or single prints)
  and choose **Combine…**. They become one project, in the folder you pick, with each piece
  as a part bringing along its prints and files. Open the project in the Library and the
  checklist sits on top: what's printed, what failed, what's still to go. Add parts you
  haven't printed yet with **+ Part**. Later prints of a piece are credited to it by name. To
  add something to a project you already have, select it together with the project (or
  pick *Add to an existing one*).
- **Set it up in one click** from the project's model files (one part per STL/STEP/OBJ,
  with folders becoming groups) or from the objects you've already printed. You can also
  add parts by hand. Voron-style names are understood: `[a]_belt_clamp_x4.stl` is an
  **Accent**-colored part needed **4** times (`[o]` = Opaque, `[c]` = Clear).
- **Automatic progress:** every labelled object on a plate (one per copy) is matched to a
  part by name, so a plate with four clamps credits four. Only successful prints count;
  failed and cancelled ones show up struck through. This needs OrcaSlicer's "Label
  objects". Without it, a print named after a single part still counts.
- **Fix it by hand when needed:** set a print's parts yourself on its page (*Parts on this
  plate → Edit*; *Back to automatic* undoes it), mark a part done, or add pieces printed
  elsewhere.
- **Where progress shows:** the model's view in the Library and its project page (both with
  a *Remaining only* filter), model tiles in the Library and Projects, and **Builds in
  progress** on the dashboard.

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
- **Matching** compares the G-code name with slicer suffixes such as `_PLA_1h2m` removed,
  plus the object names, against project names, file names and the objects inside each
  3MF. If the inbox gets a folder for a model that already has an auto-created project, that
  project takes the folder's name. Use **Printers → Re-match prints to projects** after reorganising.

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
| `LAYERLOG_AUTO_PROJECTS` | `true` | Create a project automatically for prints of a new model |
| `LAYERLOG_LOG_LEVEL` | `INFO` | `DEBUG` for troubleshooting |
| `ANTHROPIC_API_KEY` | (unset) | Key for Claude in [Auto-organize](#auto-organize); can also be set in Settings |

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
OrcaSlicer plugin ──POST /api/slices──► SliceService (store 3MF once, link prints by G-code hash)
Browser ◄── REST + Server-Sent Events ── FastAPI
```

- One websocket per printer, with automatic reconnects. On every (re)connect Layerlog
  re-reads Moonraker's history, so prints that finished while it was down are caught up.
  It reads the whole history every time (only new or changed prints are processed), so it
  doesn't depend on the printer's clock or on how a Moonraker build pages its history.
- The first import lists every print within seconds, then archives G-code, thumbnails and
  filament use newest print first, with progress on the Printers page. A long history on a
  slow printer can take a while to finish; the list is complete from the start.
- Deleted prints stay deleted: they aren't imported again on the next sync.
- If a printer's clock is more than 5 minutes off, the Printers page says so (Moonraker
  dates prints with the printer's clock).
- Timelapses are matched by moonraker-timelapse's naming
  (`timelapse_<file>_<date>.mp4`) and the file time. A render-complete event triggers the
  check immediately, and a poll is the fallback.

## Limitations

- Klipper/Moonraker printers only. Bambu Lab, OctoPrint and PrusaLink are not supported yet.
- Cura's settings block isn't fully parsed: you get the basics from its header.
- The OrcaSlicer plugin needs OrcaSlicer 2.5 or newer and only sees the project as last
  saved (see [The OrcaSlicer plugin](#the-orcaslicer-plugin)). Bambu Studio, PrusaSlicer and
  older OrcaSlicer versions can use the inbox folder instead.
- The cost has no currency. It uses whatever unit your slicer or Spoolman prices are in.
