//! `--finish-uninstall PIDS APP LOG [quiet]`: the last step of an uninstall, run from a copy of this program in
//! `%TEMP%\latheport-uninstall-<8>` (Windows won't delete a folder a running program is in, or a running program).
//!
//! 1. Wait for each Latheport process in PIDS (comma separated) to close.
//! 2. Remove what the release put in APP (RELEASE below), then APP itself
//!    once it is empty. Nothing else in APP is touched: a file of the user's keeps the folder, and is said.
//! 3. Anything left: a message says what and why (unless `quiet`, for the tests). Every step goes to LOG.
//! 4. This copy's own folder goes last, by a command that waits for this program to end (only a folder named
//!    latheport-uninstall-*, the one Latheport made for it).

use std::fs;
use std::io::Write;
use std::os::windows::process::CommandExt;
use std::path::{Path, PathBuf};
use std::process::Command;
use std::thread::sleep;
use std::time::Duration;

#[link(name = "kernel32")]
extern "system" {
    fn OpenProcess(access: u32, inherit: i32, pid: u32) -> isize;
    fn WaitForSingleObject(handle: isize, ms: u32) -> u32;
    fn CloseHandle(handle: isize) -> i32;
}

#[link(name = "user32")]
extern "system" {
    fn MessageBoxW(hwnd: isize, text: *const u16, caption: *const u16, kind: u32) -> i32;
}

const SYNCHRONIZE: u32 = 0x0010_0000;
// footprint.RELEASE; the last two are marks an update leaves
const RELEASE: [&str; 7] =
    ["Latheport.exe", "latheport-cli.exe", "_internal", "licenses", "LICENSE.txt", ".ready", ".latheport-moved-aside"];
const NO_WINDOW: u32 = 0x0800_0000;

struct Log(Option<fs::File>);

impl Log {
    fn say(&mut self, text: &str) {
        if let Some(f) = self.0.as_mut() {
            let _ = writeln!(f, "{text}");
        }
    }
}

fn wait_for(pid: u32, log: &mut Log) {
    // SAFETY: a handle opened here, waited on and closed here; a pid that's gone gives 0 and no wait
    unsafe {
        let h = OpenProcess(SYNCHRONIZE, 0, pid);
        if h == 0 {
            log.say(&format!("{pid} had already closed"));
            return;
        }
        let r = WaitForSingleObject(h, 60_000);
        CloseHandle(h);
        log.say(&format!("{pid} {}", if r == 0 { "closed" } else { "didn't close in a minute: going on" }));
    }
}

/// A file or folder removed, tried again for a while (a virus scanner or the indexer can hold a file for a moment).
fn remove(p: &Path, log: &mut Log) -> Result<(), String> {
    let mut last = String::new();
    for _ in 0..20 {
        let r = if p.is_dir() { fs::remove_dir_all(p) } else { fs::remove_file(p) };
        match r {
            Ok(()) => {
                log.say(&format!("removed {}", p.display()));
                return Ok(());
            }
            Err(_) if !p.exists() => return Ok(()),
            Err(e) => last = e.to_string(),
        }
        sleep(Duration::from_millis(500));
    }
    log.say(&format!("couldn't remove {}: {last}", p.display()));
    Err(last)
}

fn message(text: &str) {
    let wide = |s: &str| s.encode_utf16().chain(std::iter::once(0)).collect::<Vec<u16>>();
    let (t, c) = (wide(text), wide("Latheport"));
    // SAFETY: two NUL-ended UTF-16 strings that live until the call returns
    unsafe {
        MessageBoxW(0, t.as_ptr(), c.as_ptr(), 0x30); // MB_ICONWARNING
    }
}

/// What is left in APP after the release's own files went (empty when the folder itself went too).
fn clear(app: &Path, log: &mut Log) -> Vec<String> {
    let mut left = Vec::new();
    for name in RELEASE {
        let p = app.join(name);
        if p.exists() {
            if let Err(e) = remove(&p, log) {
                left.push(format!("{name} ({e})"));
            }
        }
    }
    let others: Vec<String> = fs::read_dir(app)
        .map(|d| d.filter_map(|e| e.ok()).map(|e| e.file_name().to_string_lossy().into_owned()).collect())
        .unwrap_or_default();
    if others.is_empty() && left.is_empty() {
        if let Err(e) = remove(app, log) {
            left.push(format!("the folder itself ({e})"));
        }
    } else {
        left.extend(others.into_iter().filter(|o| !RELEASE.contains(&o.as_str())).map(|o| format!("{o} (not Latheport's)")));
    }
    left
}

fn remove_own_folder(log: &mut Log) {
    let Some(here) = std::env::current_exe().ok().and_then(|p| p.parent().map(PathBuf::from)) else {
        return;
    };
    let ours = here.file_name().is_some_and(|n| n.to_string_lossy().starts_with("latheport-uninstall-"));
    if !ours {
        log.say("not in a folder of its own: it stays");
        return;
    }
    // raw: cmd reads its own command line, and Rust's quoting for other programs (\") isn't cmd's
    let script = format!("/d /c ping -n 3 127.0.0.1 >nul & rd /s /q \"{}\"", here.display());
    let _ = Command::new("cmd.exe")
        .raw_arg(&script)
        .current_dir(std::env::temp_dir())
        .creation_flags(NO_WINDOW)
        .spawn();
}


pub fn finish(args: &[std::ffi::OsString]) -> i32 {
    if args.len() < 3 {
        eprintln!("--finish-uninstall PIDS APP LOG [quiet]");
        return 2;
    }
    let pids: Vec<u32> = args[0].to_string_lossy().split(',').filter_map(|p| p.trim().parse().ok()).collect();
    let app = PathBuf::from(&args[1]);
    let quiet = args.get(3).is_some_and(|a| a == "quiet");
    let mut log = Log(fs::File::create(&args[2]).ok());
    if let Some(work) = Path::new(&args[2]).parent() {
        let _ = std::env::set_current_dir(work); // out of the app's folder, whatever folder this was started in
    }
    log.say(&format!("uninstalling {}", app.display()));
    if !app.join("Latheport.exe").is_file() && !app.join("_internal").is_dir() {
        log.say("no Latheport.exe or _internal there: nothing done");
        return 1;
    }
    for pid in pids {
        wait_for(pid, &mut log);
    }
    let left = clear(&app, &mut log);
    let code = if left.is_empty() {
        log.say("everything was removed");
        0
    } else {
        log.say(&format!("left: {}", left.join(", ")));
        if !quiet {
            message(&format!(
                "Latheport was removed, but its folder couldn't be removed completely:\n\n{}\n\n{}",
                app.display(),
                left.join("\n")
            ));
        }
        1
    };
    if !quiet {
        remove_own_folder(&mut log);
    }
    code
}
