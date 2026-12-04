# ForenX FIVE

ForenX FIVE is a browser-based forensic workbench for preserving, enhancing, and reviewing photo and CCTV evidence. It keeps the original file intact and records each processing step so an examiner can compare, reproduce, and audit the result.

[Open the hosted demo](https://forenx-five.onrender.com) · [Run locally](#run-locally) · [Deploy with durable storage](#deploy-on-render) · [Run the tests](#tests)

## What it does

| Workflow | Capabilities |
| --- | --- |
| Case management | Invite-based email accounts, isolated case workspaces, evidence metadata, case search, and archiving |
| Photo examination | Rectangle, polygon, and freehand regions of interest, Before/After views, crop, levels, spatial filters, FFT, and perspective correction |
| Restoration | Linear, traced, spatially varying, and optical deblurring with PSF inspection, plus Retinex, glare, rain, and noise tools |
| Plates and CCTV | Restoration candidates, Tesseract OCR with examiner review, frame extraction, aligned fusion, and local or global stabilization |
| Evidence integrity | SHA-256 originals and derivatives, processing lineage, hash-chained audit verification, PNG and WebM export, and printable reports |
| Optional AI | Local ONNX restoration with model provenance and clear labeling of AI-assisted results |

The workspace keeps the viewer and tool settings side by side on desktop. Smaller screens use separate **Viewer**, **Tools**, and **Evidence** panes.

## Run locally

Use Python 3.10 or later and a recent browser. The commands below use PowerShell.

```powershell
git clone https://github.com/SagarInspires/ForenX-FIVE.git
cd ForenX-FIVE
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe app.py --open
```

Open [http://127.0.0.1:8765](http://127.0.0.1:8765). The default local instance binds to loopback and stores data in `cases/evidence.sqlite3`. Use `--port` or `--data` to select a different port or database. Close the server before copying its SQLite files for backup.

For local OCR, install Tesseract with English language data. The app looks on PATH and in the usual Windows installation folder. You can also set `TESSERACT_CMD` to the executable path. The Docker image includes Tesseract and English data.

## Start a case

1. Create or open an investigation from **Cases**, then import an image or video.
2. Pick a tool and draw its region of interest. For **Crop to ROI**, draw the rectangle on **Before**.
3. Use **Preview** to check a filter. **Apply** creates a separate derivative and records its settings. **Cascade** is off by default, so reapplying a filter uses the result's input. Turn it on to chain from the current output.
4. Inspect the original, output, or both side by side. Use the processing history to revisit earlier versions.
5. Export the result and audit JSON, or open the printable case report. **Verify audit** checks file hashes and the operation ledger. Retain the audit head independently if you need to detect replacement of the entire database or ledger.

For plate work, review the restored candidates against the original image before recording a transcription. OCR scores and reblur residuals are aids for comparison. Fully clipped areas lack recoverable source detail. Measurements in physical units require a calibrated reference on the same rectified plane.

## Deploy on Render

The repository includes a [Dockerfile](Dockerfile) and a [Render Blueprint](render.yaml) for a free web service. [Deploy from GitHub](https://render.com/deploy?repo=https%3A%2F%2Fgithub.com%2FSagarInspires%2FForenX-FIVE) and use `/healthz` for the availability check.

Hosted account registration uses a private invitation code. Render generates it as `FORENX_PASSWORD` in the service's Environment settings. An invited user creates a ForenX FIVE account with their email, a new app password, and that code. Later sign-ins use the user's email and app password. The app does not send verification or password-reset emails.

### Keep data across restarts

The free Blueprint starts with temporary storage. Render can clear it on idle shutdown, restart, or redeploy. For durable storage while keeping the web service on the free plan:

1. Create a [Neon PostgreSQL project](https://console.neon.tech/) and copy its TLS-enabled connection string.
2. In the Render service's **Environment** settings, set `FORENX_DATABASE_URL` to that string. Keep `FORENX_ACCOUNTS=1`.
3. Select **Save and deploy**. Check `/api/auth/session` for `"temporaryStorage": false`.

PostgreSQL stores accounts, sessions, cases, original uploads, derivatives, and audit entries. Each account has a separate evidence schema. Database credentials belong in Render's secret settings. A fresh database starts empty, so export any evidence and audit records you need before switching storage. Neon Free's storage allowance is shared by all users of the project. A paid Render persistent disk can also be used with SQLite by setting `FORENX_DATA` to a writable path on the disk and `FORENX_PERSISTENT_STORAGE=1`.

## Processing limits

- The app accepts image views up to 12 megapixels and uploads up to 100 MiB. Image working views are RGB8 PNG, with stored pixel orientation and the first image plane for multi-page files. The original upload bytes remain available separately.
- Video decoding depends on the OpenCV build. Stabilization exports silent VP8/WebM clips with a nominal constant frame rate and a maximum of 240 frames, subject to a resolution-dependent work budget.
- AI restoration requires separately supplied OpenCV-compatible ONNX weights in `models/` or the directory set by `FORENSIC_MODELS`. Models receive reflect-padded RGB float32 NCHW input in the 0–1 range and must return the same shape and range.
- Use synthetic or disposable evidence on temporary demo storage. For formal evidence handling, retain the original acquisition and your chain-of-custody records.

## Tests

Run the processing, storage, and HTTP integration tests:

```powershell
python -B -m unittest discover -s tests -v
```

Run the end-to-end browser workflow with synthetic image and video evidence:

```powershell
python -m pip install playwright
python -m playwright install chromium
python -B -m tests.browser_e2e
```

Set `FORENX_E2E_BROWSER` to use an installed Chromium browser, or `FORENX_E2E_SCREENSHOT` to save a screenshot of the tested workspace. Set `FORENX_E2E_DATABASE_URL` to a **disposable PostgreSQL test database** to exercise account isolation and case reopening across fresh store instances.

The project uses Python, OpenCV, NumPy, Pillow, SQLite or PostgreSQL, and plain browser JavaScript. See [AUDIT.md](AUDIT.md) for the architecture and redevelopment notes.
