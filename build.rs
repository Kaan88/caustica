use std::{
    env,
    path::{Path, PathBuf},
    process::Command,
};
include!("src/shader_entries.rs");
fn main() {
    println!("cargo:rerun-if-changed=shaders");
    println!("cargo:rerun-if-changed=src/shader_entries.rs");
    println!("cargo:rerun-if-changed=bridge/ngx.cpp");
    println!("cargo:rerun-if-env-changed=DXC_PATH");
    // Cross-check mode (tools/check_windows.sh): on a Windows target, skip what only a Windows
    // machine can do (vendor SDK asserts, rc.exe, the C++ bridges, DLL copies, link args). `1`
    // writes empty .dxil stubs; `dxil` compiles real DXIL with the Linux DXC. Unset: normal build.
    println!("cargo:rerun-if-env-changed=CAUSTICA_CHECK_ONLY");
    let check_only = env::var("CAUSTICA_CHECK_ONLY")
        .ok()
        .filter(|v| !v.is_empty() && v != "0");
    // The switch is for type-checking the Windows side from Linux only: on a Windows host it would
    // build an exe with empty shaders and no bridges without failing, so refuse it there.
    if check_only.is_some() && cfg!(windows) {
        panic!("CAUSTICA_CHECK_ONLY is set on a Windows host; unset it for a real build");
    }
    let check_dxil = check_only.as_deref() == Some("dxil");
    // The release version: CI sets CAUSTICA_VERSION (the tag it is about to create, without
    // the v); local builds are the Cargo.toml version marked -dev.
    println!("cargo:rerun-if-env-changed=CAUSTICA_VERSION");
    let version = env::var("CAUSTICA_VERSION")
        .ok()
        .filter(|v| !v.is_empty())
        .unwrap_or_else(|| format!("{}-dev", env::var("CARGO_PKG_VERSION").unwrap()));
    println!("cargo:rustc-env=CAUSTICA_VERSION={version}");
    let dxc = env::var_os("DXC_PATH")
        .map(PathBuf::from)
        .unwrap_or_else(|| {
            if check_dxil {
                return PathBuf::from(env::var_os("CARGO_MANIFEST_DIR").unwrap())
                    .join("vendor/dxc-linux/bin/dxc");
            }
            let root = PathBuf::from(
                env::var_os("ProgramFiles(x86)")
                    .unwrap_or_else(|| "C:\\Program Files (x86)".into()),
            )
            .join("Windows Kits/10/bin");
            let mut candidates: Vec<_> = std::fs::read_dir(root)
                .into_iter()
                .flatten()
                .flatten()
                .map(|e| e.path().join("x64/dxc.exe"))
                .filter(|p| p.exists())
                .collect();
            candidates.sort();
            candidates.pop().unwrap_or_else(|| PathBuf::from("dxc.exe"))
        });
    // Debug builds recompile shaders at runtime with the same DXC (src/hotreload.rs).
    println!("cargo:rustc-env=CAUSTICA_DXC={}", dxc.display());
    println!(
        "cargo:rustc-env=CAUSTICA_SHADERS={}",
        PathBuf::from(env::var_os("CARGO_MANIFEST_DIR").unwrap())
            .join("shaders")
            .display()
    );
    let out = PathBuf::from(env::var_os("OUT_DIR").unwrap());
    // CAUSTICA_SHADER_DEBUG=1 embeds debug info (same -O3 code) so Nsight's shader profiler can
    // map stalls to HLSL lines (track 20a). Off by default.
    println!("cargo:rerun-if-env-changed=CAUSTICA_SHADER_DEBUG");
    // Track 20 experiments: CAUSTICA_SER_BITS sets the SER coherence-hint width (0: no
    // MaybeReorderThread, just the ray generation shader); CAUSTICA_SER_AT the one bounce to reorder at.
    println!("cargo:rerun-if-env-changed=CAUSTICA_SER_BITS");
    println!("cargo:rerun-if-env-changed=CAUSTICA_SER_AT");
    let mut ser_bits: Vec<String> = vec![];
    for (var, define) in [
        ("CAUSTICA_SER_BITS", "SER_BITS"),
        ("CAUSTICA_SER_AT", "SER_AT"),
    ] {
        if let Ok(v) = env::var(var) {
            ser_bits.extend(["-D".into(), format!("{define}={v}")]);
        }
    }
    let shader_debug: &[&str] = if env::var("CAUSTICA_SHADER_DEBUG").is_ok_and(|v| v == "1") {
        &["-Zi", "-Qembed_debug"]
    } else {
        &[]
    };
    // The entry list lives in src/shader_entries.rs, shared with src/hotreload.rs.
    let entries: &[(&str, &str, &str, &str, &[&str])] = &ENTRIES;
    // SPIR-V for the Vulkan backend from the same entries (not the SER libraries): register
    // spaces are descriptor sets, and t / b / s registers shift apart from u (u0 binding 0, t0
    // binding 100, b0 200, s0 300); D3D layout rules keep `Constants` and the structured
    // buffers byte-identical to D3D12. The DXC release build (tools/setup.ps1 / setup.sh) has
    // the SPIR-V code generator; the Windows SDK's dxc doesn't. Optional on Windows (no
    // Vulkan renderer without it), required elsewhere.
    let windows = env::var_os("CARGO_CFG_WINDOWS").is_some();
    println!("cargo:rerun-if-env-changed=DXC_SPIRV");
    println!("cargo::rustc-check-cfg=cfg(spirv)");
    let dxc_spirv = env::var_os("DXC_SPIRV")
        .map(PathBuf::from)
        .unwrap_or_else(|| {
            PathBuf::from(if windows && check_only.is_none() {
                "vendor/dxc-spirv/bin/x64/dxc.exe"
            } else {
                "vendor/dxc-linux/bin/dxc"
            })
        });
    if dxc_spirv.exists() {
        println!("cargo:rustc-cfg=spirv");
        // Hot reload on Vulkan compiles SPIR-V with the same DXC and flags as below.
        println!(
            "cargo:rustc-env=CAUSTICA_DXC_SPIRV={}",
            PathBuf::from(env::var_os("CARGO_MANIFEST_DIR").unwrap())
                .join(&dxc_spirv)
                .display()
        );
        for &(file, entry, profile, name, defines) in entries {
            if profile.starts_with("lib_") {
                continue;
            }
            let status = Command::new(&dxc_spirv)
                .args(["-spirv", "-fspv-target-env=vulkan1.3", "-fvk-use-dx-layout"])
                .args(["-fvk-t-shift", "100", "all", "-fvk-b-shift", "200", "all"])
                .args(["-fvk-s-shift", "300", "all"])
                .args([
                    "-T", profile, "-E", entry, "-HV", "2021", "-O3", "-I", "shaders",
                ])
                .args(defines)
                .arg("-Fo")
                .arg(out.join(format!("{name}.spv")))
                .arg(format!("shaders/{file}"))
                .status()
                .expect("run the SPIR-V DXC");
            assert!(status.success(), "DXC (SPIR-V) failed for {name}");
        }
    } else {
        assert!(
            windows,
            "{} missing: run sh tools/setup.sh",
            dxc_spirv.display()
        );
        println!(
            "cargo:warning=no SPIR-V DXC ({}): the Vulkan renderer is left out",
            dxc_spirv.display()
        );
    }
    // Intel Open Image Denoise (src/oidn.rs loads it at run time): its shared libraries go next to
    // the exe like the upscaler runtimes. Missing, the build goes on and the feature stays off.
    // A check-only build (tools/check_windows.sh) links nothing, so it copies nothing.
    if check_only.is_none() {
        oidn_runtime(&profile_dir(&out), windows);
    }
    // cfg(upscalers): bridge/vk.cpp is linked (NGX and XeSS on Vulkan). Always on Windows; on
    // Linux when tools/setup.sh fetched the DLSS SDK (engine-notes "Linux DLSS").
    println!("cargo::rustc-check-cfg=cfg(upscalers)");
    // Linux builds the Vulkan backend only (engine-notes "Vulkan backend: design", phase 2b):
    // no DXIL, no D3D12 upscaler bridges, no Windows resources.
    if !windows {
        linux_upscalers(&out);
        return;
    }
    println!("cargo:rustc-cfg=upscalers");
    if check_only.is_some() {
        check_only_dxil(&out, &dxc, check_dxil, entries, &ser_bits, shader_debug);
        return;
    }
    assert!(
        env::var("TARGET").unwrap().contains("windows-msvc"),
        "Caustica requires 64-bit Windows and the MSVC Rust toolchain"
    );
    assert!(
        PathBuf::from("vendor/dlss/include/nvsdk_ngx.h").exists(),
        "Run powershell -File tools/setup.ps1 to fetch the pinned NVIDIA SDK"
    );
    resources(&version);
    for e in entries {
        let status = dxil_command(&dxc, e, &ser_bits, shader_debug, &out)
            .status()
            .expect("DXC missing: install Windows SDK 26100 or set DXC_PATH");
        assert!(status.success(), "DXC failed for {}", e.1);
    }
    for (dir, what) in [
        ("vendor/fsr/Kits/FidelityFX/api/include", "AMD FSR SDK"),
        ("vendor/xess/inc", "Intel XeSS SDK"),
    ] {
        assert!(
            PathBuf::from(dir).exists(),
            "{what} missing: run powershell -File tools/setup.ps1"
        );
    }
    // Optional: ffmpeg.exe (tools/setup.ps1) next to the exe for MP4 turntables.
    println!("cargo:rerun-if-changed=vendor/ffmpeg/ffmpeg.exe");
    let ffmpeg = PathBuf::from("vendor/ffmpeg/ffmpeg.exe");
    if ffmpeg.exists() {
        let exe_dir = profile_dir(&PathBuf::from(env::var_os("OUT_DIR").unwrap()));
        runtime_copy(&ffmpeg, &exe_dir.join("ffmpeg.exe"));
    }
    println!("cargo:rerun-if-changed=bridge");
    cc::Build::new()
        .cpp(true)
        .file("bridge/ngx.cpp")
        .file("bridge/fsr.cpp")
        .file("bridge/xess.cpp")
        .file("bridge/vk.cpp")
        .include("vendor/dlss/include")
        .include("vendor/vulkan-headers/include")
        .include("vendor/fsr/Kits/FidelityFX/api/include")
        .include("vendor/fsr/Kits/FidelityFX/upscalers/include")
        .include("vendor/xess/inc")
        .flag("/std:c++17")
        .flag("/EHsc")
        .compile("caustica_ngx");
    println!(
        "cargo:rustc-link-search=native={}",
        std::fs::canonicalize("vendor/dlss/lib/Windows_x86_64/x64")
            .unwrap()
            .display()
    );
    println!("cargo:rustc-link-lib=static=nvsdk_ngx_d");
    println!("cargo:rustc-link-lib=d3d12");
    println!("cargo:rustc-link-lib=dxgi");
    println!("cargo:rustc-link-lib=shlwapi");
    let destination = profile_dir(&out);
    // Upscaler runtimes are loaded from the executable's folder.
    for source in [
        "vendor/dlss/lib/Windows_x86_64/rel/nvngx_dlss.dll",
        "vendor/dlss/lib/Windows_x86_64/rel/nvngx_dlssd.dll",
        "vendor/fsr/Kits/FidelityFX/signedbin/amd_fidelityfx_loader_dx12.dll",
        "vendor/fsr/Kits/FidelityFX/signedbin/amd_fidelityfx_upscaler_dx12.dll",
        "vendor/xess/bin/libxess.dll",
    ] {
        let source = PathBuf::from(source);
        runtime_copy(&source, &destination.join(source.file_name().unwrap()));
    }
    // Track 20: the D3D12 Agility SDK runtime (Shader Model 6.9, SER) in D3D12\ beside the
    // exe, found through the D3D12SDKVersion / D3D12SDKPath exports (src/main.rs).
    std::fs::create_dir_all(destination.join("D3D12")).expect("Create the D3D12 folder");
    for dll in ["D3D12Core.dll", "d3d12SDKLayers.dll"] {
        let source = PathBuf::from("vendor/agility").join(dll);
        runtime_copy(&source, &destination.join("D3D12").join(dll));
    }
    println!("cargo:rustc-link-arg-bins=/EXPORT:D3D12SDKVersion,DATA");
    println!("cargo:rustc-link-arg-bins=/EXPORT:D3D12SDKPath,DATA");
}

