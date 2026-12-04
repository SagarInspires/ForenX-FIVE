# ForenX FIVE

A local image enhancement and evidence restoration workspace for photographs and CCTV frames. The browser interface uses a loopback API with Python, OpenCV, Pillow and SQLite.

## Run on Windows

From this directory in PowerShell, with Python 3.10 or later:

```powershell
python -m pip install -r requirements.txt
python app.py --open
```

Open **http://127.0.0.1:8765**. Use `--port 8766` if the default port is occupied. The server saves cases in `cases/evidence.sqlite3`. Pass `--data path/to/evidence.sqlite3` to choose a separate database. Close the server before copying the database for backup.

OCR uses a local **Tesseract** installation with English language data. The app detects it on PATH, in the usual Windows installation location, or through the `TESSERACT_CMD` environment variable.

## Evidence workflow

1. **Import a source.** The app preserves its exact bytes and records a SHA-256 hash. The original file can be downloaded from the Evidence panel. Working views are lossless RGB8 PNGs. Images use stored pixel orientation and the first image plane of a multi-page file.
2. **Select the work area.** Drag a rectangle on the After canvas or enter X, Y, width and height in pixels. Leave the fields blank to process the whole view. Use the zoom menu to inspect pixels.
3. **Analyze degradation.** Open the Degradation analysis panel in the horizontal tool strip. Inspect shadow, highlight, clipping, sharpness and noise measurements. Try the suggested motion length and angle when the spectral heuristic produces one.
4. **Restore and compare.** Select a filter, adjust its parameters, and apply it. Each result is a separate version. Reopen any image in history to start a different sequence. Compare the active view against its source image or unprocessed video frame. Export the active PNG and its case audit JSON.
5. **Rectify and read a plate.** For perspective rectification, click the four corners clockwise, starting at the top left. Drag a point to correct it or edit its coordinates in the inspector. Run OCR on the plate ROI or rectified view. Compare the returned alternatives and their scores against the image, then record a transcription and review decision. OCR scores are engine estimates.
6. **Use more video frames when available.** Enter a zero-based frame index to extract a view. To fuse frames, enter two to eight distinct indices from nearby frames with the same subject. The first index anchors the alignment and its coordinate system defines the ROI. The audit records rejected frames, accepted transforms, scores, and frame-view hashes. Choose a validity-masked median or average. When motion blur changes between observations, enter individual frame, length and angle settings to apply deblurring before alignment. The case report provides a printable record alongside the JSON audit.

## Operations

| Operation | Processing |
| --- | --- |
| Linear motion | Normalized, sampled PSF and Wiener deconvolution. Select reflected or tapered boundaries and optionally run damped Richardson–Lucy refinement. |
| Traced motion | Samples an editable curved path into a normalized PSF. Apply separate paths to different ROIs to model varying blur across the frame. |
| Optical defocus | Compact disk PSF and the same adjustable regularized restoration pipeline. |
| Retinex lighting | Local illumination estimate and bounded luminance gain for shadow regions. |
| Rain streaks | Directional morphology and edge-weighted confidence for conservative streak suppression. |
| Glare mitigation | Highlight detection and local rolloff. Clipped regions are reported as unavailable in the affected frame. |
| Noise, tone and sharpness | Non-local means denoising, luminance-only CLAHE, input levels with midtone gamma, and unsharp masking. |
| Crop and resize | ROI crop and uniform resizing with recorded coordinate transforms. |
| Perspective | Four-point homography with its transformation matrix in the audit. |
| AI restoration | Optional local ONNX inference. The UI and audit label model outputs and downstream versions as AI-assisted candidates. |

## Enable AI restoration

Put a compatible restoration model in `models/` or set `FORENSIC_MODELS` to its directory, then refresh the page. Supply a trusted ONNX model supported by OpenCV DNN. A model must accept an RGB float32 NCHW tensor in the range 0 to 1 with height and width padded to multiples of eight, and return a same-size RGB tensor in the same range. The app crops back to the original selection, records the model name and SHA-256, and leaves surrounding pixels intact. Models and weights are supplied separately.

## Limits and storage

The workbench accepts image files up to 12 megapixels and uploads up to 100 MiB. Supported video decoding depends on the local OpenCV build. Workbench access is limited to the local machine. Case records include source and view hashes, UTC timestamps, parent versions, parameters, ROI coordinates, diagnostics, OCR variants and examiner decisions. The SQLite database is ordinary local storage. For formal evidence handling, retain the original acquisition and existing chain-of-custody records.

## Investigations, studio and audit

ForenX FIVE opens on **Cases**. Create, search, or archive investigations there. Select **Open case** to enter its Enhancement Workspace, then import or select evidence. Use **Back to Cases** to return to the directory. Existing imports from the previous version remain in **Unassigned evidence**. The studio keeps the category strip above the viewer and displays the current tool settings on the right. Use the wheel to zoom, select Pan to drag the zoomed view, and Shift-drag inside a rectangle to move it. Width and height are editable in the Selection panel. Polygon and freehand selections can be combined and inverted for compatible filters.

Preview renders an uncommitted view. Apply records the derivative. Presets are stored in the current browser profile. Reuse settings opens a recorded operation's input and loads its saved parameters. FFT visualization stores the originating image and ROI reference. Inverse FFT recomputes from that source's complex coefficients after a forward transform, since the PNG magnitude or phase display alone cannot reconstruct those coefficients.

