#![cfg(feature = "sim")]
use ed25519_dalek::{Signer, SigningKey};
use g1_device::{
    sim::Memory,
    update::{self, APP_START, Boot, Error, JOURNAL, PAGE, SLOT_STRIDE, Storage, Trust, Updater},
};
use g1_wire::ota::{BOARD_ID, CHUNK_SIZE, MAX_IMAGE, Manifest, Phase};
use sha2::{Digest, Sha256};

// Fresh keys only. An emulated factory record must pass the same verifier as production.
struct Rig {
    key: SigningKey,
    old: Vec<u8>,
    new: Vec<u8>,
}
impl Rig {
    fn new() -> Self {
        let mut seed = [0; 32];
        getrandom::fill(&mut seed).unwrap();
        Self {
            key: SigningKey::from_bytes(&seed),
            old: vec![0xb5; 701],
            new: (0..4567).map(|i| (i * 41 + 5) as u8).collect(),
        }
    }
    fn trust(&self) -> Trust {
        Trust::new(self.key.verifying_key().to_bytes()).unwrap()
    }
    fn manifest(&self, version: u32, data: &[u8]) -> Manifest {
        let mut m = Manifest::new(
            BOARD_ID,
            version,
            data.len() as u32,
            Sha256::digest(data).into(),
            [0; 64],
        );
        m.signature = self.key.sign(&m.signing_bytes()).to_bytes();
        m
    }
    fn memory(&self) -> Memory {
        Memory::with_factory(self.manifest(3, &self.old), &self.old)
    }
    fn load(&self, mem: &mut Memory) -> Updater {
        Updater::load(mem, self.trust()).unwrap()
    }
    fn upload(&self, mem: &mut Memory) -> update::Result<Updater> {
        let mut u = self.load(mem);
        u.begin(mem, self.manifest(4, &self.new))?;
        for (n, chunk) in self.new.chunks(CHUNK_SIZE).enumerate() {
            u.write(mem, (n * CHUNK_SIZE) as u32, chunk)?;
        }
        Ok(u)
    }
    fn ready(&self) -> Memory {
        let mut mem = self.memory();
        self.upload(&mut mem).unwrap().finish(&mut mem).unwrap();
        mem
    }
    fn assert_app(&self, m: &Memory, expected: &[u8]) {
        let app = &m.internal[APP_START as usize..][..MAX_IMAGE];
        assert_eq!(&app[..expected.len()], expected);
        assert!(app[expected.len()..].iter().all(|&v| v == 0xff));
        assert!(m.internal[..APP_START as usize].iter().all(|&v| v == 0xff));
    }
}
#[test]
fn authenticate_before_erase_and_never_allow_downgrade() {
    let rig = Rig::new();
    let mut mem = rig.memory();
    let mut u = rig.load(&mut mem);
    assert!(Trust::new([0; 32]).is_err());
    for (m, error) in [
        (rig.manifest(3, &rig.new), Error::Version),
        (rig.manifest(1, &rig.new), Error::Version),
        (rig.manifest(4, &[]), Error::Size),
        (rig.manifest(4, &vec![42; MAX_IMAGE + 1]), Error::Size),
        (Rig::new().manifest(4, &rig.new), Error::Signature),
        (
            Manifest {
                board_id: 0,
                ..rig.manifest(4, &rig.new)
            },
            Error::BadBoard,
        ),
        (
            Manifest {
                version: 9,
                ..rig.manifest(4, &rig.new)
            },
            Error::Signature,
        ),
    ] {
        assert_eq!(u.begin(&mut mem, m), Err(error));
    }
    mem.nor[0] ^= 1;
    assert_eq!(
        u.begin(&mut mem, rig.manifest(4, &rig.new)),
        Err(Error::Hash)
    );
    assert_eq!(mem.writes, 0);
}
#[test]
fn chunks_duplicate_resume_and_invalid_hash() {
    let rig = Rig::new();
    let mut mem = rig.memory();
    let mut u = rig.load(&mut mem);
    let m = rig.manifest(4, &rig.new);
    u.begin(&mut mem, m).unwrap();
    assert_eq!(u.confirm(&mut mem), Err(Error::WrongPhase));
    assert_eq!(u.write(&mut mem, 0, &[]), Err(Error::Size));
    assert_eq!(u.write(&mut mem, 0, &[1; 241]), Err(Error::Size));
    assert_eq!(u.write(&mut mem, 1, &[1]), Err(Error::Offset));
    assert_eq!(u.write(&mut mem, u32::MAX, &[1]), Err(Error::Offset));
    u.write(&mut mem, 0, &rig.new[..240]).unwrap();
    let before = mem.writes;
    u.begin(&mut mem, m).unwrap();
    assert_eq!(
        u.begin(&mut mem, rig.manifest(5, &rig.new)),
        Err(Error::Conflict)
    );
    u.write(&mut mem, 0, &rig.new[..240]).unwrap();
    assert_eq!(
        u.write(&mut mem, 200, &rig.new[200..250]),
        Err(Error::Offset)
    );
    assert_eq!(u.write(&mut mem, 70, &[0, 0, 0]), Err(Error::Conflict));
    assert_eq!(mem.writes, before);
    assert_eq!(u.finish(&mut mem), Err(Error::Size));
    assert_eq!(u.progress().next_offset, 240);
    u.abort(&mut mem).unwrap();
    let mut u = rig.upload(&mut mem).unwrap();
    mem.nor[SLOT_STRIDE as usize + 48] ^= 1;
    assert_eq!(u.finish(&mut mem), Err(Error::Hash));
    assert_eq!(update::boot(&mut mem, &rig.trust()), Ok(Boot::Confirmed(3)));
    rig.assert_app(&mem, &rig.old);
}
#[test]
fn every_interrupted_candidate_write_preserves_confirmed_slot() {
    let rig = Rig::new();
    let mut baseline = rig.memory();
    rig.upload(&mut baseline)
        .unwrap()
        .finish(&mut baseline)
        .unwrap();
    for cut in 0..baseline.writes {
        let mut m = rig.memory();
        m.cut = Some(cut);
        let result = rig.upload(&mut m).and_then(|mut u| u.finish(&mut m));
        assert_eq!(result, Err(Error::Io), "operation {cut}");
        assert_eq!(&m.nor[..rig.old.len()], &rig.old);
        assert_eq!(update::boot(&mut m, &rig.trust()), Ok(Boot::Confirmed(3)));
        assert_eq!(rig.load(&mut m).progress().phase, Phase::Idle);
        rig.assert_app(&m, &rig.old);
    }
}
#[test]
fn every_interrupted_install_is_restartable_and_trial_resets_revert() {
    let rig = Rig::new();
    let orig = rig.ready();
    let mut baseline = orig.clone();
    assert_eq!(
        update::boot(&mut baseline, &rig.trust()),
        Ok(Boot::Trial(4))
    );
    assert_eq!(
        baseline.writes - orig.writes,
        rig.new.len().div_ceil(PAGE) + 1
    );
    for cut in orig.writes..baseline.writes {
        let mut mem = orig.clone();
        mem.cut = Some(cut);
        assert_eq!(update::boot(&mut mem, &rig.trust()), Err(Error::Io));
        assert_eq!(update::boot(&mut mem, &rig.trust()), Ok(Boot::Trial(4)));
        rig.assert_app(&mem, &rig.new);
        assert_eq!(update::boot(&mut mem, &rig.trust()), Ok(Boot::Reverted(3)));
        rig.assert_app(&mem, &rig.old);
    }
    let mut reverted = baseline.clone();
    assert_eq!(
        update::boot(&mut reverted, &rig.trust()),
        Ok(Boot::Reverted(3))
    );
    for cut in baseline.writes..reverted.writes {
        let mut mem = baseline.clone();
        mem.cut = Some(cut);
        assert_eq!(update::boot(&mut mem, &rig.trust()), Err(Error::Io));
        assert_eq!(update::boot(&mut mem, &rig.trust()), Ok(Boot::Reverted(3)));
        rig.assert_app(&mem, &rig.old);
    }
}
#[test]
fn interrupted_commit_blocks_mutation_until_verified_boot() {
    let rig = Rig::new();
    let mut mem = rig.ready();
    assert_eq!(update::boot(&mut mem, &rig.trust()), Ok(Boot::Trial(4)));
    let mut u = rig.load(&mut mem);
    mem.cut = Some(mem.writes);
    assert_eq!(u.confirm(&mut mem), Err(Error::Io));
    assert!(u.faulted());
    assert_eq!(u.confirm(&mut mem), Err(Error::BootRequired));
    assert_eq!(update::boot(&mut mem, &rig.trust()), Ok(Boot::Reverted(3)));
    rig.assert_app(&mem, &rig.old);
}
#[test]
fn confirmed_image_has_new_floor_and_survives_a_second_rotation() {
    let rig = Rig::new();
    let mut mem = rig.ready();
    update::boot(&mut mem, &rig.trust()).unwrap();
    let mut u = rig.load(&mut mem);
    u.confirm(&mut mem).unwrap();
    assert_eq!(u.progress().confirmed, 4);
    assert_eq!(
        u.begin(&mut mem, rig.manifest(3, &rig.old)),
        Err(Error::Version)
    );
    mem.internal[APP_START as usize + 7] ^= 1;
    assert!(matches!(
        Updater::load(&mut mem, rig.trust()),
        Err(Error::BootRequired)
    ));
    assert_eq!(update::boot(&mut mem, &rig.trust()), Ok(Boot::Confirmed(4)));
    rig.assert_app(&mem, &rig.new);
    let mut u = rig.load(&mut mem);
    u.begin(&mut mem, rig.manifest(5, &rig.old)).unwrap();
    for (i, c) in rig.old.chunks(200).enumerate() {
        u.write(&mut mem, i as u32 * 200, c).unwrap();
    }
    u.finish(&mut mem).unwrap();
    assert_eq!(update::boot(&mut mem, &rig.trust()), Ok(Boot::Trial(5)));
    rig.assert_app(&mem, &rig.old);
    assert_eq!(update::boot(&mut mem, &rig.trust()), Ok(Boot::Reverted(4)));
    rig.assert_app(&mem, &rig.new);
}
#[test]
fn corrupted_image_or_missing_journal_is_never_executed() {
    let rig = Rig::new();
    let mut m = rig.ready();
    m.nor[SLOT_STRIDE as usize + 42] ^= 1;
    assert_eq!(update::boot(&mut m, &rig.trust()), Ok(Boot::Reverted(3)));
    m.internal[APP_START as usize] ^= 1;
    m.nor[0] ^= 1;
    assert_eq!(update::boot(&mut m, &rig.trust()), Err(Error::Hash));
    for offset in JOURNAL {
        m.internal[offset as usize] ^= 1;
    }
    assert_eq!(
        update::boot(&mut m, &rig.trust()),
        Err(Error::InvalidJournal)
    );
    assert_eq!(m.replace_page(0, &[0; PAGE]), Err(Error::Io));
}
#[test]
fn acked_version_floor_survives_single_page_damage_or_a_torn_mirror() {
    let rig = Rig::new();
    let mut mem = rig.ready();
    update::boot(&mut mem, &rig.trust()).unwrap();
    let mut cut = mem.clone();
    cut.cut = Some(cut.writes + 1);
    assert_eq!(rig.load(&mut cut).confirm(&mut cut), Err(Error::Io));
    assert_eq!(update::boot(&mut cut, &rig.trust()), Ok(Boot::Confirmed(4)));
    rig.load(&mut mem).confirm(&mut mem).unwrap();
    for offset in JOURNAL {
        let mut copy = mem.clone();
        copy.internal[offset as usize] ^= 1;
        assert_eq!(
            update::boot(&mut copy, &rig.trust()),
            Ok(Boot::Confirmed(4))
        );
        let mut up = rig.load(&mut copy);
        assert_eq!(
            up.begin(&mut copy, rig.manifest(3, &rig.old)),
            Err(Error::Version)
        );
    }
}

