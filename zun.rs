use std::{env, fs, io, os::unix::process::CommandExt, path::PathBuf, process::Command};

const HELP: &str = "ZUN 0.1.0 — локальный AI-инференс для Apple Silicon
zun --version | --help | doctor | ls | power
zun start inkling|qwen4 [--eco|--quiet|--performance] [--dry-run]
    Ручной запуск локальной Metal-сборки в этом терминале, 127.0.0.1:8003.
zun status | stop                   управление из другого терминала
zun plan [quiet|inkling|inkling-uncensored|mini|base|strata]   проверка без инференса
zun run MODEL [--message TEXT] [--seed N] [--reasoning-effort disabled|default|low|medium|high]
zun run MODEL --server [PORT] [--quiet | --no-prefix-cache]
    127.0.0.1, prefix cache включён. Quiet: локальная сборка ZUN, порт 8003.
zun bench MODEL --output FILE [--repeats N]
MODEL: каталог или имя из ~/Models (ZUN_MODELS). Движок: ZUN_ENGINE или mirai.";

fn models() -> PathBuf {
    env::var_os("ZUN_MODELS")
        .map(PathBuf::from)
        .unwrap_or_else(|| PathBuf::from(env::var_os("HOME").unwrap_or_default()).join("Models"))
}

const SINGLE: &str = "single safetensors";
const INKLING_Q4: &str = "Inkling-2-Mini-Uncensored-ZUN_q4";
const QWEN_Q4: &str = "Qwen4-35B-A3B-Uncensored-Mirai-M";

fn format_of(path: &std::path::Path) -> Option<&'static str> {
    if !path.join("config.json").is_file() {
        return None;
    }
    if path.join("model.safetensors").is_file() && path.join("tokenizer.json").is_file() {
        Some(SINGLE)
    } else if path.join("model.safetensors.index.json").is_file() {
        Some("sharded; требуется экспорт")
    } else {
        None
    }
}

fn list() -> io::Result<()> {
    let root = models();
    println!("Модели: {}", root.display());
    if !root.exists() {
        println!("Каталог отсутствует");
        return Ok(());
    }
    let mut entries = fs::read_dir(root)?.collect::<Result<Vec<_>, _>>()?;
    entries.sort_by_key(|e| e.file_name());
    for entry in entries {
        let name = entry.file_name();
        if name.as_encoded_bytes().starts_with(b".") {
            continue;
        }
        if let Some(kind) = format_of(&entry.path()) {
            let label = if name == INKLING_Q4 {
                "zun start inkling --eco | experimental, no draft | NVFP4 + INT4, attention INT8"
            } else if name == QWEN_Q4 {
                "zun start qwen4 | INT4 + INT8, DFlash"
            } else {
                kind
            };
            println!("{}  [{label}]", name.to_string_lossy());
        } else if entry.path().join("config.json").is_file()
            && fs::read_dir(entry.path())?.flatten().any(|file| file.path().extension().is_some_and(|ext| ext == "part"))
        {
            println!("{}  [загрузка не завершена]", name.to_string_lossy());
        }
    }
    Ok(())
}

fn control(stop: bool) -> io::Result<()> {
    use std::{io::{Read, Write}, os::unix::net::UnixStream, time::Duration};
    let home = env::var_os("HOME").ok_or_else(|| io::Error::other("HOME unavailable"))?;
    let path = PathBuf::from(home).join(".cache/zun/control.sock");
    let mut socket = match UnixStream::connect(path) {
        Ok(socket) => socket,
        Err(e) if matches!(e.kind(), io::ErrorKind::NotFound | io::ErrorKind::ConnectionRefused) => {
            println!("{{\"state\":\"stopped\"}}");
            return Ok(());
        },
        Err(e) => return Err(e),
    };
    socket.set_read_timeout(Some(Duration::from_secs(3)))?;
    socket.write_all(if stop { b"!" } else { b"?" })?;
    let mut reply = String::new();
    socket.take(8192).read_to_string(&mut reply)?;
    if !reply.ends_with('\n') {
        return Err(io::Error::other("Неполный ответ управляющего сокета ZUN"));
    }
    print!("{reply}");
    Ok(())
}

