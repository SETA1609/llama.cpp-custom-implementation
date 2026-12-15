# Geekom A9 Max Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Run Qwen3.6-35B-A3B on the Radeon 890M through a CMake Vulkan build, add a container image (podman first, docker second) that builds the project, then migrate the build to Zig in small steps and add the Go MCP bridge.

**Architecture:** Host first, container second, Zig third. A working CMake Vulkan build on the host is the reference for every later step. The container builds the same CMake target and later also the Zig target, and runs `llama-server` with `/dev/dri` passed through. Zig and Go code live in new directories and never edit upstream files.

**Tech Stack:** CMake + Ninja, Mesa RADV, glslc (shaderc), podman (rootless), Zig 0.17.1, Go, systemd user units.

**Spec:** [amd-890m-vulkan-and-zig-build.md](amd-890m-vulkan-and-zig-build.md), [mcp-server-go.md](mcp-server-go.md)

## Global Constraints

- CMake stays the supported build path in every task. Zig is experimental until Task 9 passes.
- Zig pin: 0.17.1 in `.zigversion` and `build.zig.zon`.
- Vulkan only (RADV). No `amdvlk`, no ROCm build.
- Flags: `-ngl 99 --flash-attn on --cache-type-k q8_0 --cache-type-v q8_0 -c 32768 --jinja`.
- MCP bridge is stdio only, no network listener beyond `llama-server` on `127.0.0.1:8080`.
- MCP bridge lists exactly two tools, `search` and `execute`. `search` needs a pattern of at least 3 letters, an empty query returns only an example. `execute` runs a plan of bridge commands, never shell commands.
- Repo text rules from `AGENTS.md`: ASCII only (no emdash, no arrows), commit trailer `Assisted-by:`, ask before every `git commit` or `git push`.
- Container: rootless podman is the default. Docker works too but this user is not in the `docker` group.
- Record every measurement next to the kernel version (`uname -r`).

## Machine state found on 2026-12-11

| Item | State | Consequence |
| --- | --- | --- |
| Kernel | 7.3.6 | PerfOpt (7.4) not available yet. Benchmark now, again after the upgrade. |
| GPU | Strix `c6:00.0`, `/dev/dri/renderD128` is `crw-rw-rw-` | Container needs `--device /dev/dri` only, no group tricks. |
| Installed | `vulkan-radeon`, `vulkan-icd-loader`, `shaderc`, `glslang`, `cmake`, `base-devel`, `git`, `zram-generator`, podman 5.x | Nothing to do for these. |
| Missing | `ninja`, `vulkan-headers`, `spirv-headers`, `vulkan-tools`, `go`, `zig` | Task 1 and later tasks install them. |
| zram | `/dev/zram0` 8G, `lzo-rle`, prio 100, plus 27G btrfs swapfile at prio 0 | Plan wants `zstd` and `ram / 2`. Task 2. |
| zswap | already off (`zswap.enabled=0` on cmdline) | Nothing to do. |
| GTT | `ttm.pages_limit=4989359` (about 19 GiB) already on cmdline | Shared heap is already raised. Check it still fits with the BIOS carve-out in Task 3. |
| GPU power level | `auto` | Task 2 tests `high`. |
| Docker | permission denied on the socket | Use podman. |
| Models | `~/models` does not exist | Task 3 creates it and downloads the GGUF. |

## Review Focus

- Model file missing or truncated: the run script must fail with a clear message, not a stack of Vulkan errors.
- Two Vulkan devices visible (iGPU and llvmpipe CPU): the container must pick the Radeon, `--list-devices` is the check.
- `/dev/dri` not passed to the container: the image must fall back to llvmpipe and the smoke test must fail loudly, not silently run on CPU.
- Container build cache: editing one source file must not redo the 170 shaders.
- Zig path adds a source file that CMake does not know (and the reverse): Task 9 must fail on drift.

## File Structure

