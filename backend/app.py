"""FastAPI entrypoint.

An audit takes 30–90 seconds, so it runs as a background job and the frontend
polls for progress. Results are held in memory and written to /reports as JSON
and PDF — no database, because nothing here needs to outlive the process.
"""
from __future__ import annotations

import asyncio
import json
import traceback
import uuid
from datetime import datetime
from pathlib import Path

from fastapi import BackgroundTasks, FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel

import config
import services
from analyzers import GEOAnalyzer

app = FastAPI(title="GEO Auditor", version="1.0")
app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["*"],
                   allow_headers=["*"])

# Works whether frontend/ sits beside backend/ (repo layout) or inside it (some
# deploy setups flatten the tree). Falls back to the repo layout if neither exists.
_HERE = Path(__file__).resolve().parent
FRONTEND = next((c for c in (_HERE.parent / "frontend", _HERE / "frontend")
                 if (c / "index.html").exists()), _HERE.parent / "frontend")
JOBS: dict[str, dict] = {}


class AuditRequest(BaseModel):
    url: str


@app.get("/")
def index():
    f = FRONTEND / "index.html"
    if f.exists():
        return FileResponse(f)
    return {"service": "GEO Auditor", "docs": "/docs"}


@app.get("/api/health")
def health():
    return {
        "ok": True,
        "openrouter_key": bool(config.OPENROUTER_API_KEY),
        "note": "Without an OpenRouter key the live AI probe and the machine-readback "
                "test are skipped and clearly marked, not faked.",
    }


@app.post("/api/audit")
async def start_audit(req: AuditRequest, bg: BackgroundTasks):
    try:
        url = services.normalise_url(req.url)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    job_id = uuid.uuid4().hex[:12]
    JOBS[job_id] = {"id": job_id, "url": url, "state": "running",
                    "progress": "Starting", "log": [], "report": None, "error": None,
                    "started": datetime.utcnow().isoformat()}
    bg.add_task(_run_job, job_id, url)
    return {"job_id": job_id, "url": url}


async def _run_job(job_id: str, url: str):
    job = JOBS[job_id]

    def progress(msg: str):
        job["progress"] = msg
        job["log"].append(msg)

    try:
        report = await GEOAnalyzer(url, progress).run()
        data = report.to_dict()
        job["report"] = data
        job["state"] = "done"
        job["progress"] = "Done"
        stem = f"{job_id}-{report.url.split('//')[-1].replace('/', '_')[:40]}"
        (config.REPORTS_DIR / f"{stem}.json").write_text(
            json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
        try:
            services.report_to_pdf(report, config.REPORTS_DIR / f"{stem}.pdf")
            job["pdf"] = f"{stem}.pdf"
        except Exception:                              # noqa: BLE001
            traceback.print_exc()
            job["pdf"] = None
    except Exception as e:                             # noqa: BLE001
        traceback.print_exc()
        job["state"] = "error"
        job["error"] = str(e)[:400]


@app.get("/api/audit/{job_id}")
def get_job(job_id: str):
    job = JOBS.get(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="No such audit. It may have expired.")
    if job["state"] == "running":
        return {"state": "running", "progress": job["progress"], "log": job["log"][-6:]}
    if job["state"] == "error":
        return JSONResponse(status_code=200,
                            content={"state": "error", "error": job["error"]})
    return {"state": "done", "pdf": job.get("pdf"), "report": job["report"]}


@app.get("/api/report/{filename}")
def download(filename: str):
    if "/" in filename or ".." in filename:
        raise HTTPException(status_code=400, detail="Bad filename")
    path = config.REPORTS_DIR / filename
    if not path.exists():
        raise HTTPException(status_code=404, detail="Report not found")
    return FileResponse(path, filename=filename,
                        media_type="application/pdf" if filename.endswith(".pdf")
                        else "application/json")


@app.get("/api/reports")
def list_reports():
    out = []
    for p in sorted(config.REPORTS_DIR.glob("*.json"), key=lambda x: -x.stat().st_mtime)[:25]:
        out.append({"file": p.name, "pdf": p.with_suffix(".pdf").name
                    if p.with_suffix(".pdf").exists() else None,
                    "modified": datetime.fromtimestamp(p.stat().st_mtime).isoformat()})
    return out


if __name__ == "__main__":
    import uvicorn
    uvicorn.run("app:app", host="127.0.0.1", port=8000, reload=False)