fn local_engine() -> io::Result<PathBuf> {
    let exe = env::current_exe()?;
    if exe.parent().is_some_and(|p| p.ends_with("Contents/Helpers")) {
        return Ok(exe.with_file_name("zun-metal"));
    }
    let target = exe.ancestors().nth(2).ok_or_else(|| io::Error::other("Не найден каталог target"))?;
    Ok(target.join("zun-metal/release/cli"))
}

fn start(args: &[String]) -> io::Result<()> {
    let invalid = || io::Error::new(io::ErrorKind::InvalidInput, HELP);
    let (name, flags) = args.split_first().ok_or_else(invalid)?;
    let (model, plan) = match name.as_str() {
        "inkling" | INKLING_Q4 => (INKLING_Q4, "inkling-uncensored"),
        "qwen4" | QWEN_Q4 => (QWEN_Q4, "quiet"),
        _ => return Err(invalid()),
    };
    let mut profile = None;
    let mut dry = false;
    for flag in flags {
        match flag.as_str() {
            "--dry-run" if !dry => dry = true,
            "--eco" | "--quiet" | "--performance" if profile.is_none() => profile = flag.strip_prefix("--"),
            _ => return Err(invalid()),
        }
    }
    let profile = profile.unwrap_or("quiet");
    let engine = local_engine()?;
    let root = models();
    let path = root.join(model);
    println!("ZUN {profile} | {model} | 127.0.0.1:8003");
    let preflight = Command::new("python3")
        .args(["-I", "-c", include_str!("benchmarks/plan.py")])
        .arg(&root).arg(&engine).arg(plan)
        .env("ZUN_ENGINE", &engine)
        .status()?;
    if !preflight.success() {
        return Err(io::Error::other("Запуск заблокирован предварительной проверкой"));
    }
    if dry {
        return Ok(());
    }
    let mut cmd = Command::new(engine);
    if model == INKLING_Q4 {
        cmd.args(server_args(&["8003".into(), "--no-prefix-cache".into()])?)
            .args(["--zun-quiet", "--zun-inkling-v1"]);
    } else {
        cmd.args(server_args(&["--quiet".into()])?);
    }
    cmd.args(["--zun-profile", profile, "--model"])
        .arg(path.canonicalize()?)
        .env_remove("UZU_TFM_SHAPE");
    if model == INKLING_Q4 {
        cmd.env("UZU_TFM_SHAPE", "null");
    }
    Err(cmd.exec())
}

fn output(
    tool: &str,
    args: &[&str],
) -> String {
    Command::new(tool)
        .args(args)
        .env("LC_ALL", "C")
        .output()
        .ok()
        .filter(|o| o.status.success())
        .map(|o| String::from_utf8_lossy(&o.stdout).trim().to_owned())
        .unwrap_or_else(|| "n/a".into())
}

fn server_args(opts: &[String]) -> io::Result<Vec<String>> {
    let (mode, ports) = match opts.split_last() {
        Some((flag, rest)) if matches!(flag.as_str(), "--quiet" | "--no-prefix-cache") => (flag.as_str(), rest),
        _ => ("", opts),
    };
    let quiet = mode == "--quiet";
    let port = match ports {
        [] => if quiet { 8003 } else { 8000 },
        [port] => port.parse::<u16>().unwrap_or(0),
        _ => 0,
    };
    if port == 0 {
        return Err(io::Error::new(io::ErrorKind::InvalidInput, "Некорректный порт или параметры сервера"));
    }
    let cache = if mode == "--no-prefix-cache" { mode } else { "--prefix-cache" };
    let mut args = vec!["server".into(), "--host".into(), "127.0.0.1".into(), "--port".into(), port.to_string(), cache.into()];
    if quiet {
        // Stock Mirai must reject the unknown flag rather than silently run unpaced.
        args.push("--zun-quiet".into());
    }
    Ok(args)
}