type Entry<'a> = (&'a str, &'a str, &'a str, &'a str, &'a [&'a str]);

/// The DXC command line for one DXIL entry. tools/check_dxil.py parses the flag lists below, so
/// keep each as one `.args([...])` / array literal of plain strings.
fn dxil_command(
    dxc: &std::path::Path,
    &(file, entry, profile, name, defines): &Entry,
    ser_bits: &[String],
    shader_debug: &[&str],
    out: &std::path::Path,
) -> Command {
    // A library (lib_*) exports its entry; its compute kernels' numthreads are ignored.
    let entry_args = if profile.starts_with("lib_") {
        ["-exports", entry, "-Wno-misplaced-attributes"]
    } else {
        ["-E", entry, "-Ges"]
    };
    let mut c = Command::new(dxc);
    c.args(["-T", profile])
        .args(entry_args)
        .args(["-HV", "2021", "-O3", "-I", "shaders"])
        .args(defines)
        .args(ser_bits.iter().filter(|_| profile.starts_with("lib_")))
        .args(shader_debug)
        .arg("-Fo")
        .arg(out.join(format!("{name}.dxil")))
        .arg(format!("shaders/{file}"));
    c
}

/// CAUSTICA_CHECK_ONLY on a Windows target: the .dxil files the crate embeds, either empty
/// stubs or (`real`) compiled by the host's DXC, several at a time.
fn check_only_dxil(
    out: &std::path::Path,
    dxc: &std::path::Path,
    real: bool,
    entries: &[Entry],
    ser_bits: &[String],
    shader_debug: &[&str],
) {
    if !real {
        for e in entries {
            std::fs::write(out.join(format!("{}.dxil", e.3)), []).expect("write a DXIL stub");
        }
        return;
    }
    let next = std::sync::atomic::AtomicUsize::new(0);
    let workers = std::thread::available_parallelism()
        .map_or(4, |n| n.get())
        .clamp(1, 8);
    std::thread::scope(|scope| {
        for _ in 0..workers {
            scope.spawn(|| {
                loop {
                    let i = next.fetch_add(1, std::sync::atomic::Ordering::Relaxed);
                    let Some(e) = entries.get(i) else { break };
                    let status = dxil_command(dxc, e, ser_bits, shader_debug, out)
                        .status()
                        .expect("run the Linux DXC (vendor/dxc-linux, sh tools/setup.sh)");
                    assert!(status.success(), "DXC failed for {}", e.3);
                }
            });
        }
    });
}

/// The exe's icon (assets/caustica.ico, drawn by tools/make_icon.py) and version info, compiled
/// by the Windows SDK's rc.exe (`RC_PATH` overrides) and linked into the binary. Without
/// rc.exe the build goes on with a warning and a plain exe.
fn resources(version: &str) {
    println!("cargo:rerun-if-changed=assets/caustica.ico");
    println!("cargo:rerun-if-env-changed=RC_PATH");
    let rc = env::var_os("RC_PATH").map(PathBuf::from).or_else(|| {
        let root = PathBuf::from(
            env::var_os("ProgramFiles(x86)").unwrap_or_else(|| "C:\\Program Files (x86)".into()),
        )
        .join("Windows Kits/10/bin");
        let mut found: Vec<_> = std::fs::read_dir(root)
            .into_iter()
            .flatten()
            .flatten()
            .map(|e| e.path().join("x64/rc.exe"))
            .filter(|p| p.exists())
            .collect();
        found.sort();
        found.pop()
    });
    let Some(rc) = rc else {
        println!("cargo:warning=rc.exe not found: the exe gets no icon (set RC_PATH)");
        return;
    };
    let icon =
        PathBuf::from(env::var_os("CARGO_MANIFEST_DIR").unwrap()).join("assets/caustica.ico");
    // VERSIONINFO wants four numbers: major, minor, patch, 0 (a -dev suffix is dropped).
    let mut n = version
        .split(|c: char| !c.is_ascii_digit())
        .filter_map(|p| p.parse::<u16>().ok());
    let v = [
        n.next().unwrap_or(0),
        n.next().unwrap_or(0),
        n.next().unwrap_or(0),
    ];
    let numbers = format!("{},{},{},0", v[0], v[1], v[2]);
    let script = format!(
        r#"1 ICON "{icon}"
1 VERSIONINFO
FILEVERSION {numbers}
PRODUCTVERSION {numbers}
FILEOS 0x40004
FILETYPE 0x1
BEGIN
  BLOCK "StringFileInfo"
  BEGIN
    BLOCK "040904B0"
    BEGIN
      VALUE "CompanyName", "Kaan"
      VALUE "FileDescription", "Caustica path tracer"
      VALUE "FileVersion", "{version}"
      VALUE "InternalName", "caustica"
      VALUE "OriginalFilename", "caustica.exe"
      VALUE "ProductName", "Caustica"
      VALUE "ProductVersion", "{version}"
    END
  END
  BLOCK "VarFileInfo"
  BEGIN
    VALUE "Translation", 0x409, 1200
  END
END
"#,
        icon = icon.display().to_string().replace('\\', "\\\\"),
    );
    let out = PathBuf::from(env::var_os("OUT_DIR").unwrap());
    let (rc_file, res) = (out.join("caustica.rc"), out.join("caustica.res"));
    std::fs::write(&rc_file, script).unwrap();
    let status = Command::new(&rc)
        .args(["/nologo", "/fo"])
        .arg(&res)
        .arg(&rc_file)
        .status()
        .unwrap_or_else(|e| panic!("{}: {e}", rc.display()));
    assert!(status.success(), "rc.exe failed on {}", rc_file.display());
    println!("cargo:rustc-link-arg-bins={}", res.display());
}

/// Linux: bridge/vk.cpp with the static NGX library and the DLSS / DLSS-D runtimes next to the
/// exe (NGX looks there first). XeSS compiles in but finds no libxess.so: Intel ships none.
/// Without the SDK (`sh tools/setup.sh` fetches it) the build has no upscalers.
fn linux_upscalers(out: &std::path::Path) {
    let lib = PathBuf::from("vendor/dlss/lib/Linux_x86_64");
    let needed = [
        lib.join("libnvsdk_ngx.a"),
        PathBuf::from("vendor/dlss/include/nvsdk_ngx_vk.h"),
        PathBuf::from("vendor/xess/inc/xess/xess_vk.h"),
        PathBuf::from("vendor/vulkan-headers/include/vulkan/vulkan.h"),
    ];
    for path in &needed {
        println!("cargo:rerun-if-changed={}", path.display());
    }
    if let Some(missing) = needed.iter().find(|p| !p.exists()) {
        println!(
            "cargo:warning=no {} (sh tools/setup.sh): DLSS is left out",
            missing.display()
        );
        return;
    }
    println!("cargo:rustc-cfg=upscalers");
    println!("cargo:rerun-if-changed=bridge/vk.cpp");
    cc::Build::new()
        .cpp(true)
        .file("bridge/vk.cpp")
        .include("vendor/dlss/include")
        .include("vendor/vulkan-headers/include")
        .include("vendor/xess/inc")
        .flag("-std=c++17")
        // The NGX headers trip these; the bridge itself is clean.
        .flag("-Wno-unused-parameter")
        .flag("-Wno-missing-field-initializers")
        .compile("caustica_vk");
    println!(
        "cargo:rustc-link-search=native={}",
        std::fs::canonicalize(&lib).unwrap().display()
    );
    println!("cargo:rustc-link-lib=static=nvsdk_ngx");
    println!("cargo:rustc-link-lib=dylib=stdc++");
    println!("cargo:rustc-link-lib=dylib=dl");
    let destination = profile_dir(out);
    let rel = lib.join("rel");
    for entry in std::fs::read_dir(&rel).expect("vendor/dlss/lib/Linux_x86_64/rel") {
        let source = entry.unwrap().path();
        let name = source.file_name().unwrap().to_string_lossy().into_owned();
        // RR (dlssd) and SR (dlss); not frame generation (dlssg).
        if !(name.starts_with("libnvidia-ngx-dlss.so")
            || name.starts_with("libnvidia-ngx-dlssd.so"))
        {
            continue;
        }
        runtime_copy(&source, &destination.join(&name));
    }
}

/// Copies the OIDN CPU device's libraries (vendor/oidn, tools/setup.ps1 / setup.sh) beside the exe.
/// Windows: the four DLLs. Linux: the versioned `.so` files, not the symlinks (the loader opens
/// them by file name). See `runtime_copy`.
fn oidn_runtime(destination: &Path, windows: bool) {
    let dir = PathBuf::from("vendor/oidn").join(if windows { "windows/bin" } else { "linux/lib" });
    println!("cargo:rerun-if-changed={}", dir.display());
    let Ok(entries) = std::fs::read_dir(&dir) else {
        println!(
            "cargo:warning=no OIDN in {} (tools/setup): the still denoiser is left out",
            dir.display()
        );
        return;
    };
    for entry in entries.flatten() {
        let source = entry.path();
        let is_link = std::fs::symlink_metadata(&source).is_ok_and(|m| m.file_type().is_symlink());
        if is_link || !source.is_file() {
            continue;
        }
        runtime_copy(&source, &destination.join(source.file_name().unwrap()));
    }
}

/// The Cargo profile folder the exe lands in (`<target-dir>/<profile>`), where the runtime DLLs
/// go. Cargo 1.100 put `OUT_DIR` one level deeper (`build/<package>/<hash>/out`, was
/// `build/<package>-<hash>/out`), so it is found as the parent of the nearest `build` folder
/// above `OUT_DIR`, not a fixed number of levels up.
///
/// That folder is the exe's own unless `build.build-dir` moves the build elsewhere (this
/// machine's `~/.cargo/config.toml` sends it to `D:\cargo-build`). Cargo holds its artifact lock
/// (`.cargo-artifact-lock`, and `.cargo-lock`, which older cargo has alone) in the exe's folder, and a separate build
/// dir has only `.cargo-build-lock`, so a folder without either is a build dir. The exe's folder
/// is then `CARGO_TARGET_DIR` or `CARGO_BUILD_TARGET_DIR` (relative to the manifest, where cargo
/// is run from here) or `target`, plus the profile. A `--target-dir` flag or a `build.target-dir`
/// config is invisible to a build script: with a separate build dir, give the target dir
/// through one of those variables instead (a warning says so).
fn profile_dir(out: &Path) -> PathBuf {
    static DIR: std::sync::OnceLock<PathBuf> = std::sync::OnceLock::new();
    DIR.get_or_init(|| {
        let profile = out
            .ancestors()
            .find(|a| a.file_name().is_some_and(|n| n == "build"))
            .and_then(Path::parent)
            .expect("Cargo profile directory")
            .to_path_buf();
        if [".cargo-artifact-lock", ".cargo-lock"]
            .iter()
            .any(|lock| profile.join(lock).exists())
        {
            return profile;
        }
        // `target` and `target/validation` share one build dir: switching between them must
        // rerun this script, or the second gets no DLLs.
        let vars = ["CARGO_TARGET_DIR", "CARGO_BUILD_TARGET_DIR"];
        for var in vars {
            println!("cargo:rerun-if-env-changed={var}");
        }
        let manifest = PathBuf::from(env::var_os("CARGO_MANIFEST_DIR").unwrap());
        let mut dir = vars
            .iter()
            .find_map(env::var_os)
            .map_or_else(|| manifest.join("target"), |d| manifest.join(d));
        // `<profile>` or, cross-compiling, `<triple>/<profile>`, as below the build dir.
        if let Some(triple) = env::var_os("TARGET")
            && profile.parent().and_then(|p| p.file_name()) == Some(triple.as_os_str())
        {
            dir.push(triple);
        }
        dir.push(profile.file_name().expect("Cargo profile name"));
        if !dir.join(".cargo-artifact-lock").exists() {
            println!(
                "cargo:warning=the runtime DLLs go to {}, which this build doesn't look like it \
                 writes to: with a separate build dir, give the target dir through \
                 CARGO_TARGET_DIR, not --target-dir or build.target-dir",
                dir.display()
            );
        }
        std::fs::create_dir_all(&dir).expect("Create the exe's folder");
        dir
    })
    .clone()
}

/// Copies a runtime beside the exe: rewrites it only when the bytes differ, gives the copy the
/// source's modification time and has cargo watch both. With a separate build dir, deleting only
/// the target folder keeps this script's output, so the script would not rerun and the exe would
/// come back without its DLLs; a missing copy now reruns it. A copy with the source's time never
/// counts as changed, so nothing reruns otherwise. A running app locks its DLLs: a copy already
/// the same size and time is not opened, and failing to set the time of an identical one is
/// harmless (the script runs again on the next build).
fn runtime_copy(source: &Path, dest: &Path) {
    println!("cargo:rerun-if-changed={}", source.display());
    println!("cargo:rerun-if-changed={}", dest.display());
    let meta = std::fs::metadata(source)
        .unwrap_or_else(|e| panic!("{}: {e} (tools/setup)", source.display()));
    let time = meta.modified().ok();
    let copy = std::fs::metadata(dest).ok();
    if copy.is_some_and(|c| c.len() == meta.len() && c.modified().ok() == time) {
        return;
    }
    let bytes = std::fs::read(source).unwrap_or_else(|e| panic!("{}: {e}", source.display()));
    if std::fs::read(dest).ok().as_deref() != Some(bytes.as_slice()) {
        std::fs::write(dest, bytes).unwrap_or_else(|e| {
            panic!(
                "copy {} beside the exe: {e}; close any running app using an older copy",
                source.display()
            )
        });
    }
    if let Some(time) = time {
        let _ = std::fs::File::options()
            .write(true)
            .open(dest)
            .and_then(|f| f.set_modified(time));
    }
}
