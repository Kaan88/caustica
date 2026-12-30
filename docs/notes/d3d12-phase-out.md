## D3D12 phase-out (2026-11-17)

Plan and gates: `docs/roadmap.md` "D3D12 phase-out". This note keeps what was built and measured for it.

### Phase 0: making the comparison possible

- **Backend switches on the tools.** `--backend d3d12|vulkan` on `oracle.py` (GPU side only; the CPU side has no renderer), `perf_history.py`, `rr_stability.py`, `motion_error.py` and `upscale_quality.py`; `-Backend` on `verify.ps1` and `perf_baseline.ps1`. Each adds `--d3d12` or `--vulkan` to every launch of the exe, the cached reference renders included. Without one, a tool runs the exe's own choice (headless runs and the self-test ignore Menu → Renderer, so that is D3D12 on Windows and Vulkan on Linux). Tools that cache references in their output folder (`motion_error`, `upscale_quality`, `rr_stability`) get a `-<backend>` suffix on the default folder, so one renderer never scores against the other's reference. `perf_history.py` tags the commit column `<hash>@<backend>` from the renderer RENDER_OK reports (so an untagged Linux run and an untagged Windows run never share a series), which keeps the CSV schema and plots the two as separate points. `upscale_quality.py` skips FSR on Vulkan (no Vulkan path; owner, 2026-11-10), since 2026-12-30 by what RENDER_OK reports, not by the switch.
- **`backend=` on `RENDER_OK`** (`Renderer::is_vulkan`). A run that asked for Vulkan and fell back would otherwise look like a pass; `backend_compare.py` fails such a run. `tracer=` and `upscaler=` joined it on 2026-12-30 ("The comparison tools' holes" below).
- **`tools/backend_compare.py`**: each scene on both renderers from one exe, raw accumulation at scale 1, `--no-vsync`, the display pinned and the clock frozen (`--time 0`). The two EXRs go through the oracle's statistical test (`oracle.test`: image mean within z 4 or 0.2%, no 8 x 8 block off) with the ratio printed as D3D12 / Vulkan, plus the RMSE x1000 of compressed luminance; timings are the RENDER_OK means. `--rr` adds an RR run per backend for timings only, with `--require-rr` so a failed RR shows as nan, not as the native denoiser's time.
- **The Vulkan validation layer on Windows.** Khronos's stable releases carry Android binaries only, so it comes from the LunarG SDK: `setup.ps1 -VulkanLayer` downloads the signed installer (SHA-256 pinned to LunarG's published hash) and runs it silently with `copy_only=1` into `vendor/vulkan-sdk/<version>`, which leaves the registry, PATH and `VULKAN_SDK` alone. The loader finds it through `VK_ADD_LAYER_PATH`, which `verify.ps1` sets, except when the process is elevated: an elevated loader ignores layer-path variables and reads only `HKLM\SOFTWARE\Khronos\Vulkan\ExplicitLayers`. Claude Code runs elevated on this machine, so `setup.ps1 -RegisterVulkanLayer` adds one value there pointing at the repo's manifest (owner's choice, 2026-11-17); an explicit layer loads only when an app asks for it.

### A one-off device loss under the layer (not explained)

The first `--vulkan --debug` run with the layer (2026-11-17, release exe, 640 x 400, 16 frames, RR on) lost the device just after the shader compile, with no validation message before it. It has not happened since: the same command ran clean 10 times out of 10 the same day, five with the layer's handle wrapping on (`VK_KHRONOS_VALIDATION_UNIQUE_HANDLES=true`) and five with it off. A first guess, that the layer's handle wrapping broke NGX's direct Vulkan calls, was wrong: the setting tried for it (`handle_wrapping`) is not the layer's key (that is `unique_handles`, "Handle Wrapping" in the manifest), the layer ignored it, and the runs passed anyway, so the change was reverted. If it comes back, note whether it is the first run after a driver, layer or pipeline-cache change.

### Phase 1, first finding: the self-test under the layer

`verify.ps1 -Release -Backend vulkan` (2026-11-17) fails in the self-test at frame 174 (Chess still life) on validation messages. Three families:
1. `vkCreateShaderModule`: SPIR-V declares `DotProduct` / `DotProductInput4x8BitPacked` without `shaderIntegerDotProduct` enabled on the device.
2. `vkQueueSubmit2`: a command buffer expects an image in `SHADER_READ_ONLY_OPTIMAL` and it is in another layout.
3. `VK_DESCRIPTOR_TYPE_MUTABLE_EXT` used without `mutableDescriptorType` enabled.
The D3D12 `verify.ps1 -Release` passes (oracle included, 415 unit tests). These are Phase 1's first row ("484 frames clean with the layer on").

All three came from XeSS on Vulkan, not from the renderer's own code (which uses neither integer dot products nor mutable descriptors):
- `src/vulkan.rs` now enables `shaderIntegerDotProduct` and, when `VK_EXT_mutable_descriptor_type` is among the enabled extensions (XeSS asks for it), `mutableDescriptorType`, each where the device has it. `xessVKGetRequiredDeviceFeatures` would patch the chain itself, but it can't patch one that sets `pEnabledFeatures`, as ours does.
- `src/vulkan/gpu/upscale.rs` moves XeSS's color, depth and motion inputs to `SHADER_READ_ONLY_OPTIMAL` around `xessVKExecute` and back to `GENERAL` after: `xess_vk.h` requires that layout for its inputs (only the output is `GENERAL`), while the bridge comment said all four were `GENERAL`, which holds for NGX only.

After the fixes (2026-11-17): `verify.ps1 -Release -Backend vulkan` passes, self-test clean under the layer, oracle GPU/CPU 0.9996 / 1.0061 / 0.9861; `verify.ps1 -Release` (D3D12) passes unchanged.

### Upscaler quality on both renderers (2026-11-17)

`tools/upscale_quality.py`, release exe, Classic preset at 1280 x 720, render scale 0.5 (RMSE x1000 of compressed luminance / without the light rim / blurred / sharpness):

| case | D3D12 still | Vulkan still | D3D12 orbit | Vulkan orbit |
|---|---|---|---|---|
| native 100 % | 1.19 / 0.96 / 0.53 / 0.84 | 1.19 / 0.96 / 0.53 / 0.84 | 6.37 / 3.32 / 2.68 / 0.87 | 6.23 / 3.37 / 2.68 / 0.87 |
| bilinear | 9.10 / 5.09 / 4.69 / 0.79 | 9.09 / 5.08 / 4.68 / 0.79 | 14.50 / 5.80 / 7.74 / 0.80 | 14.35 / 5.78 / 7.54 / 0.81 |
| bicubic | 7.50 / 4.62 / 3.15 / 0.81 | 7.50 / 4.61 / 3.15 / 0.81 | 13.19 / 5.83 / 6.80 / 0.83 | 13.05 / 5.80 / 6.62 / 0.83 |
| DLSS SR | 6.29 / 4.06 / 3.09 / 0.81 | 6.22 / 3.97 / 3.06 / 0.81 | 5.68 / 3.90 / 3.42 / 0.85 | 5.64 / 3.85 / 3.40 / 0.85 |
| FSR | 11.07 / 5.57 / 4.04 / 0.95 | (no FSR on Vulkan) | 9.22 / 4.52 / 4.78 / 0.83 | |
| XeSS | 11.19 / 5.05 / 4.82 / 0.82 | 11.18 / 5.06 / 4.82 / 0.82 | 6.41 / 4.81 / 3.44 / 0.85 | 6.40 / 4.80 / 3.44 / 0.85 |
| DLSS RR | 3.44 / 2.16 / 1.73 / 0.83 | 3.79 / 2.18 / 1.91 / 0.83 | 4.91 / 2.83 / 2.35 / 0.84 | 4.91 / 2.84 / 2.35 / 0.84 |

