use g1_domain::{Action, Address, Card, IntegrationMs, Mode, Pin};
use g1_runtime::{Channel, Config, LinkState, Package, Phase, Request, Snapshot, Updates, start};
use std::{
    sync::Arc,
    time::{Duration, Instant},
};

fn wait(stream: &Updates, ready: impl Fn(&Snapshot) -> bool) -> Arc<Snapshot> {
    let start = Instant::now();
    let mut last = None;
    while start.elapsed() < Duration::from_secs(8) {
        if let Ok(view) = stream.try_recv() {
            if ready(&view) {
                return view;
            }
            last = Some(view);
        }
        std::thread::sleep(Duration::from_millis(3));
    }
    panic!(
        "worker did not reach requested state, latest {:?}",
        last.as_ref().map(|v| (&v.state, &v.update, v.logs.front()))
    );
}
fn phase(stream: &Updates, wanted: Phase) -> Arc<Snapshot> {
    wait(stream, |v| {
        v.update.as_ref().is_some_and(|u| u.phase == wanted)
    })
}
#[test]
fn switching_channel_invalidates_previous_view_even_with_identical_addresses() {
    let (remote, stream) = start(Config::default()).unwrap();
    let old = wait(&stream, Snapshot::online);
    remote
        .submit_from(&old, Request::Switch(Config::default()))
        .unwrap();
    let new = wait(&stream, |s| s.online() && s.public_key != old.public_key);
    assert_eq!(new.selected, old.selected);
    let target = old.selected.unwrap();
    assert!(
        remote
            .submit_from(&old, Request::Prepare(target, Package::Demo))
            .is_err()
    );
    remote
        .submit_from(&new, Request::Prepare(target, Package::Demo))
        .unwrap();
    phase(&stream, Phase::Verified);
}
#[test]
fn quit_interrupts_work_and_revokes_all_submission_handles() {
    let (remote, stream) = start(Config::default()).unwrap();
    let old = wait(&stream, Snapshot::online);
    let other = remote.clone();
    let _shutdown = remote.shutdown();
    assert!(other.submit_from(&old, Request::Refresh).is_err());
    let deadline = Instant::now() + Duration::from_secs(2);
    while !stream.is_closed() && Instant::now() < deadline {
        std::thread::sleep(Duration::from_millis(5));
    }
    assert!(stream.is_closed());
}
#[test]
fn selection_bindings_invalidate_delayed_clicks_and_led_toggles_accumulate() {
    let (remote, stream) = start(Config::default()).unwrap();
    let view = wait(&stream, Snapshot::online);
    assert_eq!(view.selected_module().unwrap().profile.card, Card::Light);
    let old = view.selected.unwrap();
    let io = view.modules[&Address::try_from(2).unwrap()].target;
    remote.submit(Request::Select(io)).unwrap();
    remote
        .submit(Request::Invoke(
            old,
            Action::SetIntegration(IntegrationMs::try_from(80).unwrap()),
        ))
        .unwrap();
    remote.submit(Request::ToggleGuide(io, 59)).unwrap();
    remote.submit(Request::ToggleGuide(io, 0)).unwrap();
    let view = wait(&stream, |s| {
        s.selected_module()
            .unwrap()
            .values
            .guides
            .is_some_and(|m| m.value.get() == (1 << 59) | 1)
    });
    assert!(view.logs.iter().any(|e| e.kind == "ERROR"));
    assert_eq!(
        view.modules[&old.addr]
            .values
            .exposure_ms
            .unwrap()
            .value
            .get(),
        20
    );
    remote
        .submit(Request::PullLow(io, Pin::try_from(2).unwrap()))
        .unwrap();
    wait(&stream, |s| {
        s.selected_module().unwrap().values.pins[2]
            .mode
            .unwrap()
            .value
            == Mode::OpenDrain
    });
    remote.stop_all();
    let stopped = wait(&stream, |s| {
        s.logs.iter().any(|e| e.kind == "STOP")
            && s.selected_module()
                .unwrap()
                .values
                .guides
                .unwrap()
                .value
                .get()
                == 0
    });
    assert_eq!(
        stopped.selected_module().unwrap().values.pins[2]
            .mode
            .unwrap()
            .value,
        Mode::HighImpedance
    );
}
#[test]
fn stop_barrier_pauses_ota_and_explicit_abort_restores_idle() {
    let (remote, stream) = start(Config::default()).unwrap();
    let t = wait(&stream, Snapshot::online).selected.unwrap();
    remote.submit(Request::Prepare(t, Package::Demo)).unwrap();
    phase(&stream, Phase::Verified);
    remote.submit(Request::Transfer(t)).unwrap();
    wait(&stream, |s| {
        s.update
            .as_ref()
            .is_some_and(|v| v.phase == Phase::Writing && v.acknowledged > 0)
    });
    remote.stop_all();
    let paused = phase(&stream, Phase::Paused);
    let done = paused.update.as_ref().unwrap().acknowledged;
    assert!(done > 0 && done < 32768);
    remote.submit(Request::Abort(t)).unwrap();
    let cancelled = phase(&stream, Phase::Aborted);
    assert_eq!(
        cancelled
            .selected_module()
            .unwrap()
            .device_update
            .unwrap()
            .candidate,
        0
    );
}
#[test]
fn progress_resume_and_confirmation_require_distinct_explicit_requests() {
    let (remote, stream) = start(Config::default()).unwrap();
    let t = wait(&stream, Snapshot::online).selected.unwrap();
    for request in [Request::Prepare(t, Package::Demo), Request::Transfer(t)] {
        remote.submit(request).unwrap();
    }
    phase(&stream, Phase::Writing);
    remote.submit(Request::Pause(t)).unwrap();
    let paused = phase(&stream, Phase::Paused);
    remote
        .submit_from(&paused, Request::Switch(Config::default()))
        .unwrap();
    let locked = wait(&stream, |s| {
        s.logs.front().is_some_and(|e| e.kind == "LOCK")
    });
    assert_eq!(locked.public_key, paused.public_key);
    assert_eq!(locked.update.as_ref().unwrap().phase, Phase::Paused);
    remote.submit(Request::Transfer(t)).unwrap();
    let ready = phase(&stream, Phase::Ready);
    assert_eq!(ready.update.as_ref().unwrap().acknowledged, 32768);
    assert_eq!(ready.selected_module().unwrap().profile.firmware, 1);
    remote.submit(Request::Boot(t)).unwrap();
    let trial = phase(&stream, Phase::Trial);
    let t2 = trial.selected.unwrap();
    assert_ne!(t.binding, t2.binding);
    assert_eq!(
        trial
            .selected_module()
            .unwrap()
            .device_update
            .unwrap()
            .confirmed,
        1
    );
    remote.submit(Request::Confirm(t)).unwrap();
    wait(&stream, |s| {
        s.logs.front().is_some_and(|r| r.kind == "ERROR")
    });
    remote.submit(Request::Confirm(t2)).unwrap();
    let confirmed = phase(&stream, Phase::Confirmed);
    assert_eq!(
        confirmed
            .selected_module()
            .unwrap()
            .device_update
            .unwrap()
            .confirmed,
        2
    );
}
#[test]
fn failed_physical_open_cannot_fall_back_to_virtual_data() {
    let (remote, stream) = start(Config {
        channel: Channel::Serial {
            path: "/nonexistent/g1/test/port".into(),
            baud: 1_000_000,
        },
        public_key: None,
    })
    .unwrap();
    let view = wait(&stream, |s| matches!(s.state, LinkState::Disconnected(_)));
    assert!(view.modules.is_empty() && !view.demo_enabled && !view.channel.simulated());
    remote.stop_all();
    let view = wait(&stream, |s| {
        s.logs.front().is_some_and(|r| r.kind == "STOP")
    });
    assert!(view.modules.is_empty());
}
