//! Opt-in pacing for a single local inference server. Rates describe work
//! submitted by the host, not watts or a guaranteed GPU duty cycle.
use std::{
    sync::atomic::{AtomicU8, AtomicUsize, Ordering},
    time::{Duration, Instant},
};

static LEVEL: AtomicU8 = AtomicU8::new(0);
static PROFILE: std::sync::OnceLock<Profile> = std::sync::OnceLock::new();
static PASSES: AtomicUsize = AtomicUsize::new(0);
static MATCHED: AtomicUsize = AtomicUsize::new(0);
static BYPASSED: AtomicUsize = AtomicUsize::new(0);
static RETURNED: AtomicUsize = AtomicUsize::new(0);

pub fn returned_tokens() -> usize {
    RETURNED.load(Ordering::Relaxed)
}

pub fn draft_totals() -> (usize, usize, usize) {
    (PASSES.load(Ordering::Relaxed), MATCHED.load(Ordering::Relaxed), BYPASSED.load(Ordering::Relaxed))
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Profile {
    Eco,
    Quiet,
    Performance,
}

impl Profile {
    pub fn select(self) -> Result<(), &'static str> {
        PROFILE.set(self).map_err(|_| "profile already selected")
    }

    fn current() -> Self {
        *PROFILE.get().unwrap_or(&Self::Quiet)
    }

    pub fn rates(self, level: Level) -> (usize, usize) {
        match (self, level) {
            (_, Level::Hot) => (450, 35),
            (Self::Eco, Level::Warm) => (600, 40),
            (Self::Eco, Level::Quiet) => (800, 50),
            (_, Level::Warm) => (900, 65),
            (Self::Quiet, Level::Quiet) => (1500, 90),
            (Self::Performance, Level::Quiet) => (2400, 160),
        }
    }
}

#[cfg(any(feature = "metal", test))]
pub(crate) mod queue {
    use std::sync::{Condvar, Mutex};

    use super::Level;

    static QUEUE: Gate = Gate::new();

    pub(crate) struct Gate {
        active: Mutex<usize>,
        completed: Condvar,
    }

    impl Gate {
        pub(crate) const fn new() -> Self {
            Self {
                active: Mutex::new(0),
                completed: Condvar::new(),
            }
        }

        pub(crate) fn acquire(&self, level: impl Fn() -> Level) -> Permit<'_> {
            let mut active = self.active.lock().unwrap();
            while *active >= if level() == Level::Quiet && super::Profile::current() != super::Profile::Eco { 2 } else { 1 } {
                active = self.completed.wait(active).unwrap();
            }
            *active += 1;
            Permit(self)
        }
    }

    pub(crate) struct Permit<'a>(&'a Gate);

    impl Drop for Permit<'_> {
        fn drop(&mut self) {
            *self.0.active.lock().unwrap() -= 1;
            self.0.completed.notify_one();
        }
    }

    pub(crate) fn reserve() -> Option<Mutex<Option<Permit<'static>>>> {
        Level::current()?;
        Some(Mutex::new(Some(QUEUE.acquire(|| Level::current().unwrap_or(Level::Hot)))))
    }
}

#[derive(Default)]
pub(crate) struct DraftStats {
    pub passes: usize,
    pub candidates: usize,
    pub matched: usize,
    pub misses: usize,
    consecutive_misses: usize,
    skip: usize,
}

impl DraftStats {
    // Both the verification tree and its selected path include the root,
    // which is supplied by the target rather than guessed by DFlash.
    pub fn record(&mut self, rows: usize, path: usize) {
        debug_assert!(path > 0 && path <= rows);
        self.passes += 1;
        self.candidates += rows - 1;
        self.matched += path - 1;
        self.misses += usize::from(path == 1);
        PASSES.fetch_add(1, Ordering::Relaxed);
        MATCHED.fetch_add(path - 1, Ordering::Relaxed);
        self.consecutive_misses = if path == 1 { self.consecutive_misses + 1 } else { 0 };
        if self.consecutive_misses == 3 {
            self.consecutive_misses = 0;
            self.skip = 8;
        }
    }

