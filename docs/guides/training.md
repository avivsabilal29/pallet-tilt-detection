# Training and Calibration Guide

This guide covers two different activities that are often called "training":

1. **S5 calibration** of the classical geometry pipeline on real pallet data.
   This is required before the provisional thresholds can become production
   values.
2. **S8 supervised training** of an optional YOLO OBB model. This is advisory
   only. The classical geometry verdict remains the primary decision.

The repository currently contains the classical geometry pipeline and its
runtime. It does not yet contain a labeled dataset, a training script, an ONNX
model, or an inference sidecar. Treat the training material below as the data
and integration plan that must be implemented in S8, not as a description of
existing scripts.

## Current decision

| Question | Current position |
|---|---|
| Is geometry trained? | No. Tilt and offset come from OpenCV Hough lines, thresholding, contours, and `minAreaRect`, with thresholds in `configs/default.yaml` |
| What is trained? | Optionally a YOLO OBB detector in S8 for scene variation; it is advisory and must not block the deterministic path |
| Current thresholds | `max_tilt_deg: 1.0`, `max_offset_px: 20.0`; provisional until S5 |
| Current trigger | Camera `TriggerMode Off` free-run at 25 fps; hardware trigger is deferred to S7 |
| Current ML runtime | Not present; no Ultralytics, ONNX Runtime, or OpenVINO dependency is installed in the runtime image |

Read [../flows/runtime.md](../flows/runtime.md) for the geometry stages and
[../flows/development.md](../flows/development.md) for gate status.

## S5: real-data calibration

The goal of S5 is to replace the provisional thresholds with values supported
by real measurements and to establish a pixel-to-millimetre mapping for the
fixed camera position.

### Required inputs

- At least **20 real samples** with a mix of OK and NG pallets, as specified in
  the project plan; more samples are preferable when lighting, pallet size,
  and stack height vary.
- A reference measurement for each sample: true tilt angle and true offset in
  a known unit, plus the OK or NG label assigned by the line owner.
- The same camera, lens, mounting position, ROI, and commissioning settings
  that production will use. If the camera moves, the calibration must be
  repeated.
- Intrinsic calibration images for the lens if pixel-to-mm mapping is required,
  and a fixed working-distance geometry or homography for the camera view.

### Collecting samples from the dashboard

The dashboard **Capture photo** button in the feed panel header saves a clean
1920x1200 PNG to `data/captures/`. Each file is named
`capture_<UTC timestamp>.png`, for example `capture_20261221_052102_364Z.png`,
with millisecond resolution. The image has no overlay, so it can be used directly
for S5 measurements or S8 annotation and training. One click captures one frame;
the button is disabled while the request is in flight.

Before collecting a dataset, save the production camera profile in **Settings**
under a stable profile id and wait for the live apply ack. The profile records
the read-back exposure, gain, white balance, and color values under
`data/camera/`; the JSONL log also records the exposure and gain used for each
frame. Keep the same active profile for the whole capture session, keep the HMI
in `live` mode, and do not enter `tuning` mode or change the lens while
collecting. The audit trail in `data/camera/audit.jsonl` exists to map a session
to the profile revision and values that produced it.

Keep a separate log that maps each capture timestamp to the reference
measurement and the operator-assigned OK/NG label. Move or prune captures
outside the runtime data directory when collecting large datasets, because the
runtime writer writes every capture synchronously inside the non-RT writer
thread.

### Production flow

```mermaid
flowchart TD
    A["Define measurement scope<br/>ROI, tilt direction, offset reference"] --> B["Capture real pallet samples<br/>OK and NG, fixed camera"]
    B --> C["Record reference measurements<br/>angle, offset, unit, label"]
    C --> D["Calibrate camera and view<br/>intrinsics, homography, pixels_per_mm"]
    D --> E["Analyze samples with current pipeline"]
    E --> F["Compare tilt and offset with reference<br/>compute error and confusion"]
    F --> G{"Errors and separation acceptable?"}
    G -->|"no"| H["Adjust ROI, lighting, masks,<br/>or capture more samples"]
    H --> B
    G -->|"yes"| I["Set final max_tilt_deg and max_offset_px<br/>save calibration and report"]
    I --> J["Approve thresholds with owner"]
    J --> K["Write values to configs/default.yaml"]
```

### S5 acceptance criteria

From the project plan, the provisional targets are:

- Tilt error below **0.5 deg** and offset error below **2 px**, or the limits
  Aviv approves for the actual pallet and camera setup.
- False OK and false NG counts measured on the real sample set.
- Final `max_tilt_deg` and `max_offset_px` values approved by Aviv and written
  into `configs/default.yaml`.

The planned tooling names in the project plan are `tools/calibrate.py` for
camera/homography calibration and `tools/validate_geometry.py` for batch
validation. Those files are not present in the repository at commit `8e4c664`;
treat them as future S5 deliverables. Store calibration data under
`data/calibration/`; do not commit private pallet images or calibration data to
the repository.

## S8: optional YOLO OBB training

S8 adds a learned detector for scenes that vary more than the classical
pipeline can cover. In the intended design the detector output is advisory:
the deterministic geometry pipeline still produces `OK`, `NG`, `NO_DETECTION`,
or `FAILSAFE`, and the ML result must never gate or block that path.

### Dataset requirements