The plate lab generates separately recorded classical candidates and provides a manual review workflow. Reblur residuals describe agreement with the observed input under the chosen kernel. They do not establish a correct reconstruction. The spatially varying tool restores each captured rectangular patch with its own traced PSF and feathers patch boundaries. For calibrated measurements, both the reference and the target must lie on the same plane after rectification.

Video stabilization uses verified optical flow and robust affine or projective motion estimation. Global mode smooths camera trajectory and local mode locks a textured region to its starting position. Clip rendering is limited to 240 frames and a resolution-dependent work budget. Derivatives are VP8/WebM with a constant nominal frame rate and without audio. Source playback depends on browser codec support. The decoder can still extract static views from some videos the browser cannot play.

Use **Verify audit** to hash the original, image and video derivatives and check the append-only ledger. The evidence audit JSON contains the entries and head checksum. To detect ledger replacement by someone with write access outside the app, retain the head separately and pass it to `GET /api/cases/{evidence_id}/verify?head={checksum}`. A database owner with full write access can replace the database and recalculate a chain. Records imported before this version are marked as legacy, since their original operation-time chain did not exist. For local password access, set `FORENX_PASSWORD` and optionally `FORENX_OPERATOR` before starting the server. Without a password, local access follows the host account's controls and the recorded operator is the case investigator or a local label.

## Verification

Run `python -B -m unittest discover -s tests -v` for the unit and integration suite. It checks synthetic blur with a known reference, PSF normalization and centering, edge handling, measured PSNR and SSIM, masked ROI operations, reproducibility, original preservation, case membership, audit verification, preview isolation, and frame alignment and stabilization.

The nighttime frame on slide 24 of [Richard Llewellyn's CIHT presentation](https://www.ciht.org.uk/media/17834/paper-5-richard-llewellyn.pdf#page=24) was also inspected qualitatively. Retinex lifted dim road regions, and glare compression reduced highlight intensity without yielding additional readable detail inside the brightest sources. The brightness mask also selected the white timestamp, a useful example of why a threshold mask needs examiner interpretation. This published frame has no clean reference, so reference-based quality metrics do not apply to it.

Run the browser end-to-end checks with Playwright. The test starts a temporary server and database, imports synthetic image and video evidence, and checks the workflow through exports and audit verification.

```powershell
python -m pip install playwright
python -m playwright install chromium
python -B -m tests.browser_e2e
```

To use a compatible browser already installed, set `FORENX_E2E_BROWSER` to its executable path. Set `FORENX_E2E_SCREENSHOT` to a PNG path to capture the tested comparison view.

## Hosted accounts on Render

The Render Blueprint enables email-and-password sign-in and generates `FORENX_PASSWORD`. In account mode this value is a registration invitation code. Retrieve it from the service's Environment settings and share it only with authorized users. Each user selects **Create an account**, enters their email, creates a ForenX FIVE password, and enters the invitation code. Later sign-ins use their own email and password. Email addresses are account identifiers. This configuration does not send verification or password-reset emails.

Cases, originals, derivatives, and audit logs are stored in a separate SQLite database for each account. Existing single-user databases remain separate. The app binds to Render's `PORT`, validates `RENDER_EXTERNAL_HOSTNAME`, and requires a session for evidence routes. The `/healthz` endpoint reports availability only.

The free service uses temporary storage. Its accounts and case data can disappear after restarts, redeploys, or idle spin-down. For durable storage, attach a persistent disk on a compatible paid Render service, set `FORENX_DATA` to a file path on that disk writable by the container user, and set `FORENX_PERSISTENT_STORAGE=1` only after mounting that disk. Account databases are created in the `accounts/` directory beside `FORENX_DATA`. Back up that directory along with the account database and per-user evidence databases. The free Blueprint does not provision a paid plan or disk.

The container includes English Tesseract OCR. Local operation remains available through `python app.py`. To test account mode locally, use `FORENX_ACCOUNTS=1` and set a private `FORENX_PASSWORD` invitation code of at least 16 characters before starting the app.

### Free durable storage with PostgreSQL

Create or claim a free [Neon project](https://console.neon.tech/), then copy its PostgreSQL connection string with TLS enabled. In Render, set `FORENX_DATABASE_URL` to that connection string on the **forenx-five** web service and select **Save and deploy**. Keep `FORENX_ACCOUNTS=1`. The app initializes its own schemas and saves accounts, sessions, cases, original uploads, derivatives, and audit history in PostgreSQL. It does not fall back to temporary storage if PostgreSQL is configured and unavailable.

When live, `/api/auth/session` reports `"temporaryStorage": false`. New accounts and cases will survive Render restarts as long as the PostgreSQL database remains available. A new PostgreSQL database starts empty. Switching storage does not move cases in the previous Render filesystem, so download any evidence and audit records you need before redeploying. Neon Free has a shared database size limit across all users of this project.

To exercise this backend in the browser suite, set `FORENX_E2E_DATABASE_URL` to a **disposable PostgreSQL test database**. The test creates account and evidence schemas, then reopens them with a fresh application store and a different local data directory.
