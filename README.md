# GeoLABEL

Active learning for labeling multimodal remote sensing imagery in QGIS.

> **Note:** GeoLABEL is still in development, so expect rough edges and changes. If something doesn't work, please [open an issue](https://github.com/lgordon99/geolabel/issues) (see [Support](#support)).

**Requirements:** QGIS 3.x or 4.x (tested with 3.44+), Python 3.9+, macOS / Linux / Windows.  
**Repo:** https://github.com/lgordon99/geolabel

## Install

1. Clone (or download) the repo:

```bash
git clone https://github.com/lgordon99/geolabel.git
```

2. Create the QGIS plugins folder if it does not exist yet, then symlink or copy the repo so the directory is named `geolabel`. Replace `PATH_TO_GEOLABEL` with the path to the repo, absolute or relative to your current folder (write `$HOME/...` rather than `~/...`, since `~` isn't expanded inside quotes). The commands turn it into an absolute path first: a link stores its target as typed, and a relative one would be read from the plugins folder, giving a broken link. A path that doesn't exist stops the commands before a link is made. Running them again, e.g. after downloading the code to a new folder, replaces an existing link; after a `git pull` in the same folder, nothing needs relinking.

**macOS** (uses QGIS4 if present, otherwise QGIS3)
```bash
if [ -d "$HOME/Library/Application Support/QGIS/QGIS4" ]; then qgisDir=QGIS4; else qgisDir=QGIS3; fi
mkdir -p "$HOME/Library/Application Support/QGIS/$qgisDir/profiles/default/python/plugins"
target="$(cd "PATH_TO_GEOLABEL" && pwd)" && ln -sfn "$target" "$HOME/Library/Application Support/QGIS/$qgisDir/profiles/default/python/plugins/geolabel"
```

**Linux** (uses QGIS4 if present, otherwise QGIS3)
```bash
if [ -d "$HOME/.local/share/QGIS/QGIS4" ]; then qgisDir=QGIS4; else qgisDir=QGIS3; fi
mkdir -p "$HOME/.local/share/QGIS/$qgisDir/profiles/default/python/plugins"
target="$(cd "PATH_TO_GEOLABEL" && pwd)" && ln -sfn "$target" "$HOME/.local/share/QGIS/$qgisDir/profiles/default/python/plugins/geolabel"
```

**Windows** (PowerShell; uses QGIS4 if present, otherwise QGIS3)
```powershell
$qgisDir = if (Test-Path "$env:APPDATA\QGIS\QGIS4") { "QGIS4" } else { "QGIS3" }
New-Item -ItemType Directory -Force -Path "$env:APPDATA\QGIS\$qgisDir\profiles\default\python\plugins"
$link = "$env:APPDATA\QGIS\$qgisDir\profiles\default\python\plugins\geolabel"
$target = (Resolve-Path "PATH_TO_GEOLABEL" -ErrorAction Stop).Path
if (Test-Path $link) { (Get-Item $link).Delete() }
New-Item -ItemType Junction -Path $link -Target $target
```

3. In QGIS: **Plugins → Manage and Install Plugins → Installed** → enable **GeoLABEL**.

4. Open the panel from the toolbar icon (or **Plugins → GeoLABEL**).

On first use in **Local** or **Remote** mode, the plugin downloads a standalone Python runtime and installs dependencies with `uv` under `~/.geolabel_runtime` (can take several minutes once).

## Quick start

1. Open or create a **QGIS project** and save it.
2. In the GeoLABEL panel, choose a **project folder** (where patches, metadata, and outputs will live).
3. Add your raster layers to the project. Organize them into **sites** (layer groups / naming as the panel expects) and set **modality**, **bands**, etc. in the site tables. TIFFs that already live on an HPC can be added with **☁️ Add remote TIFFs** instead of copying them (see [TIFFs on an HPC](#tiffs-on-an-hpc)).
4. Optionally draw **ROIs** and **Crop TIFFs to ROIs**. Set **domain knowledge** if you want Heuristic / MultimodAL.
5. Enter a **patch size** (must be divisible by each TIFF resolution) and **Patchify**. The grid is anchored at the union’s top-left and padded only on the right and bottom; alignment uses WarpedVRT in memory. Mostly-NoData patches are dropped—full aligned GeoTIFFs are not rewritten.
6. Choose an **active learning strategy**:
   - **Random** — no model needed for batch picking  
   - **Heuristic** — needs domain knowledge; no model for batch picking  
   - **Uncertainty** / **Certainty** — need the ML backend  
   - **MultimodAL** — needs domain knowledge and the ML backend  
7. Choose a **mode** (below), then **Start labeling**.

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
3. If asked, set a **remote base directory** (saved in the QGIS project for next time): type it, or click **Browse...** to choose or make one in the remote file browser (RemoteRaster's). Project files go under `{base}/geolabel_{project_name}/`.
4. Wait for uploads, job submit, tunnel, and remote setup. First remote setup can take a long time; later jobs reuse a cached venv archive and are much faster.
5. When **Start labeling** appears, continue as in Local mode.

The plugin starts a small **SSH gateway** on your machine (port **9000**) and tunnels the remote backend to local port **8000**. Reloading/disabling the plugin should cancel the Slurm job when possible.

**On the cluster (first time):** ensure you can run `sbatch` / `sinfo` and that GPU partitions are available. Optional cleanup of old runtimes: `rm -rf ~/.geolabel_runtime` (forces a full rebuild next run).

### TIFFs on an HPC

If your rasters already live on a Slurm cluster, you can use them in place instead of downloading them. They are added and shown with the [RemoteRaster](https://github.com/lgordon99/remoteraster) plugin. RemoteRaster isn't in the QGIS plugin repository yet, so install it first as its README describes ([Installing a test version](https://github.com/lgordon99/remoteraster#installing-a-test-version)) and make sure it's enabled. Without it, GeoLABEL works with local TIFFs only. RemoteRaster browses the cluster, makes cloud-optimized copies and mosaics, and draws display tiles on the cluster. GeoLABEL runs its own steps on the same files there.

1. Create a site with **+**, then click **☁️ Add remote TIFFs**. If there are several sites, choose one. Log in when asked (same SSH login as Remote mode). RemoteRaster uses this login too, so there's only one, with one two-factor code. The first time, RemoteRaster's panel asks for its working folder on the cluster, where it keeps copies and mosaics.
2. In RemoteRaster's file browser, select TIFFs, or zip files of TIFFs, and click **Add**. They can also be merged into one mosaic. RemoteRaster asks for a no data value where a TIFF doesn't declare one, and makes the copies it needs in Slurm jobs. See RemoteRaster's README for how copies, mosaics and no data values work.
3. Each TIFF goes into the site's group as two layers:
   - **"<name> (XYZ tiles)"**: what you see on the map, drawn on the cluster;
   - **"<name>"**: its original pixels, switched off, which GeoLABEL's site table uses.

   Choose a job length for RemoteRaster's tile server in its panel to see the tiles.
4. Continue as usual. The bands checked in the site table are also the bands the tiles show (three or more: the first three as RGB; one or two: the first). A remote TIFF's no data value is set in RemoteRaster, from the layer's right-click menu (**Set no data on the cluster...**), not in the site table.
5. Steps that read whole rasters (**Crop TIFFs to ROIs**, **Patchify**, statistics) run as short Slurm CPU jobs (`srun`, 4 GB and 30 min each; 1 CPU, or 32 for **Patchify**, which reads each TIFF in parallel) on the cluster, next to the data. ROI crops of remote TIFFs are written to `{base}/geolabel_{project_name}/data/{site}/`, and RemoteRaster then shows the crop in the same layers.
6. The mode is fixed to **Remote**, so training also reads the files on the cluster. They are not uploaded again.

Moving a remote TIFF's tile layer or data layer to another site's group moves both. Removing the data layer removes its tile layer too.

When you reopen the project, log in again in GeoLABEL's Sites section to load the remote TIFFs. The first HPC step builds a small Python environment (rasterio, numpy) in `~/.geolabel_runtime/tasks_venv` on the login node.

## Labeling

- Enter **1** (detection), **0** (empty), or **-1** (unlabeled), then press **Enter** to advance (the panel shows “Press Enter to advance” when ready).
- **Segment** uses SAM2 (prompt on the map); with domain knowledge the plugin can seed a prompt from high/low values. First use may download model weights.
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
| Remote TIFFs show as unavailable after reopening a project | Expected until you log in; use the login form in the Sites section, then RemoteRaster reloads them |
| ☁️ Add remote TIFFs says RemoteRaster is needed | Install **RemoteRaster** as its [README](https://github.com/lgordon99/remoteraster#installing-a-test-version) describes (it isn't in the QGIS plugin repository yet), then make sure it is enabled in Plugins → Manage and Install Plugins |
| Tile layer stays blank | Choose a job length in RemoteRaster's Tile server section, then wait for the job to start (`squeue -u $USER`) |
| HPC step waits a long time | It is queued as a Slurm job; check with `squeue -u $USER` |

## Developers

Main pieces:

- `geolabel.py` — QGIS plugin UI (patchify, labeling, modes)  
- `dataset.py` / `datamodule.py` / `model.py` — WarpedVRT patch reads, Lightning datamodule, multimodal model  
- `server.py` — local venv + uvicorn for backend / SSH gateway  
- `backend_app.py` — FastAPI ML API (Local, Docker, and Remote)  
- `ssh_app.py` — SSH gateway (login, upload, `sbatch`, tunnel, HPC tasks on remote TIFFs); RemoteRaster's gateway is mounted in it at `/remoteraster` and shares its login  
- `request_check.py` — refuses requests to the backend and SSH gateway without the plugin's per-session token, or not addressed to this computer (so web pages and other cluster users can't use them)  
- `raster_operations.py` — statistics, patchify scan, ROI crop, and no-data edits of local TIFFs (shared by the plugin and the HPC)  
- `remote_tasks.py` — runs `raster_operations` tasks on the HPC inside a Slurm job  
- `run_remote_backend.sh` — Slurm script on the compute node  
- `remote_runtime.sh` / `setup_remote_tasks_env.sh` — shared Python/uv bootstrap and the HPC task environment  

## Project site

Academic project pages live in `docs/` (GitHub Pages).

1. On GitHub: **Settings → Pages → Build and deployment**
2. Source: **Deploy from a branch**
3. Branch: `main` / folder: `/docs`

Site URL: https://lgordon99.github.io/geolabel/

## Support

Report problems and suggestions in [GitHub Issues](https://github.com/lgordon99/geolabel/issues). Please say what you were doing and what happened, and include GeoLABEL's log: **View → Panels → Log Messages**, in the GeoLABEL tab. For remote TIFFs, RemoteRaster's tab helps too.
