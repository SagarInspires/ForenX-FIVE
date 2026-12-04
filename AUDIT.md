# ForenX FIVE repository audit

## Baseline before redevelopment

- The frontend is a single vanilla JavaScript page in web/index.html, web/app.js and web/styles.css. It has horizontal category navigation, a contextual tool form, evidence selection, a canvas, comparison panes and history. There is no dashboard page or case hierarchy. Numeric ROI and pointer rectangles use active-view pixel coordinates. Perspective and trajectories use editable points. There is no affine mapping back through the entire derivative chain, reusable polygon mask, pan, or named preset.
- app.py uses Python's threaded standard-library HTTP server, loopback binding and a request header for write actions. It serves static assets, configuration, upload/list/detail, operations, original and derivative downloads, audit JSON and printable report. The /api/cases route refers to individual evidence files.
- forensic/store.py uses SQLite BLOBs for preserved original files and individually hashed PNG views. Each version records the previous view, settings and timestamp. There are no independent investigation records, hash chain, verification endpoint, operator identity, EXIF extraction or export logs. Report and operation dispatch sit inside large methods.
- forensic/processing.py implements sampled linear and traced PSFs, disk defocus, Wiener plus damped Lucy refinement, reflection/taper, heuristic degradation analysis, luminance restoration, directional rain suppression, glare rolloff, four-point perspective and ECC alignment for frame integration. Additional operations routed from store.py include denoising, CLAHE, levels, unsharp masking, crop and resize.
- forensic/integrations.py implements OCR alternatives through Tesseract and optional OpenCV ONNX inference. OCR availability requires Tesseract and AI requires separately supplied weights. AI lineage is recorded. A selected frame can be extracted and multiple frames aligned and integrated. There is no stabilized clip renderer or interactive playback.
- Missing or partial catalogue areas include standalone Fourier examination, broader spatial and geometry filters, Retinex variants, glare and rain mask views, blind candidate comparison, dedicated plate lab, authenticity, calibrated measurement, overlays, quality evaluation and persistent presets.
- Existing browser and synthetic-media checks were ad hoc. There is no checked-in test suite. The angle hint displays a stray question mark. OCR can be clicked without its executable, with failure reported by the backend. The existing resize and geometric operations use whole views, while shared ROI metadata assumes a rectangle. These gaps should be corrected at their entry points.

## Implementation plan and file impact

1. Retain the existing local stack and database. Add forensic/cases.py and forensic/audit.py. Update forensic/store.py and app.py with investigation membership, metadata, persistent verification, and backward-compatible source routes.
2. Update web/index.html, web/app.js and web/styles.css. Add web/dashboard.js for investigation management. Keep the horizontal tool groups, existing comparison workflow and existing evidence files.
3. Add forensic/spatial.py and forensic/frequency.py with standalone algorithms. Extend the existing shared operation catalogue and geometry dispatch.
4. Extend forensic/processing.py for PSF options and use a dedicated forensic/lab.py for plate candidates. Keep OCR and model inference in forensic/integrations.py.
5. Add forensic/video.py for stabilized derivatives and preserve the existing frame-integration path.
6. Add forensic/examination.py for authenticity, measurements and annotations. Keep analysis results connected to the input evidence record.
7. Update README.md and add tests/test_forenx.py for storage migration, input validation, processing, synthetic quality, alignment and audit verification. Existing files and data remain in place.

## Redevelopment file map

- `app.py` serves static assets, bounded local API requests, authenticated access when configured, printable reports, and byte-range video responses.
- `forensic/store.py` integrates the processing services with evidence and derivative transactions. `forensic/cases.py` owns investigation membership and lifecycle. `forensic/audit.py` implements the ledger and verification.
- `forensic/selection.py` validates and rasterizes ROI geometry. `forensic/geometry.py` constructs affine transforms. `forensic/spatial.py` and `forensic/frequency.py` implement the spatial and FFT operations.
- `forensic/processing.py` retains the PSF, Wiener and Richardson–Lucy routines, frame integration, glare and rain processing. `forensic/lab.py` adds candidate generation and quality metrics. `forensic/illumination.py` implements extended color and lighting corrections.
- `forensic/video.py` handles tracking and stabilization rendering. `forensic/examination.py` handles examination aids, measurement, annotations and comparison derivatives. `forensic/integrations.py` remains the Tesseract and ONNX boundary.
- `web/index.html`, `web/styles.css` and `web/app.js` implement the viewer and studio. `web/dashboard.js` manages investigations. `tests/test_forenx.py` exercises storage, transforms, image quality, video and HTTP integration.
- Existing evidence and application files were retained. Existing evidence rows are migrated into the audit chain without rewriting their stored source or derivative bytes.
