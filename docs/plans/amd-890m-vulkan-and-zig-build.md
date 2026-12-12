# Plan: Radeon 890M Vulkan defaults and Zig build migration

Status: plan only. This document adds no build code. CMake stays the supported build path.

Scope of this fork change:

1. A tuned build and runtime profile for one machine (Geekom A9 Max 2026), Vulkan only.
2. A phased plan to add `zig build` as an orchestration layer next to CMake, with one Zig file per dependency or step.

Everything below was checked against this fork at commit `f7c9e79` (see "What was verified" at the end).

## 1. Hardware profile

| Item | Value |
| --- | --- |
| Machine | Geekom A9 Max 2026 |
| OS | Omarchy (Arch Linux based) |
| CPU | Ryzen AI 9 HX 470 (Zen 5, AVX-512 capable) |
| iGPU | Radeon 890M, RDNA 3.5, `gfx1150` |
| RAM | 32 GB dual-channel DDR5-5600, UMA (CPU and iGPU share it) |
| iGPU carve-out | 16 GB assigned to the iGPU in BIOS |
| Main model | Qwen3.6-35B-A3B, `UD-Q4_K_XL` |
| Current setup | Ollama, 65536 context |

Notes that shape every decision below:

- Memory bandwidth is the limit for token generation. DDR5-5600 dual channel is about 90 GB/s on paper, shared between CPU and iGPU. A 35B MoE with about 3B active parameters per token is a good fit because only the active experts are read per token.
- Memory is unified. Moving layers "to the GPU" does not copy them to a separate chip. It changes which engine reads the same RAM.
- The model file is larger than the 16 GB carve-out. See the memory budget in section 3.

## 2. Build: Vulkan, not ROCm

```bash
# Omarchy (Arch-based), pacman package names. glslc is in shaderc, RADV is vulkan-radeon.
sudo pacman -S --needed base-devel cmake ninja git \
    vulkan-headers vulkan-icd-loader shaderc spirv-headers vulkan-radeon vulkan-tools

cmake -B build -G Ninja -DGGML_VULKAN=ON -DCMAKE_BUILD_TYPE=Release
cmake --build build -j
vulkaninfo --summary        # must list the Radeon 890M with the RADV driver
./build/bin/llama-cli --list-devices
```

Prerequisites, all from `ggml/src/ggml-vulkan/CMakeLists.txt`:

- `glslc` (found with `find_package(Vulkan COMPONENTS glslc REQUIRED)`). It compiles the 170 compute shaders in `ggml/src/ggml-vulkan/vulkan-shaders/`.
- SPIRV-Headers (`find_package(SPIRV-Headers CONFIG REQUIRED)`). They are not always pulled in by the Vulkan dev package.
- A Vulkan loader and a driver. Use Mesa RADV (`vulkan-radeon` on Arch). Do not install `amdvlk` next to it, because two AMD Vulkan drivers make device selection unclear. Keep Mesa current (`sudo pacman -Syu`), because RDNA 3.5 support and Vulkan compute performance improve with each release.

CPU flags: `GGML_NATIVE` defaults to ON for native builds (`ggml/CMakeLists.txt`), so Zen 5 features such as AVX-512 are picked up by the compiler for the CPU backend. Do not add `-DGGML_AVX512=ON` by hand unless you turn `GGML_NATIVE` off.

Why Vulkan and not ROCm/HIP for this machine:

- Reports from other AMD iGPU and dGPU users in 2026 show Vulkan (RADV) ahead of ROCm for llama.cpp in most tests, including Qwen3.6-35B-A3B on Strix Halo (Phoronix Lemonade tests, NixOS Discourse thread). ROCm sometimes wins prompt processing. No published 890M numbers for this model were found.
- ROCm for `gfx1150` is no longer only possible with overrides: AMD's Lemonade project publishes nightly llama.cpp ROCm 7 builds for `gfx1150` with the runtime bundled (`lemonade-sdk/llamacpp-rocm`), and the AUR has `rocm-gfx1150-bin`. So a ROCm comparison needs a download, not a build. See "Optional: Vulkan vs ROCm A/B" below.
- Vulkan needs no vendor SDK, only Mesa. RADV is a mature, open driver for RDNA 3 and 3.5.
- The Vulkan backend in this fork has RDNA 3 specific tuning paths (`AMD_RDNA3` in `ggml/src/ggml-vulkan/ggml-vulkan.cpp`) and a UMA code path (`device->uma`) for integrated GPUs. The architecture is detected from device features and has no separate RDNA 3.5 entry, so the 890M is expected to use the RDNA 3 path (not confirmed by a run).
- One Vulkan build is not tied to one GPU generation, which helps the Zig plan in section 6.

Useful runtime variables seen in the Vulkan backend source:

| Variable | Use |
| --- | --- |
| `GGML_VK_VISIBLE_DEVICES=0` | Pick the iGPU if more than one Vulkan device exists |
| `GGML_VK_PERF_LOGGER=1` | Per-op timing log |
| `GGML_VK_MEMORY_LOGGER=1` | Log allocations, useful for the UMA memory budget |
| `GGML_VK_PREFER_HOST_MEMORY=1` | Prefer host-visible memory over device-local |
| `GGML_VK_ALLOW_SYSMEM_FALLBACK=1` | Allow fallback to system memory on non-UMA paths |

