# GeoLABEL

Active learning for labeling multimodal remote sensing imagery in QGIS.

**Requirements:** QGIS 3.x (tested with 3.44+), Python 3.9+, macOS / Linux / Windows.  
**Repo:** https://github.com/lgordon99/geolabel

## Install

1. Clone (or download) the repo:

```bash
git clone https://github.com/lgordon99/geolabel.git
```

2. Create the QGIS plugins folder if it does not exist yet, then symlink or copy the repo so the directory is named `geolabel`:

**macOS**
```bash
mkdir -p "$HOME/Library/Application Support/QGIS/QGIS3/profiles/default/python/plugins"
ln -s <PATH_TO_GEOLABEL> "$HOME/Library/Application Support/QGIS/QGIS3/profiles/default/python/plugins/geolabel"
```

**Linux**
```bash
mkdir -p "$HOME/.local/share/QGIS/QGIS3/profiles/default/python/plugins"
ln -s <PATH_TO_GEOLABEL> "$HOME/.local/share/QGIS/QGIS3/profiles/default/python/plugins/geolabel"
```

**Windows** (PowerShell; uses QGIS4 if present, otherwise QGIS3)
```powershell
$qgisDir = if (Test-Path "$env:APPDATA\QGIS\QGIS4") { "QGIS4" } else { "QGIS3" }
New-Item -ItemType Directory -Force -Path "$env:APPDATA\QGIS\$qgisDir\profiles\default\python\plugins"
New-Item -ItemType Junction -Path "$env:APPDATA\QGIS\$qgisDir\profiles\default\python\plugins\geolabel" -Target "<PATH_TO_GEOLABEL>"
```

3. In QGIS: **Plugins → Manage and Install Plugins → Installed** → enable **GeoLABEL**.

4. Open the panel from the toolbar icon (or **Plugins → GeoLABEL**).

On first use in **Local** or **Remote** mode, the plugin downloads a standalone Python runtime and installs dependencies with `uv` under `~/.geolabel_runtime` (can take several minutes once).

## Quick start

1. Open or create a **QGIS project** and save it.
2. In the GeoLABEL panel, choose a **project folder** (where patches, metadata, and outputs will live).
3. Add your raster layers to the project. Organize them into **sites** (layer groups / naming as the panel expects) and set **modality**, **bands**, etc. in the site tables.
4. Draw **ROIs** if needed, then **Crop TIFFs to ROIs** and **Patchify**.
5. Choose an **active learning strategy**:
   - **Random** / **Heuristic** — no model training required for batch picking  
   - **Uncertainty** / **Certainty** / **MultimodAL** — need the ML backend  
6. Choose a **mode** (below), then **Start labeling**.

## Modes

### Local

Runs the ML backend on your machine (`backend_app` on port **8000**).

- Best for: laptop GPU/CPU (e.g. Apple Silicon MPS).
- Click **Start labeling**; the plugin creates/uses the local venv and starts the server, then runs setup.

### Docker

Runs the backend in a local Docker container (image built from `Dockerfile`).

- Requires **Docker Desktop** (or Docker Engine) running.
- Port **8000** must be free.

### Remote (HPC / Slurm)

Runs the backend on a Slurm cluster; the plugin talks to it through an SSH tunnel.

You need:

- SSH access to a login host (e.g. `login.rc.fas.harvard.edu`)
- A GPU partition and enough home-disk quota for `~/.geolabel_runtime` (shared Python/venv archive)
- Outbound network from compute nodes for the **first** dependency install (PyTorch, SAM2, etc.)

**Flow**

1. Select **Remote**, enter **username** and **remote host**.
2. Click **Login**. Complete 2FA / password prompts in the panel.
3. If asked, set a **remote base directory** (saved in the QGIS project for next time). Project files go under `{base}/geolabel_{project_name}/`.
4. Wait for uploads, job submit, tunnel, and remote setup. First remote setup can take a long time; later jobs reuse a cached venv archive and are much faster.
5. When **Start labeling** appears, continue as in Local mode.

The plugin starts a small **SSH gateway** on your machine (port **9000**) and tunnels the remote backend to local port **8000**. Reloading/disabling the plugin should cancel the Slurm job when possible.

**On the cluster (first time):** ensure you can run `sbatch` / `sinfo` and that GPU partitions are available. Optional cleanup of old runtimes: `rm -rf ~/.geolabel_runtime` (forces a full rebuild next run).

## Labeling

- Advance through patches with the UI / shortcut shown in the panel.
- **Segment** uses SAM2 (prompt on the map); first use may download model weights.
- **Classify all patches** runs inference over unlabeled patches (model-based strategies).

## Troubleshooting

| Issue | What to try |
|--------|-------------|
| Plugin doesn’t appear | Check the symlink path and that the folder is named `geolabel`; restart QGIS |
| Port in use (`8000` / `9000`) | Reload the plugin, or quit leftover Python processes using those ports |
| Remote login stream stuck / old code | Reload GeoLABEL so the SSH gateway restarts |
| Remote setup very slow | Normal on first install; later runs should unpack a cached venv |
| Segment / train fails after Remote login | Ensure setup finished; Remote paths are remapped on upload—re-login if you changed code that must be re-uploaded |
| Cancel job | Disable/reload the plugin, or `scancel <job_id>` on the cluster |

## Developers

Main pieces:

- `geolabel.py` — QGIS plugin UI  
- `server.py` — local venv + uvicorn for backend / SSH gateway  
- `backend_app.py` — FastAPI ML API (Local, Docker, and Remote)  
- `ssh_app.py` — SSH gateway (login, upload, `sbatch`, tunnel)  
- `run_remote_backend.sh` — Slurm script on the compute node  

## Project site

Academic project pages live in `docs/` (GitHub Pages).

1. On GitHub: **Settings → Pages → Build and deployment**
2. Source: **Deploy from a branch**
3. Branch: `main` / folder: `/docs`

Site URL: https://lgordon99.github.io/geolabel/

## Support

Issues: https://github.com/lgordon99/geolabel/issues