#[test]
fn trial_confirmation_must_arrive_before_the_thirty_second_deadline() {
    use g1_device::node::{Identity, Node};
    use g1_wire::{Frame, Header, Kind, Status, opcode::OTA_CONFIRM};
    let rig = Rig::new();
    let mut trial = rig.ready();
    assert_eq!(update::boot(&mut trial, &rig.trust()), Ok(Boot::Trial(4)));
    let req = Frame::new(
        Header {
            kind: Kind::Request,
            flags: 0,
            hops: 4,
            src: 1,
            dst: 1,
            session: 8,
            topology_rev: 1,
            binding: 2,
            seq: 1,
            endpoint: 0,
            opcode: OTA_CONFIRM,
        },
        &[],
    )
    .unwrap();
    let start = 170;
    for (elapsed, status, boot) in [
        (29_999, Status::Ok, Boot::Confirmed(4)),
        (30_000, Status::Busy, Boot::Reverted(3)),
    ] {
        let mut mem = trial.clone();
        let id = Identity::new(1, 2, 8, 1, [9; 16]).unwrap();
        let mut node = Node::base(id, 4, Some(rig.load(&mut mem)), start);
        assert!(!node.normal());
        let response = node.exchange(&mut mem, &req, start + elapsed).unwrap();
        assert_eq!(&response.body()[..2], &(status as u16).to_le_bytes());
        node.tick(start + 90_000);
        assert_eq!(node.reset_requested(), elapsed >= 30_000);
        assert_eq!(update::boot(&mut mem, &rig.trust()), Ok(boot));
    }
}

