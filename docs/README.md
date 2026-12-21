# Documentation

This directory is the reference set for the pallet tilt detection project. The
root [README](../README.md) is the entry point; each subdirectory has its own
README that defines the scope of the files in that directory.

The documentation was reviewed against the repository at commit `8e4c664`
(2026-12-21), including the dashboard and camera settings additions. Measured validation results are dated in
[flows/development.md](flows/development.md); they describe the deployment host
and the image that produced them, not a claim that applies unchanged to every
machine.

## Reading order

| Reader | Read in this order | Goal |
|---|---|---|
| New contributor | [../README.md](../README.md) -> this file -> [architecture](architecture/README.md) -> [tech stack](tech-stack/README.md) -> [runtime flow](flows/runtime.md) -> [development flow](flows/development.md) | Understand the system, then the build and change workflow |
| Operator or integrator | [../README.md](../README.md) -> [guides/usage.md](guides/usage.md) -> [architecture](architecture/README.md) | Install, configure, run, probe, and troubleshoot the stack |
| Vision or ML engineer | [architecture](architecture/README.md) -> [runtime flow](flows/runtime.md) -> [guides/training.md](guides/training.md) | Understand the geometry pipeline and the optional training path |
| Reviewer | [flows/development.md](flows/development.md) -> [flows/runtime.md](flows/runtime.md) -> [tech-stack](tech-stack/README.md) | Check phase status, gates, and design decisions |

## Folder map

| Path | Scope |
|---|---|
| [architecture/README.md](architecture/README.md) | Processes, threads, shared memory contract, real-time design, fail-safe behavior, deployment topology |
| [tech-stack/README.md](tech-stack/README.md) | Languages, libraries, versions, hardware, container stages, and tooling |
| [flows/README.md](flows/README.md) | Index for the technical and end-to-end runtime flow and the Python-to-C++ development flow |
| [flows/runtime.md](flows/runtime.md) | Acquisition, geometry, decision, HMI, logging, and failure paths with Mermaid diagrams |
| [flows/development.md](flows/development.md) | Phase map, why the RT core moved from Python to C++, gates, and current status |
| [guides/README.md](guides/README.md) | Index for operating and data training guides |
| [guides/usage.md](guides/usage.md) | Build, run, configure, probe, tune the host, move offline, test, and troubleshoot |
| [guides/training.md](guides/training.md) | S5 calibration data and the optional S8 YOLO OBB training and inference workflow |

## Document rules

- One topic has one canonical document. The table above names it; other files
  link to it instead of repeating the full table.
- Commands in [guides/usage.md](guides/usage.md) are written for the repository
  root and for Ubuntu 24.04 LTS with Docker Engine and Compose v2.
- Mermaid blocks stay as editable text. Use short node identifiers, quote
  labels that contain `/`, `*`, `(`, `)`, `:`, or `<br/>`, and validate the
  blocks with Mermaid CLI before merging a diagram change.
- Separate verified facts from open decisions. Dates, measured values, failed
  conditions, and pending gates are explicit. Provisional settings such as
  `max_tilt_deg` and `max_offset_px` keep that label.
- Keep English technical documentation in the files under `docs/`. Code comments
  and runtime log messages in the repository are a mix of English and
  Indonesian; do not translate runtime keys or field names.

## Keeping documents in sync

| Change | Update at least |
|---|---|
| Process, thread, shared memory contract, or fail-safe behavior | `architecture/README.md`, `flows/runtime.md`, root summary if the public behavior changed |
| Camera settings mailbox, tuning mode, or profile precedence | `architecture/README.md`, `flows/runtime.md`, `guides/usage.md` |
| Build, run, environment variable, volume, or endpoint | `guides/usage.md`, root quick start, `architecture/README.md` if topology changed |
| Phase order, gate result, or RT implementation choice | `flows/development.md`, root status summary |
| Dependency, runtime version, or image stage | `tech-stack/README.md`, `guides/usage.md` if a command changed |
| Dataset, calibration, or ML inference rule | `guides/training.md`, `flows/development.md` if phase status changed |
| Directory layout or new documentation folder | Root directory tree, this index, and the new folder README |
| New Mermaid diagram | Render and label-check every block in the changed document before handover |
