# 0002 — Local web app, single-device delivery
- Status: Accepted
- Date: 2026-07-13

## Context
The UI needs to be modern and cross-platform, but the product must stay local (ADR-0001). "Website" can mean three very different things with very different privacy implications.

## Decision
Ghirbal is a **local web app**: a small local server the user runs on their **own machine**, opened in a browser at `localhost`. Delivered as a single double-click executable that starts the server and opens the browser. **Single-device** — no cloud host and no shared company server / multi-user deployment.

## Alternatives considered
- **Native desktop app (Tauri/Electron):** heavier per-OS builds, no natural multi-user path; the browser UI is simpler and cross-platform. Rejected.
- **In-browser inference (WebGPU/WASM):** privacy-preserving but heavy on the browser and weak for larger/Arabic models. Rejected for the core.
- **Shared company server (Docker, multi-user):** was considered as a "bonus" tier, but the founder chose single-device only — which keeps "nothing leaves your device" literally true and removes auth/RBAC complexity. Rejected for now.

## Consequences
- "Nothing leaves your device" stays literally accurate.
- No login/RBAC/multi-user needed; the security surface is a single loopback server (see INV-1, R-SEC-1).
- Large batches run on one machine (background queue); there is no server tier to offload heavy volume.