| Path | Responsibility | Task |
| --- | --- | --- |
| `scripts/amd-890m/run-server.sh` | exists; wrapper for the server flags | 3 |
| `scripts/amd-890m/bench.sh` | `llama-bench` matrix, writes a results line with kernel version | 3 |
| `scripts/amd-890m/sysfs-perf.sh` | read, set and undo `power_dpm_force_performance_level` | 2 |
| `containers/Containerfile` | multi-stage build and runtime image | 4 |
| `scripts/amd-890m/container.sh` | `build`, `run`, `check`, `shell` through podman or docker | 5 |
| `build.zig`, `build.zig.zon`, `.zigversion`, `zbuild/*.zig` | Zig build, one file per node of the DAG | 6 to 9 |
| `tools/mcp-server-go/` | Go MCP bridge | 10 to 11 |
| `~/.config/systemd/user/llama-server.service` | user service (not in the repo, template in `scripts/amd-890m/`) | 12 |

---

### Task 1: Host toolchain and CMake Vulkan baseline

**Files:**
- Create: `build/` (git-ignored)

**Interfaces:**
- Produces: `./build/bin/llama-server`, `llama-cli`, `llama-bench`; the reference every later task compares against.

- [ ] **Step 1: Install missing packages**

```bash
sudo pacman -S --needed ninja vulkan-headers spirv-headers vulkan-tools
```

- [ ] **Step 2: Check the GPU is visible**

Run: `vulkaninfo --summary`
Expected: a device named `AMD Radeon Graphics (RADV GFX1150)` or similar, driver `radv`. If only `llvmpipe` shows, stop and fix the driver first.

- [ ] **Step 3: Configure and build**

```bash
cmake -B build -G Ninja -DGGML_VULKAN=ON -DCMAKE_BUILD_TYPE=Release
cmake --build build -j 24
```

Expected: ends without errors; `ls build/bin/llama-server` exists. Note the wall time of the first build (needed for Task 5 and 9 comparisons).

- [ ] **Step 4: Verify the device**

Run: `./build/bin/llama-cli --list-devices`
Expected: a `Vulkan0` line naming the Radeon 890M.

- [ ] **Step 5: Commit nothing.** `build/` is ignored. Run `git status` and confirm it is clean.

### Task 2: System tweaks (zram, power level), measured one at a time

**Files:**
- Create: `scripts/amd-890m/sysfs-perf.sh` with subcommands `show`, `high`, `auto`.
- Modify (system, not repo): `/etc/systemd/zram-generator.conf`, `/etc/sysctl.d/99-vm-zram-parameters.conf`

**Interfaces:**
- Consumes: `build/bin/llama-bench` from Task 1 (needs a model, so do the baseline in Task 3 first and come back here for the A/B runs).
- Produces: a decision per tweak, written into section 4 of the 890M plan.

- [ ] **Step 1: Write `sysfs-perf.sh`.** Find the card whose `device/vendor` is `0x1002` instead of hard-coding `card1`. `show` prints the current value, `high` and `auto` write it with `sudo tee`. Verify: `scripts/amd-890m/sysfs-perf.sh show` prints `auto`.
- [ ] **Step 2: Do Task 3 first**, then run `bench.sh` with `auto` and with `high`. Keep `high` only if tokens per second rise and temperature stays acceptable (check `sensors`). Persist with the udev rule from the 890M plan only if kept.
- [ ] **Step 3: Switch zram to zstd.** Current device is `lzo-rle`. Write the two config files from section 4b of the 890M plan, then `sudo systemctl daemon-reload && sudo systemctl restart systemd-zram-setup@zram0.service`. If the restart is refused because the device is in use, run `sudo swapoff /dev/zram0` first. Verify: `zramctl` shows `zstd`.
- [ ] **Step 4: A/B under load.** Run `bench.sh` plus the usual desktop programs open, with and without the sysctl values. Keep them if speed is equal or better and nothing is killed.
- [ ] **Step 5: Commit** the script only (ask the user first).

### Task 3: Model, run script and baseline numbers

**Files:**
- Create: `scripts/amd-890m/bench.sh`
- Modify: `scripts/amd-890m/run-server.sh` only if a flag in it is wrong for this fork (check against `./build/bin/llama-server --help`).

**Interfaces:**
- Produces: `~/models/Qwen3.6-35B-A3B-UD-Q4_K_XL.gguf`; `bench.sh [extra llama-bench args]` appends one line per run to `~/models/bench-results.tsv` with columns `date, kernel, git sha, args, pp512, tg128`.