fn doctor(engine: &str) -> io::Result<()> {
    let sys = |key| output("sysctl", &["-n", key]);
    println!(
        "macOS {} | {} | CPU: {}",
        output("sw_vers", &["-productVersion"]),
        sys("machdep.cpu.brand_string"),
        sys("hw.ncpu")
    );
    let gpu = output("system_profiler", &["SPDisplaysDataType", "-json"]);
    for (field, label) in [("sppci_cores", "GPU cores"), ("spdisplays_mtlgpufamilysupport", "Metal")] {
        let value = gpu
            .lines()
            .find(|line| line.contains(field))
            .and_then(|line| line.split_once(':'))
            .map(|(_, v)| v.trim_matches([' ', '"', ',']))
            .unwrap_or("n/a");
        println!("{label}: {value}");
    }
    let vm = output("vm_stat", &[]);
    let pages = |key: &str| {
        vm.lines()
            .find_map(|line| line.strip_prefix(key))
            .and_then(|s| s.trim().trim_end_matches('.').parse::<u64>().ok())
    };
    let available = (|| {
        Some(
            (pages("Pages free:")? + pages("Pages inactive:")? + pages("Pages speculative:")?)
                * sys("hw.pagesize").parse::<u64>().ok()?,
        )
    })();
    println!(
        "Unified Memory: {} bytes | доступно ≈ {} (free+inactive+speculative)",
        sys("hw.memsize"),
        available.map_or("n/a".into(), |n| format!("{:.2} GiB", n as f64 / 1073741824.))
    );
    println!(
        "Swap: {}\nMemory Pressure (1 normal, 2 warn, 4 critical): {}",
        sys("vm.swapusage"),
        sys("kern.memorystatus_vm_pressure_level")
    );
    println!("SSD (KiB):\n{}", output("df", &["-k", "/System/Volumes/Data"]));
    let power = output("pmset", &["-g"]);
    println!(
        "Питание: {} | {}",
        output("pmset", &["-g", "batt"]).lines().next().unwrap_or("n/a"),
        power.lines().find(|s| s.contains("powermode")).unwrap_or("n/a").trim()
    );
    let standalone = env::var_os("ZUN_METAL_TOOLCHAIN").map(PathBuf::from).or_else(|| {
        env::var_os("HOME").map(|home| PathBuf::from(home).join(".local/opt/zun-metal-27C47/Metal.xctoolchain"))
    }).map(|dir| dir.join("usr/bin/metal")).filter(|path| path.is_file());
    println!(
        "Engine ({engine}): {} | Metal compiler: {}",
        output(engine, &["--version"]),
        standalone.map_or_else(|| output("xcrun", &["-f", "metal"]), |p| p.display().to_string())
    );
    list()
}

