//! WF-13: supervise the desktop shell's owned sidecar and stop it on app exit.
//! The launch command is supplied once by the shell. The policy and watcher can
//! be tested without starting Tauri or a sidecar.

use std::io;
use std::process::Child;
use std::sync::{Arc, Condvar, Mutex};
use std::thread::{self, JoinHandle};
use std::time::Duration;

const POLL_DELAY: Duration = Duration::from_millis(250);

/// How many times one app launch may respawn the sidecar, and how long to wait between tries.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct RestartPolicy {
    /// Total respawns allowed per app launch.
    pub max_restarts: u32,
    /// Delay before the first respawn; doubles for each further one.
    pub base_delay: Duration,
    /// Ceiling for that doubling.
    pub max_delay: Duration,
}

impl Default for RestartPolicy {
    fn default() -> Self {
        Self {
            max_restarts: 5,
            base_delay: Duration::from_millis(500),
            max_delay: Duration::from_secs(30),
        }
    }
}

impl RestartPolicy {
    /// Delay before respawn number `restarts_so_far + 1`, or `None` once the budget is spent.
    pub fn delay_for(&self, restarts_so_far: u32) -> Option<Duration> {
        if restarts_so_far >= self.max_restarts {
            return None;
        }
        let mut delay = self.base_delay;
        for _ in 0..restarts_so_far {
            delay = delay.saturating_mul(2);
            if delay >= self.max_delay {
                return Some(self.max_delay);
            }
        }
        Some(delay)
    }
}

/// What the watchdog should do about a sidecar that has just exited.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Verdict {
    /// Wait this long, then respawn on the same port with the same token.
    Restart(Duration),
    /// Leave it dead.
    GiveUp,
}

/// Decide what to do about a sidecar that has just exited.
///
/// `app_quitting` becomes true once the shell has seen `ExitRequested`/`Exit`. A sidecar that dies
/// while we are shutting down is *supposed* to die, and respawning it there would leave an orphan
/// holding the port — the exact failure `ServerProcess` exists to prevent.
pub fn judge(app_quitting: bool, restarts_so_far: u32, policy: &RestartPolicy) -> Verdict {
    if app_quitting {
        return Verdict::GiveUp;
    }
    match policy.delay_for(restarts_so_far) {
        Some(delay) => Verdict::Restart(delay),
        None => Verdict::GiveUp,
    }
}

pub(crate) trait WatchedProcess: Send + 'static {
    fn has_exited(&mut self) -> io::Result<bool>;
    fn stop_and_wait(&mut self);
}

impl WatchedProcess for Child {
    fn has_exited(&mut self) -> io::Result<bool> {
        self.try_wait().map(|status| status.is_some())
    }

    fn stop_and_wait(&mut self) {
        if matches!(self.try_wait(), Ok(Some(_))) {
            return;
        }
        if let Err(error) = self.kill() {
            // The process can exit between try_wait and kill.
            if !matches!(self.try_wait(), Ok(Some(_))) {
                eprintln!("[coworker] failed to stop owned server sidecar: {error}");
            }
            return;
        }
        if let Err(error) = self.wait() {
            eprintln!("[coworker] failed to reap owned server sidecar: {error}");
        }
    }
}

struct WatchState<P> {
    quitting: bool,
    child: Option<P>,
}

pub(crate) struct SidecarWatch<P: WatchedProcess> {
    state: Arc<(Mutex<WatchState<P>>, Condvar)>,
    worker: Mutex<Option<JoinHandle<()>>>,
}

