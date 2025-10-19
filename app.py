#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
AI Thermal Skin Care – Flask backend
"""

from __future__ import annotations
import json, os, re, subprocess, uuid, time, shutil, threading
from collections import deque
from typing import Iterable, Iterator, List, Dict, Any
from pathlib import Path
from flask import (
    Flask, render_template, jsonify, request, abort,
    send_from_directory, send_file
)

# ------------------ DECA config (edit or set env vars) ------------------
DECA_PYTHON = Path(os.environ.get("DECA_PYTHON", "/home/fabless/miniforge3/envs/deca/bin/python"))
DECA_REPO   = Path(os.environ.get("DECA_REPO",   "/home/fabless/UI/DECA"))
DECA_SCRIPT = DECA_REPO / "demos" / "demo_reconstruct.py"

# ---------------------------------------------------------------------
# Paths & constants
# ---------------------------------------------------------------------
APP_DIR  = Path(__file__).resolve().parent
WORK_DIR = APP_DIR / "work"
CAP_DIR  = WORK_DIR / "captures"
OUT_DIR  = WORK_DIR / "outputs"
for d in (WORK_DIR, CAP_DIR, OUT_DIR):
    d.mkdir(parents=True, exist_ok=True)

MODEL_BASE_URL = "/external"  # generic file server for previews

CONFIG_PATH    = os.environ.get("PELTIER_CONFIG", "/home/fabless/peltier_config.json")
TEMP_LOG       = os.environ.get("TEMP_LOG", str(APP_DIR / "temperature_log.txt"))
LOGGER_SCRIPT  = os.environ.get("LOGGER_SCRIPT", str(APP_DIR / "mlx90614_run.py"))

DEFAULT_CFG = {
    "control": "target",
    "mode": "auto",
    "target_c": 26.0,
    "deadband_c": 0.5,
    "on_s": 1.0,
    "off_s": 2.0,
}

_LOG_LINE_RE = re.compile(
    r'^(?P<ts>\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}),\s*'
    r'Ambient=(?P<amb>-?\d+(?:\.\d+)?)\s*°C,\s*'
    r'Object=(?P<obj>-?\d+(?:\.\d+)?)\s*°C\s*$'
)

app = Flask(
    __name__,
    template_folder=str(APP_DIR / "templates"),
    static_folder=str(APP_DIR / "static"),
)

# optional compression
try:
    from flask_compress import Compress
    Compress(app)
except Exception:
    pass

# ----------------------------- DECA jobs ------------------------------
JOBS: Dict[str, Dict[str, Any]] = {}
# Each job: { id, image_path, out_dir, log_path, state, progress, started_at, finished_at, error }

# ---------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------
def load_config() -> Dict[str, Any]:
    if not os.path.exists(CONFIG_PATH):
        return DEFAULT_CFG.copy()
    try:
        with open(CONFIG_PATH, "r", encoding="utf-8") as f:
            data = json.load(f) or {}
    except Exception:
        data = {}
    cfg = DEFAULT_CFG.copy()
    cfg.update(data)
    return cfg

def save_config(cfg: Dict[str, Any]) -> Dict[str, Any]:
    cleaned = {k: cfg.get(k, DEFAULT_CFG[k]) for k in DEFAULT_CFG}
    os.makedirs(os.path.dirname(CONFIG_PATH), exist_ok=True)
    with open(CONFIG_PATH, "w", encoding="utf-8") as f:
        json.dump(cleaned, f, ensure_ascii=False)
    return cleaned

def _parse_log_lines(lines_iter: Iterable[str]) -> Iterator[Dict[str, Any]]:
    for line in lines_iter:
        m = _LOG_LINE_RE.match(line.strip())
        if m:
            yield {"ts": m.group("ts"),
                   "amb": float(m.group("amb")),
                   "obj": float(m.group("obj"))}

# ---- camera tool detection ----
def _which(cmd: str) -> str | None:
    try:
        return shutil.which(cmd)
    except Exception:
        return None

def _find_camera_cmd() -> list[str] | None:
    """
    Return argv list for the camera capture command, or None if none found.
    Prefer rpicam-still; fallback to libcamera-still.
    Allow override with env CAMERA_CMD.
    """
    forced = os.environ.get("CAMERA_CMD")
    if forced:
        return [forced]
    rp = _which("rpicam-still")
    if rp:
        return [rp]
    lc = _which("libcamera-still")
    if lc:
        return [lc]
    return None

# ---------------------------------------------------------------------
# Page routes
# ---------------------------------------------------------------------
@app.get("/", endpoint="index")
def home():
    return render_template("index.html")

@app.get("/cooling")
def cooling():
    return render_template("cooling.html")

@app.get("/viewer")
def viewer():
    # Optional: accept ?obj=<url> to preload a model
    return render_template("view3d.html")

@app.get("/generate")
def generate3d():
    return render_template("generate3d.html")

# ---------------------------------------------------------------------
# Config + logger routes
# ---------------------------------------------------------------------
@app.get("/get")
def get_cfg():
    return jsonify(load_config())

@app.post("/set")
def set_cfg():
    data = request.get_json(force=True, silent=False) or {}
    cfg = load_config()

    if data.get("control") == "target" or "target_c" in data:
        t  = float(data.get("target_c",   cfg["target_c"]))
        db = float(data.get("deadband_c", cfg["deadband_c"]))
        mode = str(data.get("mode", cfg["mode"])).lower()
        if mode not in ("cool", "heat", "auto"):
            mode = "auto"
        cfg.update({
            "control": "target",
            "mode": mode,
            "target_c": round(max(10.0, min(45.0, t)), 1),
            "deadband_c": round(max(0.0, min(5.0, db)), 1),
        })
    else:
        on_s  = max(0.0, float(data.get("on_s",  cfg["on_s"])))
        off_s = max(0.0, float(data.get("off_s", cfg["off_s"])))
        cfg.update({
            "control": "timing",
            "on_s": round(on_s, 3),
            "off_s": round(off_s, 3),
        })
    return jsonify(save_config(cfg))

@app.get("/chart-tail")
def chart_tail():
    if not os.path.exists(TEMP_LOG):
        return jsonify({"ofs": 0, "points": []})

    try:
        ofs = int(request.args.get("ofs", "-1"))
    except ValueError:
        ofs = -1

    filesize = os.path.getsize(TEMP_LOG)
    if ofs < 0 or ofs > filesize:
        dq = deque(maxlen=600)
        with open(TEMP_LOG, "r", encoding="utf-8", errors="ignore") as f:
            for line in f:
                dq.append(line)
        points = list(_parse_log_lines(dq))
        return jsonify({"ofs": filesize, "points": points})

    points = []
    if ofs < filesize:
        with open(TEMP_LOG, "r", encoding="utf-8", errors="ignore") as f:
            f.seek(ofs)
            points = list(_parse_log_lines(f.read().splitlines()))
    return jsonify({"ofs": filesize, "points": points})

@app.post("/run-mlx")
def run_mlx():
    if not os.path.exists(LOGGER_SCRIPT):
        abort(404, f"LOGGER_SCRIPT not found: {LOGGER_SCRIPT}")
    try:
        subprocess.Popen(
            ["nohup", "python3", LOGGER_SCRIPT],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            preexec_fn=os.setpgrp,
        )
    except Exception as e:
        abort(500, f"Failed to start logger: {e}")
    return jsonify({"ok": True, "message": "logger started"})

# ---------------------------------------------------------------------
# Camera capture (for 3D 모델 생성)
# ---------------------------------------------------------------------
LAST_CAPTURE: Dict[str, str | None] = {"path": None}

@app.route("/take-photo", methods=["POST", "GET"])
def take_photo():
    """
    POST: take a new picture with rpicam-still/libcamera-still, return JSON {ok, filename, url}
    GET : return the last picture (for compatibility)
    """
    if request.method == "POST":
        cam = _find_camera_cmd()
        if not cam:
            return jsonify({"ok": False, "error": "No camera tool. Install rpicam-still or libcamera-still."}), 500

        fname = f"capture_{uuid.uuid4().hex[:8]}.jpg"
        fpath = CAP_DIR / fname

        argv = cam + ["-o", str(fpath), "-t", "1000", "-n", "--width", "1024", "--height", "1024"]
        try:
            subprocess.run(argv, check=True, timeout=30)
        except subprocess.TimeoutExpired:
            return jsonify({"ok": False, "error": "Camera timed out"}), 500
        except subprocess.CalledProcessError as e:
            return jsonify({"ok": False, "error": f"Camera failed: {e}"}), 500
        except FileNotFoundError:
            return jsonify({"ok": False, "error": "Camera binary not found"}), 500
        except Exception as e:
            return jsonify({"ok": False, "error": str(e)}), 500

        LAST_CAPTURE["path"] = str(fpath)
        url = f"{MODEL_BASE_URL}/{str(fpath).lstrip('/')}"
        return jsonify({"ok": True, "filename": fname, "url": url})

    # GET
    lp = LAST_CAPTURE.get("path")
    if not lp or not Path(lp).exists():
        return ("No photo yet. Use POST /take-photo first.", 404)
    return send_file(lp, mimetype="image/jpeg")

# ---------------------------------------------------------------------
# Serve external files (for previews and DECA input)
# ---------------------------------------------------------------------
@app.route("/external/<path:filename>")
def serve_external(filename):
    p = Path("/" + filename)
    return send_from_directory(str(p.parent), p.name, as_attachment=False)

# ---------------------------------------------------------------------
# 3D MODEL GENERATION (DECA) – upload/start/status/result serving
# ---------------------------------------------------------------------
@app.post("/gen3d/upload")
def gen3d_upload():
    f = request.files.get("file")
    if not f:
        return ("No file", 400)
    ext = (Path(f.filename).suffix or ".jpg").lower()
    if ext not in (".jpg", ".jpeg", ".png"):
        return ("Only .jpg/.png are accepted", 400)
    fname = f"upload_{uuid.uuid4().hex[:8]}{ext}"
    dest = CAP_DIR / fname
    f.save(dest)
    url = f"{MODEL_BASE_URL}/{str(dest).lstrip('/')}"
    return jsonify({"ok": True, "filename": fname, "url": url})

def _run_deca_job(job_id: str, image_path: Path, out_dir: Path, log_path: Path):
    """
    Prepare DECA input folder, run demo_reconstruct.py with correct args, copy results to out_dir.
    """
    try:
        # Prepare per-job input & results under DECA repo (matches demo script's expectations)
        examples = DECA_REPO / "TestSamples" / "examples"
        in_dir   = examples / job_id
        res_root = examples / "results"
        res_dir  = res_root / job_id
        in_dir.mkdir(parents=True, exist_ok=True)
        res_dir.mkdir(parents=True, exist_ok=True)

        # Copy the image into DECA input folder
        shutil.copy2(image_path, in_dir / image_path.name)

        # Build correct DECA command: -i <inputpath>  -s <savefolder>
        cmd = [
            str(DECA_PYTHON),
            str(DECA_SCRIPT),
            "-i", str(in_dir),
            "-s", str(res_root),
            "--device", "cpu",
            "--rasterizer_type", "pytorch3d",
            "--saveObj",   "True",
            "--saveDepth", "True",
            "--saveImages","True",
            "--saveVis",   "True",
            "--extractTex","True",
            "--useTex",    "False",
        ]

        with open(log_path, "w") as logf:
            proc = subprocess.run(cmd, stdout=logf, stderr=subprocess.STDOUT, cwd=str(DECA_REPO))

        # Copy results to our OUT_DIR/<job_id>
        out_dir.mkdir(parents=True, exist_ok=True)
        if res_dir.exists():
            for p in res_dir.glob("*"):
                try:
                    if p.is_file():
                        shutil.copy2(p, out_dir / p.name)
                    elif p.is_dir():
                        target = out_dir / p.name
                        if target.exists():
                            shutil.rmtree(target)
                        shutil.copytree(p, target)
                except Exception:
                    pass

        # Final state
        obj_exists = any(out_dir.glob("*.obj")) or any(out_dir.glob("**/*.obj"))
        if obj_exists and proc.returncode == 0:
            JOBS[job_id]["state"] = "done"
            JOBS[job_id]["progress"] = 100
            JOBS[job_id]["finished_at"] = time.time()
        else:
            JOBS[job_id]["state"] = "error"
            JOBS[job_id]["progress"] = 100
            JOBS[job_id]["error"] = "DECA finished without OBJ (see run.log)."

    except Exception as e:
        JOBS[job_id]["state"] = "error"
        JOBS[job_id]["progress"] = 100
        JOBS[job_id]["error"] = f"Worker failed: {e}"

@app.post("/gen3d/start")
def gen3d_start():
    data = request.get_json(force=True, silent=False) or {}
    image_url = data.get("image_url")
    if not image_url:
        return ("No image_url", 400)

    # Convert /external/... URL back to absolute path
    abs_path = Path("/" + image_url.replace("/external/", ""))
    if not abs_path.exists():
        return (f"Image not found: {abs_path}", 404)

    # Validate DECA availability
    if not DECA_PYTHON.exists():
        return (f"DECA_PYTHON not found: {DECA_PYTHON}", 500)
    if not DECA_SCRIPT.exists():
        return (f"DECA script not found: {DECA_SCRIPT}", 500)

    job_id = uuid.uuid4().hex[:8]
    out_dir = OUT_DIR / job_id
    log_path = out_dir / "run.log"
    out_dir.mkdir(parents=True, exist_ok=True)

    JOBS[job_id] = {
        "id": job_id,
        "image_path": str(abs_path),
        "out_dir": str(out_dir),
        "log_path": str(log_path),
        "state": "running",
        "progress": 5,
        "started_at": time.time(),
        "finished_at": None,
        "error": None,
    }

    # Run DECA in a worker thread
    threading.Thread(
        target=_run_deca_job, args=(job_id, abs_path, out_dir, log_path), daemon=True
    ).start()

    return jsonify({"ok": True, "job_id": job_id})

@app.get("/gen3d/status")
def gen3d_status():
    job_id = request.args.get("job")
    if not job_id or job_id not in JOBS:
        return jsonify({"state": "error", "error": "unknown job"}), 404

    j = JOBS[job_id]
    out_dir = Path(j["out_dir"])

    obj = next(out_dir.glob("*.obj"), None) or next(out_dir.glob("**/*.obj"), None)
    if obj and j["state"] != "done":
        j["state"] = "done"
        j["progress"] = 100
        j["finished_at"] = j.get("finished_at") or time.time()

    obj_url = f"/gen3d/out/{job_id}/{obj.name}" if obj else None
    out_url = f"/gen3d/out/{job_id}/"

    return jsonify({
        "state": j["state"],
        "progress": j.get("progress"),
        "error": j.get("error"),
        "output_dir": j["out_dir"],
        "obj_url": obj_url,
        "out_url": out_url,
    })

@app.route("/gen3d/out/<job_id>/")
@app.route("/gen3d/out/<job_id>/<path:filename>")
def gen3d_out(job_id: str, filename: str | None = None):
    if job_id not in JOBS:
        abort(404)
    base = Path(JOBS[job_id]["out_dir"])
    if not filename:
        files = [p.name for p in sorted(base.glob("*"))]
        return jsonify({"job": job_id, "files": files})
    p = base / filename
    if not p.exists():
        abort(404)
    return send_from_directory(str(p.parent), p.name, as_attachment=False)

# ---------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------
if __name__ == "__main__":
    port = int(os.environ.get("PORT", "7446"))
    app.run(host="0.0.0.0", port=port, debug=False)
