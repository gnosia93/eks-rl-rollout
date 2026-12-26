# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## What this repo is

Mostly a **Korean-language documentation + benchmark repo**: it measures RL rollout sandboxes (OpenSandbox 1.3.1 on EKS) across runtimes (runc, runc+userns, gVisor, Kata-QEMU/Firecracker/Cloud Hypervisor, EC2 Nitro Sandbox), diagnoses GPU idle ("GPU bubble") time, and documents fixes (session reuse, tmpfs `/tmp`, async rollouts). There is no build, lint, or test suite. The "code" in `src/` is benchmark harness scripts that only run against a live EKS cluster.

- Docs live at the root (`key-findings.md`, `benchmark-results.md`, `sandbox-runtimes.md`, `opensandbox-eks-rl-guide.md`, `soci-benchmark.md`), in `bottlenecks/`, in `opensandbox/` and in `workshop/`. `README.md` is the table of contents. Add new docs there.
- Write docs in Korean, matching the existing style.
- Numbers in docs come from the raw data in `src/results/*.jsonl`. Don't invent or round measurements; regenerate tables with `src/analysis/report.py`.
- Do not add Claude `Co-Authored-By`/attribution lines to commits or PRs in this repo.
- Edit docs only through file edits in this repo. Never call the Artifact tool or any other publish/share tool unless the user explicitly asks for a published page. A mistaken call once sent an empty `/dev/null` publish while fixing a doc sentence.

## Pipeline (`src/`, numbered scripts = workshop steps)

`workshop/README.md` maps each step to its doc. Every script `cd`s to its own directory and sources `src/infra/profiles.env`.

| Step | Script | Does |
| :--- | :--- | :--- |
| 1 | `01-create-cluster.sh` | eksctl cluster (`infra/cluster.yaml`, `infra/gen-nodegroups.yaml`) |
| 2 | `02-install-runtimes.sh` | runtimeClasses (`infra/runtimes/`: gVisor, Kata Helm values, devmapper, Nitro NodePool) |
| 3 | `03-install-opensandbox.sh` | clones the OpenSandbox charts at `release-$OSB_VERSION`, installs base CRDs + one controller + **one server Helm release per profile**, then the driver pod |
| 4 | `04-run-bench.sh [profile...]` | per profile: cold create → apply warm `Pool` → warm claim → delete pool |
| 5 | `05-run-rl.sh [profile...]` | GRPO loop per profile, measuring stages T1–T6 |
| 6 | `06-report.sh` | copies jsonl from the driver to `src/results/` and renders `results/report.md` |
| 7–9 | engine / GPU-sandbox / SOCI benches | optional |
| 99 | `99-cleanup.sh` | deletes the cluster |

Examples:
```bash
./04-run-bench.sh runc-vm gvisor-vm                 # subset of profiles
SCRATCH=tmpfs TAG=tuned-tmpfs ./04-run-bench.sh     # tmpfs /tmp pools, labelled for before/after
MODES=reuse ./05-run-rl.sh runc-metal               # session reuse
PIPELINES="0 1" KS="64 32 16 8" ./05-run-rl.sh runc-metal   # sync vs async, concurrency sweep
python3 analysis/report.py --bench results/bench.jsonl --rl results/rl.jsonl --out results/report.md   # local, no cluster
```

## Architecture you need to read several files to see

- **Profiles are the central abstraction.** `infra/profiles.env` defines `PROFILES` as rows of `<profile> <runtimeClass> <secure_runtime.type> <node class>`, plus `OSB_VERSION`, `POOL_SIZE`, and `SANDBOX_IMAGE`.
  - `secure_runtime` is a per-server setting, so each profile gets its own OpenSandbox server, reachable at `http://opensandbox-<profile>.opensandbox-system.svc:80`.
  - `analysis/report.py` has a hard-coded `ORDER` list of profiles. Update it when you add a profile.
- **Generated manifests.** `infra/opensandbox/render.sh` renders server Helm values and `Pool` CRs per profile into `infra/opensandbox/out/` (gitignored). `SCRATCH=tmpfs` renders into `out-tmpfs/` instead.
  - Per-profile quirks live in `render.sh`: `*-userns` gets `hostUsers: false`; Nitro gets requests equal to its VM size, and its throttle-disabling annotations only under tmpfs.
  - Change pod-spec things like volumes in `render.sh`, never in the generated files. Warm-pool pods start before any request, so these settings must be in the `Pool` template.
- **Everything runs inside the `driver` pod** (`k8s/driver.yaml`, namespace `rl-bench`, on the GPU node). This keeps the GPU→sandbox network hop (T3) realistic.
  - There is no image build. `sync-code.sh` pushes `bench/sandbox_bench.py`, `rl/grpo_sandbox.py`, and `analysis/report.py` into ConfigMap `rl-code`, mounted at `/code`, and waits until the pod sees the new files. The run scripts call it automatically.
  - Adding a new Python file to the driver means editing `sync-code.sh`.
  - Results append to `/results/*.jsonl`, a hostPath on the GPU node. `06-report.sh` pulls them back.
- **`rl/grpo_sandbox.py`** is a real GRPO loop (Qwen2.5-Coder-0.5B on MBPP) with stage timings T1–T6. These follow the definitions in `bottlenecks/gpu-bubble-diagnosis.md`, and `report.py` depends on those field names.
  - `--sandbox-mode cold|warm|reuse`, `--staleness` (0 = sync, ≥1 = queue-based async), `--max-inflight` (K), and `--jail bwrap` (per-rollout isolation in reuse mode).
- **Result tagging.** Every run writes a `tag` (`baseline` by default, `tuned-*` for tuning runs). When there are two or more tags, `report.py` produces before/after tables.
  - `*-c5metal.jsonl` holds an older bare-metal generation, kept for comparison. Files named `*.invalid-*` / `*.run2-old-*` are superseded data; don't use them in docs.
- **Nitro capacity limit.** Nitro nodes hold about 60 sandboxes, so the scripts cap its concurrency at 48 instead of 64. Keep that special case when changing the defaults.