    // Keep feeding the draft KV state during ordinary one-token passes.
    // Probe again after a bounded cooldown, even if the topic has changed.
    pub fn allow_next(&mut self) -> bool {
        if self.skip == 0 {
            return true;
        }
        self.skip -= 1;
        BYPASSED.fetch_add(1, Ordering::Relaxed);
        false
    }

    pub fn tokens_per_pass(&self) -> Option<f64> {
        (self.passes > 0).then(|| 1.0 + self.matched as f64 / self.passes as f64)
    }
}

#[derive(Default)]
pub struct SwapGuard {
    low: Option<u64>,
}

impl SwapGuard {
    pub fn check(&mut self, used: u64) -> Result<(), &'static str> {
        let low = self.low.get_or_insert(used);
        *low = (*low).min(used);
        if used - *low >= 64 * 1024 * 1024 {
            return Err("system swap grew by 64 MiB");
        }
        Ok(())
    }
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
#[repr(u8)]
pub enum Level {
    Quiet = 1,
    Warm = 2,
    Hot = 3,
}

impl Level {
    pub fn from_sample(temp: f32, pressure: i32, starting: bool) -> Result<Self, &'static str> {
        if pressure != 1 {
            return Err("memory pressure elevated or unavailable");
        }
        if !temp.is_finite() || temp <= 0.0 {
            return Err("invalid Tg0a reading");
        }
        if temp >= 70.0 {
            return Err("Tg0a reached 70 C");
        }
        if starting && temp >= 60.0 {
            return Err("wait for Tg0a below 60 C");
        }
        Ok(if temp >= 66.0 {
            Self::Hot
        } else if temp >= 61.0 {
            Self::Warm
        } else {
            Self::Quiet
        })
    }

    pub fn activate(self) {
        LEVEL.store(self as u8, Ordering::Relaxed);
    }

    fn current() -> Option<Self> {
        match LEVEL.load(Ordering::Relaxed) {
            1 => Some(Self::Quiet),
            2 => Some(Self::Warm),
            3 => Some(Self::Hot),
            _ => None,
        }
    }

    pub fn rates(self) -> (usize, usize) {
        Profile::current().rates(self)
    }
}

#[derive(Default)]
pub(crate) struct Pacer {
    previous: Option<(Instant, usize)>,
}

pub(crate) fn delay(tokens: usize, rate: usize, elapsed: Duration) -> Duration {
    Duration::from_secs_f64(tokens as f64 / rate as f64).saturating_sub(elapsed)
}

impl Pacer {
    pub(crate) fn emitted(&self) {
        RETURNED.fetch_add(1, Ordering::Relaxed);
    }

    pub(crate) fn enabled() -> Option<Self> {
        Level::current().map(|_| Self::default())
    }

    // Account for encoding time and backpressure. Idle time does not create
    // credit for a burst. Never charge the first batch or the last twice.
    pub(crate) fn before_prefill(&mut self, tokens: usize) {
        if let Some((start, count)) = self.previous {
            Self::pace(start, count, true);
        }
        self.previous = Some((Instant::now(), tokens));
    }

    pub(crate) fn begin_decode(&mut self) {
        self.previous = Some((Instant::now(), 0));
    }

    pub(crate) fn before_decode(&mut self, emitted: usize) {
        if let Some((start, _)) = self.previous {
            Self::pace(start, emitted, false);
        }
        self.begin_decode();
    }

    fn pace(start: Instant, count: usize, prefill: bool) {
        if let Some(level) = Level::current() {
            let (input, output) = level.rates();
            let pause = delay(count, if prefill { input } else { output }, start.elapsed());
            if !pause.is_zero() {
                std::thread::sleep(pause);
            }
        }
    }
}