fn main() -> io::Result<()> {
    let engine = env::var("ZUN_ENGINE").unwrap_or_else(|_| "mirai".into());
    let args: Vec<_> = env::args().skip(1).collect();
    let invalid = || io::Error::new(io::ErrorKind::InvalidInput, HELP);
    match args.first().map(String::as_str) {
        None | Some("--help" | "-h") => println!("{HELP}"),
        Some("--version" | "-V") => println!("zun 0.1.0"),
        Some("ls") => return list(),
        Some("start") => return start(&args[1..]),
        Some("status" | "stop") if args.len() == 1 => return control(args[0] == "stop"),
        Some("power") if args.len() == 1 => {
            return Err(Command::new("python3")
                .args(["-I", "-c", include_str!("scripts/power.py")])
                .exec());
        },
        Some("doctor") => return doctor(&engine),
        Some("plan") if args.len() <= 2 => {
            let engine = match env::var_os("ZUN_ENGINE") {
                Some(path) => PathBuf::from(path),
                None => local_engine()?,
            };
            return Err(Command::new("python3")
                .args(["-I", "-c", include_str!("benchmarks/plan.py")])
                .env("ZUN_ENGINE", &engine)
                .arg(models())
                .arg(engine)
                .args(&args[1..])
                .exec());
        },
        Some(op @ ("run" | "bench")) => {
            if args.len() == 1 || args[1] == "--help" {
                println!("{HELP}");
                return Ok(());
            }
            let name = args.get(1).ok_or_else(invalid)?;
            let path = PathBuf::from(name);
            let path = if path.is_dir() {
                path
            } else {
                models().join(path)
            }
            .canonicalize()?;
            if format_of(&path) != Some(SINGLE) {
                return Err(io::Error::new(io::ErrorKind::InvalidInput, "Нужен локальный комплект Uzu"));
            }
            let opts = &args[2..];
            if op == "bench" {
                return Err(Command::new("python3")
                    .arg("-c")
                    .arg(include_str!("benchmarks/run.py"))
                    .arg(path)
                    .args(opts)
                    .env("ZUN_LAUNCHER", env::current_exe()?)
                    .exec());
            }
            let mut cmd = Command::new(&engine);
            if path.ends_with("Inkling-2-Mini-M") || path.ends_with(INKLING_Q4) {
                // This revision's DFlareSpeculatorConfig arm is still todo!().
                cmd.env("UZU_TFM_SHAPE", "null");
            }
            if opts.first().is_some_and(|s| s == "--server") {
                let server = server_args(&opts[1..])?;
                if server.iter().any(|arg| arg == "--zun-quiet") && env::var_os("ZUN_ENGINE").is_none() {
                    return Err(io::Error::new(io::ErrorKind::InvalidInput, "Quiet требует ZUN_ENGINE с поддержкой --zun-quiet"));
                }
                cmd.args(server);
            } else {
                for pair in opts.chunks(2) {
                    if pair.len() != 2
                        || !matches!(pair[0].as_str(), "--message" | "-m" | "--seed" | "--reasoning-effort")
                    {
                        return Err(invalid());
                    }
                }
                cmd.arg("--no-tools").args(opts);
            }
            let err = cmd.arg("--model").arg(path).exec();
            return Err(io::Error::new(err.kind(), format!("Engine {engine}: {err}. Проверьте ZUN_ENGINE.")));
        },
        _ => return Err(invalid()),
    }
    Ok(())
}

// Run policy tests without the engine's custom GPU test harness.
#[cfg(test)]
#[path = "crates/uzu-engine/src/quiet.rs"]
mod quiet;

#[cfg(test)]
mod tests {
    use super::*;
    use quiet::{Level, Pacer, delay};
    use std::time::Duration;

    #[test]
    fn metal_feedback_releases_capacity_even_before_pending_is_polled() {
        use quiet::queue::Gate;
        use std::sync::mpsc;
        let gate = Gate::new();
        std::thread::scope(|scope| {
            let first = gate.acquire(|| Level::Quiet);
            let second = gate.acquire(|| Level::Quiet);
            let (tx, rx) = mpsc::channel();
            let gate = &gate;
            let worker = scope.spawn(move || {
                let _permit = gate.acquire(|| {
                    tx.send(()).unwrap();
                    Level::Warm
                });
            });
            rx.recv_timeout(Duration::from_secs(2)).unwrap();
            drop(first);
            // Warm permits only one in flight: the second is still active.
            rx.recv_timeout(Duration::from_secs(2)).unwrap();
            drop(second);
            worker.join().unwrap();
        });
    }

    #[test]
    fn profiles_back_off_on_heat() {
        use quiet::Profile::*;
        assert_eq!(Eco.rates(Level::Quiet).1, 50);
        assert_eq!(Quiet.rates(Level::Quiet).1, 90);
        assert_eq!(Performance.rates(Level::Quiet).1, 160);
        for profile in [Eco, Quiet, Performance] {
            let (mut input, mut output) = profile.rates(Level::Quiet);
            for level in [Level::Warm, Level::Hot] {
                let (next_input, next_output) = profile.rates(level);
                assert!(next_input < input && next_output < output);
                (input, output) = (next_input, next_output);
            }
        }
        Quiet.select().unwrap();
        assert!(Performance.select().is_err());
    }