- [ ] **Step 1: Download the model (22.36 GB).** `mkdir -p ~/models`, then `./build/bin/llama-server -hf unsloth/Qwen3.6-35B-A3B-GGUF:UD-Q4_K_XL --help` is not needed; use `hf download unsloth/Qwen3.6-35B-A3B-GGUF Qwen3.6-35B-A3B-UD-Q4_K_XL.gguf --local-dir ~/models` or the `-hf` flag on first server start. Verify: file size is about 22.36 GB and `df -h ~` shows room (btrfs root, check free space first).
- [ ] **Step 2: First load.** Run `scripts/amd-890m/run-server.sh` with `GGML_VK_MEMORY_LOGGER=1`. Expected: all layers offloaded, server answers `curl -s 127.0.0.1:8080/health`. This answers the open question from the plan: do 22 GB of weights fit with the 16 GB carve-out. If not, follow the fallback order in section 3 (BIOS carve-out, `--n-cpu-moe`, `-lm none`).
- [ ] **Step 3: Write `bench.sh`.** Runs `llama-bench -m <model> -ngl 99 -fa on -p 512 -n 128 -lm none "$@"` and appends the result. Verify: running it twice adds two lines.
- [ ] **Step 4: Baseline matrix.** Run `-lm mmap` vs `-lm none`, and a `-d 16384` row. Write the results table into section 3 of the 890M plan.
- [ ] **Step 5: Commit** `bench.sh` and the plan update (ask first).

### Task 4: Containerfile

**Files:**
- Create: `containers/Containerfile` (the root `.dockerignore` already excludes `build*/` and `models/*`, and podman reads it, so no extra ignore file)

**Interfaces:**
- Produces image targets: `toolchain` (build tools only), `build-cmake` (CMake Vulkan build), `server` (runtime with `llama-server`), `dev` (toolchain plus Zig and Go, used from Task 6). Build argument `ZIG_VERSION` default `0.17.1`.

Design decisions:

- Base `docker.io/library/archlinux:latest`. It matches the host Mesa and `glslc` versions, so a result in the container means the same as on the host. The existing `.devops/vulkan.Dockerfile` (Ubuntu 26.04) stays untouched and is the reference for the runtime layers.
- Zig is downloaded as the pinned tarball from `ziglang.org/download`, verified against the sha256 in the download index, not taken from pacman (Arch may be on another version).
- Cache: the CMake build runs with a cache mount (`RUN --mount=type=cache,target=/app/build`), so a source edit rebuilds only what changed. Layer caching alone cannot do this, because `COPY . .` comes before the build. Binaries are copied to `/app/out` inside the same `RUN`.
- The web UI stage from `.devops/vulkan.Dockerfile` (node build of `ui/apps/chat`) is copied as is, because the server needs `ui/apps/chat/dist`.
- Runtime stage installs only `vulkan-radeon`, `vulkan-icd-loader`, `libgomp`, `curl`, copies binaries and `.so` files, `HEALTHCHECK` on `/health`, `ENV LLAMA_ARG_HOST=0.0.0.0`.
- Native flags cannot be used inside a generic image: the container build passes `-DGGML_NATIVE=OFF -DGGML_AVX=ON -DGGML_AVX2=ON -DGGML_FMA=ON -DGGML_F16C=ON -DGGML_BMI2=ON -DGGML_AVX512=ON -DGGML_AVX512_VBMI=ON -DGGML_AVX512_VNNI=ON -DGGML_AVX512_BF16=ON` (Zen 5 set, tag the image `-znver5`). Option names checked with `cmake -LH` on the host build.
- Podman builds OCI images by default and ignores `HEALTHCHECK`, so build with `--format docker`.

- [ ] **Step 1: Write the `toolchain` and `build-cmake` stages.** Verify: `podman build -f containers/Containerfile --target build-cmake -t llama-build:cmake .` ends with exit 0.
- [ ] **Step 2: Write the `server` stage.** Verify: `podman build --target server -t llama-server:vulkan .` and `podman images` shows it under 3 GB.
- [ ] **Step 3: Verify GPU access.**

```bash
podman run --rm --device /dev/dri llama-server:vulkan --list-devices
```