impl<P: WatchedProcess> SidecarWatch<P> {
    pub(crate) fn start(
        mut spawn: impl FnMut() -> io::Result<P> + Send + 'static,
        policy: RestartPolicy,
    ) -> Self {
        let state = Arc::new((
            Mutex::new(WatchState {
                quitting: false,
                child: launch(&mut spawn),
            }),
            Condvar::new(),
        ));
        let shared = Arc::clone(&state);
        let worker = thread::Builder::new()
            .name("kdna-sidecar-watch".into())
            .spawn(move || {
                let (lock, wake) = &*shared;
                let mut state = lock.lock().unwrap_or_else(|error| error.into_inner());
                let mut restarts = 0;
                while !state.quitting {
                    if let Some(child) = state.child.as_mut() {
                        match child.has_exited() {
                            Ok(true) => state.child = None,
                            Ok(false) => {
                                state = wake
                                    .wait_timeout_while(state, POLL_DELAY, |s| !s.quitting)
                                    .unwrap_or_else(|error| error.into_inner())
                                    .0;
                                continue;
                            }
                            Err(error) => {
                                // Keep the existing handle for shutdown. A failed check
                                // does not establish that the original process exited.
                                eprintln!(
                                    "[coworker] could not check owned server sidecar: {error}"
                                );
                                return;
                            }
                        }
                    }
                    let Verdict::Restart(delay) = judge(state.quitting, restarts, &policy) else {
                        eprintln!("[coworker] server sidecar restart budget exhausted");
                        return;
                    };
                    state = wake
                        .wait_timeout_while(state, delay, |s| !s.quitting)
                        .unwrap_or_else(|error| error.into_inner())
                        .0;
                    if state.quitting {
                        return;
                    }
                    restarts += 1;
                    // Serialize launch and handover with shutdown. If a spawn is
                    // already in flight, shutdown receives the new owned handle.
                    state.child = launch(&mut spawn);
                }
            });
        let worker = match worker {
            Ok(worker) => Some(worker),
            Err(error) => {
                eprintln!("[coworker] could not start server sidecar watcher: {error}");
                None
            }
        };
        Self {
            state,
            worker: Mutex::new(worker),
        }
    }

    pub(crate) fn shutdown(&self) {
        // Both ExitRequested and Exit can call this. Wait for the first shutdown
        // to finish before a second caller returns.
        let mut worker = self
            .worker
            .lock()
            .unwrap_or_else(|error| error.into_inner());
        let (lock, wake) = &*self.state;
        let child = {
            let mut state = lock.lock().unwrap_or_else(|error| error.into_inner());
            state.quitting = true;
            wake.notify_all();
            state.child.take()
        };
        if let Some(mut child) = child {
            child.stop_and_wait();
        }
        if let Some(worker) = worker.take() {
            let _ = worker.join();
        }
    }
}

impl<P: WatchedProcess> Drop for SidecarWatch<P> {
    fn drop(&mut self) {
        self.shutdown();
    }
}