fn control_node(updater: Updater) -> g1_device::node::Node {
    use g1_device::{
        identity::BaseId,
        node::{Identity, Node},
    };
    let id = Identity::new(1, 2, 8, 1, [9; 16]).unwrap();
    Node::base(id, updater.progress().running, Some(updater), 0)
        .with_base_id(BaseId::Eeprom([9; 16]))
        .unwrap()
}
fn control_frame(seq: u32, op: u16, body: &[u8]) -> g1_wire::Frame {
    use g1_wire::{Frame, Header, Kind, opcode::CALL};
    Frame::new(
        Header {
            kind: Kind::Request,
            flags: 0,
            hops: 4,
            src: 1,
            dst: 1,
            session: 8,
            topology_rev: 1,
            binding: 2,
            seq,
            endpoint: u16::from(op == CALL),
            opcode: op,
        },
        body,
    )
    .unwrap()
}
fn run_control(
    node: &mut g1_device::node::Node,
    mem: &mut Memory,
    req: &g1_wire::Frame,
) -> g1_wire::Status {
    let reply = node.exchange(mem, req, u64::from(req.header.seq)).unwrap();
    g1_wire::Status::try_from(u16::from_le_bytes(reply.body()[..2].try_into().unwrap())).unwrap()
}

#[test]
fn non_storage_fault_blocks_install_and_confirm_but_does_not_trap_upgrade_or_trial() {
    use g1_device::node::OtaWork;
    use g1_wire::{Status, opcode::*};
    let rig = Rig::new();
    for phase in [Phase::Receiving, Phase::Ready, Phase::Trial] {
        let mut mem = rig.memory();
        let mut updater = rig.upload(&mut mem).unwrap();
        if phase != Phase::Receiving {
            updater.finish(&mut mem).unwrap();
            if phase == Phase::Trial {
                assert_eq!(update::boot(&mut mem, &rig.trust()), Ok(Boot::Trial(4)));
                updater = rig.load(&mut mem);
            }
        }
        let mut n = control_node(updater);
        n.observe_interlocks(false, false, false);
        let old = n.fault_bits();
        let writes = mem.writes;
        // 对同一控制器，接受试运行与撤回试运行共用 OTA_REBOOT 操作码。
        let denied = control_frame(
            1,
            match phase {
                Phase::Receiving => OTA_FINISH,
                Phase::Ready => OTA_REBOOT,
                Phase::Trial => OTA_CONFIRM,
                _ => unreachable!(),
            },
            &[],
        );
        if phase == Phase::Ready {
            assert_eq!(n.ota_work(&denied), Some(OtaWork::StartTrial));
        }
        assert_eq!(run_control(&mut n, &mut mem, &denied), Status::Inhibited);
        assert_eq!(mem.writes, writes);
        assert_eq!(n.progress().unwrap().phase, phase);
        assert!(!n.reset_requested());
        let exit = control_frame(
            2,
            if phase == Phase::Trial {
                OTA_REBOOT
            } else {
                OTA_ABORT
            },
            &[],
        );
        assert_eq!(n.ota_work(&exit), Some(OtaWork::Retreat));
        assert!(!n.needs_maintenance(&exit));
        assert_eq!(run_control(&mut n, &mut mem, &exit), Status::Ok);
        assert_eq!(n.fault_bits(), old);
        assert!(!n.permitted());
        assert_eq!(n.reset_requested(), phase == Phase::Trial);
        if phase == Phase::Trial {
            assert_eq!(update::boot(&mut mem, &rig.trust()), Ok(Boot::Reverted(3)));
        } else {
            assert_eq!(n.progress().unwrap().phase, Phase::Idle);
            assert_eq!(mem.writes, writes + usize::from(phase == Phase::Ready));
            assert_eq!(update::boot(&mut mem, &rig.trust()), Ok(Boot::Confirmed(3)));
        }
        rig.assert_app(&mem, &rig.old);
    }
}