Expected: `Vulkan0` is the Radeon 890M, not `llvmpipe`. Also run it once without `--device /dev/dri` and confirm it does not list the Radeon (this is the Review Focus case).
- [ ] **Step 4: Verify the cache.** Touch one `.cpp` file under `src/`, rebuild, and confirm the shader layer shows `CACHED` in the output.
- [x] **Step 5: Result (2026-12-12).** Done and verified:
  - `build-cmake` full build 3m14s to 3m47s (host: 2m37s). Image `llama-server:vulkan-znver5` is 843 MB.
  - `--device /dev/dri` lists `Vulkan0: AMD Radeon 890M Graphics (RADV STRIX1)`. Without it the device list is empty (no silent CPU fallback).
  - One-line edit of `src/llama-vocab.cpp` rebuilt in 14 s (65 Ninja steps, no shader recompiled).
  - `dev` target: `zig version` 0.17.1 (sha256 checked), Go 1.27.5, `glslc` 2026.4.
- [ ] **Step 6: Commit** (ask first).

### Task 5: container.sh (podman first, docker fallback)

**Files:**
- Create: `scripts/amd-890m/container.sh`

**Interfaces:**
- Consumes: image targets from Task 4.
- Produces: `container.sh build [target]`, `container.sh run` (starts `llama-server` with the flags of Task 3, `-v ~/models:/models:ro`, `-p 127.0.0.1:8080:8080`), `container.sh check` (runs `--list-devices` and fetches `/health`), `container.sh shell`.

- [ ] **Step 1: Engine detection.** Use `podman` if present, else `docker`; `CONTAINER_ENGINE` overrides. If docker is chosen and `docker info` fails, print "add yourself to the docker group or use podman" and exit 1.
- [ ] **Step 2: `run` binds to `127.0.0.1` only** (`-p 127.0.0.1:8080:8080`), so nothing is exposed on the LAN. Add `--security-opt label=disable` only if SELinux is enforcing (it is not on Arch; check with `getenforce` when present).
- [ ] **Step 3: Verify:** `scripts/amd-890m/container.sh run` in one terminal, `scripts/amd-890m/container.sh check` in another. Expected: `/health` returns `{"status":"ok"}` and a short completion works.
- [ ] **Step 4: Compare** `bench.sh` numbers host vs container. Accept up to 3 percent difference. A larger gap means the image is missing a flag (usually CPU feature flags or `GGML_NATIVE`).
- [ ] **Step 5: Verify docker too** after `sudo usermod -aG docker $USER` and a re-login, if the user wants docker. Same commands, `CONTAINER_ENGINE=docker`.
- [ ] **Step 6: Commit** (ask first).

---

## Zig migration (starts only after Tasks 1 to 5 pass)

Each task is its own pull request-sized change, and the acceptance criteria come from section 7 of the 890M plan. Time-box Task 8 (Vulkan shaders) and stop the migration there if the shader pipeline cannot match CMake.

### Task 6: Zig toolchain in the `dev` image and skeleton

**Files:**
- Create: `build.zig`, `build.zig.zon`, `.zigversion`, `zbuild/options.zig`
- Modify: `containers/Containerfile` (add the `dev` target)

**Interfaces:**
- Produces: `zbuild/options.zig` exporting `pub const Options = struct { optimize: std.builtin.OptimizeMode, vulkan: bool, gpu_target: []const u8, backend_dl: bool, cpu_only: bool, glslc: ?[]const u8, tools: []const u8, tests: bool }` and `pub fn read(b: *std.Build) Options`. Option names and defaults are the table in section 6 of the 890M plan.

- [ ] **Step 1:** Run Zig only inside the `dev` image (`container.sh shell`), so the host stays without Zig until the migration proves useful. Verify: `zig version` prints `0.17.1`.
- [ ] **Step 2:** Write `options.zig` and a root `build.zig` that reads it. Verify: `zig build --help` lists `-Dvulkan`, `-Dgpu-target`, `-Dcpu`, `-Dbackend-dl`, `-Dcpu-only`, `-Dglslc`, `-Dtools`, `-Dtests`.
- [ ] **Step 3:** Check every Zig API name against 0.17.1 (`std.Build` docs) before use. The 890M plan says names such as `addRunArtifact` and `addDepFileOutputArg` were not verified.
- [ ] **Step 4: Commit** (ask first). Verify `git diff --stat master` shows only new files plus the Containerfile.