The two renderers match within a few percent everywhere but DLSS RR on the still camera, 10 % worse on Vulkan (3.79 against 3.44; without the light rim it is 2.18 against 2.16, so most of the difference sits at the light's edge, where pre-exposure matters): the lead for the RR row of phase 1 ("pre-exposure unproven on Vulkan"). XeSS's still score being worse than bilinear is the same on both and older than the layout fix. These tables are no longer comparable with the README's older upscaler table (different code, references and metric revisions).

### Phase 1, the RR row: the still-camera gap is inside NGX (2026-12-10)

The lead was wrong. Vulkan hands DLSS RR the same inputs and parameters as D3D12, and NGX's own Vulkan path turns them into a different picture at the light's edge. That is NVIDIA's code, so it was measured and left alone (no workaround). Release exe, RTX 4070 Ti SUPER, driver 621.14, `nvngx_dlssd.dll` 310.9.16, RR preset F on both.

What was checked, in order:
- **Pre-exposure does not run in that test.** `upscale_quality.py` renders the Classic preset with manual exposure 1, so P = 1 and the scale passes are skipped. `CAUSTICA_PRE_EXPOSURE=0` gives a bit-identical Vulkan image.
- **Pre-exposure on a night scene, where it does run.** This is the E5 starlight-field test: auto exposure, RR at scale 0.667, 640 x 480, 96 frames, the 200 brightest star pixels of a raw D3D12 reference, and the last 32 frames for flicker. P runs over the same range on both renderers, 2^13 to 2^22. The results agree:

  | | D3D12 | Vulkan |
  |---|---|---|
  | mean linear luminance | 1.621e-8 | 1.621e-8 |
  | star median ratio RR / reference | 0.774 | 0.788 |
  | stars vanished (< 0.25) | 0 | 0 |
  | median temporal CV of the stars | 0.057 | 0.052 |
  | stars flickering (CV > 0.5) | 0 | 0 |
  | mean frame difference | 0.00021 | 0.00020 |

  With P forced to 1 the two also agree with each other: ratio 2.19 / 2.19, CV 0 and frame difference 0.00001, so RR's output is frozen there. That is E5's underflow and is no longer what the app runs.
- **The RR inputs are the same.** Textures 0 (colour and alpha), 2 (normals and roughness), 3, 4 (albedos), 5 (depth), 6 (motion) and 7 (specular hit distance) were dumped on the frame of the RR call, after 1, 2, 3, 4 and 160 frames. They are equal within 4e-4. At frame 3 one pixel of colour is 0.03 off, a path that split on float rounding.
- **The evaluate parameters are the same,** logged per call: size, jitter, reset, P, and the view and projection matrices. NVIDIA's D3D12 and Vulkan DLSSD helpers set the same keys. NGX's own log (`CAUSTICA_NGX_LOG=1`, below) shows the same creation on both: HDR 1, low-res MVs 1, jittered MVs 0, depth inverted 0, MaxPerf, DLUnified, preset F, the same snippet and the same internal resource plan.
- **Runs are deterministic.** Repeated runs are bit-identical on each renderer, so the wall-clock frame time passed to NGX plays no part; `--no-vsync` changes nothing either.
- **The outputs part inside NGX at the third evaluation.** After 1 and 2 frames the two RR outputs are equal (max difference 3e-4). After 3 frames, with inputs equal but for that one pixel, 80,000 output pixels differ by more than 1e-3. The 308 that differ by more than 0.1 all sit on the light's edge (rows 103-132).
- **The NGX app id is not it.** On D3D12, NGX maps our project id to CMS id 876232c. On Vulkan its mapping file fails to parse ("Member file in JSON file is not array") and it falls back to e658702. Starting NGX with the same explicit app id on both changed neither image.
- **The input layout is not it.** NVIDIA's guide ("Resource States") wants the inputs in a read state, which D3D12 does with NON_PIXEL_SHADER_RESOURCE. Vulkan passed them in GENERAL. Moving them to SHADER_READ_ONLY_OPTIMAL gives bit-identical images. It is kept anyway, since it is the documented contract. NGX runs its Vulkan kernels as binaries ("texmode_raw" in its log) that the validation layer can't see into, which is why the layer never flagged the old layout.
- **It shows only at scale 0.5.** RR still, last frame, RMSE x1000 / without the light rim:

  | scale | D3D12 | Vulkan |
  |---|---|---|
  | 1 (DLAA) | 3.95 / 2.95 | 3.98 / 2.96 |
  | 0.667 | 4.46 / 2.10 | 4.44 / 2.10 |
  | 0.5, frames 159 / 160 / 161 | 3.36 / 3.44 / 3.51 | 3.67 / 3.79 / 3.90 |

  The orbit at scale 0.5 is equal (4.91 on both).

The tools, D3D12 and Vulkan, before and after. "Before" is this branch's exe with the NGX inputs kept in GENERAL as on `main`. `main`'s own exe can't start D3D12 on this machine (see below).

| `upscale_quality.py` still (RMSE / no rim / blurred / sharpness) | D3D12 | Vulkan before | Vulkan after |
|---|---|---|---|
| DLSS SR | 6.29 / 4.06 / 3.09 / 0.81 | 6.22 / 3.97 / 3.06 / 0.81 | 6.22 / 3.97 / 3.06 / 0.81 |
| XeSS | 11.19 / 5.05 / 4.82 / 0.82 | 11.18 / 5.06 / 4.82 / 0.82 | 11.18 / 5.06 / 4.82 / 0.82 |
| DLSS RR | 3.44 / 2.16 / 1.73 / 0.83 | 3.79 / 2.18 / 1.91 / 0.83 | 3.79 / 2.18 / 1.91 / 0.83 |
| DLSS RR orbit | 4.91 / 2.83 / 2.35 / 0.84 | 4.91 / 2.84 / 2.34 / 0.84 | 4.91 / 2.84 / 2.34 / 0.84 |

Every other row is as in the 2026-11-17 table on both renderers. The one exception is FSR's orbit on D3D12, 9.44 / 4.53 / 4.88 against 9.22 / 4.52 / 4.78.

| `rr_stability.py` | D3D12 | Vulkan before | Vulkan after |
|---|---|---|---|
| edge temporal std | 0.00695 | 0.00700 | 0.00700 |
| mean frame difference | 0.000156 | 0.000158 | 0.000158 |
| result | PASS | PASS | PASS |

Also from this work:
- **The runtime DLLs went to the wrong folder.** Since `~/.cargo/config.toml` sets `build.build-dir`, `OUT_DIR` sits under `D:\cargo-build`, and build.rs copied every runtime (Agility SDK, DLSS, XeSS, FSR, OIDN, ffmpeg) there instead of beside the exe. The symptom: D3D12 stopped with "No D3D12 adapter with DXR tier 1.1" or "The D3D12 SDK version configuration of the host exe is invalid". Changes in build.rs:
  - `profile_dir` tells a separate build dir from the exe's folder by cargo's lock files: the exe's folder holds `.cargo-artifact-lock` / `.cargo-lock`, a build dir only `.cargo-build-lock`. In the plain layout it is unchanged.
  - With a separate build dir, the DLLs go to `CARGO_TARGET_DIR` or `CARGO_BUILD_TARGET_DIR` (or `target`) plus the profile, and build.rs reruns when either variable changes. `target` and `target/validation` (verify.ps1) share one build dir, so switching between them reruns build.rs, which also recompiles every shader and the C++ bridges before the crate: about 12 minutes here.
  - A `--target-dir` flag or a `build.target-dir` config is invisible to build.rs. With a separate build dir, use the variables instead; build.rs warns when its guess is not the folder cargo is writing to.
  - Every copy (`runtime_copy`) gets its source's modification time and is watched by cargo. Deleting only a target folder, or one DLL, therefore reruns build.rs once and restores the copies, and nothing reruns otherwise (checked on a scratch crate).
- **The unit tests failed for the same reason.** Test binaries are not copied out of the build dir. Run from `D:\cargo-build\…\deps`, `dirs::mode` saw no `target` folder and took them for an installed copy, so 10 tests looked for scenes in `%APPDATA%` and failed. Under `cfg(test)` the mode is now always Development; the app's own detection is unchanged.
- **`CAUSTICA_NGX_LOG=1`** (any value but empty or `0`) turns on NGX's own verbose log on stderr, in both bridges. It shows the snippet versions, app id, preset and creation parameters, and is the quickest way to re-check this after a driver or DLSS update. At that level NGX also writes its own `nvngx*.log` files into the exe's folder.
- **No validation layer.** `vendor/vulkan-sdk` is gone from the main checkout, while the HKLM entry still points at it. `--vulkan --debug` runs (verify, `rr_stability.py`) therefore went without the layer and printed "validation layer not installed". `tools/setup.ps1 -VulkanLayer` restores it.

### Phase 1, HDR on Windows: not a driver limit (2026-12-10)

The surface offers both HDR formats, and Vulkan's HDR output passes the same checks as D3D12's. RTX 4070 Ti SUPER, driver 621.14 (package installed 2026-11-05), Vulkan loader 1.4.357. Windows HDR is on, and the window is on the one monitor, a Dell S3422DWG (530 nits peak, SDR white 240 nits).

- **What the driver reports.** `vulkaninfo`, and a ctypes probe making its own Win32 surface, both get this list for the RTX:
  - B8G8R8A8_UNORM, B8G8R8A8_SRGB, R8G8B8A8_UNORM and R8G8B8A8_SRGB, all with SRGB_NONLINEAR;
  - R16G16B16A16_SFLOAT with EXTENDED_SRGB_LINEAR (scRGB);
  - A2B10G10R10_UNORM_PACK32 with HDR10_ST2084;
  - A2B10G10R10_UNORM_PACK32 with SRGB_NONLINEAR.

  The list stays the same in every case tried: with `VK_EXT_swapchain_colorspace` enabled or not, with the window hidden or shown, inside the desktop or at (-5000, -5000), and with or without the validation layer. The extension is still needed to use those colour spaces, and `Device::new` enables it whenever the loader offers it, as it has since port phase 4. The device also offers `VK_EXT_hdr_metadata` and `VK_EXT_full_screen_exclusive`. The instance offers `VK_KHR_get_surface_capabilities2`. Neither is needed for this list.
- **Why the 2026-11-05 run saw only SRGB_NONLINEAR could not be found.** The swap chain code that picks formats has not changed since then, and no log from that run survives. Two things fit, and neither was tested: Windows HDR off at the time, or the window on one of the machine's virtual displays (SudoMaker / Apollo, Virtual Desktop) rather than the Dell. Testing either means changing the owner's display setup. In case it happens again, `Swapchain::recreate` now prints the surface's whole list, once, when the wanted HDR pair is missing ("vulkan: the surface offers no … only …").
- **No code change in the HDR path.** It already matched D3D12, and it shares D3D12's code wherever it can:
  - choosing the output, the levels and the fallback: `App::redraw` sets `hdr_levels`, paper white and peak, from the monitor, the same for both renderers;
  - the encode: the same `post.hlsl` `hdr_map`, scRGB linear or PQ into texture 26, from the constants `render.rs` builds;
  - the UI: the same `gui.hlsl` over the swap chain, where the sign of `eye.w` picks scRGB or PQ;
  - turning HDR on and off at runtime: `set_hdr` recreates the swap chain and falls back from HDR10 to scRGB to SDR, as D3D12's does.

  **One difference is left: HDR metadata.** `Device::new` enables `VK_EXT_hdr_metadata` whenever the device offers it, and the RTX does. `Swapchain::set_hdr_metadata` then sends `vkSetHdrMetadataEXT` with `max_luminance` set to the peak. It does this from the present path, whenever the peak changes, on Windows as well as on Wayland. D3D12 sends no `SetHDRMetaData`. The saved PNGs and the back buffer match, but what the driver and the monitor receive differs by this metadata. The code is left as it is. Whether Windows should send it is an open item in the roadmap's HDR row.
- **Self-test, release exe, `--vulkan --self-test` with the layer on:** 478 frames, exit 0, no skip note. Frame 187 compares scRGB pixel by pixel with `display::hdr_map` at a tolerance of 2e-3. Frame 226 sets HDR10, and the check after frame 227's render finds it not refused and compares it at 2e-2. The HDR PNG and JPEG XR saves at frames 187 and 227-228 run as well. The D3D12 self-test passes as before. Both renderers check headless, into an image of the swap chain's format, and present nothing. Along the way the swap chain switches at runtime from scRGB to SDR (frame 188), back to scRGB (189, Auto), to HDR10 (226) and back to scRGB (229).
- **`verify.ps1 -Release -Backend vulkan`** passes. Every `--vulkan --debug` run printed "validation layer on (1.4.363)" and there were no validation messages. 415 unit tests pass, and the oracle gives 0.9996 / 1.0061 / 0.9861. **`verify.ps1 -Release`** (D3D12) passes too, with the oracle at 0.9993 / 1.0027 / 0.9816.
- **Presented output, windowed:** Classic Cornell box, 640 x 400, 64 frames, raw, exposure fixed at 1, forced HDR at 1000 / 200 nits, run with the layer on. Vulkan logged "swap chain R16G16B16A16_SFLOAT / EXTENDED_SRGB_LINEAR_EXT" for scRGB and "A2B10G10R10_UNORM_PACK32 / HDR10_ST2084_EXT" for HDR10. Frames were paced at the monitor's 6.9 ms, and the layer printed no messages. Against D3D12 with the same settings:

  | | scRGB | HDR10 |
  |---|---|---|
  | HDR PNG mean, D3D12 / Vulkan (nits) | 29.19 / 29.20 | 29.18 / 29.19 |
  | HDR PNG peak, D3D12 / Vulkan (nits) | 1000.0 / 1000.0 | 998.9 / 998.9 |
  | HDR PNG median relative difference per pixel | 0 | 0 |
  | presented back buffer (`--capture-ui`), mean absolute difference (8-bit) | 0.034 | 0.044 |
  | back-buffer pixels more than 8 apart | 0.15 % | 0.17 % |

  The pixels that differ by more than 8 are all on the red wall's edge (x 143-155), which is sampling noise. The panels and text match.
- **Diagnostics added:**
  - `--vulkan --debug` prints "vulkan: validation layer on (1.4.363)" when the layer loads, so a clean run under the layer can be told from one without it;
  - every change of the swap chain's colour space prints "vulkan: swap chain <format> / <colour space>" (SDR at startup prints nothing);
  - the full list above when the wanted HDR pair is missing, once per missing pair rather than on every resize.

### Phase 1, the opacity micromap row: ported, and not the Sponza gap (2026-12-10)

`VK_EXT_opacity_micromap` is ported and works on the RTX. It gives Vulkan the same gain it gives D3D12, about 5-8 %. The Sponza gap is something else: Vulkan stays about 47 % slower with micromaps on both sides. Driver 621.14 offers `VK_EXT_opacity_micromap` (revision 2, `micromap` feature on) and `VK_KHR_opacity_micromap`. Only Sponza and sponza-cloth have alpha-tested (glTF MASK) materials among the scenes.

What was built, as D3D12's micromaps (GPU efficiency 20a):
- **Device** (`vulkan.rs`): the EXT and its `micromap` feature are enabled when the device offers both, unless `CAUSTICA_NO_OMM=1`; `Device::micromap` holds its functions. `Device::micromap_level` is the device's `maxOpacity4StateSubdivisionLevel`, at most 7 (the RTX allows 12). `omm::build_to` caps the levels there, and with no level at all micromaps stay off, with a log line. Without the extension, nothing changes: no micromaps and the shaders are unpatched (Linux on lavapipe, other GPUs).
- **Builds** (`vulkan/res.rs` `build_micromap`, `vulkan/gpu.rs` `omm_blas`): the same `omm::build` output as D3D12, so the same 4-state format, subdivision up to level 7 at about 16 texels per micro-triangle, the same special indices, the same one unused level-1 micromap when every triangle has a special index, and the same choice of meshes (`plan::visible_meshes` with micromaps on, BLAS keyed by mesh, map and cutoff, no FORCE flag on those instances). The triangles link through `VkAccelerationStructureTrianglesOpacityMicromapEXT` in the geometry's `pNext`, with per-level usage counts. The BLAS is built for compaction and compacted with the others. The compacted copy keeps the link, and the micromap lives beside the BLAS in `MeshBlas` until the BLAS goes. `MeshBlas` also keeps the base map, as D3D12's does: the BLAS key holds the map's address, so a freed map whose address came back could otherwise match a stale micromap BLAS. The micromap inputs go in one buffer at 256-byte aligned addresses (`upload_aligned`), so alignment can't fail a scene. On an error, a guard frees whatever the build made. No refit: mesh BLASes are never refit, only the TLAS.
- **SPIR-V** (`vulkan/layout.rs` `declare_micromaps`): with micromaps on, every ray-query module gets `OpCapability RayTracingOpacityMicromapEXT` and `OpExtension "SPV_EXT_opacity_micromap"`, patched in at pipeline creation, and the pipeline cache key changes with it. No force-2-state flag anywhere, as on D3D12, so unknown micro-triangles still run the alpha test.

**Why the patch.** The spec says ray queries read micromaps whenever the EXT is enabled. The ray traversal chapter, "Ray Opacity Micromap": "If VK_EXT_opacity_micromap is enabled, OpRayQueryProceedKHR traversal always uses opacity micromap data without the OpacityMicromapIdKHR execution mode being declared." `SPV_EXT_opacity_micromap` gives `RayTracingOpacityMicromapEXT` one use only: the `ForceOpacityMicromap2StateEXT` ray flag. So the driver does not conform here. The NVIDIA driver doesn't read them: without the capability, it ignored them. Forcing every micromap state to opaque, or every triangle to fully transparent, changed no pixel. Compaction was ruled out by the same test. With the capability declared, both forced builds change the image. DXC emits the capability only for SM 6.9's `RAYQUERY_FLAG_ALLOW_OPACITY_MICROMAPS`, which the Vulkan tracers can't use. The capability is valid only with the extension enabled, so it can't be compiled into the shared SPIR-V. This is the counterpart of D3D12's pipeline flag for its pre-6.9 tracers.

**Proof that it works:** the BVH cost view (`view=9`, Proceed calls per pixel, blue mean of the heat PNG, Sponza at 960 x 600):

| | micromaps on | off |
|---|---|---|
| D3D12 (SER tracers, as shipped) | 49.12 | 60.56 |
| D3D12, `CAUSTICA_NO_SER=1` (compute tracers) | 49.18 | 60.59 |
| Vulkan, extension only | 59.73 | 60.37 |
| Vulkan, with the capability | 48.91 | 60.37 |

On and off differ in about 90,500 pixels on all three working rows.

**Timings.** Release exe, RTX 4070 Ti SUPER, 960 x 600, 256 frames x 4 spp, raw accumulation, `--no-vsync`, the switches of `backend_compare.py`. Values are medians of `gpu_ms_mean` / `trace_ms_mean`. "Before" is 3 runs of `main`'s code. "After" is 7 runs, interleaved on/off pairs. Other builds and GPU work were running on the machine, so single Vulkan runs swing by about ±10 %, and the paired ratio is the steadier number.

| scene | D3D12 before | Vulkan before | D3D12 after, OMM on / off | Vulkan after, OMM on / off | paired on/off D3D12, Vulkan |
|---|---|---|---|---|---|
| sponza | 7.12 / 7.05 | 10.58 / 10.51 | 7.10 / 7.02, 7.44 / 7.37 | 10.43 / 10.36, 11.31 / 11.24 | 0.92, 0.93 (7 of 7 faster) |
| sponza-cloth | 11.39 / 11.32 | 18.09 / 18.02 | 11.80 / 11.73, 12.15 / 12.08 | 16.94 / 16.88, 18.19 / 18.12 | 0.98, 0.95 (6 of 7 faster, 1 tie) |

D3D12 on compute tracers (`CAUSTICA_NO_SER=1`, 3 runs, OMM on / off): sponza 7.82 / 8.18, sponza-cloth 13.64 / 14.42. So of Sponza's gap (Vulkan 10.43 against D3D12 7.10), the SER tracers explain about 10 % (7.82 against 7.10). The rest, Vulkan's compute tracer about 33 % slower than D3D12's with micromaps on both, is not alpha and remains open for phase 2.

**Images.** Vulkan OMM on and off: max absolute difference 6.6e-7 on Sponza (RMSE 0, the oracle test passes with ratio 1.0000); sponza-cloth is bit-identical. D3D12 OMM on and off: max 1.3e-5 on Sponza, sponza-cloth bit-identical. D3D12 against Vulkan, Sponza: ratio 0.9993, z -3.90, worst block 0.9967, as in the first comparison table and the same with OMM on or off. sponza-cloth fails D3D12 against Vulkan (worst block 0.964, z -1.02) before and after this change, and with OMM on or off. It isn't in `backend_compare.py`'s list. The cause is texture filtering, not the cloth ("Phase 1, image parity" below). `backend_compare.py` on the new exe passes all 12 scenes. Every ratio, z, worst block and RMSE equals the first comparison table's, Sponza included. One run of Sponza timed 7.54 ms on D3D12 and 9.76 ms on Vulkan.

**Checks.** `verify.ps1 -Release -Backend vulkan` passes with the validation layer on: 416 unit tests, among them `micromap_declaration` for the patch. The self-test ran 478 frames with every scene file, Sponza and sponza-cloth included, and raised no validation message. Oracle GPU/CPU 0.9996 / 1.0061 / 0.9861. `verify.ps1 -Release` (D3D12) passes too.


### Phase 1, image parity: Vulkan matches D3D12 except on sponza-cloth (2026-12-10, scored again 2026-12-30)

**Open: sponza-cloth, as shipped, is not the same picture on the two renderers.** At 960 x 600 and 1024 spp two blocks at its near curtain read 0.964 and 0.971 (z about -12). The sampler filters the same request differently per API, below our code; why is not known. texture-loft-corner and texture-brick-box show the same effect below the test's limits. Every other scene file is within noise of D3D12, and Vulkan passes the oracle wherever D3D12 does. No renderer change was made. The tables here were scored again with fixed tools, twice, and every scene was rendered again: see "Image parity scored again" below. Release exe, RTX 4070 Ti SUPER, driver 621.14.

**Oracle (GPU against the CPU reference), default list of 8 scenes, 320 x 240, 1024 GPU / 512 CPU spp.** Each integrator runs against the CPU path tracer (`--integrator N`). The Vulkan runs reuse D3D12's CPU captures (`--reuse-cpu`; the CPU reference is deterministic). That switch checked nothing then; all 24 references were right (below).

| integrator | D3D12 | Vulkan |
|---|---|---|
| 0, path tracer | 8 of 8 | 8 of 8 |
| 1, BDPT | 8 of 8 | 8 of 8 |
| 2, photon mapping | 3 of 8 | 3 of 8 |

Photon mapping fails the same five scenes on both renderers, with the same numbers to the third decimal: mirror-room 1.0103, white-furnace 0.9942, nighthawks 1.0071, aquarium 0.9926 and shape-material-matrix 1.0356. That is photon mapping's own bias against the path tracer (roadmap "Now e"), not Vulkan's.

**Every scene file (`backend_compare.py --all`), 170 files, 640 x 400, 64 frames x 4 spp:**
- 166 passed the first time.
- Three runs crashed while a cargo build ran beside them, and passed on a rerun: kaleidoscope-15 ("LLVM ERROR: out of memory" on D3D12), and beautiful-game and Sponza (a panic on Vulkan, exit 0xC0000409). The panic messages are lost: the tool kept only the last output line ("note: run with `RUST_BACKTRACE=1`…"), and the app writes no crash log. Memory pressure fits the timing but is not shown, so the panics are open in the roadmap. The tool now saves a failed run's output as `<scene>.<backend>.log` and prints its panic line.
- fairy-lights failed two blocks at 256 spp: (2, 6) at 0.946 and (0, 5) at 1.021. At 2048 spp it passes (ratio 1.0000, z -0.61). The default list's old z 6.7 at 960 x 600 shrinks too: at 4096 spp it is z 2.23.
- So 169 pass at these settings, and fairy-lights with more samples. sponza-cloth passes here even without its pin (block 0.987): it fails at 960 x 600.

Some rows pass with little power at 256 spp, so they were rerun at 2048 spp (640 x 400):

| scene | D3D12 / VK | z | worst block | note |
|---|---|---|---|---|
| underwater | 0.9921 | -0.29 | 0.6173 | caustic fireflies; ok |
| diamond-fire | 0.9903 | -0.60 | 0.9997 | ok |
| sun-greenhouse | 1.0006 | 0.06 | 0.9999 | ok (a 7.1 block at 256 spp) |
| mirror-maze | 0.9999 | -0.74 | 1.0019 | ok |
| texture-loft-corner | 0.9987 | -12.35 | 0.9935 | passes only on the 0.2 % floor; at mip 0: 0.9999, z -1.00 |
| texture-brick-box | 0.9997 | -7.17 | 0.9912 | at mip 0: 1.0000, z -1.57 |

**sponza-cloth: a texture filtering difference, open.** It fails at 960 x 600, 1024 spp: ratio 0.9995 and z -1.02 overall, but the blocks at the near left curtain, seen almost edge-on, read 0.964 and 0.972 (block z about -12). Steps, in order:
- **The cloth state is the same.** `--time 0` freezes the scene with physics off (`reference::at_time`), so both renderers draw each curtain's rest grid. The variant without the curtains' maps passes (1.0001, worst block 1.0018). At mip 0, both renderers' albedo views have the same mean on the same rays (1.0000 in every curtain block; single pixels differ, below). Neither could hold if the geometry differed.
- **Not sheen, alpha or micromaps.** With sheen 0 it still fails (worst block 0.951). The fabrics (glTF materials 14-19) are OPAQUE. Micromaps on or off gave identical images (micromap row).
- **Texture filtering.** The curtains take Sponza's base colour, metal-roughness and normal maps. With `anisotropy=1` (isotropic) the worst block by z reads 0.989, which passed the old test, but it hid a block at 0.971 (z -5.3): the scene fails, so the mip filtering differs too, not only the anisotropic. With `lod0_textures=true` (mip 0) it passes (1.0025). The albedo view (`view=2`, 64 spp, same rays on both) on that curtain:

  | albedo view, curtain region, RGB | D3D12 | Vulkan |
  |---|---|---|
  | as shipped (anisotropic, 16 taps) | 0.276 / 0.153 / 0.077 | 0.283 / 0.160 / 0.079 |
  | `anisotropy=1` | 0.288 / 0.167 / 0.081 | 0.289 / 0.168 / 0.081 |
  | `lod0_textures=true` | 0.2529 / 0.1292 / 0.0714 | 0.2529 / 0.1292 / 0.0714 |

  Over the whole frame, D3D12's albedo is 0.14 % darker than Vulkan's, mostly at texture edges. The curtain is where the footprint is longest. Normal maps (UNORM) differ too, so this is not sRGB decoding. At 120 x 75, where coarse mips dominate, Vulkan is 0.25 % brighter, not wildly off, so the Vulkan mip chain isn't corrupt.
- **The inputs are the same:**
  - the CPU-built mips, uploaded whole on both (`R8G8B8A8_SRGB` / `_UNORM`, the full chain in the view);
  - the sampler: linear min, mag and mip, wrap, max anisotropy 16, LOD 0 to unclamped, no bias;
  - the `SampleGrad` gradients from the shared HLSL, with the ray-cone constants from the shared `Constants`.

  So the difference arises after them, in the sampler: see "The sponza-cloth test" below.
- **The pin hides it, it does not solve it.** `backend_compare.py` compares sponza-cloth with `--set lod0_textures=true` (its `PINNED` table), only so that the rest of the scene is still checked; its summary names every pinned scene, and `--no-pin` compares them as shipped. Pinned, at 960 x 600, 1024 spp: 0.9997, z -0.90, worst block 1.0025, RMSE 2.21.

**Default list again (960 x 600, 1024 spp)**, from this exe: every ratio, z, worst block and RMSE equals the first comparison table's, Sponza's 0.9993 / -3.90 included.

**Tools added:** `backend_compare.py --all`, `--no-pin`, `--set`, `--timeout` and `PINNED`; `oracle.py --reuse-cpu`, and the backend in the GPU capture's name, so both renderers can share one `--out`. What they do is in their docstrings and `docs/claude/testing.md`.

**Checks.** `verify.ps1 -Release -Backend vulkan` passes with the validation layer on ("validation layer on (1.4.363)", no validation messages): 418 unit tests, 478 self-test frames, oracle 0.9996 / 1.0061 / 0.9861. `verify.ps1 -Release` (D3D12) passes, oracle 0.9993 / 1.0027 / 0.9816. Only Python tools and docs changed, so D3D12's output is as before.

### The comparison tools' holes, fixed (2026-12-30)

A review (2026-11-25) found that the tools could pass a wrong image or file it under the wrong name. What each fix does:
- **`oracle.test`, a pixel that is not finite** fails at once, naming the image and the first bad pixel, before the CPU image is clamped (the clamp turns -inf into 0). Pixels so bright that the statistics overflow fail too. The GPU side can't show a NaN: the tracers drop such samples and `post.hlsl` `beauty` ends in `max(c, 0)`, which makes a NaN 0. The saved images were therefore also searched for single black pixels among lit ones; both renderers have them in the same scenes, in like numbers (sparse light, not NaN).
- **`oracle.test`, every block** meets both limits. Before, only the block with the largest |z| did, so a tiny uniform offset could hide a block 8 % off. The limits are unchanged, and a pass still prints the block with the largest |z|.
- **A run the CPU traced** (no ray tracing on the device, `CAUSTICA_NO_RT=1`, `--cpu`) is refused before its image or timings are read. `CPU_VIEW` was not enough to go by: it is printed only while the CPU view's renderer exists. RENDER_OK now says `tracer=cpu`, from the state that decides it; the old marks are still looked for, for older builds.
- **`--d3d12` where there is no D3D12** ends with an error while the arguments are read. Menu > Restart drops both renderer switches as before, so the menu's choice decides.
- **FSR scored as bicubic.** RENDER_OK says which upscaler made the last frame (`upscaler=`), and `upscale_quality.py` scores a case only when it is the one asked for. The same check found that a Ray Reconstruction that did not start would have been scored as RR there, and timed as RR by `perf_history.py` and `perf_baseline.ps1`; they now leave it out. `motion_error.py` and `rr_stability.py` refuse a run on another renderer than asked for, and a cached reference another renderer made is refused.

A second review the same day found cases still open. Fixed:
- **`oracle.test`** skipped a block that was dark in the reference alone, passed an all-black image, and let ten huge pixels shared by both images hide everything else (32-bit sums, and a dark level taken from the plain mean). It now computes in 64 bits, skips a block only when both images are dark there, takes the dark level from a mean without the brightest 1 %, and fails an all-black image. The limits are the same. Two things it can't see stay:
  - a difference in a few pixels only, which looks like noise;
  - a difference beside many very bright pixels that both images share. They lift every mean, and with it what 0.2 % and 2 % of it allow: 300 scattered shared pixels of 1e6 in a 256 x 256 image hide a half that is 50 % brighter (with 30 such pixels, blocks without one still fail). The second look for that is the same test on compressed luminance l/(1+l), where such a pixel weighs no more than 1: it fails that image in both orders, by 9 to 10 % and 32 blocks, and still does with 20,000 shared pixels (5 %). It is a check to run by hand, not part of the tools. Its own limit: it squeezes differences between bright pixels, and noise shifts its mean, so it does not replace the plain test.
- **Tools that still took any run:** `verify.ps1`, `native_aa.py`, `integrator_sweep.py` and `perf_baseline.ps1` now refuse a run that failed, that the CPU traced or that another renderer made. A cached reference without a record of its renderer is refused.
- **Left-over files:** each image is written under another name and takes its own only when the run is accepted; old export frames are removed first; every run has a time limit.
- **RENDER_OK** said `upscaler=none` for Ray Reconstruction at 100 %, and described the GPU's RR in the software view. When an RR evaluation failed, the display pass of that frame still showed RR's texture, on both renderers.
- **`--turntable`** with `--frames` 1 or 2 exported nothing and reported success; fewer than 3 frames is now an error.

A third review (2026-12-30) found the software view's `--turntable` still wrong, and the oracle passing over errors. Fixed, and run on both renderers (results below):
- **`--turntable` on the CPU** (`--cpu`, `CAUSTICA_NO_RT=1`, a GPU that can't trace) takes the path of `--reference SPP --turntable`: `turntable_on_cpu` runs `video::render_cpu` before anything draws the viewport, prints `TURNTABLE` and ends the run, without RENDER_OK. With `--cpu` no window or device is made; without it the app learns that the GPU can't trace once the device is up, and exports then. So there is no viewport render to wait for or to compete with, and the export gets the moving scene, which `--turntable-timeline` needs. `--capture` beside it is an error.
- **A hidden run in the software view** waits for the finished render. Only `--cpu` froze the scene first, so under `CAUSTICA_NO_RT=1` physics, rotation or keys restarted the render on every redraw and the run never ended. `frozen_for_cpu_view` now freezes it in one place, once the device is known, for both. `--drag-test` no longer waits, as `--orbit-test` never did.
- **Exports got the frame's copy of the settings**, which already holds the flashlight and the walk avatar. The software view's exports and the GPU's timeline exports then added a second flashlight (`--reference` exports did not); a GPU turntable or still had one, but took the avatar along (below). All now take the user's settings, and `Job::start` also gets the frame's copy, to know what the GPU holds.
- **`oracle.py`** took any exit code 1 of the CPU run for "the reference can't render this scene" and skipped it, a mistyped scene or setting included. Only the app's own refusals are a SKIP now (`REFUSALS`). `backend_compare.py --rr` called a scene ok when its RR run failed, and `scene_sheet.py` exited 0 with failed scenes; both exit 1 now.

Runs of these fixes (2026-12-30, exe `5858E853`; "the old exe" is `B7E61CED`, built before them):
- **The hang was real:** the old exe under `CAUSTICA_NO_RT=1` did not end within 40 s on newtons-cradle and on preset 0 with `rotate`; now both take about 1 s. Physics, rotation, keys and a per-frame script end in the software view, from `--cpu` on both renderers and from `CAUSTICA_NO_RT=1` on Vulkan (D3D12 ignores that variable). Turntables and timelines, with keys and with physics, write every frame on the CPU and on both GPUs.
- **The flashlight was doubled:** flashlight-crypt, 320 x 200, 1024 spp. In the old exe's timeline export its light was 2.002 (D3D12) and 2.001 (Vulkan) times the still's; now 1.000 on both. The first frame of a turntable and of a timeline agrees with the still (GPU 1.0002, z 0.6; the CPU's are equal bit for bit), and a turntable's second frame agrees between each GPU and the CPU. `tables/final-flashlight-exports.txt` and `final-flashlight-old-exe.txt`.
- **Walk mode:** the body is in no export and is back in the viewport afterwards. mirror-room, 320 x 200, 1024 spp, with the walker standing free: a turntable's first frame agrees with the still without the body (D3D12 0.9995, z -0.6; Vulkan 0.9992, z -0.9) and not with the one that has it (1.069, z 67), and the viewport after the export the other way round (0.9993, z -0.9; 1.0000, z 0.0). The old exe's export was an almost flat dark picture, 0.3 % of the light. `tables/final-walk-avatar-free-standing.txt`. The self-test exports in walk mode, once to the end and once cancelled, and fails if a redraw restarts a running export's accumulation. It was tried against two deliberate faults: rebuilding during the export fails at frame 277, not rebuilding after it at 276. So an export in walk mode does not rebuild the scene per frame.
- **Images unchanged:** of 52 scenes, 51 are bit-identical on each renderer to the images before these fixes, and veach-ajar differs by float rounding (at most 9.5e-7). The oracle's default list gives the same verdicts for all three integrators. `verify.ps1 -Release` passes on both (427 unit tests, 478 self-test frames).

The review fixes begun on 2026-12-10 were finished along with it. `--reuse-cpu` compares hashes of the exe, the scene file and the capture itself. A failed run shows its panic message (Rust prints it on the line after "panicked at", which the first version cut off), and a run past its time limit keeps its output. Every run's log is kept, not only a failed one's. `tools/test_compare.py` holds the tests.

### Image parity scored again (2026-12-30)

Release exe of this branch on the same RTX 4070 Ti SUPER. No renderer change lies between the two dates: `main`'s commits since touch the updater, links and the installer, and this branch's touch what RENDER_OK prints. The driver did change, on 2026-12-16, from 621.14 to 621.47, so this is also the re-check after a driver update: the filtering difference is unchanged, and so is Ray Reconstruction's still-camera gap (3.79 against 3.44).

- **The saved captures, fixed test, nothing rendered:** 170 pairs from `--all`, the default list, the 2048 spp reruns and the 48 oracle images get the verdict they had. One other image does not: sponza-cloth with isotropic filtering (above). After the second review every saved pair of both dates was scored once more: no verdict changed, and none depends on which image is the reference. Tables, timings and the bitwise comparisons: `captures/parity-2026-12-30/tables/` (`summary.txt` first; `rescore2.py` makes them; captures are not in the repo).
- **They were the right images.** All 170 scenes were rendered again on both renderers, now with logs, each `tracer=gpu`. 328 of the 340 images are bit-identical to 2026-12-10 across the driver change, so those Vulkan images came from the GPU too. The other twelve: eight differ by float rounding (under 4e-6); `dark-side` (two) is spectral photon mapping in fog, which differs as much between two runs of one exe; sponza-cloth's two had been rendered without the pin and are bit-identical to a run with `--no-pin`.
- **The CPU references were the right ones.** `--reuse-cpu` checked nothing on 2026-12-10, but each reference was written in the same pass as the D3D12 image it judged, and all 24 are bit-identical to fresh ones.

| | scenes | pass | fail |
|---|---|---|---|
| every scene file, 640 x 400, 256 spp, sponza-cloth pinned | 170 | 169 | fairy-lights |
| sponza-cloth as shipped, 960 x 600, 1024 spp | 1 | 0 | **sponza-cloth, open** |
| default list, 960 x 600, 1024 spp | 12 | 12 | |
| oracle, path tracer / BDPT / photon mapping, D3D12 | 8 / 8 / 8 | 8 / 8 / 3 | the five photon scenes above |
| oracle, the same on Vulkan | 8 / 8 / 8 | 8 / 8 / 3 | the same five |

Each failure:
- **fairy-lights' two blocks shrink with samples, as noise does:**

  | block | 256 spp | 2048 spp | 8192 spp |
  |---|---|---|---|
  | (2, 6) | 0.946, z -6.9 | 0.983, z -7.2 | 0.999, z -0.9 |
  | (0, 5) | 1.021, z 5.4 | 1.003, z 2.1 | 1.001, z 1.4 |

  At 2048 spp block (2, 6) passes on the 2 % limit alone. At 8192 the largest is another one, (4, 4), at 0.997 with z -8.0. The scene uses ReSTIR, whose neighbouring pixels share samples, so z overstates; whether 0.3 % is real is not settled (roadmap "GPU ReSTIR small excess").
- **sponza-cloth without its pin is the open filtering difference.** Shipped settings at 960 x 600, 1024 spp: block (5, 0) 0.964, z -12.4, and (6, 0) 0.971. Isotropic: 0.971 at 1024 spp and 0.975 at 4096, so it does not shrink. At mip 0 it passes at both (0.9991 at 4096). It is the only pinned scene.
- **The five photon scenes fail against the path tracer on both renderers alike,** and D3D12 against Vulkan passes on all 24 oracle images. Against the CPU's photon mapping their means agree (0.9998 to 1.0021 on both), but at 512 spp only aquarium and white-furnace pass: mirror-room (0.980, 0.976), nighthawks (1.068) and shape-material-matrix (0.959) each have blocks off, on both renderers. At 2048 spp mirror-room and nighthawks pass and shape-material-matrix does not, on both renderers.

**Rows with little power.** Ten scenes at 256 spp had a mean more than 1 % or a block more than 10 % off and still passed on their noise. All pass at 2048 spp, and six of them, rendered further, at 16,384, where the means close in on 1 (hdri-sunrise-glass 1.093, 1.030, 0.995). As a second look, the same test on compressed luminance l/(1+l), where fireflies weigh little, leaves two of the 170 off at 256 spp: fairy-lights, and texture-loft-corner's known filtering shift (0.9977).

**Open, not Vulkan's:** in shape-material-matrix the bottom right block (7, 7) is darker on the GPU than on the CPU with photon mapping on both sides (D3D12 0.9592 and Vulkan 0.9599 at 512 spp; at 2048 spp 0.9674, z -12.55, and 0.9675, z -12.58). BDPT shows it against the path tracer (0.982).

**Checks (2026-12-30).** `verify.ps1 -Release` passes on D3D12 (oracle 0.9993 / 1.0027 / 0.9816) and on Vulkan with the validation layer on (1.4.363, no messages; 0.9996 / 1.0061 / 0.9861): 423 unit tests and 478 self-test frames each. `verify.ps1` relinked the exe after the scoring; of 52 scenes rendered with the final one on both renderers, 51 are bit-identical and veach-ajar differs by float rounding (`tables/relink-52-scenes-bitwise.txt`). `upscale_quality.py` gives the 2026-12-10 tables again, with FSR on Vulkan reported as "asked for fsr, vulkan ran bicubic", and `rr_stability.py` passes on both (0.00695 and 0.00700). With `CAUSTICA_NO_RT=1`, `backend_compare.py` and `oracle.py` refuse the run; `motion_error.py` and `rr_stability.py` stop with the app's own error and leave no image or result.

**Timing, an open question for phase 2.** In the parity runs (one run each, `tables/timings-all.txt`) D3D12 was 10 to 12 times slower than Vulkan on two scenes. Timed again on 2026-12-30 in one session: 960 x 600, raw accumulation at 4 spp, 256 frames, three rounds with the renderers in turn, no build or load test running. Median GPU ms per frame (`tables/timings-3-runs.txt`):

| Scene | D3D12 | D3D12, `CAUSTICA_NO_SER=1` | Vulkan | D3D12 / Vulkan |
|---|---|---|---|---|
| fairy-lights | 59.67 (55.3 to 60.0) | 52.68 (52.2 to 54.3) | 5.38 (5.33 to 5.38) | 11.1 |
| kusama-infinity-room | 87.79 (87.3 to 90.7) | 87.04 (80.0 to 88.1) | 6.15 (6.07 to 6.22) | 14.3 |

The time is all in the trace pass. SER is not the cause: without it fairy-lights is 12 % faster and kusama-infinity-room the same. Nor is ReSTIR alone, which fairy-lights uses and kusama-infinity-room does not. On 2026-11-17 fairy-lights took D3D12 16.48 ms at 960 x 600 and Vulkan 5.21, so D3D12 became more than three times slower there while Vulkan stayed. Not traced. A power cut on 2026-12-30 reset the PC's CPU power limits, so timings from before it, on this page and elsewhere, may have been taken at another CPU limit: compare the renderers only within one session.

**The sponza-cloth test (run 2026-12-30): it is the sampler, not our shaders or data. Still open.** Two things could make the same inputs give other texels: DXC's output for the filtering code, or the driver and the filter hardware behind it.
- *Read:* the compiled `trace_maps_lean` (DXIL, and SPIR-V of the same build) does the same operations in the same order from the footprint to the sample: one `sampleGrad` / `OpImageSampleExplicitLod ... Grad` per map, six in each, ddx the short axis and ddy the long one, no offset, no LOD clamp, no bias, no relaxed precision. The SER library's samples have the same form.
- *Run:* in a scratch copy, the `SampleGrad` line of `sample_map_lod` (`shaders/pathtrace.hlsl`) replaced by the code below, one build per variant (shaders compile the same in debug and release). Then `backend_compare.py --scenes scenes/meshes/sponza-cloth.json --no-pin` (960 x 600, 1024 spp), and the albedo view as PNG (`--set view=2`, 64 spp; an EXR ignores the view). The albedo view traces the same rays on both, so it has no path-tracing noise.

```hlsl
    uint i=slot-1,w,h,mips;maps[NonUniformResourceIndex(i)].GetDimensions(0,w,h,mips);
    float lod=clamp(log2(max(length(f.major*float2(w,h)),length(f.minor*float2(w,h)))),0,mips-1);
#if FILTER_TEST==1 // the shader picks the mip, the sampler filters
    return maps[NonUniformResourceIndex(i)].SampleLevel(map_sampler,uv,lod);
#else // the shader does it all: eight texel loads, no sampler
    float4 sum=0;
    for(uint k=0;k<8;k++){
        uint m=min(uint(lod)+(k>>2),mips-1);int2 d=max(int2(w,h)>>m,1);float2 q=uv*d-0.5,r=q-floor(q);
        int2 at=int2(floor(q))+int2(k&1,(k>>1)&1);at=((at%d)+d)%d;
        float3 g=float3((k&1)!=0?r.x:1-r.x,(k&2)!=0?r.y:1-r.y,(k&4)!=0?frac(lod):1-frac(lod));
        sum+=maps[NonUniformResourceIndex(i)].Load(int3(at,m))*(g.x*g.y*g.z);
    }
    return sum;
#endif
```

D3D12 against Vulkan, ratio (block z):

| variant | block (5, 0) | block (5, 1) | block (6, 0) | verdict | albedo view, whole image | its block (5, 0) |
|---|---|---|---|---|---|---|
| as shipped | 0.964 (-12.4) | 0.972 (-4.7) | 0.971 (-12.4) | fails | 0.99877 | 0.979 |
| `CAUSTICA_NO_SER=1` | 0.964 (-12.6) | 0.973 (-4.5) | 0.971 (-12.8) | fails | 0.99878 | 0.979 |
| `anisotropy=1` | 0.994 (-3.0) | 0.971 (-5.3) | 0.999 (-0.5) | fails | 0.99888 | 0.997 |
| 1: `SampleLevel`, the shader picks the mip | 0.993 (-2.9) | 0.962 (-6.1) | 1.000 (-0.2) | fails | 0.99877 | 0.997 |
| 2: texel loads, no sampler | 1.004 (1.7) | 0.992 (-2.0) | 1.003 (1.5) | passes | 1.00000 | 1.0000 |
| mip 0 (the pin) | 0.997 (-1.0) | 0.996 (-0.7) | 0.999 (-0.2) | passes | 1.00001 | 1.0000 |

What it rules out:
- the geometry and the rays, the footprint and the LOD at run time, the mip data and its upload: variant 2 uses all of them on both renderers, and agrees;
- DXC, for the filtering code: variant 1 asks for nothing but one LOD, and still differs;
- the SER tracers: D3D12 without them gives the same.

What is left is what the sampler does with a request that is the same on both. Between mips it blends differently (variant 1), and along a long footprint it differs more (as shipped against isotropic). Even at mip 0, where the means agree, 44 % of the pixels differ, mostly by 1 or 2 of 255, against 7 % with texel loads. Neither renderer's sampler gives exactly what the loads give: at the same LOD D3D12's is 0.05 % darker and Vulkan's 0.07 % brighter over the image.

**Not settled:** which driver setting or default does it, and so whether we can make the two alike. The candidates are NVIDIA's own filtering optimisations (trilinear, anisotropic sample, "Texture filtering - Quality"), which the driver may apply to one API and not the other. To tell: the owner switches them off in the NVIDIA control panel and runs `backend_compare.py --scenes sponza-cloth --no-pin` again. Tables: `tables/sponza-cloth-test.txt` and `sponza-cloth-albedo.txt`.

**Not run on Linux:** the exe (the CI machine's disk had 2.6 GiB free). `--d3d12`'s refusal is covered there by a unit test only, and that `--vulkan` and no switch still start is read from the code. The tools' time limit was tested on Linux.

### First comparison table (2026-11-17)

`tools/backend_compare.py`, release exe, 960 x 600, 256 frames x 4 spp, RTX 4070 Ti SUPER. Every scene agrees within noise (ratio D3D12 / Vulkan, z, worst 8 x 8 block, RMSE x1000 of compressed luminance); timings are `gpu_ms_mean` / `trace_ms_mean` in ms, raw accumulation, one run each, so they are a first look, not the phase 2 gate:

| scene | D3D12/VK | z | worst block | RMSE | D3D12 gpu/trace | Vulkan gpu/trace |
|---|---|---|---|---|---|---|
| preset:0 | 1.0000 | -0.28 | 0.9929 | 3.02 | 1.53 / 1.43 | 1.35 / 1.28 |
| preset:13 | 0.9999 | -0.93 | 0.9991 | 4.65 | 1.55 / 1.47 | 1.42 / 1.34 |
| preset:17 | 1.0000 | -0.43 | 0.9972 | 8.17 | 2.47 / 2.38 | 2.00 / 1.94 |
| preset:21 | 0.9999 | -2.29 | 0.9998 | 1.32 | 1.51 / 1.44 | 1.41 / 1.35 |
| sponza | 0.9993 | -3.90 | 0.9967 | 0.86 | 7.14 / 7.07 | 10.44 / 10.37 |
| stylised-forest | 1.0000 | 1.62 | 0.9996 | 1.52 | 1.58 / 1.51 | 1.46 / 1.39 |
| glass-of-water | 0.9997 | -1.33 | 0.9950 | 18.53 | 4.95 / 4.88 | 4.66 / 4.60 |
| fairy-lights | 1.0005 | 6.73 | 1.0021 | 5.40 | 16.48 / 16.41 | 5.21 / 5.15 |
| veach-ajar (BDPT) | 1.0000 | -1.20 | 1.0003 | 0.29 | 75.59 / 75.53 | 107.12 / 107.06 |
| cornell-caustic (photon) | 1.0000 | 1.20 | 0.9999 | 0.09 | 3.52 / 3.44 | 3.83 / 3.77 |
| blackbody-forge (spectral) | 0.9999 | -0.87 | 0.9982 | 0.94 | 3.68 / 3.60 | 4.17 / 4.09 |
| hdri-noon-spheres | 0.9996 | -0.32 | 1.0000 | 10.31 | 1.74 / 1.67 | 8.40 / 8.32 |

fairy-lights' z 6.7 passes only through the 0.2 % floor (ratio 1.0005); at 4096 spp it is z 2.23, so it was noise ("Phase 1, image parity"). Read as leads for phase 2: Vulkan is slower on Sponza (+46 %), veach-ajar BDPT (+42 %), the HDRI scene (4.8x) and the spectral scene (+13 %), and faster on fairy-lights (3.2x less GPU time then, about 10x on 2026-12-30: "Timing" above; ReSTIR on there by default) and slightly faster on the simple presets. None of these causes is traced yet. The Sponza gap is not the opacity micromaps, which were missing on Vulkan then: with them it stays about 47 % (the opacity micromap row above).