fn launch<P>(spawn: &mut impl FnMut() -> io::Result<P>) -> Option<P> {
    match spawn() {
        Ok(child) => Some(child),
        Err(error) => {
            eprintln!("[coworker] failed to start server sidecar: {error}");
            None
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::sync::mpsc::{self, Sender};
    use std::time::Instant;

    const WAIT: Duration = Duration::from_secs(2);

    struct FakeChild {
        id: u32,
        poll: io::Result<bool>,
        polled: Option<Sender<()>>,
        stopped: Sender<u32>,
    }

    impl WatchedProcess for FakeChild {
        fn has_exited(&mut self) -> io::Result<bool> {
            if let Some(polled) = self.polled.take() {
                polled.send(()).unwrap();
            }
            self.poll
                .as_ref()
                .copied()
                .map_err(|error| error.kind().into())
        }

        fn stop_and_wait(&mut self) {
            self.stopped.send(self.id).unwrap();
        }
    }

    fn quick_policy(max_restarts: u32) -> RestartPolicy {
        RestartPolicy {
            max_restarts,
            base_delay: Duration::from_millis(10),
            max_delay: Duration::from_millis(40),
        }
    }

    fn policy() -> RestartPolicy {
        RestartPolicy {
            max_restarts: 3,
            base_delay: Duration::from_millis(500),
            max_delay: Duration::from_secs(4),
        }
    }

    #[test]
    fn a_dead_sidecar_is_restarted_after_a_backoff() {
        assert_eq!(
            judge(false, 0, &policy()),
            Verdict::Restart(Duration::from_millis(500))
        );
        assert_eq!(
            judge(false, 1, &policy()),
            Verdict::Restart(Duration::from_secs(1))
        );
    }

    #[test]
    fn the_backoff_doubles_then_stops_at_the_ceiling() {
        assert_eq!(policy().delay_for(2), Some(Duration::from_secs(2)));
        // Doubling past the ceiling yields the ceiling, never more.
        let wide = RestartPolicy {
            max_restarts: 9,
            base_delay: Duration::from_secs(1),
            max_delay: Duration::from_secs(4),
        };
        assert_eq!(wide.delay_for(8), Some(Duration::from_secs(4)));
    }

    #[test]
    fn the_budget_is_finite() {
        // 3 restarts allowed ⇒ attempts 0,1,2 restart; 3 and beyond give up.
        assert_eq!(policy().delay_for(2).is_some(), true);
        assert_eq!(policy().delay_for(3), None);
        assert_eq!(judge(false, 3, &policy()), Verdict::GiveUp);
        assert_eq!(judge(false, 99, &policy()), Verdict::GiveUp);
    }

    #[test]
    fn a_sidecar_that_dies_during_shutdown_is_left_dead() {
        // Respawning here would orphan a server holding the port.
        assert_eq!(judge(true, 0, &policy()), Verdict::GiveUp);
        assert_eq!(judge(true, 0, &RestartPolicy::default()), Verdict::GiveUp);
    }

    #[test]
    fn the_shipped_default_is_a_small_bounded_budget() {
        let d = RestartPolicy::default();
        assert_eq!(d.max_restarts, 5);
        assert_eq!(d.delay_for(0), Some(Duration::from_millis(500)));
        assert_eq!(d.delay_for(5), None);
    }

    #[test]
    fn watcher_restarts_after_backoff_and_reaps_only_the_replacement_on_quit() {
        let (launched, launches) = mpsc::channel();
        let (stopped, stops) = mpsc::channel();
        let mut id = 0;
        let watcher = SidecarWatch::start(
            move || {
                id += 1;
                launched.send((id, Instant::now())).unwrap();
                Ok(FakeChild {
                    id,
                    poll: Ok(id == 1),
                    polled: None,
                    stopped: stopped.clone(),
                })
            },
            quick_policy(2),
        );
        let (first, first_at) = launches.recv_timeout(WAIT).unwrap();
        let (replacement, replacement_at) = launches.recv_timeout(WAIT).unwrap();
        assert_eq!((first, replacement), (1, 2));
        assert!(replacement_at.duration_since(first_at) >= quick_policy(2).base_delay);
        watcher.shutdown();
        watcher.shutdown();
        assert_eq!(stops.recv_timeout(WAIT).unwrap(), 2);
        assert!(stops.try_recv().is_err());
        assert!(launches.try_recv().is_err());
    }

    #[test]
    fn shutdown_interrupts_pending_backoff_and_joins_without_respawning() {
        let (checked, checks) = mpsc::channel();
        let (launched, launches) = mpsc::channel();
        let (stopped, stops) = mpsc::channel();
        let mut checked = Some(checked);
        let watcher = SidecarWatch::start(
            move || {
                launched.send(()).unwrap();
                Ok(FakeChild {
                    id: 1,
                    poll: Ok(true),
                    polled: checked.take(),
                    stopped: stopped.clone(),
                })
            },
            RestartPolicy {
                base_delay: Duration::from_secs(5),
                ..RestartPolicy::default()
            },
        );
        launches.recv_timeout(WAIT).unwrap();
        checks.recv_timeout(WAIT).unwrap();
        let start = Instant::now();
        watcher.shutdown();
        assert!(start.elapsed() < WAIT);
        assert!(launches.try_recv().is_err());
        assert!(stops.try_recv().is_err());
    }

    #[test]
    fn initial_and_failed_respawns_stop_at_the_budget() {
        let (launched, launches) = mpsc::channel();
        let watcher = SidecarWatch::<FakeChild>::start(
            move || {
                launched.send(()).unwrap();
                Err(io::ErrorKind::NotFound.into())
            },
            quick_policy(3),
        );
        for _ in 0..=3 {
            launches.recv_timeout(WAIT).unwrap();
        }
        // The launch closure is dropped only when its worker stops.
        assert_eq!(
            launches.recv_timeout(WAIT),
            Err(mpsc::RecvTimeoutError::Disconnected)
        );
        watcher.shutdown();
    }

    #[test]
    fn failed_poll_cannot_authorize_a_second_child() {
        let (checked, checks) = mpsc::channel();
        let (launched, launches) = mpsc::channel();
        let (stopped, stops) = mpsc::channel();
        let mut checked = Some(checked);
        let watcher = SidecarWatch::start(
            move || {
                launched.send(()).unwrap();
                Ok(FakeChild {
                    id: 1,
                    poll: Err(io::ErrorKind::PermissionDenied.into()),
                    polled: checked.take(),
                    stopped: stopped.clone(),
                })
            },
            quick_policy(2),
        );
        launches.recv_timeout(WAIT).unwrap();
        checks.recv_timeout(WAIT).unwrap();
        assert_eq!(
            launches.recv_timeout(WAIT),
            Err(mpsc::RecvTimeoutError::Disconnected)
        );
        watcher.shutdown();
        assert_eq!(stops.recv_timeout(WAIT).unwrap(), 1);
    }

    #[test]
    fn shutdown_reaps_a_replacement_that_was_already_spawning() {
        let (launched, launches) = mpsc::channel();
        let (release, released) = mpsc::channel();
        let (stopped, stops) = mpsc::channel();
        let mut id = 0;
        let watcher = Arc::new(SidecarWatch::start(
            move || {
                id += 1;
                launched.send(id).unwrap();
                if id == 2 {
                    released.recv_timeout(WAIT).unwrap();
                }
                Ok(FakeChild {
                    id,
                    poll: Ok(id == 1),
                    polled: None,
                    stopped: stopped.clone(),
                })
            },
            quick_policy(3),
        ));
        assert_eq!(launches.recv_timeout(WAIT).unwrap(), 1);
        assert_eq!(launches.recv_timeout(WAIT).unwrap(), 2);
        let (quitting, quit) = mpsc::channel();
        let stop = thread::spawn(move || {
            quitting.send(()).unwrap();
            watcher.shutdown();
        });
        quit.recv_timeout(WAIT).unwrap();
        release.send(()).unwrap();
        stop.join().unwrap();
        assert_eq!(stops.recv_timeout(WAIT).unwrap(), 2);
        assert!(launches.try_recv().is_err());
        assert!(stops.try_recv().is_err());
    }

    #[test]
    fn dropping_a_watch_reaps_the_owned_child_if_setup_unwinds() {
        let (stopped, stops) = mpsc::channel();
        let watcher = SidecarWatch::start(
            move || {
                Ok(FakeChild {
                    id: 1,
                    poll: Ok(false),
                    polled: None,
                    stopped: stopped.clone(),
                })
            },
            quick_policy(2),
        );
        drop(watcher);
        assert_eq!(stops.recv_timeout(WAIT).unwrap(), 1);
        assert!(stops.try_recv().is_err());
    }

    #[cfg(unix)]
    #[test]
    fn owned_child_shutdown_kills_and_reaps_a_real_process() {
        fn state_bounds<T: Send + Sync + 'static>() {}
        state_bounds::<SidecarWatch<Child>>();
        // Exercise the production Child implementation with a command that
        // cannot bind a port or touch the Work state.
        let mut child = std::process::Command::new("sleep")
            .arg("10")
            .spawn()
            .unwrap();
        child.stop_and_wait();
        assert!(child.try_wait().unwrap().is_some());
    }
}
