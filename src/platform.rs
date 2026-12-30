//! What differs between Windows and Linux outside the GPU backends.
use std::process::Command;

#[cfg(windows)]
pub use windows::Win32::Foundation::HWND;
/// Stand-in so code that carries a window handle compiles off Windows; never constructed there.
#[cfg(not(windows))]
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
#[allow(clippy::upper_case_acronyms)]
pub struct HWND(pub *mut std::ffi::c_void);

/// Keeps a console child process from flashing up a window (Windows `CREATE_NO_WINDOW`).
pub fn no_window(cmd: &mut Command) -> &mut Command {
    #[cfg(windows)]
    {
        use std::os::windows::process::CommandExt;
        cmd.creation_flags(0x0800_0000);
    }
    cmd
}

/// `text` is a web address (http or https), not a path, a program or another scheme. Spaces,
/// control characters and quotes are refused: a quoted argument to rundll32 may not open.
pub fn is_web_url(text: &str) -> bool {
    let has_address = ["http://", "https://"].iter().any(|scheme| {
        text.len() > scheme.len()
            && text
                .get(..scheme.len())
                .is_some_and(|start| start.eq_ignore_ascii_case(scheme))
    });
    has_address && !text.contains(|c: char| c.is_whitespace() || c.is_control() || c == '"')
}

/// Opens a web page (or on Linux a folder) with whatever the desktop uses for it.
pub fn open_url(url: &str) {
    // The Windows shell would run a path to a program, and a link's text can come from a file.
    #[cfg(windows)]
    if !is_web_url(url) {
        eprintln!("Not a web address, not opened: {url}");
        return;
    }
    #[cfg(windows)]
    let mut command = {
        // Not `cmd /c start`, which would read & and | in the URL as commands.
        let mut c = Command::new("rundll32");
        c.arg("url.dll,FileProtocolHandler");
        c
    };
    #[cfg(not(windows))]
    let mut command = Command::new("xdg-open");
    // A browser it starts must outlive the app.
    let _ = spawn_detached(command.arg(url));
}

/// The job [`contain_children`] put this process in (a raw `HANDLE`), or 0.
#[cfg(windows)]
static JOB: std::sync::atomic::AtomicUsize = std::sync::atomic::AtomicUsize::new(0);

/// Windows: puts this process in a job object that the kernel closes when the process exits,
/// however it exits, and that kills every process still in it then. Each DLSS init starts about
/// ten `nvngx_update.exe` children of this process, which end one after another, about a second
/// each: without the job, runs shorter than that leave the rest behind, and back-to-back runs
/// pile them up. Children that must outlive the app go through [`spawn_detached`].
/// A failure to set the job up is logged and the app runs as before.
pub fn contain_children() {
    #[cfg(windows)]
    unsafe {
        use windows::Win32::Foundation::CloseHandle;
        use windows::Win32::System::JobObjects::{
            AssignProcessToJobObject, CreateJobObjectW, JOB_OBJECT_LIMIT_BREAKAWAY_OK,
            JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE, JOBOBJECT_EXTENDED_LIMIT_INFORMATION,
            JobObjectExtendedLimitInformation, SetInformationJobObject,
        };
        use windows::Win32::System::Threading::GetCurrentProcess;
        // Not inheritable: only this process holds the handle, so the job closes with it.
        let job = match CreateJobObjectW(None, windows::core::PCWSTR::null()) {
            Ok(job) => job,
            Err(e) => {
                eprintln!("Job object: {e}");
                return;
            }
        };
        let mut info = JOBOBJECT_EXTENDED_LIMIT_INFORMATION::default();
        info.BasicLimitInformation.LimitFlags =
            JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE | JOB_OBJECT_LIMIT_BREAKAWAY_OK;
        let result = SetInformationJobObject(
            job,
            JobObjectExtendedLimitInformation,
            &info as *const _ as *const std::ffi::c_void,
            size_of_val(&info) as u32,
        )
        .and_then(|()| AssignProcessToJobObject(job, GetCurrentProcess()));
        match result {
            Ok(()) => JOB.store(job.0 as usize, std::sync::atomic::Ordering::Relaxed),
            Err(e) => {
                eprintln!("Job object (child processes won't end with the app): {e}");
                let _ = CloseHandle(job);
            }
        }
    }
}

