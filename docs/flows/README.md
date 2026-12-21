# Flows

This folder contains two views of how the system moves:

- [runtime.md](runtime.md): the technical flow from camera capture to verdict,
  shared memory, HMI, and persistence, plus the end-to-end frame lifecycle and
  failure paths.
- [development.md](development.md): how the project moved from the Python
  reference pipeline to the C++ `rt-core` path, which gates were run, and the
  current phase status.

Both documents use Mermaid diagrams stored as text in the Markdown source. The
architecture boundaries are described in
[../architecture/README.md](../architecture/README.md); operational commands
belong in [../guides/usage.md](../guides/usage.md).
