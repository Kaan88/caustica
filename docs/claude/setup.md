# Setup: stack, vendor SDKs, defaults, machine

Moved out of `CLAUDE.md` on 2026-11-02 (unchanged text). Paths are relative to the repo root. Where this file says "see X", X is a section listed in the index `docs/engine-notes.md` (one file per section in `docs/notes/`).

## What it is

- Caustica: a path tracer for Windows (D3D12 and Vulkan) and Linux (Vulkan), plus an independent CPU reference renderer (`src/reference/`), that began as a Cornell box renderer.
- Stack:
  - Rust 2024 for the app; HLSL shaders compiled by DXC at build time and embedded as DXIL (Windows) and SPIR-V (Windows and Linux).
  - Direct3D 12 with DXR 1.1 inline `RayQuery` (plus 9 optional SM 6.9 `lib_6_9` SER raygen state objects with 1-record shader tables via Agility SDK 1.620.1) and Vulkan 1.3 with `VK_KHR_acceleration_structure` and `VK_KHR_ray_query` (plus `VK_EXT_opacity_micromap`).
  - An egui 0.37 overlay with the custom painted Instrument skin (`src/ui/skin.rs`) drawn straight into the swapchain.
  - Small C++ bridges (`bridge/{ngx,fsr,xess,vk}.cpp`) to NVIDIA NGX (DLSS RR and SR on D3D12 and Vulkan), AMD FSR (D3D12) and Intel XeSS (D3D12 and Windows Vulkan), plus runtime-loaded Intel OIDN (`src/oidn.rs`).
- Vendor SDKs and tools, fetched by `tools/setup.ps1` (Windows) and `tools/setup.sh` (Linux) into `vendor/` (gitignored, shared by worktrees):
  - `vendor/dlss`: NVIDIA DLSS 310.9.16, commit `9981c63…` (`Get-Sdk` / `get_sdk`).
  - `vendor/fsr`: AMD FSR SDK 2.3.0, commit `60f4ea8…` (`Get-Sdk`). FidelityFX API headers plus signed `amd_fidelityfx_loader_dx12.dll` and `amd_fidelityfx_upscaler_dx12.dll`.
  - `vendor/xess`: Intel XeSS SDK 3.0.2, commit `8fe81bd…` (`Get-Sdk` / `get_sdk`). Headers plus `libxess.dll`.
  - `vendor/vulkan-headers`: Khronos Vulkan-Headers 1.4.367, commit `9fbc2a7…` (`Get-Sdk` / `get_sdk`, Apache-2.0).
  - `vendor/agility`: Microsoft D3D12 Agility SDK 1.620.1 (`Get-Agility`, NuGet archive SHA-256 pinned; matches `D3D12SDKVersion = 620` in `src/main.rs`).
  - `vendor/dxc-spirv` (Windows `Get-DxcSpirv`) / `vendor/dxc-linux` (Linux `get_dxc`): Microsoft DXC `v1.9.2609` release (SHA-256 pinned) used by `build.rs` for SPIR-V compilation.
  - `vendor/oidn`: Intel Open Image Denoise 2.5.1 (Apache-2.0), CPU device only, from the GitHub release (`Get-Oidn` in setup.ps1, `get_oidn` in setup.sh, SHA-256 pinned in both). `windows/` (bin: `OpenImageDenoise.dll`, `_core.dll` 50 MB, `_device_cpu.dll`, `tbb12.dll`; lib: import libs; include), `linux/` (lib: the `.so` set and `libtbb`; include) and `doc/` (licence texts). CUDA/HIP/SYCL devices and tbbbind are left out. ~104 MB on disk.
  - `vendor/ffmpeg`: gyan.dev FFmpeg 9.0.2 essentials build (`Get-Ffmpeg` on Windows, SHA-256 pinned, GPL-3.0 separate executable) for `ffmpeg.exe` video export.
  - The FSR and XeSS licenses allow binary redistribution only, with no modification or reverse engineering.
