# Architecture: source map, frame pipeline, rendering

Moved out of `CLAUDE.md` on 2026-11-02 (unchanged text). Paths are relative to the repo root. Where this file says "see X", X is a section listed in the index `docs/engine-notes.md` (one file per section in `docs/notes/`).

## Source map

| File | Key places |
|---|---|
| `src/main.rs` | `App` state. `App::new` is the CLI parser (`--set key=json`, `--ui-*`). `redraw()` runs each frame: self-test script, HDR/monitor sync, egui (`ui()` lives in `ui.rs`), save/load, dirty keys, render, self-test asserts, actions, export. `window_event()` handles input and the single-key toggles (each one toasts). |
| `src/scene.rs` | `Settings`, `Material`, `Object`, `AreaLight`, `Shape` (15) and `Pattern` (4). `PRESETS` holds 24 names. `Settings::randomize()`, `Settings::preset()` (builds 0–8 inline and sends 9+ to `presets::apply`; keeps the camera only when moving between Cornell presets 0–8) and `Settings::validate()` (bounds every field). `camera()` returns `look_at_rh` and `perspective_rh` with near 0.01 and far 500. `light_color()` converts Kelvin to linear RGB at unit luminance, times tint and intensity. |
| `src/presets.rs` | 12-entry material library (`material(i)`), `studio()` base stage, `apply()` for presets 9–23, `description()`. |
| `src/geometry.rs` | Unit meshes cached in a `LazyLock`. `object_geometry()` applies scale (size·0.35), YXZ Euler rotation and floor grounding (floor at y = −1). `geometry()` builds one triangle soup. Also frame, focus and CPU pick (Möller–Trumbore over every object, every click). |
| `src/lighting.rs` | `PackedMaterial` (176 B) and `Emitter` (64 B), `materials()` ordering, `analytic()` and `emitter_table()` (suns, spheres, then triangles; power-weighted CDF plus a per-triangle lookup, 1-based, 0 = not an emitter; see "Analytic lights"). |
| `src/update.rs` | Self-update: release check, `SHA256SUMS` verification, install through the setup or the AppImage (engine-notes "Self-update"). |
| `src/display/linux.rs` | Linux `Monitor`: the window's output through `wp_color_manager_v1` (engine-notes "Linux on a real desktop"). |
| `src/display.rs` | `Monitor::query(hwnd)`: the DXGI output holding most of the window, `GetDesc1` (HDR on, peak/full-frame/min nits) and the SDR white level via `DisplayConfigGetDeviceInfo`; `current()` = `IDXGIFactory1::IsCurrent`. Also `hdr_map` (CPU copy of the shader transform, for tests), `write_hdr_png` (16-bit PQ/BT.2020 with a cICP chunk) and `write_jxr` (16-bit scRGB JPEG XR via WIC). |
| `src/ui.rs` + `src/ui/` | Split 2026-11-04: `ui.rs` keeps `UiState`, `Tab` (Render, Look, Lights, Object, Material, Export), helpers (`row`, `more`, `theme`) and `App::ui`; `ui/` has `windows`, `overlay`, `chrome` (layout B: top bar with Menu and pins, left tool rail, right column with outliner over the six property tabs, status bar, toasts), `icons` (painted line icons), `skin` (the app's own painted controls, their atlas and fonts; engine-notes "UI skin: Instrument"), `ai`, `scene_tab` (the outliner and the Lights, Object and Material tabs), `render_tab`, `look_tab` (Look and Export) and `stage` (free panel functions). `UiState` (tab, advanced, panel_hidden, selection, toasts, export size/samples) is never stored in `Settings`. `UiState::delete_selected`, `toast`, `error`. |
| `src/gizmo.rs` | Roadmap 3b (2026-10-30). `View` (camera in physical pixels: project, ray, world-per-pixel), `frame()` (pivot + rotation of the selection; lights are `flat`), `Transform` (mode, constraint, typed value, snap, original settings; `apply` restores the target then transforms; `restore` cancels), `layout`/`hit`/`draw`, `draw_lights`, `pick` (objects via `pick_object_hit` plus light quads). Unit tests cover typed values, arrow drags, screen-angle rotation, Blender's axis toggling and light scaling. |
| `src/scenes.rs` | Roadmap 4 (2026-10-30). `folder()` (`./scenes`, next to the exe, or `exe/../../scenes`), `list()` (packs by `pack.json` order; builtin first, user last), `read()` (wrapper `{format, title, description, tags, credits, settings}` or bare `Settings`; validated; title becomes `scene_name`), `find()` (path, stem or title), `load_into()` (uses `Settings::keep_output` so render choices survive), `save_user()`. Test `builtin_scenes_are_valid`. |
| `src/hotreload.rs`, `src/shader_entries.rs` | Roadmap 5a. `HotReload::new(spirv)` (debug builds, not the self-test) watches `CAUSTICA_SHADERS` (build.rs bakes the source path and DXC paths `CAUSTICA_DXC` / `CAUSTICA_DXC_SPIRV`); `poll()` every 0.5 s on the newest mtime; `compile()` compiles the 37 entries of `shader_entries::ENTRIES` (28 on SPIR-V, skipping the 9 `lib_6_9` SER entries) with build.rs's flags. `Gpu::reload_shaders` builds all pipelines before swapping, so an error keeps the old ones; prints `SHADERS RELOADED` / `SHADER ERROR`. |
| `src/paths.rs` | Track 14 path visualizer: `Record` (the shader's `PathVertex`), `parse`, `draw`, `window`, `PathView` (in `UiState`). See engine-notes "Path visualizer". |
| `src/lpe.rs` | Track 14 light path expressions: parser, NFA → minimal DFA (`compile`), the GPU `table`, `PRESETS`. See engine-notes "Light path expressions". |
| BDPT, photon mapping, battle mode | Track 15 part 2: `shaders/integrators.hlsl`, `Gpu::integrate` / `battle_frame` / `prepare_aux`, `Settings::integrator` / `photons` / `photon_radius` / `battle`, the `region` constant. See engine-notes "BDPT and photon mapping". |
| ReSTIR DI | Track 15: `restir_presample` / `restir_initial` / `restir_spatial` in pathtrace.hlsl (before `trace`), `lighting::alias_records`, `Gpu::prepare_restir`, `Settings::restir*`. See engine-notes "ReSTIR DI". |
| `src/lens.rs` | Track 16 real lenses: `LENSES` (prescriptions), `INFO` (focal length, wide-open f-number), `pack` (focus, film size, exit-pupil bands for the shader). Glare is in post.hlsl `glare_pass` + `Gpu::run_glare`. See engine-notes "Real lenses and glare". |
| `src/physics.rs` | Track 17 physics sandbox: `Sim` (rapier3d rigid bodies and joints from `Settings::objects`, written back each step), `ClothSim` (verlet cloth), grab / explode tools and `App::step_physics`. See engine-notes "Physics sandbox". |
| `src/textscene.rs` | Track 19 text-to-scene: six `Provider` backends (Claude CLI, Claude API, Codex CLI, opencode CLI, OpenAI API, custom endpoint) behind `Transport`, `generate` with validate-and-repair. See engine-notes "Text-to-scene". |
| `src/script.rs` | Track 19 Rhai scripting: `--script` runs on its own thread; each call is a `Request` the app answers between frames (`App::poll_script`). `set` applies a JSON-pointer edit through `validate()`. See engine-notes "Scripting". |
| `src/look.rs` | Roadmap 5c: `read_cube` (.cube 3D LUT) and `color_wheel` (lift/gamma/gain widget: chroma from a dragged dot in an orthonormal RGB chroma plane, level from a slider, double-click resets). |
| `src/walk.rs`, `video.rs` | Roadmap 5d toys: walk mode, video export (see "Video export"). |
| `src/sky.rs` | Track 9 physical sky: `PhysicalSky` (`Settings::physical_sky`), solar position, atmosphere bake, the sun light, `environment_key` / `upload_environment`. See "Physical sky". |
| `src/anim.rs`, `timeline_ui.rs` | Track 8 keyframes and the timeline strip; see "Animation and timeline". |
| `src/video_ui.rs` | The video export dialog and the progress window shown during an export. |
| `src/dirs.rs` | Every path the app writes: installed (%APPDATA% / %LOCALAPPDATA%), portable (`portable` marker beside the exe) or development (exe under `target/`: repo `scenes/`, cwd outputs). `scenes()` is the shipped folder, `user_scenes()` the writable one, `scene_roots()` both (relative mesh / texture / HDRI paths resolve user first), `cache()` thumbnails (named by the scene file's hash: a scene change re-renders or removes its thumbnail, `scenes::sync_thumbnails`), `bundled_thumbnails()` the read-only set shipped beside the exe, `output()` images, videos, settings.json. `migrate()` copies an old install's files once. |
| `src/prefs.rs` | UI preferences in %APPDATA%\Caustica\prefs.json: favourite and recent scenes, UI size, advanced toggle, first-run hint. |
| `src/editor.rs` | Inspectors used by the Scene tab: `object_ui`, `light_ui`, `material_ui`, `shape_combo`, `new_object`. Ranges match `validate()`. |
| `src/mesh.rs`, `procedural.rs`, `environment.rs`, `texture.rs` | Core tracks 2, 1, 3 and 5: mesh import (parts, UVs, texture maps), `gen:` procedural meshes, HDRI maps and their CDFs, texture sets. See their sections below. |
| `src/assets.rs`, `browser.rs` | Item 6 asset browser: online catalogs, pinned downloads, the Assets window. See "Asset browser". |
| `src/gpu.rs` + `src/gpu/` | Everything D3D12. `gpu.rs`: the `Gpu` struct, constants and shared types. `impl Gpu` is split by theme (2026-11-04): `init.rs` (`new`), `device.rs` (submit, upscaler setup, HDR, LUT / environment, readbacks, `reload_shaders`, `resize*`), `scene.rs` (`rebuild_scene`, BLAS / TLAS, OMMs, `update_materials`), `passes.rs` (aux, integrators, battle, ReSTIR, glare, lens, LPE, texture maps), `frame.rs` (`render`, upscalers, egui), `capture.rs` (references, captures, readbacks); `util.rs` holds the free D3D12 helpers. Methods shared between these files are `pub(super)`. |
| `src/render.rs` + `src/render/`, `src/renderer.rs`, `src/vulkan.rs` + `src/vulkan/`, `src/platform.rs` | Backend-neutral renderer code: `GpuState`, `Constants` and `constants()`, `texture_layout`, the shared constants (`gpu.rs` re-exports them); `render/plan.rs` the scene plan both backends build from (static groups, visible meshes, instances, light tables). `renderer.rs` (Windows): the `Renderer` enum the app drives, D3D12 or Vulkan. The Vulkan backend: `vulkan.rs` `Device`, `Swapchain`, `Frame`, `--vulkan-smoke`; `vulkan/res.rs` buffers, images, acceleration structures, opacity micromaps; `vulkan/layout.rs` the descriptor sets and pipeline layout; `vulkan/gpu.rs` (+ `gpu/passes.rs`, `gpu/upscale.rs`) the renderer (Linux `crate::gpu`); `vulkan/gui.rs` egui painter; `vulkan/progress.rs` splash/status frame; `bridge/vk.cpp` NGX and XeSS Vulkan bridge. `platform.rs`: Windows / Linux shims. |
| `src/reference/` | Independent CPU reference renderer (`--reference`, `--cpu`) and its `Truth` exact-transport switches (`--truth`). |
| `src/teapot_data.rs` | Generated by `tools/build_teapot_data.py` from `assets/TeapotGeometry.source.js`. Do not hand-edit. |
| `shaders/common.hlsli` | `cbuffer Frame`, which **must mirror `Constants` in `src/render.rs` field for field** (checked by `src/guards.rs`). Also the resource bindings. |
| `shaders/pathtrace.hlsl` | `trace` (`trace_rg`, `trace_main` for SER): guide/AOV ray, then the spp loop; also `trace_paths`, `trace_lpe`, `restir_*`. |
| `shaders/post.hlsl` | `filter` (5 à-trous passes plus temporal), `glare_pass` (FFT aperture diffraction) and `display` (exposure meter, pre-exposure scale, views, tonemap, look, HDR, A/B). |
| `shaders/gui.hlsl` | Declares a partial cbuffer (4 matrices, eye, then `dimensions`) that relies on that offset in `Constants`. |
| `bridge/ngx.cpp` | NGX C ABI: `caustica_ngx_caps` (bit 0 RR, bit 1 DLSS SR), RR create/eval (DLSSD), SR create/eval (DLSS) with its own parameter block. Initializes with the app's own project GUID, as the DLSS guide says to without an NVIDIA application ID. |
| `bridge/fsr.cpp` | FSR through the FidelityFX API; `LoadLibrary` of the loader DLL next to the exe. Context = upscale desc → DX12 backend desc → version desc (pNext chain). |
| `bridge/xess.cpp` | XeSS through `GetProcAddress` on `libxess.dll`; `xessD3D12Init` again on size change. |
| `docs/archive/ui-plan.md`, `docs/archive/scene-research.md` | Archived plans (2026-10-29): UI redesign in 5 phases; scene sources, licenses, 42 buildable presets, generators, and an engine-feature roadmap. |
| `tools/upscale_quality.py` | Upscaler comparison, still and orbit, against full-resolution references. |

## Frame pipeline (`Gpu::render`)

1. Upload `Constants` to offset 0, then `trace` dispatch (8×8 groups, render resolution).
2. Then one of:
   - **If RR is active:** transition inputs 0, 2–7 to SRV, call `NGX_D3D12_EVALUATE_DLSSD_EXT` into texture 14, transition back. Around it (and around the upscalers) the pre-exposure passes scale the colour input by P and texture 14 back (engine-notes "Pre-exposure for RR and the upscalers (E5)").
   - **Otherwise, if denoise is on:** filter passes 0–6, constants at offset `CB_STRIDE`·(i+1) (1024 B).
     - 0 reproject: only on a camera move.
     - 1 integrate: when samples were traced, or the integration is stale. It then copies guides 2→16, 5→17 and 19→20 for the next reprojection.
     - 2–6 à-trous.
     - Flags `camera_moved`, `history_valid` and `integrated_valid` in `Gpu` decide which passes run.
3. When `meter.runs(s)`, run `display` at `METER_SLOT`·`CB_STRIDE` (slot 23) to update the exposure meter; when `s.glare > 0`, run `run_glare` (slots 13–22; battle mode uses slots 9–12, pre-exposure uses slots 24–26). Then `display` (constants at offset 8·`CB_STRIDE`) writes `output_image` (10, RGBA8), `linear_output` (18), and `hdr_output` (26, when `hdr_active`).
4. Copy 10 (or 26 in HDR) to the backbuffer, draw egui, Present (skipped when `headless`).
5. **One frame in flight.** `submit()` blocks on the fence every frame, so per-frame upload buffers in `keep` survive until it signals. CPU writes into the shared upload CB are safe only because of that.

**Dirty tracking in `redraw()`.** Each frame, three serialized keys are compared with the previous frame's:

| Key | Covers | On change |
|---|---|---|
| `geometry_key` | Shapes and transforms, light placement, room and floor | `rebuild_scene` (new BLAS and TLAS) |
| `material_key` | The packed material bytes | `update_materials` (materials, emitters, lookup) |
| `transport_key` | All settings except display, camera-motion and name fields | Accumulation restart (see below) |

When `transport_key` changes, the accumulation restarts in one of two ways:

- **Camera-only change:** `reset(false)` sets samples to 0 but keeps RR and temporal history.
- **Any other change:** `reset(true)` also resets RR and the native temporal history.

A change to `rr` (serialized from `denoiser`), `rr_preset`, `upscaler`, `dlss_preset` or `native_aa` also calls `reconfigure_upscalers()`, which releases the active NGX / FSR / XeSS feature so it is recreated cleanly. `max_samples` and `spp` are in `transport_key`, so moving those sliders restarts accumulation.

## Rendering behaviour worth remembering

- **Guide ray** (per pixel, before the spp loop): writes the RR guides.
  - Jittered with Halton(2,3) over 64 phases when RR is on; unjittered otherwise.
  - Specular hit distance comes from a deterministic mirror-reflection ray, not the sampled lobe. This was the RR stability fix.
- **Transport:**
  - NEE picks over suns, spheres and emissive triangles by power (plus catalogue stars and procedural SDF emitters when present). MIS uses the balance heuristic on both the NEE and the BSDF-hit side. With ReSTIR DI on, the first hit's light sample comes from the reservoirs instead (weight 1, BSDF hits on table emitters from that vertex count 0).
  - The BSDF is Lambert + GGX (Smith G1·G1 form) as a mixture chosen by `spec_probability`, under an optional sheen and clear coat (track 11, see "Layered materials"); the GGX lobes are energy-compensated from tables in `layers.hlsli` and the base can be anisotropic (see "Energy compensation and anisotropy").
  - Dielectrics: stochastic choice by the exact Fresnel term (TIR included). Rough glass defaults to an approximation (refracted direction lerped toward a cosine sample); `Settings::exact_glass` (on in the Accurate bundle) switches to the exact GGX BTDF with visible-normal and light sampling (`EXACT_BTDF`).
  - Nested dielectrics (track 10): a per-path stack of up to 4 media (one 64-bit word) ranked by `Material::priority`; surfaces that don't bound the current medium are false hits (skipped, no bounce). See "Nested dielectrics".
  - Beer–Lambert absorption inside glass. Russian roulette after bounce 3 (`gentle_roulette`: bounce 8 with survival floor 0.2); `specular_bounces` gives smooth dielectrics and low-roughness GGX lobes extra vertices in the path tracer. The firefly clamp is off by default.
- **AOVs:**
  - direct = emission/environment at bounce ≤ 1, plus NEE at bounce 0.
  - spec = paths whose first bounce was specular or delta.
  - The direct/indirect sliders recompose the image from these.
- **Sampling:**
  - Native mode uses padded 2D Owen-scrambled Sobol. RR mode always uses white noise (NVIDIA's guidance).
  - There is no blue-noise mask.
  - The sequence index is `scene_info.z + samples + sample_id`. The base moves to a new 8192-aligned block on every reset, and the per-pixel scramble is fixed.
  - **Performance:**
    - Dimension pairs are computed together, and the second dimension uses a closed form (5-step superset transform). Before this, Sobol cost 6.5 ms vs 1.5 ms for white noise at 1440×900, 4 spp; now 1.7 ms.
    - The output is bit-identical to the old loop. Keep any change bit-identical, or re-measure convergence.
- **Native filter** (`post.hlsl`):
  - SVGF-style, with everything in albedo-demodulated light until the last pass:
    - **Pass 0, reproject** (camera moves only): bilinear warp of last frame's integration into this view. Each tap is checked against the object id, normal (> 0.9) and depth (3% + 1 cm). Coverage below 0.25 means no history.
    - **Pass 1, integrate:** blend the accumulation with history.
      - Weight h/(h+n): h is the history count, capped at 24 and lowered to 2 by the 3×3 specular share, then faded over 256 fresh samples.
      - Also integrates luminance moments. The variance is spatial (5×5) while fewer than 4 samples exist, otherwise from the moments.
    - **Passes 2–6, à-trous:** B3 kernel. Weights: object id (hard stop), normal pow 64, view-space plane distance, and luminance against 8·strength·√(3×3 Gaussian of variance).
      - Variance propagates with w², and pass 6 multiplies the albedo back in.
  - At render scale < 1 without RR, an upscaler takes over (see "Upscalers").
- **RR (`bridge/ngx.cpp`):**
  - Settings: DLUnified denoise mode, packed roughness, linear depth, IsHDR and MVLowRes flags, MV scale 1.
  - **NGX jitter offset = −ray jitter on both axes. Do not change it without rerunning `tools/rr_stability.py`.** Measured result: 94% less edge shimmer (`captures/rr-stability/regression/metrics.json`).
  - Quality mode is derived from the ratio of render width to output width.
  - The preset hint is set for every quality mode. Preset ids: 0 default, 4 D, 5 E, 6 F.
- **Exports:**
  - PNG (JPEG saves go through `video::encode_still`; `--capture name.jpg` does not, see the roadmap) reads texture 10 (no UI); when `still_denoise` (`--oidn`) is on, Intel OIDN filters linear beauty guided by albedo and normal before display tone-mapping. With `--capture-ui`, `Gpu::keep_ui_frame` copies each backbuffer into `ui_frame` before Present, and the capture reads that.
  - EXR reads texture 18; `.layers.exr` reads beauty plus the diagnostic and LPE AOVs (`read_layers`, `video::write_layers`).
  - HDR PNG (`--capture name.hdr.png`, or the button in HDR mode) and JPEG XR (`.jxr`, Windows scRGB) read texture 26.
  - A UI capture in HDR mode converts the FP16 backbuffer back to sRGB with paper white = 1.0.
  - High-resolution export and video export render at their own output size without touching the swapchain, as a `video::Job` (see "Video export" and "UI phases 3–5").