### Task 7: ggml-base and ggml-cpu in Zig (CPU only)

**Files:**
- Create: `zbuild/ggml_base.zig`, `zbuild/ggml_cpu.zig`, `zbuild/cmake_defines.md` (table of every CMake definition per file group)
- Test: `zbuild/tests/link_smoke.c`

**Interfaces:**
- Consumes: `Options` from Task 6.
- Produces: `pub fn addGgmlBase(b: *std.Build, o: Options, target, optimize) *std.Build.Step.Compile` and `pub fn addGgmlCpu(...) *std.Build.Step.Compile`.

- [ ] **Step 1:** Write `link_smoke.c`: calls `ggml_init`, builds a 4x4 `ggml_mul_mat` graph, computes it with the CPU backend, asserts the result against a hand value. It must fail to link before the Zig files exist.
- [ ] **Step 2:** Produce `cmake_defines.md` from `build/compile_commands.json` (Task 1 build with `-DCMAKE_EXPORT_COMPILE_COMMANDS=ON`) by grouping `-D` flags per file.
- [ ] **Step 3:** Implement the two functions for x86_64 with `-Dcpu=znver5` default. Reproduce the arch file selection and AVX-512 defines from `ggml/src/ggml-cpu/CMakeLists.txt`.
- [ ] **Step 4:** Verify: `zig build -Dvulkan=false test` passes and `git diff master -- CMakeLists.txt ggml` is empty.
- [ ] **Step 5: Commit** (ask first).

### Task 8: Vulkan shader pipeline and ggml-vulkan in Zig

**Files:**
- Create: `zbuild/vulkan_probe.zig`, `zbuild/vulkan_shaders_gen.zig`, `zbuild/vulkan_shaders.zig`, `zbuild/ggml_vulkan.zig`, `zbuild/ggml.zig`, `zbuild/smoke.zig`

**Interfaces:**
- Consumes: `addGgmlBase`, `addGgmlCpu`.
- Produces: `addVulkanProbe(b, glslc) []const []const u8` (the `GGML_VULKAN_*_GLSLC_SUPPORT` defines), `addShaderGen(b, defines) *Compile` (host target), `addShaders(b, gen, glslc) Generated` (header plus 170 `.comp.cpp` outputs), `addGgmlVulkan(...)`, `addGgml(...)`.

- [ ] **Step 1:** Count the reference: `ls build/ggml/src/ggml-vulkan/vulkan-shaders-gen* ` and the generated `.cpp` list from the Task 1 build. Save the count and the file names to compare.
- [ ] **Step 2:** Probe and generator first. Verify: the generator binary builds for the host and runs with `--help`.
- [ ] **Step 3:** Shaders. Verify: the set of generated `.comp.cpp` files equals the CMake set, and editing one `.comp` file rebuilds exactly one shader (`zig build --summary all`, count of rebuilt steps).
- [ ] **Step 4:** `ggml_vulkan.zig`, `ggml.zig`, `smoke.zig`. Verify: `zig build smoke -Dvulkan=true` prints the Radeon 890M and runs one op.
- [ ] **Step 5:** Stop gate. If the shader outputs differ from CMake and the cause is not clear after the time box, write the finding into the 890M plan and stop here.
- [ ] **Step 6: Commit** (ask first).

### Task 9: llama, common, tools and parity check

**Files:**
- Create: `zbuild/llama.zig`, `zbuild/common.zig`, `zbuild/tools_server.zig`, `zbuild/tools_cli.zig`, `scripts/zig-parity.sh`

**Interfaces:**
- Produces: `zig-out/bin/llama-server`, `zig-out/bin/llama-cli`; `scripts/zig-parity.sh` compares the CMake and Zig builds and exits non-zero on drift.