- Startup defaults (`Settings::default()`): RR on (`Denoiser::Rr`), RR2/F preset, DLAA (scale 1), 4 spp per frame, 6 bounces, sample cap 4096, auto exposure on (centre-weighted meter, 0 EV bias) with the Eyes look on, ACES tonemap, Blackman-Harris 1.5 px pixel filter (native path), 16× texture anisotropy.
- **Public since 2026-11-06:** the code is MIT; what ships keeps its own terms (`THIRD-PARTY-NOTICES.md`, plan in `docs/roadmap.md`).
- **Git:** the repo root is the local folder `cornell/` (it kept the old name), with a public GitHub remote, `Kaan88/caustica`. `main` is the verified state. Commit and push only when the user asks.

### Machine (2026-10-29)

- Hardware and drivers: RTX 4070 Ti SUPER 16 GB, driver 616.64, Windows 11.
- Toolchain: Rust 1.101.0 MSVC, DXC from Windows SDK 10.0.26100, Python 3.13 with numpy and Pillow (for `tools/rr_stability.py`).
- Cargo build dir (2026-12-10): `~/.cargo/config.toml` sets `build.build-dir` to `D:\cargo-build\<workspace hash>`, so intermediates and test binaries live outside `target`.
  - build.rs still copies the runtime DLLs beside the exe (`profile_dir`, `runtime_copy`). If the target dir isn't `target`, give it with `CARGO_TARGET_DIR`, not `--target-dir`.
  - `target` and `target/validation` share one build dir, so switching between them reruns build.rs (shaders and bridges recompile).
  - Unit tests always run in the Development mode of `dirs`.
  - See engine-notes "D3D12 phase-out".
- Vulkan validation layer (2026-11-17): LunarG Vulkan SDK 1.4.363.1, installed copy-only by `tools/setup.ps1 -VulkanLayer` into `vendor/vulkan-sdk/1.4.363.1` (installer SHA-256 pinned, equal to LunarG's published hash; Authenticode-signed by LunarG) and registered for elevated runs with `-RegisterVulkanLayer` (testing.md). Development only: nothing from it ships, so it is not in THIRD-PARTY-NOTICES.md. The driver's loader is 1.4.357.

### Windows checks on Linux (2026-11-10)

`tools/check_windows.sh` and `tools/check_dxil.py` (testing.md "Windows-side checks on Linux") need:
- `vendor/dxc-linux` (`sh tools/setup.sh`): DXC 1.9 for the shaders, also what `build.rs` uses for SPIR-V.
- An official Rust 1.99.1 toolchain with the `x86_64-pc-windows-msvc` std, because the Arch rustc cannot use official std builds. It is the rustup `stable` toolchain in `~/.rustup/toolchains/stable-x86_64-unknown-linux-gnu` (official builds, MIT or Apache-2.0, with clippy), with the windows-msvc `rust-std` copied into its `lib/rustlib`. `tools/check_windows.sh` selects it with `RUSTUP_TOOLCHAIN=stable` and builds into `target/wincheck`; `tools/check_windows.sh clippy` runs clippy with `-D warnings` for the Windows target. Nothing is installed system-wide, and the Windows SDK, MSVC and a C compiler are not needed: `cargo check` does not link. Only the Windows-target check uses it; everything else stays on the system toolchain.
- The crate sources are already in `~/.cargo/registry`; the script sets `CARGO_NET_OFFLINE`.
- CI and releases: `.github/workflows/ci.yml`. Checks (fmt, clippy -D warnings, test --locked) on windows-latest and ubuntu-24.04 for every push to main and PR; a `v*` tag adds packaging on both and a `release` job that writes one `SHA256SUMS` and creates the release (workflow_dispatch builds the packages as artifacts only). The Linux runner installs `tools/setup.sh`'s SDKs and nfpm (version and SHA-256 pinned in the workflow env). Packaging: `tools/appimage.sh` (with `STAGE_OUT`), `tools/package_linux.sh`, `packaging/nfpm.yaml`; see `docs/notes/linux-packages.md`. Local fallback: `tools/release.ps1`.