#[test]
fn hardware_clear_only_applies_to_idle_known_root_with_recovered_clearable_faults() {
    use g1_wire::{Status, fault::*, opcode::CALL};
    let rig = Rig::new();
    let clear = control_frame(1, CALL, &[3, 0]);
    for phase in [Phase::Idle, Phase::Receiving, Phase::Ready, Phase::Trial] {
        let mut mem = rig.memory();
        let mut updater = rig.load(&mut mem);
        if phase != Phase::Idle {
            updater = rig.upload(&mut mem).unwrap();
            if phase != Phase::Receiving {
                updater.finish(&mut mem).unwrap();
                if phase == Phase::Trial {
                    update::boot(&mut mem, &rig.trust()).unwrap();
                    updater = rig.load(&mut mem);
                }
            }
        }
        let mut n = control_node(updater);
        n.observe_interlocks(true, false, false);
        n.observe_interlocks(true, true, true);
        assert_eq!(n.fault_bits(), BOARD_FAULT | UNHEALTHY);
        assert_eq!(n.can_clear_latch(&clear), phase == Phase::Idle);
        let result = run_control(&mut n, &mut mem, &clear);
        assert_eq!(
            result,
            if phase == Phase::Idle {
                Status::Ok
            } else {
                Status::Inhibited
            }
        );
        assert_eq!(n.fault_bits() == 0, phase == Phase::Idle);
        assert!(!n.can_clear_latch(&clear));
    }
    let mut mem = rig.memory();
    let mut n = control_node(rig.load(&mut mem));
    n.observe_interlocks(false, true, false);
    n.observe_interlocks(true, true, true);
    assert!(!n.can_clear_latch(&clear));
    assert_eq!(run_control(&mut n, &mut mem, &clear), Status::Inhibited);
    assert_ne!(n.fault_bits() & STOPPED, 0);
}