- [ ] **Step 1:** Write `zig-parity.sh` first. It must (a) diff the source file lists of the two builds, (b) diff exported `ggml_*`, `gguf_*`, `llama_*` C symbols per library with `nm -D`, (c) run both binaries with the same model, prompt, `--seed 1 --temp 0` and compare the output text. Verify it fails today (Zig binaries missing).
- [ ] **Step 2:** Implement the four Zig files. For the web UI, use the pre-generated `ui/apps/chat/dist` (built in the container's node stage) rather than reproducing the CMake embedding. Note this in the file.
- [ ] **Step 3:** Verify: `scripts/zig-parity.sh` exits 0. Then `bench.sh` against the Zig binary is within 3 percent of the CMake numbers.
- [ ] **Step 4:** Add a `container.sh build zig` target that builds with Zig inside the `dev` image, and compare image build time to Task 4 (the plan says speed is not the argument).
- [ ] **Step 5: Commit** (ask first). Write the Phase 6 decision (keep both build systems or not) as a short note in the 890M plan.

---

## MCP bridge and service (independent of Zig, can run in parallel after Task 3)

### Task 10: Go MCP bridge, phases 1 and 2

**Files:**
- Create: everything under `tools/mcp-server-go/` as listed in section 4 of the Go plan.

**Interfaces:**
- Produces: MCP tools `search` and `execute` (section 5 of the Go plan) over a command registry with the commands `delegate_task`, `chat`, `list_models`, `health`; `registry.Search(query string, max int) string`; `registry.Validate(step Step) error`; `config.Load() (Settings, error)`; `llama.Client.Stream(ctx, req) (Result, error)`.

- [ ] **Step 1:** `sudo pacman -S --needed go`. Verify: `go version`.
- [ ] **Step 2:** Follow phase 1 and phase 2 of section 9 of the Go plan task by task, with the test list of section 8 (including the `search`, `execute` and token budget tests) written first (fake `llama-server` in `internal/llama/fake/`). Verify: `go test ./... && go vet ./... && gofmt -l .` is clean.
- [ ] **Step 3:** Verify the build: `CGO_ENABLED=0 go build -trimpath -ldflags "-s -w" -o ~/.local/bin/llama-mcp-server ./cmd/llama-mcp-server`.
- [ ] **Step 4: Commit** (ask first).

### Task 11: Bridge on this PC and clients

**Files:**
- Create: `scripts/amd-890m/install-mcp.sh`, `docs/mcp-server.md`, `docs/examples/CLAUDE.delegation.md`

- [ ] **Step 1:** Install script wraps the build command above. Verify: `~/.local/bin/llama-mcp-server --check` passes against the running server (host or container, same port).
- [ ] **Step 2:** Add the server to Claude Code with an absolute path. Verify: an `execute` plan with a `delegate_task` step returns an answer; cancelling a call frees the slot (`curl 127.0.0.1:8080/slots`).
- [ ] **Step 3:** Measure start time and RSS of the bridge and write them into the Go plan. Compare `-np 2` and `-np 4`.
- [ ] **Step 4:** Repeat for Grok Build, Cursor and Antigravity (raise its timeout above 180 s). Verify: each lists two tools (`search`, `execute`) and completes one `execute` plan.
- [ ] **Step 5: Commit** (ask first).

### Task 12: llama-server as a user service

**Files:**
- Create: `scripts/amd-890m/llama-server.service` (template), `scripts/amd-890m/install-service.sh`

- [ ] **Step 1:** Unit runs `run-server.sh` with `-c 65536 -np 2 --kv-unified`. The service starts either the host binary or `container.sh run`; pick one and keep the other as a documented alternative (default: container, since it is the reproducible one).
- [ ] **Step 2:** Verify: `systemctl --user enable --now llama-server`, then `curl 127.0.0.1:8080/health`, then `ss -ltnp` shows only `127.0.0.1:8080`.
- [ ] **Step 3:** `loginctl enable-linger $USER` only if the server must survive logout.
- [ ] **Step 4: Commit** (ask first).

## Order and dependencies

1 -> 3 -> 2 (A/B runs) -> 4 -> 5 -> 6 -> 7 -> 8 -> 9. Tasks 10 to 12 need only Task 3 and can start any time after it. Task 4 needs Task 1 only for the option names.

## Open questions to settle while executing

- Does the 22 GB model fit with the 16 GB carve-out and about 19 GiB GTT (Task 3 step 2)?
- Is `RADV_PERFTEST=nogttspill` a gain (add to `bench.sh` matrix in Task 3)?
- Linux 7.4 arrives later: rerun the Task 3 baseline once, with `amdgpu.iommu_perfopt=0` as the A/B.
- MTP speculative decoding (section 5 of the 890M plan) is not in this plan. Add it as a Task 3 follow-up only after the baseline is stable.