    #[test]
    fn dflash_recovers_after_a_bounded_cooldown() {
        let mut stats = quiet::DraftStats::default();
        for path in [1, 1, 3, 1, 1, 1] {
            assert!(stats.allow_next());
            stats.record(8, path);
        }
        for _ in 0..8 {
            assert!(!stats.allow_next());
        }
        assert!(stats.allow_next());
        assert_eq!(quiet::draft_totals().2, 8);
        stats.record(8, 2);
        assert!(stats.allow_next());
    }

    #[test]
    fn dflash_excludes_target_root_and_counts_misses() {
        let mut stats = quiet::DraftStats::default();
        assert_eq!(stats.tokens_per_pass(), None);
        stats.record(9, 4);
        stats.record(5, 1);
        assert_eq!((stats.candidates, stats.matched, stats.misses), (12, 3, 1));
        assert_eq!(stats.tokens_per_pass(), Some(2.5));
    }

    #[test]
    fn swap_guard_tracks_growth_from_lowest_sample() {
        let mut guard = quiet::SwapGuard::default();
        for mib in [2048, 2050, 512, 530, 575] {
            guard.check(mib << 20).unwrap();
        }
        assert!(guard.check(576 << 20).is_err());
    }

    #[test]
    fn stops_on_heat_pressure_or_invalid_sensor() {
        for temp in [0.0, f32::NAN, f32::INFINITY, 70.0, 92.0] {
            assert!(Level::from_sample(temp, 1, false).is_err());
        }
        for pressure in [0, 2, 4] {
            assert!(Level::from_sample(45.0, pressure, false).is_err());
        }
        assert!(Level::from_sample(60.0, 1, true).is_err());
        assert_eq!(Level::from_sample(60.0, 1, false), Ok(Level::Quiet));
        assert_eq!(Level::from_sample(61.0, 1, false), Ok(Level::Warm));
        assert_eq!(Level::from_sample(66.0, 1, false), Ok(Level::Hot));
    }

    #[test]
    fn speculative_pass_charges_returned_tokens_and_subtracts_elapsed_time() {
        assert!(Pacer::enabled().is_none());
        Level::from_sample(45.0, 1, true).unwrap().activate();
        let mut pacer = Pacer::enabled().unwrap();
        let slot = quiet::queue::reserve().unwrap();
        drop(slot.lock().unwrap().take());
        pacer.before_prefill(256);
        assert_eq!(quiet::returned_tokens(), 0);
        pacer.emitted();
        assert_eq!(quiet::returned_tokens(), 1);
        pacer.begin_decode();
        pacer.before_decode(0);
        assert_eq!(delay(9, 90, Duration::from_millis(40)), Duration::from_millis(60));
        assert_eq!(delay(9, 90, Duration::from_secs(2)), Duration::ZERO);
        assert_eq!(delay(0, 90, Duration::ZERO), Duration::ZERO);
        assert!(delay(256, 450, Duration::ZERO) > delay(256, 1500, Duration::ZERO));
    }

    #[test]
    fn server_modes_do_not_mix_cache_or_bind_externally() {
        assert_eq!(server_args(&[]).unwrap(), ["server", "--host", "127.0.0.1", "--port", "8000", "--prefix-cache"]);
        assert_eq!(server_args(&["--quiet".into()]).unwrap(),
                   ["server", "--host", "127.0.0.1", "--port", "8003", "--prefix-cache", "--zun-quiet"]);
        assert_eq!(server_args(&["51423".into(), "--no-prefix-cache".into()]).unwrap(),
                   ["server", "--host", "127.0.0.1", "--port", "51423", "--no-prefix-cache"]);
        for invalid in ["--host 0.0.0.0", "0", "65536", "--quiet --no-prefix-cache", "8003 --bad"] {
            let args = invalid.split_whitespace().map(String::from).collect::<Vec<_>>();
            assert!(server_args(&args).is_err());
        }
    }
}
