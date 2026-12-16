use anyhow::Result;
use clap::{Parser, Subcommand};
use shoji::types::basic::ReasoningEffort;

mod common;
#[cfg(target_os = "macos")]
mod control;
mod interactive;
mod server;
mod storage;

#[derive(Parser)]
#[command(name = "cli", bin_name = "cli", version, args_conflicts_with_subcommands = true)]
struct Cli {
    /// Model repository ID, such as trymirai/Qwen3.5-0.8B-M, or local model directory.
    #[arg(long, value_name = "MODEL")]
    model: Option<String>,
    /// Send one chat message, stream the reply, and exit.
    #[arg(short, long, value_name = "TEXT", requires = "model")]
    message: Option<String>,
    /// Reasoning effort: disabled, default, low, medium or high.
    /// Overrides the saved preference for this run only; never persisted.
    #[arg(long, value_name = "EFFORT")]
    reasoning_effort: Option<ReasoningEffort>,
    /// Sampling seed for chat sessions. In server mode, the seed for requests that don't set `seed`.
    #[arg(long, value_name = "SEED", allow_negative_numbers = true, global = true)]
    seed: Option<i64>,
    /// Disable built-in tools in interactive chat sessions.
    #[arg(long)]
    no_tools: bool,
    #[command(subcommand)]
    command: Option<Commands>,
}

#[derive(Subcommand)]
enum Commands {
    /// List the models that `--model` accepts.
    ListModels,
    Server {
        /// Model repository ID, such as trymirai/Qwen3.5-0.8B-M, or local model directory.
        #[arg(long, value_name = "MODEL")]
        model: String,
        #[arg(long, default_value_t = 8000)]
        port: u16,
        #[arg(long, default_value = "127.0.0.1")]
        host: String,
        /// Reuse the previous request's state when the new prompt extends it (enabled by default).
        #[arg(long = "prefix-cache", action = clap::ArgAction::SetTrue, conflicts_with = "no_prefix_cache")]
        prefix_cache: bool,
        /// Reset the session on every request, disabling prefix cache reuse.
        #[arg(long = "no-prefix-cache", action = clap::ArgAction::SetTrue)]
        no_prefix_cache: bool,
        /// ZUN: pace text generation and monitor Tg0a and memory pressure on macOS.
        #[arg(long)]
        zun_quiet: bool,
        /// Inkling Mini-M: require a local checkpoint without speculative decoding.
        #[arg(long = "zun-inkling-v1", requires_all = ["zun_quiet", "no_prefix_cache"])]
        zun_inkling: bool,
        #[arg(long, requires = "zun_quiet", value_parser = ["eco", "quiet", "performance"])]
        zun_profile: Option<String>,
        /// Print verbose information into the file log
        #[arg(long)]
        verbose_file_log: bool,
        /// Collect energy readings during requests on macOS and iOS.
        #[arg(long)]
        measure_energy: bool,
    },
    Storage {
        #[arg(long, value_enum, default_value_t = storage::DownloadManagerCliType::default())]
        download_manager: storage::DownloadManagerCliType,
    },
}

#[tokio::main]
async fn main() -> Result<()> {
    let cli = Cli::parse();

    if !matches!(cli.command, Some(Commands::Server { .. }))
        && std::env::var("MIRAI_FILE_LOG").as_deref() != Ok("0")
        && let Some(path) = uzu::storage::default_base_path()
        && let Ok((dispatch, _guard)) = uzu::logs::file(&path)
    {
        use tracing::instrument::WithSubscriber;
        return run(cli).with_subscriber(dispatch).await;
    }
    run(cli).await
}