/// Starts a process that must outlive the app (a browser, Explorer, the installer, the app
/// restarting itself): outside the job of [`contain_children`]. It replaces `cmd`'s creation
/// flags. A job the app was already in may forbid breaking away: the process then leaves ours
/// only. One that something put on the app later is asked first and refuses: the process starts
/// inside both, and ours stops killing its processes at exit.
pub fn spawn_detached(cmd: &mut Command) -> std::io::Result<std::process::Child> {
    #[cfg(windows)]
    {
        use std::os::windows::process::CommandExt;
        let job = JOB.load(std::sync::atomic::Ordering::Relaxed);
        if job != 0 {
            const CREATE_BREAKAWAY_FROM_JOB: u32 = 0x0100_0000;
            return match cmd.creation_flags(CREATE_BREAKAWAY_FROM_JOB).spawn() {
                // ERROR_ACCESS_DENIED: from such a job, or the file itself can't be started,
                // which must leave the job armed.
                Err(e) if e.raw_os_error() == Some(5) => {
                    cmd.creation_flags(0).spawn().inspect(|_| disarm(job))
                }
                r => r,
            };
        }
    }
    cmd.spawn()
}

/// Lets the processes in the job outlive the app after all.
#[cfg(windows)]
fn disarm(job: usize) {
    use windows::Win32::System::JobObjects::{
        JOB_OBJECT_LIMIT_BREAKAWAY_OK, JOBOBJECT_EXTENDED_LIMIT_INFORMATION,
        JobObjectExtendedLimitInformation, SetInformationJobObject,
    };
    let mut info = JOBOBJECT_EXTENDED_LIMIT_INFORMATION::default();
    info.BasicLimitInformation.LimitFlags = JOB_OBJECT_LIMIT_BREAKAWAY_OK;
    let job = windows::Win32::Foundation::HANDLE(job as *mut std::ffi::c_void);
    if let Err(e) = unsafe {
        SetInformationJobObject(
            job,
            JobObjectExtendedLimitInformation,
            &info as *const _ as *const std::ffi::c_void,
            size_of_val(&info) as u32,
        )
    } {
        eprintln!("Job object: {e}");
    }
}

/// Lowers the calling thread's priority, for long CPU work behind a window.
pub fn background_thread() {
    #[cfg(windows)]
    unsafe {
        use windows::Win32::System::Threading::{
            GetCurrentThread, SetThreadPriority, THREAD_PRIORITY_BELOW_NORMAL,
        };
        let _ = SetThreadPriority(GetCurrentThread(), THREAD_PRIORITY_BELOW_NORMAL);
    }
    // On Linux "process" 0 is the calling thread alone.
    #[cfg(not(windows))]
    unsafe {
        libc::setpriority(libc::PRIO_PROCESS, 0, 10);
    }
}

/// Local wall-clock time as (year, month, day, hour, minute, second).
pub fn local_time() -> [u32; 6] {
    #[cfg(windows)]
    {
        let t = unsafe { windows::Win32::System::SystemInformation::GetLocalTime() };
        [t.wYear, t.wMonth, t.wDay, t.wHour, t.wMinute, t.wSecond].map(u32::from)
    }
    #[cfg(not(windows))]
    unsafe {
        let now = libc::time(std::ptr::null_mut());
        let mut tm: libc::tm = std::mem::zeroed();
        libc::localtime_r(&now, &mut tm);
        [
            tm.tm_year as u32 + 1900,
            tm.tm_mon as u32 + 1,
            tm.tm_mday as u32,
            tm.tm_hour as u32,
            tm.tm_min as u32,
            tm.tm_sec as u32,
        ]
    }
}

#[cfg(windows)]
pub use winit::platform::windows::WindowAttributesExtWindows;
/// The Windows-only window attributes the app sets, as no-ops elsewhere.
#[cfg(not(windows))]
pub trait WindowAttributesExtWindows {
    fn with_taskbar_icon(self, icon: Option<winit::window::Icon>) -> Self;
}
#[cfg(not(windows))]
impl WindowAttributesExtWindows for winit::window::WindowAttributes {
    fn with_taskbar_icon(self, _icon: Option<winit::window::Icon>) -> Self {
        self
    }
}

/// The app id / window class desktop rules match ("caustica"): the Wayland
/// xdg app id and the X11 WM_CLASS. Other platforms have no such name.
#[cfg(target_os = "linux")]
pub const APP_ID: &str = "caustica";

/// Tags a window with [`APP_ID`] for whichever Linux backend winit picks.
#[cfg(target_os = "linux")]
pub fn with_app_id(attrs: winit::window::WindowAttributes) -> winit::window::WindowAttributes {
    use winit::platform::{wayland::WindowAttributesExtWayland, x11::WindowAttributesExtX11};
    let attrs = WindowAttributesExtWayland::with_name(attrs, APP_ID, APP_ID);
    WindowAttributesExtX11::with_name(attrs, APP_ID, APP_ID)
}
#[cfg(not(target_os = "linux"))]
pub fn with_app_id(attrs: winit::window::WindowAttributes) -> winit::window::WindowAttributes {
    attrs
}