Mesa variable to test (from the upstream Vulkan performance thread, `ggml-org/llama.cpp` discussion #10879): `RADV_PERFTEST=nogttspill`. It is reported to fix performance problems on RADV. Measure it with `llama-bench` before keeping it.

### Kernel: Linux 7.4 or newer (AMD IOMMU PerfOpt)

Linux 7.4 adds AMD IOMMU Performance Optimization ("PerfOpt"). The GPU skips the IOMMU when it reads system memory directly. The `amdgpu` driver turns it on by default for integrated GPUs. Phoronix measured up to about 18 to 23 percent more llama.cpp throughput on Radeon iGPUs, with Strix Point among the tested systems. On this machine, where token generation is limited by memory access, this is likely the largest single gain in the plan.

- Check the kernel: `uname -r`. Arch, and so Omarchy, ships new stable kernels soon after release. Linux 7.4 is expected around the end of 2026.
- A/B test: boot once with `amdgpu.iommu_perfopt=0` on the kernel command line and compare `llama-bench` results with the default.
- Run every benchmark in this plan on the same kernel. Note the kernel version next to each result.

### Optional: Vulkan vs ROCm A/B

1. Download the newest `gfx1150` Ubuntu build from `lemonade-sdk/llamacpp-rocm` releases into its own directory (it bundles the ROCm runtime; it is built for Ubuntu, so check that it starts on Arch).
2. Run the same `llama-bench` command with both builds: `-m <model> -ngl 99 -fa on -p 512 -n 128 -lm none`, plus a long-context row (for example `-d 16384`). The Lemonade build follows upstream, so check `llama-bench --help` for its exact load-mode and flash-attention syntax, because other users report that the ROCm lead at empty context can shrink or turn around at long context.
3. Keep Vulkan unless ROCm is clearly faster for both prompt processing and generation at the context sizes used.

## 3. Runtime defaults

Flags checked against `common/arg.cpp` in this fork:

| Flag | Syntax in this fork |
| --- | --- |
| `-ngl`, `--gpu-layers`, `--n-gpu-layers` | `N`, `auto` or `all`. `-ngl 99` works. |
| `-fa`, `--flash-attn` | Takes a value: `on`, `off` or `auto` (default `auto`). Write `--flash-attn on`. |
| `-ctk`, `--cache-type-k` | Type name, e.g. `q8_0`. Env: `LLAMA_ARG_CACHE_TYPE_K`. |
| `-ctv`, `--cache-type-v` | Type name, e.g. `q8_0`. Env: `LLAMA_ARG_CACHE_TYPE_V`. |
| `-c`, `--ctx-size` | `N`. `0` means the model's trained context. |
| `-ncmoe`, `--n-cpu-moe` | `N`: keep the MoE expert weights of the first N layers on the CPU. |
| `-cmoe`, `--cpu-moe` | Keep all MoE expert weights on the CPU. |
| `-ot`, `--override-tensor` | `<tensor name pattern>=<buffer type>,...` |
| `-fit`, `--fit` | `on` or `off`. Default is `on`: unset arguments are adjusted to fit device memory. |

### Default context: 32768

- Use 32768 as the default and 16384 as the "small and fast" setting. Raise it only when a task needs it. Ollama's 65536 is possible but costs memory and prompt-processing time on a shared-bandwidth iGPU.
- The KV cache for this model is small. Qwen3.6-35B-A3B is a hybrid: 40 layers, but only every 4th layer is full attention (`full_attention_interval: 4`, so 10 layers), with 2 KV heads of dimension 256 (values from the model's Hugging Face `config.json`). The other 30 layers are linear attention with a fixed-size state.
- Estimate for the full-attention KV cache: `10 layers x 2 (K and V) x 2 heads x 256 dim = 10240 values per token`.
  - f16: about 20 KiB per token, so about 0.6 GiB at 32k and 1.25 GiB at 64k.
  - q8_0 (1.0625 bytes per value): about 10.6 KiB per token, so about 0.33 GiB at 32k and 0.66 GiB at 64k.
  - These are hand calculations, not measurements. Add the fixed linear-attention state and compute buffers. Measure with `GGML_VK_MEMORY_LOGGER=1` or the load log.
- So `q8_0` KV saves about half of a small number for this model. It is still the recommended default (low quality loss, less bandwidth), but the larger part of the memory budget is the weights.

### Memory budget

| Part | Size |
| --- | --- |
| Weights, `unsloth/Qwen3.6-35B-A3B-GGUF` file `Qwen3.6-35B-A3B-UD-Q4_K_XL.gguf` | 22.36 GB (about 20.8 GiB), from the Hugging Face file listing. Check the size of the file you actually have. |
| Weights, MTP variant `unsloth/Qwen3.6-35B-A3B-MTP-GGUF`, same quant name | 22.85 GB |
| KV cache, q8_0, 32k | about 0.33 GiB (estimate above) |
| Compute buffers and fixed state | check the load log |
| Optional vision projector (`mmproj-F16.gguf`) | 0.9 GB |

The weights are larger than the 16 GB iGPU carve-out. What the code does about it:

- For an integrated GPU, `ggml_backend_vk_get_device_memory()` adds up all memory heaps, not only the device-local one. So the carve-out plus the shared (GTT) heap count as available.
- On UMA, `ggml_vk_create_buffer_device()` (`ggml/src/ggml-vulkan/ggml-vulkan-buffers.cpp`) first asks for device-local and host-visible memory, then device-local, then host-visible. So an allocation that does not fit in the carve-out can fall back to shared system memory.
- `--fit on` (the default) lowers unset values such as context size if the model does not fit.

I did not run this on the target machine, so treat "all 40 layers fit and run at full speed with `-ngl 99`" as a hypothesis to test. A reasonable test order:

1. `-ngl 99 -c 32768`, read the load log and `GGML_VK_MEMORY_LOGGER=1` output.
2. Compare a smaller BIOS carve-out (for example 4 to 8 GB) with the current 16 GB. On UMA the OS needs RAM too: 22 GB of weights plus 16 GB reserved is more than 32 GB in total. This is also not measured. Check what the Linux kernel allows for the shared heap size (`amdgpu` module parameter for GTT size) before changing it.
3. If memory is still short, keep some experts on the CPU: `--n-cpu-moe 10`, raise N until it loads. On UMA both sides read the same RAM, so the gain is only from fitting, not from locality.
4. Test loading without mmap. This fork has no `--no-mmap` or `--mlock` flags; it uses `-lm, --load-mode <auto|none|mmap|mlock|mmap+mlock|dio>` in `common/arg.cpp` and `llama-bench` (default `auto`, which means mmap). Compare `-lm mmap` with `-lm none`. Strix Halo testers recommend turning mmap off on these unified-memory APUs. Without mmap the weights are read once into memory instead of being mapped from the file, which changes how the page cache and zram (section 4b) behave. Compare load time, tokens per second and `free -h`.

### Measured baseline (2026-12-12)

First measurements on a Geekom A9 Max 2026 (Ryzen AI 9 HX 470, Radeon 890M, 32 GB DDR5-5600 UMA, 16 GB iGPU carve-out), model `Qwen3.6-35B-A3B-UD-Q4_K_XL` from Unsloth. Kernel 7.3.6-17-omarchy, fork commit `d8d7080a6`, CMake Vulkan build, GPU power level `auto`, `scripts/amd-890m/bench.sh` (`-ngl 99 -fa on -p 512 -n 128`). Results are appended to `~/models/bench-results.tsv`.

| Test | pp512 (t/s) | tg128 (t/s) |
| --- | --- | --- |
| `-lm mmap`, depth 0 | 671 | 25.7 |
| `-lm none`, depth 0 | 681 | 25.6 |
| `-lm none`, depth 4096 | 642 | 24.9 |
| `-lm none`, q8_0 KV, depth 16384 | 538 | 24.0 |

- The model (22.36 GB) loads with `-ngl 99` and the default 16 GB carve-out. The memory logger showed 20.3 GiB of device buffers and about 0.5 GiB of host buffers. The server answered a chat request at about 24 t/s generation.
- `-lm mmap` and `-lm none` are within noise of each other for speed. Not yet compared: load time and `free -h` behavior.
- Memory is tight. With the server running, `free -h` showed under 1 GiB available and zram held 730 MiB. Close other programs before benchmarking, and expect swapping with a browser and editors open.
- `llama-bench` with the default f16 KV cache at depth 16384 crashed once (`radv/amdgpu: Not enough memory for command submission`, then `vk::DeviceLostError`). The same depth with `-ctk q8_0 -ctv q8_0` ran fine. Cause not confirmed (not re-run with f16). Keep q8_0 KV, as in the server defaults.

### Ready-to-copy commands

`llama-server`:

```bash
./build/bin/llama-server \
    -m ~/models/Qwen3.6-35B-A3B-UD-Q4_K_XL.gguf \
    -ngl 99 --flash-attn on \
    --cache-type-k q8_0 --cache-type-v q8_0 \
    -c 32768 --jinja \
    --host 127.0.0.1 --port 8080
```

`llama-cli`:

```bash
./build/bin/llama-cli \
    -m ~/models/Qwen3.6-35B-A3B-UD-Q4_K_XL.gguf \
    -ngl 99 --flash-attn on \
    --cache-type-k q8_0 --cache-type-v q8_0 \
    -c 32768 --jinja
```

The same flags are wrapped in `scripts/amd-890m/run-server.sh`, with environment overrides for the model path, context and MTP.

A quantized V cache requires flash attention. In `src/llama-context.cpp`, `--flash-attn auto` is switched to on for a quantized V cache, and `--flash-attn off` gives an error. `--flash-attn on` is written out so the intent is explicit. Check the load log on your build for the flash attention state and any fallback warning.

## 4. System tweak: GPU power level

The amdgpu driver exposes a sysfs knob. Forcing `high` stops the iGPU from clocking down between short bursts of work.

```bash
# find the card that is the AMD iGPU (vendor 0x1002)
for c in /sys/class/drm/card[0-9]; do
    echo "$c $(cat $c/device/vendor) $(cat $c/device/driver/module/name 2>/dev/null)"
done

# current value, then set it (replace card1 with your AMD card)
cat /sys/class/drm/card1/device/power_dpm_force_performance_level
echo high | sudo tee /sys/class/drm/card1/device/power_dpm_force_performance_level
```

A glob such as `/sys/class/drm/card*/device/power_dpm_force_performance_level` works if only the AMD card has this file. The card number can change between boots or kernels, so check it before you use a fixed path.

- Valid values include `auto` (default), `low` and `high`. Use `auto` to undo it.
- It is not persistent. It resets on reboot and often after suspend and resume.
- Trade-off: higher idle power, more heat and more fan noise, a shorter battery life on a laptop (not a concern on a mini PC) and possibly higher sustained temperature under load. Gains are largest for short, bursty requests. Measure with and without it: tokens per second of `llama-bench` and package temperature.

Example udev rule (`/etc/udev/rules.d/99-amd-igpu-perf.rules`). It matches every card that uses the `amdgpu` driver, so check that no discrete AMD GPU is installed:

```udev
ACTION=="add|change", SUBSYSTEM=="drm", KERNEL=="card[0-9]", DRIVERS=="amdgpu", ATTR{device/power_dpm_force_performance_level}="high"
```

Example systemd unit (`/etc/systemd/system/amd-igpu-perf-high.service`):

```ini
[Unit]
Description=Force AMD iGPU performance level to high

[Service]
Type=oneshot
ExecStart=/bin/sh -c 'for f in /sys/class/drm/card[0-9]/device/power_dpm_force_performance_level; do [ -e "$f" ] && echo high > "$f"; done; true'

[Install]
WantedBy=multi-user.target
```

Do not add `After=multi-user.target` to this unit: with `WantedBy=multi-user.target` it makes an ordering cycle. Neither the udev rule nor the unit runs again after suspend and resume, so check the value after resume.

Both are examples. The udev rule and the unit were not tested. `scripts/amd-890m/sysfs-perf.sh show|high|auto` finds the AMD card by vendor ID and sets the level.

Measured result (2026-12-12, kernel 7.3.6-17-omarchy, `-lm none`, same `bench.sh` command, two runs each):

| Test | `auto` | `high` |
| --- | --- | --- |
| pp512, depth 0 (t/s) | 664 to 688 | 571 to 628 |
| tg128, depth 0 (t/s) | 25.6 to 25.8 | 23.4 to 23.5 |
| pp512, q8_0 KV, depth 16384 (t/s) | 538 | 535 |
| tg128, q8_0 KV, depth 16384 (t/s) | 24.0 | 24.1 |

Decision: keep `auto`. `high` gave no gain and generation at depth 0 was about 8 percent slower, with GPU edge 53 C and CPU Tctl 65 C during the runs. Caveat: the `auto` and `high` runs were taken hours apart, so desktop load may differ. Do not install the udev rule or the unit unless a later test on a newer kernel or Mesa shows a gain.

## 4b. System tweak: swap on zram

zram is a compressed swap device in RAM. Pages that are swapped out are compressed (zstd usually gets 2:1 to 4:1 on desktop app memory) and stay in RAM instead of going to disk.

What it does and does not do for this machine:

- It does not make token generation faster. The model weights are not swapped: they come from the GGUF file (page cache, which the kernel drops and re-reads instead of swapping) or sit in Vulkan buffers. Q4 weights hardly compress anyway.
- It keeps the model in RAM while other programs run. 22 GB of weights on 32 GB of RAM leaves little for Cursor, Antigravity, a browser and the agents. Without zram the kernel drops weight pages from the page cache or the OOM killer stops something. With zram, idle memory of the other programs is compressed first, so the model stays resident and speed stays stable.
- It is a better fallback than disk swap, which stalls the whole system when it is used.
- Cost: compression uses CPU time. This matters only when the system is short of memory, and most when `--n-cpu-moe` puts expert layers on the CPU.

Setup on Omarchy. First check whether zram already exists:

```bash
zramctl
swapon --show
cat /sys/module/zswap/parameters/enabled
```

If there is no zram device:

```bash
sudo pacman -S --needed zram-generator
```

`/etc/systemd/zram-generator.conf`:

```ini
[zram0]
zram-size = ram / 2
compression-algorithm = zstd
swap-priority = 100
```

`/etc/sysctl.d/99-vm-zram-parameters.conf` (values from the Arch wiki zram page):

```ini
vm.swappiness = 180
vm.watermark_boost_factor = 0
vm.watermark_scale_factor = 125
vm.page-cluster = 0
```

```bash
sudo systemctl daemon-reload
sudo systemctl start systemd-zram-setup@zram0.service
sudo sysctl --system
zramctl
```

Notes:

- `ram / 2` is a maximum, not a reservation. RAM is used only for pages that are actually swapped, after compression. `ram` is the RAM Linux sees, which is less than 32 GB with a 16 GB carve-out.
- Turn off zswap when zram is used, so pages are not compressed twice: add `zswap.enabled=0` to the kernel command line (recent Omarchy installs boot with Limine, so check your bootloader config, for example `/boot/limine.conf`). Check the result in `/sys/module/zswap/parameters/enabled`.
- `vm.swappiness = 180` makes the kernel prefer swapping idle program memory over dropping page cache. This is right for zram, but if zram is turned off later, remove the sysctl file too.
- A disk swap partition or file, if present, gets a lower priority than zram so it is only used when zram is full.

How to measure, on the target machine:

1. Without zram: start `llama-server` with the defaults from section 3, open the usual programs (Cursor, Antigravity, browser), run `llama-bench` or a fixed server prompt, and note tokens per second and `free -h`.
2. Same with zram. Also watch `zramctl` (DATA vs COMPR) and `grep -E 'pswp' /proc/vmstat` during the run.
3. Keep zram if speed is equal or better under load and nothing is killed. If tokens per second drop while zram is busy, lower `vm.swappiness` (for example 100) before turning it off.

Finding (2026-12-12): Omarchy already sets this up on purpose, so the setup steps above are not needed and should not be applied as written.

- `/usr/lib/systemd/zram-generator.conf.d/90-omarchy.conf`: `zram-size = min(ram / 2, 8192)`, `compression-algorithm = lzo-rle`, `swap-priority = 100`, `options = discard=pages`. The comments in that file say the 8 GiB cap and `lzo-rle` are chosen because browser and local AI model buffers compress only about 1.6 to 1.9:1, and a larger zram can pin memory and stall the desktop. A disk swapfile at priority 0 takes the overflow.
- `/etc/sysctl.d/99-omarchy-sysctl.conf`: `vm.swappiness=1`, `vm.page-cluster=0`, `vm.watermark_boost_factor=0`, `vm.watermark_scale_factor=125`. With swappiness 1 the kernel drops clean file cache (such as model files) before swapping desktop memory. The `vm.swappiness = 180` in the example above would reverse that choice.
- zswap is already off (`zswap.enabled=0` on the kernel command line).

Measured side effect: with the 22 GB model loaded and the desktop open, `free -h` showed under 1 GiB available and zram held about 730 MiB. The system kept running and benchmarks were stable.

Decision: leave zram and the sysctl values as Omarchy sets them. Only revisit if the system stalls or the OOM killer acts while the model runs. Then test one change at a time (for example `zstd` for a better ratio) and measure with `bench.sh` under the usual desktop load.

Test `-lm none` (section 3, step 4) together with zram: without mmap the weights are not page cache, so the "kernel drops weight pages" case above does not apply. `-lm mlock` (or `-lm mmap+mlock`) keeps the model pages in RAM so they are never swapped or compressed. With a 16 GB carve-out and 22 GB of weights this can fail or squeeze everything else, so test it only after zram, and measure the same way.

## 5. Optional: speculative decoding for Qwen3.6-35B-A3B

What this fork contains (checked in the source):

- `--spec-type draft-mtp` exists in `common/arg.cpp` and `common/speculative.cpp` (`COMMON_SPECULATIVE_TYPE_DRAFT_MTP`). `docs/speculative.md` describes it as "Use Multi Token Prediction (MTP) heads from the main model".
- The Qwen3.5/3.6 MoE architecture (`qwen35moe`, `src/models/qwen35moe.cpp`) has an MTP block loader (`load_block_mtp`, `nextn_predict_layers` in `src/llama-arch.cpp`).
- `convert_hf_to_gguf.py` has `--mtp` (export only the MTP head) and `--no-nextn` / `--no-mtp` (leave it out). The `Qwen3_5MoeForConditionalGeneration` class used by this model supports that export (`conversion/qwen.py`, `supports_mtp_export = True`).
- `--mtp` on the download tool and `-hf` sidecar discovery can fetch an MTP head when the repo ships one.

What is external and not verified by running it here:

- The MTP head must be present in the GGUF you load. The common `UD-Q4_K_XL` file you use with Ollama probably has no MTP tensors. Unsloth publishes a separate repo, `unsloth/Qwen3.6-35B-A3B-MTP-GGUF` (its `UD-Q4_K_XL` file is 22.85 GB, about 0.5 GB larger), and `ggml-org/Qwen3.6-35B-A3B-MTP-GGUF` exists as well. Unsloth's MTP guide says to plan about 2 GB extra memory headroom and suggests `--spec-draft-n-max 2` as a start.
- Upstream PR [ggml-org/llama.cpp#22673](https://github.com/ggml-org/llama.cpp/pull/22673) introduced MTP and reports about 75% steady-state acceptance with 3 draft tokens on a CUDA GPU. No number exists for the 890M. Gains are smaller where memory bandwidth is the limit, and this machine is bandwidth-limited. Benchmark before adopting it.

Commands (to try, not measured):

```bash
# MTP-enabled GGUF, heads inside the same file
./build/bin/llama-server \
    -m ~/models/Qwen3.6-35B-A3B-UD-Q4_K_XL-MTP.gguf \
    -ngl 99 --flash-attn on --cache-type-k q8_0 --cache-type-v q8_0 -c 32768 --jinja \
    --spec-type draft-mtp --spec-draft-n-max 2

# or download with sidecar discovery
./build/bin/llama-server -hf unsloth/Qwen3.6-35B-A3B-MTP-GGUF:UD-Q4_K_XL \
    -ngl 99 --flash-attn on --cache-type-k q8_0 --cache-type-v q8_0 -c 32768 --jinja \
    --spec-type draft-mtp --spec-draft-n-max 2

# separate MTP-only GGUF made with: convert_hf_to_gguf.py <model> --mtp
./build/bin/llama-server -m target.gguf -md mtp-head.gguf --spec-type draft-mtp --spec-draft-n-max 2
```

With `-hf`, if the repo ships an MTP sidecar and no `--spec-type` is given, `common/arg.cpp` picks `draft-mtp` on its own. Writing `--spec-type draft-mtp` keeps the command explicit.

Try `--spec-draft-n-max` from 1 to 4 and keep the fastest. Compare against the same command without `--spec-type`, using `llama-bench` or the server's timing output.

Fallbacks, if MTP is slower or does not fit:

- Classic draft model: `-md small-model.gguf --spec-type draft-simple --spec-draft-n-max 3` (flags from `docs/speculative.md`; `-md` is `--spec-draft-model`). The draft model needs the same vocabulary as the target. A small Qwen3.x draft model for this target is not verified, so check vocabulary compatibility first. A draft model also costs extra memory.
- Draftless n-gram methods (`--spec-type ngram-mod` and others) need no extra model and add no weights. They help most on repetitive text such as code edits.

## 6. Zig build: goals and constraints

Goal: `zig build` becomes an optional orchestration layer that builds the same targets as CMake, with Vulkan on the Radeon 890M as the primary configuration.

Constraints and decisions:

- Additive only. All Zig files live under a new top-level `zbuild/` directory plus a root `build.zig` and `build.zig.zon`. No existing file is edited, except possibly one pointer line in docs. This keeps merges from upstream (which is CMake-based) conflict-free.
- Pinned Zig: **0.17.1** (released 2026-11-02), the newest stable release listed at `ziglang.org/download/index.json` on 2026-12-11. The Zig build API changes between releases, so the pin goes in `build.zig.zon` (`minimum_zig_version`) and in a `.zigversion` file. Update it on purpose, not by accident.
- Zig is used as the build runner and as the C and C++ compiler front end (`zig cc`, `zig c++`). It does not replace the project's C and C++ sources.
- No new third-party dependency in phase 2 to 4. `vendor/` stays as it is.
- The Vulkan "target" for gfx1150: Vulkan shaders compile to SPIR-V, which is not tied to one GPU generation. The GPU chosen at run time is whatever the loader reports. So `-Dgpu-target=gfx1150` does not change shader code generation. It selects a named profile: default runtime flags, the device check in the smoke test, and documentation. A real per-GPU code path (like HIP) does not exist for Vulkan in this code base. Do not promise one.

### Build options

| Option | Default | Meaning |
| --- | --- | --- |
| `-Doptimize` | `ReleaseFast` | Standard Zig optimize mode (`Debug`, `ReleaseSafe`, `ReleaseFast`, `ReleaseSmall`). Zig's own default is `Debug`, so set the preferred mode in `build.zig`. |
| `-Dvulkan` | `true` | Build `ggml-vulkan` and the shader pipeline |
| `-Dgpu-target` | `gfx1150` | Profile name for the Radeon 890M. Other values are accepted but only change the profile. |
| `-Dcpu` | `znver5` | Standard Zig target option (from `standardTargetOptions`, next to `-Dtarget`), not a custom one. The `znver5` default is set through the default target query. Gives AVX-512 for the CPU backend. Use `native` on other machines. |
| `-Dbackend-dl` | `false` | Same idea as `GGML_BACKEND_DL` |
| `-Dcpu-only` | `false` | Build without Vulkan, for CI machines with no Vulkan SDK |
| `-Dglslc` | auto-detect | Path to `glslc` |
| `-Dtools` | `server,cli` | Which tools to build |
| `-Dtests` | `false` | Build the test executables |

These map to the CMake options `GGML_VULKAN`, `GGML_NATIVE`, `GGML_AVX512` and `GGML_BACKEND_DL`. Phase 2 must produce a table that lists every CMake definition the CMake build applies per file group, because Zig must pass the same defines.

### DAG of build steps

One Zig file per node under `zbuild/`, composed by the root `build.zig`. Each file exports one function that adds its step and returns its artifact, so the root file only wires dependencies together.

```mermaid
flowchart TD
    root["build.zig (root, options, wiring)"]
    root --> opts["zbuild/options.zig"]
    opts --> base["zbuild/ggml_base.zig"]
    base --> cpu["zbuild/ggml_cpu.zig"]
    opts --> shgen["zbuild/vulkan_shaders_gen.zig (host tool)"]
    opts --> probe["zbuild/vulkan_probe.zig (glslc feature tests)"]
    probe --> shgen
    shgen --> shaders["zbuild/vulkan_shaders.zig (header + 170 shaders)"]
    shaders --> vk["zbuild/ggml_vulkan.zig"]
    base --> vk
    base --> ggml["zbuild/ggml.zig (registry, backend glue)"]
    cpu --> ggml
    vk --> ggml
    ggml --> llama["zbuild/llama.zig"]
    llama --> common["zbuild/common.zig"]
    common --> server["zbuild/tools_server.zig"]
    common --> cli["zbuild/tools_cli.zig"]
    llama --> tests["zbuild/tests.zig"]
    common --> tests
    server --> install["install step: bin/llama-server"]
    cli --> install2["install step: bin/llama-cli"]
    ggml --> smoke["zbuild/smoke.zig (run: --list-devices, 1-token decode)"]
```

Mapping to the existing CMake targets:

| Zig file | CMake target or directory | Notes |
| --- | --- | --- |
| `ggml_base.zig` | `ggml-base` (`ggml/src/CMakeLists.txt`) | `ggml.c`, `ggml.cpp`, `ggml-alloc.c`, `ggml-backend.cpp`, `gguf.cpp`, and the rest of that list |
| `ggml_cpu.zig` | `ggml-cpu` (`ggml/src/ggml-cpu`) | Arch files chosen by the target CPU. The arch selection logic in `ggml-cpu/CMakeLists.txt` must be reproduced for x86_64 first. |
| `vulkan_shaders_gen.zig` | `vulkan-shaders-gen` (ExternalProject) | Host executable built from `vulkan-shaders-gen.cpp` with threads. Must build for the host, even when cross-compiling. |
| `vulkan_probe.zig` | `test_shader_extension_support()` calls | Runs `glslc` on the files in `vulkan-shaders/feature-tests/` and produces the `GGML_VULKAN_*_GLSLC_SUPPORT` defines |
| `vulkan_shaders.zig` | custom commands in `ggml-vulkan/CMakeLists.txt` | One header step plus one step per `.comp` file |
| `ggml_vulkan.zig` | `ggml-vulkan` | Needs the generated header and `.cpp` files, Vulkan headers and SPIRV-Headers |
| `ggml.zig` | `ggml` | `ggml-backend-reg.cpp`, `ggml-backend-dl.cpp`, backend defines such as `GGML_USE_VULKAN` |
| `llama.zig` | `llama` (`src/CMakeLists.txt`) | Many model files under `src/models/` |
| `common.zig` | `common` (`common/CMakeLists.txt`) | Includes `build-info` generation, which CMake does at configure time |
| `tools_server.zig`, `tools_cli.zig` | `tools/server`, `tools/cli` | The server embeds web UI assets. Phase 4 must decide how (see risks). |
| `tests.zig` | `tests/` | Start with a small subset |

### Generated shader headers

Today CMake does this in three stages (see `ggml/src/ggml-vulkan/CMakeLists.txt`):

1. Build `vulkan-shaders-gen` as an ExternalProject for the host.
2. Run it once to write `ggml-vulkan-shaders.hpp`.
3. Run it once per `.comp` file (`--glslc`, `--source`, `--output-dir`, `--target-hpp`, `--target-cpp`) to write `<name>.comp.cpp` with the SPIR-V as arrays. Each run has a dependency file (`.d`) for include tracking.

In Zig:

- `vulkan_shaders_gen.zig` builds the generator with `b.addExecutable` using the host target (`b.graph.host`), linking libc++ and pthreads. Phase 3 verifies this compiles with the Zig C++ toolchain.
- `vulkan_probe.zig` runs `glslc` through `b.addSystemCommand` once per feature test and keeps the result as defines for both the generator and the backend. Because the generator is compiled with these defines, the probe must run before it. This is why `vulkan_probe` is a parent of `vulkan_shaders_gen` in the diagram.
- `vulkan_shaders.zig` lists `ggml/src/ggml-vulkan/vulkan-shaders/*.comp` at build graph construction time and adds one `b.addRunArtifact(gen)` per file with `addOutputFileArg` for the `.cpp` output and a dependency file output, plus one run for the header. The Zig build system then runs them in parallel and tracks them in its cache.
- The generated `.cpp` files and header are added to `ggml_vulkan.zig` as generated sources and include path. They are never checked in.
- `glslc` is called through `addSystemCommand` or as an argument to the generator, from `-Dglslc` or `PATH`.
- Exact function names (`addRunArtifact`, `addDepFileOutputArg`, `addWriteFiles`) must be checked against the pinned Zig version when phase 3 starts. This plan does not claim they match 0.17.1 exactly.

### Zen 5 CPU features

Zig's `-Dcpu=znver5` (or `std.Target.Query` with the `znver5` model) enables the Zen 5 feature set, including AVX-512. CMake gets the same from `GGML_NATIVE`. `ggml_cpu.zig` must define the same macros the CMake path defines for each feature (see the `GGML_AVX512*` handling in `ggml/src/ggml-cpu/CMakeLists.txt`), because the source files use those macros to select kernels, not only the compiler flags.

## 7. Transition and acceptance criteria

CMake remains the supported and tested path in every phase. The Zig path is experimental until phase 5 passes. Phases are separate pull requests.

| Phase | Work | Acceptance criteria |
| --- | --- | --- |
| 1. Plan and doc | This document, the helper script, a link from `docs/build.md`. | Docs build and read correctly. No build file changes. |
| 2. Skeleton | Root `build.zig`, `build.zig.zon`, `.zigversion`, `zbuild/options.zig`, `ggml_base.zig`, `ggml_cpu.zig` (x86_64 only, CPU only). | With the pinned Zig, `zig build --help` lists the options. `zig build -Dvulkan=false` builds `ggml-base` and `ggml-cpu`. A small C test links against them and passes. CMake output unchanged. |
| 3. Vulkan | `vulkan_probe`, `vulkan_shaders_gen`, `vulkan_shaders`, `ggml_vulkan`, `ggml.zig`, `smoke.zig`. | `zig build` with `-Dvulkan=true` produces the same set of 170 shader outputs as CMake. A smoke run lists the Radeon 890M and runs one op. Incremental rebuild after editing one `.comp` file rebuilds only that shader. |
| 4. llama, common, tools | `llama.zig`, `common.zig`, `tools_server.zig`, `tools_cli.zig`, a starting subset of `tests.zig`. | `llama-server` and `llama-cli` build and start on the 890M. The same model, prompt and seed give the same greedy output as the CMake build. |
| 5. Parity CI | A CI job that builds both ways and compares. | Same exported C API symbols (`ggml_*`, `gguf_*`, `llama_*`) per library (C++ symbols differ between libc++ and libstdc++), same `--list-devices` output, `llama-bench` within an agreed margin (for example 3 percent), greedy outputs equal, test subset passes. The job fails on drift, for example a new source file added to CMake but missing in Zig. |
| 6. Decision | Review of the cost of keeping two build systems. | A written decision: deprecate CMake in this fork, or keep both. Because upstream merges are CMake-based, keeping both is the default unless the drift cost is low. |

### Risks and how to limit them

- Upstream sync conflicts. Upstream keeps changing `CMakeLists.txt` files and adds source files. Zig files are in a separate directory and never edit CMake files, so a merge cannot conflict with them. The remaining risk is silent drift: upstream adds a file and the Zig build does not know it. Phase 5 CI catches this by diffing the source lists, and a script (to be written in phase 2) can print the file list from `cmake --build --target help` style output or from `compile_commands.json` for comparison.
- Zig version changes. Pin the version and update it deliberately, with a changelog line.
- C++ standard library and ABI. Zig builds C++ with its bundled libc++, while CMake uses the system libstdc++. Mixing both in one process is not a goal. Parity CI compares behavior, not binary layout.
- CMake features with no direct Zig equivalent: install and package config files, `GGML_CPU_ALL_VARIANTS`, macOS and Windows specifics, the other backends (CUDA, HIP, Metal, SYCL and so on). They are out of scope. Only the Linux x86_64 CPU and Vulkan backends are targeted.
- The web UI for `llama-server` is embedded through CMake logic (`tools/server/CMakeLists.txt`, `ui/`). If it cannot be reproduced cleanly, phase 4 may build the server from pre-generated assets or leave the server on CMake.
- Nobody has done the Vulkan part before. Earlier Zig builds of llama.cpp exist but cover the CPU only: upstream shipped a `build.zig` for Zig 0.11 that was later removed, and `Deins/llama.cpp.zig` (Zig 0.14.x, llama.cpp as a git submodule) marks only the CPU backend as supported. No project was found that builds `ggml-vulkan` and its shaders with Zig. Use those projects as references for phase 2, and treat phase 3 as the highest-risk phase: time-box it, and stop the migration there if the shader pipeline cannot match CMake.
- Compile time. Zig has a fast cache, but the first full build of `llama` and the 170 shaders will not be faster than Ninja by default. Do not use speed as the argument for the migration. The arguments are one tool, a hermetic compiler, and easy cross builds.

## 8. What was verified

Verified by reading this fork at commit `f7c9e79`:

- CMake options `GGML_VULKAN`, `GGML_NATIVE`, `GGML_AVX512*`, `GGML_BACKEND_DL` and the Vulkan CMake logic (`ggml/CMakeLists.txt`, `ggml/src/ggml-vulkan/CMakeLists.txt`, `vulkan-shaders/CMakeLists.txt`).
- Flag syntax in `common/arg.cpp`: `--flash-attn [on|off|auto]`, `-ctk`, `-ctv`, `-ngl` (number, `auto`, `all`), `-c`, `--n-cpu-moe`, `--cpu-moe`, `-ot`, `--fit`.
- MTP and draft code paths: `draft-mtp` in `common/speculative.cpp` and `common/arg.cpp`, the `qwen35moe` model with an MTP loader, converter `--mtp` support, and `-md` with the `draft-*` types in `docs/speculative.md`.
- The UMA memory logic in `ggml-vulkan`.

Checked on the web (2026-12-11):

- File sizes of the two Unsloth GGUF repos (Hugging Face API file listing).
- Model layout from `Qwen/Qwen3.6-35B-A3B` `config.json`.
- Upstream MTP PR #22673, `ggml-org/Qwen3.6-35B-A3B-MTP-GGUF` and Unsloth's MTP guide.
- Latest stable Zig release (0.17.1) from the Zig download index.
- Vulkan vs ROCm reports: Phoronix "AMD ROCm vs. Vulkan Performance For Lemonade" (October 2026), NixOS Discourse "How to Llama on AMD Strix Halo?", `ggml-org/llama.cpp` discussions #10879 and #15021.
- `gfx1150` ROCm builds: `lemonade-sdk/llamacpp-rocm` (nightly, ROCm 7 bundled), AUR `rocm-gfx1150-bin`.
- Linux 7.4 AMD IOMMU PerfOpt: Phoronix "AMD Boosting AI/LLM Performance For Radeon iGPUs As Much As 18~23% With Linux 7.4".
- Existing Zig builds: upstream `build.zig` (removed), `Deins/llama.cpp.zig`.
- `ik_llama.cpp` was checked and is not used: it targets CPU and hybrid CPU/GPU inference, and its README says not to use Unsloth quants with `_XL` in the name, which is the quant used here.

Not verified (no run on the target machine, and no Zig was installed where this was written):

- Any build, run, speed or memory result on the Geekom A9 Max.
- Whether all layers run on the iGPU at 22 GB of weights with a 16 GB carve-out.
- Whether the Lemonade `gfx1150` ROCm build runs on Omarchy, and how it compares to Vulkan on the 890M.
- The PerfOpt gain on the 890M, and `RADV_PERFTEST=nogttspill` on this machine.
- The udev rule, the systemd unit and the sysfs behavior after suspend.
- Any Zig API detail. No `build.zig` is included for this reason.
- Whether an MTP speedup exists on this bandwidth-limited iGPU.

## Related

- [Go MCP server plan](mcp-server-go.md): lets local coding agents (Claude Code, Grok Build, Cursor, Antigravity) send coding tasks to the local `llama-server` configured above.