async fn run(cli: Cli) -> Result<()> {
    match cli.command {
        Some(Commands::ListModels) => interactive::run_list_models().await?,
        Some(Commands::Server {
            model,
            port,
            host,
            prefix_cache,
            no_prefix_cache,
            zun_quiet,
            zun_inkling,
            zun_profile,
            verbose_file_log,
            measure_energy,
        }) => {
            #[cfg(target_os = "macos")]
            let _server_lock = {
                let cache = dirs::cache_dir().ok_or_else(|| anyhow::anyhow!("cache directory unavailable"))?;
                let file = std::fs::File::options().create(true).append(true).open(cache.join("zun-server.lock"))?;
                file.try_lock().map_err(|e| anyhow::anyhow!("cannot exclusively lock ZUN server: {e}"))?;
                file
            };
            if zun_quiet {
                if zun_inkling {
                    anyhow::ensure!(
                        !std::path::Path::new(&model).join("speculator").try_exists()?
                            && std::env::var("UZU_TFM_SHAPE").as_deref() == Ok("null"),
                        "Inkling requires flat decoding without a speculator"
                    );
                }
                anyhow::ensure!(
                    host == "127.0.0.1" && std::path::Path::new(&model).is_dir(),
                    "ZUN Quiet requires a local directory and loopback"
                );
                let profile = zun_profile.as_deref().unwrap_or("quiet");
                start_quiet_monitor(profile)?;
                #[cfg(target_os = "macos")]
                control::listen(&model, profile, port)?;
            }
            server::run_server(
                model,
                host,
                port,
                prefix_cache || !no_prefix_cache,
                zun_inkling.then_some(4096),
                verbose_file_log,
                cli.seed,
                measure_energy,
            )
            .await?
        },
        Some(Commands::Storage {
            download_manager,
        }) => storage::run(download_manager).await?,
        None => match cli.message {
            Some(message) => {
                interactive::run_non_interactive(
                    cli.model.expect("--message requires --model"),
                    message,
                    cli.reasoning_effort,
                    cli.seed,
                )
                .await?;
            },
            None => interactive::run_interactive(cli.model, cli.reasoning_effort, cli.seed, cli.no_tools).await?,
        },
    }

    Ok(())
}

#[cfg(not(target_os = "macos"))]
fn start_quiet_monitor(_: &str) -> Result<()> {
    anyhow::bail!("ZUN Quiet requires macOS and Tg0a")
}

#[cfg(target_os = "macos")]
fn start_quiet_monitor(profile: &str) -> Result<()> {
    use std::{thread, time::Duration};
    use uzu_engine::quiet::{Level, Profile};

    match profile {
        "eco" => Profile::Eco,
        "quiet" => Profile::Quiet,
        "performance" => Profile::Performance,
        _ => anyhow::bail!("unknown ZUN profile"),
    }.select().map_err(anyhow::Error::msg)?;

    let smc = keisoku::Smc::new().ok_or_else(|| anyhow::anyhow!("AppleSMC unavailable"))?;
    let mut swap = uzu_engine::quiet::SwapGuard::default();
    let mut sample = move |starting| {
        let temp = smc.gpu_temperature().ok_or("Tg0a unavailable")?;
        let pressure = keisoku::memory_pressure_level().ok_or("memory pressure unavailable")?;
        let level = Level::from_sample(temp, pressure, starting)?;
        let used = keisoku::swap_bytes().ok_or("swap usage unavailable")?.0;
        swap.check(used)?;
        let (input, output) = level.rates();
        let fans: Vec<_> = smc.fans().fans.into_iter().map(|fan| fan.actual.value()).collect();
        *control::SAMPLE.lock().unwrap() = serde_json::json!({
            "gpu_c": temp, "fans_rpm": fans, "memory_pressure": pressure, "swap_bytes": used,
            "prefill_target": input, "decode_target": output
        });
        Ok::<_, &'static str>(level)
    };
    let mut level = sample(true).map_err(anyhow::Error::msg)?;
    level.activate();
    // The local server owns the model. Stop the process even if the request
    // worker is busy loading weights or encoding a long prompt.
    thread::Builder::new().name("zun-quiet".into()).spawn(move || loop {
        thread::sleep(Duration::from_millis(250));
        match sample(false) {
            Ok(next) if next != level => {
                next.activate();
                level = next;
            },
            Ok(_) => {},
            Err(reason) => {
                eprintln!("ZUN Quiet stopped: {reason}");
                std::process::exit(1);
            },
        }
    })?;
    Ok(())
}
