"""Shared job lifecycle for synchronous CLI and asynchronous HTTP callers."""

import gzip
import json
import shutil
import tempfile
import threading
import time
import uuid
from copy import deepcopy
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path

from app.audio_analysis import analyze_audio, estimate_key
from app.config import ACTIVE_METADATA, CACHE_DIR, MAX_ACTIVE_JOBS
from app.media import (
    can_passthrough,
    convert_audio,
    copy_original,
    download_source,
    metadata_from_info,
    warnings_for,
)
from app.restoration import restore_to_pcm24


jobs_lock = threading.Lock()
metadata_lock = threading.Lock()
jobs = {}
executor = ThreadPoolExecutor(max_workers=MAX_ACTIVE_JOBS)


def create_job(input_kind, input_value, output_format, output_dir, restore=None, engine="auto"):
    """Register a queued job and return a detached public snapshot."""
    job_id = uuid.uuid4().hex
    now = time.time()
    job = {
        "id": job_id,
        "created_at": now,
        "created_at_display": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "updated_at": now,
        "input_kind": input_kind,
        "input_value": input_value,
        "format": output_format,
        "output_dir": str(output_dir),
        "restore": restore,
        "engine": engine,
        "status": "queued",
        "progress": "Waiting",
        "warnings": [],
    }
    with jobs_lock:
        jobs[job_id] = job
    return deepcopy(job)


def get_job(job_id):
    """Return a detached snapshot safe to serialize outside the state lock."""
    with jobs_lock:
        return deepcopy(jobs[job_id])


def update_job(job_id, **changes):
    with jobs_lock:
        jobs[job_id].update(changes)
        jobs[job_id]["updated_at"] = time.time()
        return deepcopy(jobs[job_id])


def add_warning(job_id, warning):
    """Append a warning without racing another worker update."""
    with jobs_lock:
        current = list(jobs[job_id].get("warnings", []))
        current.append(warning)
        jobs[job_id]["warnings"] = current
        jobs[job_id]["updated_at"] = time.time()
        return deepcopy(jobs[job_id])


def public_jobs():
    """Return newest-first snapshots, never the mutable internal dictionaries."""
    with jobs_lock:
        ordered = sorted(jobs.values(), key=lambda item: item["created_at"], reverse=True)
        return deepcopy(ordered)


def append_metadata(report):
    """Append and rotate the report ledger as one synchronized operation."""
    with metadata_lock:
        CACHE_DIR.mkdir(parents=True, exist_ok=True)
        with ACTIVE_METADATA.open("a") as handle:
            handle.write(json.dumps(report, sort_keys=True) + "\n")
        with ACTIVE_METADATA.open() as handle:
            lines = sum(1 for _ in handle)
        if lines >= 50:
            archive = CACHE_DIR / f"metadata-{int(time.time())}.jsonl"
            ACTIVE_METADATA.rename(archive)
            with archive.open("rb") as source, gzip.open(f"{archive}.gz", "wb") as dest:
                shutil.copyfileobj(source, dest)
            archive.unlink(missing_ok=True)


