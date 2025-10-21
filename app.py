#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
AI Thermal Skin Care – Flask backend (FAKE DECA MODE)
- Simulates DECA by showing progress and returning a pre-existing OBJ.
"""

from __future__ import annotations
import json, os, re, uuid, time, shutil, threading, subprocess
from collections import deque
from typing import Iterable, Iterator, Dict, Any
from pathlib import Path
from flask import (
    Flask, render_template, jsonify, request, abort,
    send_from_directory, send_file
)
import board, busio, numpy as np, cv2
from adafruit_amg88xx import AMG88XX

# ---------------------------------------------------------------------
# Paths & constants
# ---------------------------------------------------------------------
APP_DIR   = Path(__file__).resolve().parent
WORK_DIR  = APP_DIR / "work"
CAP_DIR   = WORK_DIR / "captures"
OUT_DIR   = WORK_DIR / "outputs"        # kept for compatibility (not used by fake job)
STATIC_DIR = APP_DIR / "static"
STATIC_MODELS_DIR = STATIC_DIR / "models"    # <-- put demo.obj here
STATIC_UPLOADS_DIR = STATIC_DIR / "uploads"  # for uploaded previews

for d in (WORK_DIR, CAP_DIR, OUT_DIR, STATIC_MODELS_DIR, STATIC_UPLOADS_DIR):
    d.mkdir(parents=True, exist_ok=True)

# If your templates/viewers expect external file URLs for previews:
MODEL_BASE_URL = "/external"  # generic passthrough (we'll keep it)

CONFIG_PATH    = os.environ.get("PELTIER_CONFIG", str(APP_DIR / "peltier_config.json"))
TEMP_LOG       = os.environ.get("TEMP_LOG",       str(APP_DIR / "temperature_log.txt"))
LOGGER_SCRIPT  = os.environ.get("LOGGER_SCRIPT",  str(APP_DIR / "mlx90614_run.py"))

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
    static_folder=str(STATIC_DIR),
)

# Optional compression
try:
    from flask_compress import Compress
    Compress(app)
except Exception:
    pass

# ----------------------------- Fake DECA jobs ------------------------------
JOBS: Dict[str, Dict[str, Any]] = {}
# Each job: { id, image_path, state, progress, started_at, finished_at, error,
#             output_dir, obj_url, out_url }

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

def _parse_log_lines(lines_iter: Iterable[str]):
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
    """
    Loads a 3D viewer template and passes ?obj=/static/models/demo.obj by default.
    You can change the template name below to whichever viewer you prefer.
    """
    # Default to demo.obj if none provided
    obj_url = request.args.get("obj") or "/static/models/demo.obj"
    return render_template("view3d.html", obj_url=obj_url)

@app.get("/generate")
def generate3d():
    # This is your main UI where "DECA 실행" lives.
    return render_template("generate3d.html")

# ---------------------------------------------------------------------
# Config + logger routes (unchanged)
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
        on_s  = max(0.0, float(data.get("on_s",  cfg["on_s"])) )
        off_s = max(0.0, float(data.get("off_s", cfg["off_s"])) )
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
# Camera capture (for 3D 모델 생성) – unchanged
# ---------------------------------------------------------------------
LAST_CAPTURE: Dict[str, str | None] = {"path": None}

def capture_thermal_image(filename: str):
    """AMG8833 열화상 카메라 캡처 후 이미지 저장"""
    try:
        i2c = busio.I2C(board.SCL, board.SDA)
        sensor = AMG88XX(i2c, addr=0x69)
        time.sleep(0.5)

        pixels = np.array(sensor.pixels, dtype=float)
        pixels = np.nan_to_num(pixels)
        pixels = np.flipud(pixels)

        interp_size = (240, 240)
        frame = cv2.resize(pixels, interp_size, interpolation=cv2.INTER_CUBIC)

        norm = cv2.normalize(frame, None, 0, 255, cv2.NORM_MINMAX)
        norm = np.uint8(norm)
        heatmap = cv2.applyColorMap(norm, cv2.COLORMAP_JET)

        cv2.imwrite(filename, heatmap)
        print(f"💾 열화상 이미지 저장 완료 → {filename}")

    except Exception as e:
        print(f"⚠️ 열화상 카메라 캡처 실패: {e}")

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

        thermal_fname = f"sample_{fname}"
        thermal_fpath = CAP_DIR / thermal_fname
        capture_thermal_image(str(thermal_fpath))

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
    """
    Allows the frontend to reference absolute filesystem paths via /external/<abs path>.
    Example: /external/home/user/UI/work/captures/abc.jpg
    """
    p = Path("/" + filename)
    return send_from_directory(str(p.parent), p.name, as_attachment=False)

# ---------------------------------------------------------------------
# 3D MODEL GENERATION (FAKE) – upload/start/status/out
# ---------------------------------------------------------------------
@app.post("/gen3d/upload")
def gen3d_upload():
    """
    Save uploaded image for preview and return a URL the frontend can display.
    """
    f = request.files.get("file")
    if not f:
        return ("No file", 400)
    # Preserve extension; default to .jpg
    ext = (Path(f.filename).suffix or ".jpg").lower()
    if ext not in (".jpg", ".jpeg", ".png"):
        return ("Only .jpg/.png are accepted", 400)
    fname = f"upload_{uuid.uuid4().hex[:8]}{ext}"
    dest = STATIC_UPLOADS_DIR / fname
    f.save(dest)
    # Use /external so your existing JS preview logic continues to work
    url = f"{MODEL_BASE_URL}/{str(dest).lstrip('/')}"
    return jsonify({"ok": True, "filename": fname, "url": url})

def _fake_worker(job_id: str):
    """
    Simulate DECA progress, then point to a pre-existing OBJ.
    """
    try:
        for p in (10, 25, 40, 60, 80, 90, 100):
            time.sleep(0.7)
            if job_id in JOBS:
                JOBS[job_id]["progress"] = p
        # When "finished", return the demo OBJ
        demo_obj = STATIC_MODELS_DIR / "demo.obj"
        JOBS[job_id].update({
            "state": "done",
            "finished_at": time.time(),
            "output_dir": str(STATIC_MODELS_DIR),
            "obj_url": "/static/models/demo.obj" if demo_obj.exists() else None,
            "out_url": "/static/models"
        })
    except Exception as e:
        if job_id in JOBS:
            JOBS[job_id].update({
                "state": "error",
                "error": str(e),
                "progress": 100
            })

@app.post("/gen3d/start")
def gen3d_start():
    """
    Start a FAKE DECA job. We ignore image_url content; it’s only for UX.
    """
    data = request.get_json(force=True, silent=False) or {}
    image_url = data.get("image_url")
    if not image_url:
        return ("No image_url", 400)

    # If using /external, we can verify the file exists (optional)
    if image_url.startswith("/external/"):
        abs_path = Path("/" + image_url.replace("/external/", ""))
        if not abs_path.exists():
            return (f"Image not found: {abs_path}", 404)

    job_id = uuid.uuid4().hex[:8]
    JOBS[job_id] = {
        "id": job_id,
        "image_path": image_url,
        "state": "running",
        "progress": 5,
        "started_at": time.time(),
        "finished_at": None,
        "error": None,
        "output_dir": None,
        "obj_url": None,
        "out_url": None,
    }

    threading.Thread(target=_fake_worker, args=(job_id,), daemon=True).start()
    return jsonify({"ok": True, "job_id": job_id})

@app.get("/gen3d/status")
def gen3d_status():
    job_id = request.args.get("job")
    if not job_id or job_id not in JOBS:
        return jsonify({"state": "error", "error": "unknown job"}), 404

    j = JOBS[job_id]
    return jsonify({
        "state": j["state"],
        "progress": j.get("progress", 0),
        "error": j.get("error"),
        "output_dir": j.get("output_dir"),
        "obj_url": j.get("obj_url"),
        "out_url": j.get("out_url"),
    })

@app.route("/gen3d/out/<job_id>/")
@app.route("/gen3d/out/<job_id>/<path:filename>")
def gen3d_out(job_id: str, filename: str | None = None):
    """
    Kept for compatibility with your previous API; lists/serves files from OUT_DIR.
    In FAKE mode we don't write per-job outputs, but the route remains available.
    """
    if job_id not in JOBS:
        abort(404)
    base = OUT_DIR / job_id
    base.mkdir(parents=True, exist_ok=True)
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
    port = int(os.environ.get("PORT", "7447"))
    # Set debug=True if you want auto-reload during development
    app.run(host="0.0.0.0", port=port, debug=False)