/// The event loop. Wayland can't hide a window, so every hidden run (thumbnails, headless
/// renders, turntables) put an entry on the taskbar for its whole life. With `hidden` set it uses
/// X11 instead when a local X server answers (XWayland on a Wayland desktop), where a window that
/// is never mapped stays invisible. winit allows one event loop per process, so it only tries X11
/// when the server's socket answers.
#[cfg(target_os = "linux")]
pub fn event_loop(hidden: bool) -> anyhow::Result<winit::event_loop::EventLoop<()>> {
    use winit::platform::x11::EventLoopBuilderExtX11;
    let mut builder = winit::event_loop::EventLoop::builder();
    if hidden && local_x_server() {
        builder.with_x11();
    }
    Ok(builder.build()?)
}
#[cfg(not(target_os = "linux"))]
pub fn event_loop(_hidden: bool) -> anyhow::Result<winit::event_loop::EventLoop<()>> {
    Ok(winit::event_loop::EventLoop::new()?)
}
/// `DISPLAY` names a local server (`:N` or `:N.S`) whose socket accepts a connection (a socket
/// left behind by a server that exited refuses; a lazily started XWayland accepts). It can't see
/// a refused X authorisation, such as a run that inherited `DISPLAY` but not `XAUTHORITY`.
#[cfg(target_os = "linux")]
fn local_x_server() -> bool {
    let Some(display) = std::env::var_os("DISPLAY") else {
        return false;
    };
    let Some(number) = display.to_str().and_then(|d| d.strip_prefix(':')) else {
        return false;
    };
    let number = number.split('.').next().unwrap_or_default();
    !number.is_empty()
        && number.bytes().all(|b| b.is_ascii_digit())
        && std::os::unix::net::UnixStream::connect(format!("/tmp/.X11-unix/X{number}")).is_ok()
}

#[cfg(test)]
mod url_tests {
    #[test]
    fn only_web_addresses_are_opened() {
        for url in ["http://a.org", "https://a.org/b?c=d&e", "HTTPS://A.ORG"] {
            assert!(super::is_web_url(url), "{url}");
        }
        for text in [
            "",
            "http",
            "https:/a.org",
            " https://a.org",
            "tools/fetch_assets.ps1",
            r"C:\Windows\System32\calc.exe",
            r"\\server\share\a.bat",
            "file:///C:/a.exe",
            "calc.exe",
            "https.exe",
            "ftp://a.org",
            "httpé://a.org",
            "http://",
            "https://",
            "https://a.org/b c",
            "https://a.org/\"b",
            "https://a.org/\nb",
            "https://a.org\n",
            "https://a.org/\0",
        ] {
            assert!(!super::is_web_url(text), "{text}");
        }
    }
}

#[cfg(all(test, windows))]
mod tests {
    use super::*;
    use std::io::{BufRead, BufReader, Write};
    use std::os::windows::io::AsRawHandle;
    use std::process::Stdio;
    use windows::Win32::Foundation::{CloseHandle, HANDLE, WAIT_OBJECT_0};
    use windows::Win32::System::JobObjects::{
        AssignProcessToJobObject, CreateJobObjectW, IsProcessInJob,
        JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE, JOBOBJECT_EXTENDED_LIMIT_INFORMATION,
        JobObjectExtendedLimitInformation, QueryInformationJobObject,
    };
    use windows::Win32::System::Threading::{
        GetCurrentProcess, OpenProcess, PROCESS_SYNCHRONIZE, PROCESS_TERMINATE, TerminateProcess,
        WaitForSingleObject,
    };

    fn in_job(child: &std::process::Child, job: HANDLE) -> bool {
        let mut result = windows::core::BOOL(0);
        let process = HANDLE(child.as_raw_handle());
        unsafe { IsProcessInJob(process, Some(job), &mut result) }.unwrap();
        result.as_bool()
    }