#[test]
fn busy_refusal_is_definitive_even_if_old_write_is_presented_after_recovery() {
    use g1_wire::{Status, opcode::OTA_BEGIN};
    let rig = Rig::new();
    let mut mem = rig.memory();
    let mut n = control_node(rig.load(&mut mem));
    let manifest = rig.manifest(4, &rig.new).encode();
    let begin = control_frame(1, OTA_BEGIN, &manifest);
    assert!(n.needs_maintenance(&begin));
    let denied = n.reject_control(&begin, Status::Busy).unwrap();
    assert_eq!(n.seq_floor(), 1);
    assert!(!n.needs_maintenance(&begin));
    assert_eq!(n.exchange(&mut mem, &begin, 2), Some(denied));
    assert_eq!(n.progress().unwrap().phase, Phase::Idle);
    let next = control_frame(2, OTA_BEGIN, &manifest);
    assert_eq!(run_control(&mut n, &mut mem, &next), Status::Ok);
    assert_eq!(n.progress().unwrap().phase, Phase::Receiving);
}

#[test]
fn late_fault_between_image_check_and_journal_commit_cannot_promote_a_candidate() {
    use g1_wire::{Status, opcode::*};
    let rig = Rig::new();
    for trial in [false, true] {
        let mut mem = rig.memory();
        let mut u = rig.upload(&mut mem).unwrap();
        if trial {
            u.finish(&mut mem).unwrap();
            assert_eq!(update::boot(&mut mem, &rig.trust()), Ok(Boot::Trial(4)));
            u = rig.load(&mut mem);
        }
        let mut n = control_node(u);
        assert_eq!(n.fault_bits(), 0);
        // 模拟入口检查已通过、哈希验证完成、落笔前硬件状态刚刚失效。
        mem.promotion_allowed = false;
        let writes = mem.writes;
        let commit = control_frame(1, if trial { OTA_CONFIRM } else { OTA_FINISH }, &[]);
        assert_eq!(run_control(&mut n, &mut mem, &commit), Status::Inhibited);
        assert_ne!(n.fault_bits(), 0);
        assert_eq!(mem.writes, writes);
        assert_eq!(n.progress().unwrap().confirmed, 3);
        let retreat = control_frame(2, if trial { OTA_REBOOT } else { OTA_ABORT }, &[]);
        assert_eq!(run_control(&mut n, &mut mem, &retreat), Status::Ok);
        let boot = update::boot(&mut mem, &rig.trust()).unwrap();
        assert_eq!(
            boot,
            if trial {
                Boot::Reverted(3)
            } else {
                Boot::Confirmed(3)
            }
        );
        rig.assert_app(&mem, &rig.old);
    }
}