| Requirement | Recommendation | Reason |
|---|---|---|
| Image source | Raw frames from the production camera at 1920x1200 | Preserve the sensor geometry, Bayer-to-BGR path, and lens characteristics used at runtime |
| Image state | Original frames without overlay, crop, or low-resolution preview | Do not train on preview JPEG or annotated snapshots; the model must see the same information as the runtime |
| Example count | Starting target: 300-500 labeled frames for a first proof of concept | The plan does not set a fixed minimum; confirm sufficiency with the validation set and the S8 gate |
| Split | Independent train, validation, and test sets; split by capture session/time and pallet identity, not adjacent frames | Prevent near-duplicate frames from leaking between train and test |
| Coverage | OK and NG, allowed tilt range, positions near ROI edges, different stack heights, lighting, background, partial occlusion, and empty/no-pallet frames | Train and test the variation that production will see |
| Ground truth | Verdict (OK/NG) and reference tilt/offset per frame in metadata | Needed to compare model output with the geometry verdict and S5 reference |
| Labels | Rotated bounding boxes in YOLO OBB text format, with one class taxonomy agreed before annotation | Prevent label churn and ambiguous classes |

Recommended directory layout under `data/` (runtime data is excluded from git):

```text
data/
├── dataset/
│   ├── images/
│   │   ├── train/
│   │   ├── val/
│   │   └── test/
│   ├── labels/
│   │   ├── train/
│   │   ├── val/
│   │   └── test/
│   ├── data.yaml
│   └── metadata.jsonl
├── calibration/              # S5 calibration artifacts
└── models/                   # exported ONNX models and model cards
```

Each label file corresponds to one image and contains one line per object:

```text
class x1 y1 x2 y2 x3 y3 x4 y4
```

The four points are the rotated box corners in normalized image coordinates
(0 to 1), ordered around the box. Use a label tool that can review rotated
boxes and perform a second-person QA pass. Include no-object images as
negative examples with empty label files.

A `metadata.jsonl` record should at least contain:

```json
{
  "image": "images/train/000123.png",
  "session": "2026-12-21_lane1",
  "pallet_id": "P-0017",
  "timestamp": "2026-12-21T10:00:00+07:00",
  "verdict_gt": "NG",
  "tilt_deg_ref": 2.3,
  "offset_px_ref": [112.0, -18.5],
  "exposure_us": 38000.0,
  "gain": 238,
  "calibration_version": "s5-v1",
  "annotator": "initials",
  "notes": ""
}
```

### End-to-end training and integration flow

```mermaid
flowchart TD
    A["Decide label taxonomy and metric<br/>class names, OBB, advisory role"] --> B["S5 calibration<br/>fixed camera and thresholds"]
    B --> C["Collect raw production frames<br/>1920x1200, no overlay"]
    C --> D["Annotate rotated boxes<br/>QA and version dataset"]
    D --> E["Split by session<br/>train, validation, test"]
    E --> F["Train YOLO OBB model<br/>Python training environment"]
    F --> G["Evaluate on held-out test<br/>mAP, verdict confusion, failure cases"]
    G -->|"not sufficient"| C
    G -->|"accepted for advisory use"| H["Export ONNX model<br/>store in data/models"]
    H --> I["Deploy inference sidecar<br/>separate process or profile"]
    I --> J["Verify deterministic path<br/>geometry verdict remains primary"]
    J --> K["Monitor failures and collect<br/>new hard examples for retraining"]
```

### Training environment

- Training and annotation are Python work outside the deterministic runtime
  path. The plan calls for a Python-first toolchain and an ONNX export.
- The plan notes CPU or Intel Iris Xe iGPU as possible training hardware; a
  development laptop or a cloud GPU will usually shorten experiments. Training
  on the NUC while it is on a latency soak invalidates that soak.
- Ultralytics YOLO is the candidate training framework mentioned in the plan.
  Its AGPL license needs an explicit decision from Aviv before any production
  use or redistribution.
- Export the trained model to ONNX. Runtime inference should use ONNX Runtime
  or OpenVINO in a separate process; the exact dependency choice belongs in
  S8 and must be reflected in `docs/tech-stack/README.md` when added.

### S8 runtime integration rules

1. **Separate process.** Do not load the model or run inference inside the
   `rt-core` capture/geometry threads. The plan reserves a Compose profile
   (`--profile yolo`) and a sidecar process for S8; that profile is not present
   yet.
2. **Model location.** Store exported models in `data/models/` and keep them out
   of git. The S8 plan gate keeps the default runtime image below **800 MB**, but
   the measured R3 runtime image is already 1.15 GB; this conflict must be
   resolved before S8 acceptance. A model-heavy variant should be a separate
   profile or image, not the default.
3. **Bounds and deadlines.** Inference receives frames through a bounded queue
   and drops stale or excess work instead of growing memory. A late model result
   must not delay the geometry verdict.
4. **Fallback.** If the sidecar is missing, crashes, or misses its deadline, the
   geometry verdict remains available. The `ml_dead` fault scenario in
   `scripts/soak_test.py` is currently marked `skipped_na` and becomes testable
   only when the sidecar exists.
5. **Evaluation and acceptance.** Report accuracy on the held-out test set,
   including confusion with the OK/NG verdict and the effect of combining ML
   advisory output with geometry. Acceptance also requires that the default
   image size, cycle timing, and fail-safe behavior meet the S8 gate in
   [../flows/development.md](../flows/development.md).
6. **Data hygiene.** Keep raw images, labels, and model artifacts versioned and
   access-controlled. Remove unnecessary personal information from metadata; do
   not commit dataset files to the repository.

### Real-time latency check before release

Run the same type of short gates used for R3 after adding the sidecar:

- 600-frame latency sample with the sidecar running and with it stopped.
- `ml_dead` fault injection: stop or hang the inference process and confirm the
  geometry verdict and HMI state remain available.
- Memory and queue check under slow inference: bounded queue depth, no growth
  over a soak, and no deadline misses caused by inference on the RT cores.
- Only after those pass should the sidecar be enabled in production, and even
  then it remains advisory until the project changes that decision.