    /// A plain child is in the app's job; a detached one breaks away, or else the job must no
    /// longer kill at exit.
    #[test]
    fn job_contains_children_but_not_detached_ones() {
        contain_children();
        let job = JOB.load(std::sync::atomic::Ordering::Relaxed);
        if job == 0 {
            eprintln!("Not in a job of our own (an outer job forbids it): nothing to test");
            return;
        }
        let job = HANDLE(job as *mut std::ffi::c_void);
        let ping = || {
            let mut c = Command::new("ping");
            c.args(["-n", "3", "127.0.0.1"])
                .stdout(std::process::Stdio::null());
            c
        };
        let mut plain = no_window(&mut ping()).spawn().unwrap();
        let mut detached = spawn_detached(&mut ping()).unwrap();
        let mut info = JOBOBJECT_EXTENDED_LIMIT_INFORMATION::default();
        unsafe {
            QueryInformationJobObject(
                Some(job),
                JobObjectExtendedLimitInformation,
                &mut info as *mut _ as *mut std::ffi::c_void,
                size_of_val(&info) as u32,
                None,
            )
        }
        .unwrap();
        let armed = info.BasicLimitInformation.LimitFlags & JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
            == JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE;
        let (plain_in, detached_in) = (in_job(&plain, job), in_job(&detached, job));
        for c in [&mut plain, &mut detached] {
            let _ = c.kill();
            let _ = c.wait();
        }
        assert!(plain_in);
        assert_eq!(detached_in, !armed);
    }

    /// Stands in for the app in the test below, which starts it as a process of its own.
    #[test]
    #[ignore = "a helper process, not a test"]
    fn job_helper() {
        let Ok(mode) = std::env::var("CAUSTICA_JOB_HELPER") else {
            return;
        };
        // A job that allows no breakaway.
        let strict_job = || unsafe {
            let job = CreateJobObjectW(None, windows::core::PCWSTR::null()).unwrap();
            AssignProcessToJobObject(job, GetCurrentProcess()).unwrap();
        };
        if mode == "outer" {
            strict_job();
        }
        contain_children();
        if JOB.load(std::sync::atomic::Ordering::Relaxed) == 0 {
            println!("\nNO_JOB");
            std::process::exit(0);
        }
        if mode == "inner" {
            strict_job();
        }
        let ping = || {
            let mut c = Command::new("ping");
            c.args(["-n", "60", "127.0.0.1"])
                .stdin(Stdio::null())
                .stdout(Stdio::null())
                .stderr(Stdio::null());
            c
        };
        let plain = no_window(&mut ping()).spawn().unwrap();
        let detached = spawn_detached(&mut ping()).unwrap();
        println!("\nCHILDREN {} {}", plain.id(), detached.id());
        // Until the test holds both processes.
        let _ = std::io::stdin().read_line(&mut String::new());
        std::process::exit(7);
    }

    /// When the app exits or is killed, a plain child dies with it, a detached one lives on,
    /// and the app's own exit code stays what it was. "outer" and "inner": inside a job that
    /// forbids breaking away, put on the app before or after ours. Only the second makes ours
    /// let the plain child live too.
    #[test]
    fn detached_children_outlive_the_app_and_plain_ones_do_not() {
        for mode in ["exit", "kill", "outer", "inner"] {
            let mut app = Command::new(std::env::current_exe().unwrap())
                .args(["--ignored", "--exact", "platform::tests::job_helper"])
                .arg("--nocapture")
                .env("CAUSTICA_JOB_HELPER", mode)
                .stdin(Stdio::piped())
                .stdout(Stdio::piped())
                .spawn()
                .unwrap();
            let line = BufReader::new(app.stdout.take().unwrap())
                .lines()
                .map_while(Result::ok)
                .find(|l| l == "NO_JOB" || l.starts_with("CHILDREN "))
                .expect("the helper started its children");
            if line == "NO_JOB" {
                let _ = app.wait();
                eprintln!("{mode}: the helper has no job of its own: nothing to test");
                continue;
            }
            let ids: Vec<u32> = line
                .split(' ')
                .skip(1)
                .map(|n| n.parse().unwrap())
                .collect();
            let access = PROCESS_SYNCHRONIZE | PROCESS_TERMINATE;
            let open = |id| unsafe { OpenProcess(access, false, id) }.unwrap();
            let (plain, detached) = (open(ids[0]), open(ids[1]));
            if mode == "kill" {
                app.kill().unwrap();
            } else {
                app.stdin.take().unwrap().write_all(b"\n").unwrap();
            }
            let code = app.wait().unwrap().code();
            let ended = |p, ms| unsafe { WaitForSingleObject(p, ms) } == WAIT_OBJECT_0;
            let wait = if mode == "inner" { 500 } else { 5000 };
            let (plain_ended, detached_ended) = (ended(plain, wait), ended(detached, 500));
            unsafe {
                for p in [plain, detached] {
                    let _ = TerminateProcess(p, 0);
                    let _ = CloseHandle(p);
                }
            }
            assert!(!detached_ended, "{mode}: the detached child died");
            assert_eq!(
                plain_ended,
                mode != "inner",
                "{mode}: the plain child ended"
            );
            if mode != "kill" {
                assert_eq!(code, Some(7), "{mode}: exit code");
            }
        }
    }
}