def process_job(job_id):
    job = get_job(job_id)
    input_kind = job["input_kind"]
    input_value = job["input_value"]
    output_format = job["format"]
    output_dir = Path(job["output_dir"]).expanduser()

    workdir = Path(tempfile.mkdtemp(prefix=f"formydj-{job_id}-"))
    try:
        update_job(job_id, status="downloading", progress="Preparing source")
        if input_kind == "url":
            source_path, info_path, thumbnail_path = download_source(input_value, workdir)
            source_url = input_value
        else:
            source_path = Path(input_value)
            info_path = None
            thumbnail_path = None
            source_url = None

        update_job(job_id, status="analyzing", progress="Reading metadata")
        metadata = metadata_from_info(info_path, source_path, source_url)
        update_job(
            job_id,
            title=metadata.get("title"),
            artist=metadata.get("artist") or metadata.get("uploader"),
            genre=metadata.get("genre"),
            duration_seconds=metadata.get("duration"),
            cover_url=metadata.get("thumbnail"),
            warnings=warnings_for(metadata, output_format),
        )

        key = None
        try:
            key = estimate_key(source_path, workdir)
        except Exception as exc:
            add_warning(job_id, f"Key estimate failed: {exc}")
        update_job(job_id, estimated_key=key)  # surface key as soon as it's known

        bpm = None
        waveform = []
        try:
            bpm, waveform = analyze_audio(source_path, workdir)
        except Exception as exc:
            add_warning(job_id, f"Audio analysis failed: {exc}")
        update_job(job_id, estimated_bpm=bpm, waveform=waveform)  # surface BPM + waveform live

        restoration_stats = None
        update_job(job_id, status="converting", progress=f"Writing {output_format.upper()}")
        if output_format == "original":
            output_path = copy_original(source_path, metadata, output_dir, thumbnail_path=thumbnail_path)
        elif can_passthrough(source_path, output_format):
            output_path = copy_original(
                source_path,
                metadata,
                output_dir,
                thumbnail_path=thumbnail_path,
                suffix_override=output_format,
            )
        elif output_format in {"wav", "aiff"} and job.get("restore") is not False:
            fmt_upper = output_format.upper()
            update_job(job_id, status="converting", progress=f"Restoring 24-bit {fmt_upper}")
            allow_neural = job.get("restore") is True or bool(metadata.get("is_lossy"))
            output_path, restoration_stats = restore_to_pcm24(
                source_path,
                metadata,
                output_dir,
                workdir,
                output_format=output_format,
                thumbnail_path=thumbnail_path,
                allow_neural=allow_neural,
                engine=job.get("engine") or "auto",
            )
            if metadata.get("is_lossy") and restoration_stats:
                tp = restoration_stats.get("final_true_peak_dbtp")
                fc = restoration_stats.get("cutoff_hz")
                mode_str = str(restoration_stats.get("mode") or "")
                if mode_str.startswith("neural_") and fc:
                    eng_lbl = "Apollo" if "apollo" in mode_str else "MPASCNet"
                    note = f"Restored lossy source to 24-bit {fmt_upper} via {eng_lbl} ({tp} dBTP, high-band {fc / 1000.0:.1f} -> 20.5 kHz)"
                elif fc:
                    note = f"Unclipped lossy source to 24-bit {fmt_upper} ({tp} dBTP, intact {fc / 1000.0:.1f} kHz top preserved)"
                else:
                    note = f"Unclipped lossy source to 24-bit {fmt_upper} ({tp} dBTP)"
                generic_warn = f"{fmt_upper} output is converted from a lossy source"
                current_warnings = [
                    note if w == generic_warn else w
                    for w in get_job(job_id).get("warnings", [])
                ]
                if allow_neural and restoration_stats.get("missing_restore_extras") and restoration_stats.get("route_class") in {"class_a_full_ai_bwe", "stdlib_no_dsp"}:
                    current_warnings.append("Run 'formydj setup' (or 'pip install numpy scipy torch') to enable Audio-DLSS neural restoration")
                if restoration_stats.get("neural_error"):
                    current_warnings.append(f"Neural high-band synthesis skipped ({restoration_stats['neural_error']})")
                update_job(job_id, warnings=current_warnings)
        else:
            output_path = convert_audio(source_path, metadata, output_dir, output_format, thumbnail_path=thumbnail_path)
        report = {
            "id": job_id,
            "created_at": job["created_at"],
            "input_kind": input_kind,
            "input_value": input_value,
            "output_path": str(output_path),
            "output_format": output_format,
            "metadata": metadata,
            "estimated_key": key,
            "estimated_bpm": bpm,
            "waveform": waveform,
            "restoration": restoration_stats,
            "warnings": get_job(job_id).get("warnings", []),
        }
        append_metadata(report)
        update_job(
            job_id,
            status="finished",
            progress="Done",
            output_path=str(output_path),
            restoration=restoration_stats,
            report=report,
        )
    except Exception as exc:
        update_job(job_id, status="failed", progress="Failed", error=str(exc))
    finally:
        shutil.rmtree(workdir, ignore_errors=True)


def enqueue(input_kind, input_value, output_format, output_dir, restore=None, engine="auto"):
    """Create a job and schedule it on the shared worker pool."""
    job = create_job(input_kind, input_value, output_format, output_dir, restore=restore, engine=engine)
    executor.submit(process_job, job["id"])
    return job


def run_sync(input_kind, input_value, output_format, output_dir, restore=None, engine="auto"):
    """Create and complete a job in the current thread for CLI callers."""
    output_path = Path(output_dir).expanduser()
    output_path.mkdir(parents=True, exist_ok=True)
    job = create_job(input_kind, input_value, output_format, output_path, restore=restore, engine=engine)
    process_job(job["id"])
    return get_job(job["id"])
