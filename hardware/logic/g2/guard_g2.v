`timescale 1ns/1ps
// G2 interlock for the 12 MHz EF2L15. No external configuration flash, SB_IO
// primitives or MCU clock. FIT_POWER=0 is the only default. FIT_POWER=1 is
// for an isolated, current-limited power fixture after electrical sign-off.
// A receiving board boots via the autonomous, one-hot pilot/ROLE latch. This
// FPGA CANNOT connect a receiver. RX_KILL can only reset an existing latch.
`default_nettype none
module guard_g2 #(
    parameter integer FIT_POWER = 0,
    parameter integer TICKS_PER_MS = 12000
)(
    input wire clk, sck, sel_n, mosi,
    output wire miso, guard_ready_n,
    input wire reset_ok, stop_ok, arm, main_good, fault_n, root_n, pd_ok,
    input wire card_health, id_ok, f3_ok, f5_ok, event_local,
    input wire [3:0] detect_n, selected, aux_fault_n, aux_dry, main_dry, role_ok, main_fault_n,
    output wire [3:0] rx_kill, export_main, export_aux, transmit, receive_n, connect_side,
    output wire enable3, enable5, release_card, permit_out, sync_local, trig_local,
    inout wire [3:0] run_pin, health_pin, sync_pin, trig_pin, event_pin
);
    // Tri-states occur only on real package pads. The core reads the actual
    // pad voltages and never treats the data it drives as sensor feedback.
    wire [3:0] down, up, trigger_out;
    wire miso_d, miso_oe, run_d, health_d, event_d;
    assign miso = miso_oe ? miso_d : 1'bz;
    genvar p;
    generate for (p=0; p<4; p=p+1) begin: PAD
        assign run_pin[p]    = down[p] ? run_d          : 1'bz;
        assign sync_pin[p]   = down[p] ? sync_local     : 1'bz;
        assign trig_pin[p]   = down[p] ? trigger_out[p] : 1'bz;
        assign health_pin[p] = up[p]   ? health_d       : 1'bz;
        assign event_pin[p]  = up[p]   ? event_d        : 1'bz;
    end endgenerate
    guard_g2_core #(.FIT_POWER(FIT_POWER), .TICKS_PER_MS(TICKS_PER_MS)) u (
        .clk(clk), .sck(sck), .sel_n(sel_n), .mosi(mosi), .miso_d(miso_d), .miso_oe(miso_oe),
        .guard_ready_n(guard_ready_n), .reset_ok(reset_ok), .stop_ok(stop_ok), .arm(arm),
        .main_good(main_good), .fault_n(fault_n), .root_n(root_n), .pd_ok(pd_ok),
        .card_health(card_health), .id_ok(id_ok), .f3_ok(f3_ok), .f5_ok(f5_ok), .event_local(event_local),
        .detect_n(detect_n), .selected(selected), .aux_fault_n(aux_fault_n), .aux_dry(aux_dry),
        .main_dry(main_dry), .role_ok(role_ok), .main_fault_n(main_fault_n),
        .rx_kill(rx_kill), .export_main(export_main), .export_aux(export_aux), .transmit(transmit),
        .receive_n(receive_n), .connect_side(connect_side), .enable3(enable3), .enable5(enable5),
        .release_card(release_card), .permit_out(permit_out), .sync_local(sync_local), .trig_local(trig_local),
        .run_i(run_pin), .health_i(health_pin), .sync_i(sync_pin), .trig_i(trig_pin), .event_i(event_pin),
        .down(down), .up(up), .trigger_out(trigger_out), .run_d(run_d), .health_d(health_d), .event_d(event_d)
    );
endmodule

// SPI mode 0, MSB first, <=500 kHz. Use 2 us CS setup, hold and high time.
// Exactly 96 bits per CS. Replies describe the snapshot BEFORE this request.
// Bytes, high nibble first. Port bits 0..3 are N,E,S,W respectively.
// MOSI  A6 CTL AUX|MAIN TREE|LISTEN TX|PROVE TRIG_MASK|ACK 00 00 PAGE SEQ ~SEQ CRC
// CTL   b0 F3, b1 F5, b2 RELEASE, b3 RUN, b4 PERMIT, b5 CLEAR, b6 SYNC, b7 TRIG.
//       SYNC and TRIG are one-shot rising edges, root only. TRIG_MASK selects
//       downstream targets on each board. PROVE is the MCU's one-shot assertion
//       that a fresh IDQ read and budget check succeeded on this pilot, never
//       an identity read by the FPGA. Never reuse an ID after a source cut.
//       CLEAR is a dedicated disarmed frame with CTL=20h and all other fields
//       except SEQ, ~SEQ, CRC zero. ACK clears only expressly disabled edges.
//       RX_KILL is a distinct disarmed, all-off command: bytes 6..8 = D7 4B
//       {~owner,owner}, all earlier payload bytes zero. No software undo.
// MISO  6A STATUS PARENT|PRESENT ROLE|QUALIFIED AUX_EN|MAIN_EN AUX_FAULT|MAIN_FAULT
//       DET_LOSS|LINK_FAULT AUX_DRY|MAIN_DRY PROVEN|HEALTH FLAGS ECHO CRC
//       PAGE=01 selects a single alternate snapshot in the following transfer:
//       6B with bytes 7..8 replaced by ms modulo 256 and event count modulo 256.
//       PAGE=02 selects 6C. Byte 7 b7..0: extension ready, sampled PWR_FAULT_N,
//       any lost source, any refused source, lost source mask. Byte 8 is
//       REFUSED|MAIN_WET. MAIN_WET means DRY cleared, not a voltage measurement.
//       Both power masks also contribute to LINK_FAULT. PAGE=03 is reserved.
// Read-only diagnostic request A7 00 00 00 00 00 00 00 03 00 FF CRC.
// It selects the first-cut record for the next transfer, including after a
// global trip. No sequence consumption, output control or lease renewal.
// Reply 6D REASON TIME[31:0] AUX|MAIN AFFECTED|OWNER LAST_SEQ FLAGS ECHO CRC.
// REASON b7..0 valid, expired lease, global path/command fault, expansion,
// pilot fault, main fault, detach, link/timeout. Several bits may be set.
// TIME = {18-bit ms modulo 262144, 14-bit clock within ms}, big endian.
// Captured at the first observed interlock loss on a commanded path. It
// records digital causes, not contact timing or measured current. The
// frozen bytes 1..8 survive port ACK and clear on reset or disarmed CLEAR.
// FLAGS and ECHO remain live. Repeat the query to read while stopped.
// STATUS b7..0 lease, root, running, permit, card health, STOP_OK, global fault, bus OK.
// FLAGS  b7..0 FIT_POWER, parent RUN, rearm required, local and four child EVENT latches.
// CRC-8 polynomial 07, init 00, over bytes 0..10. ECHO is the last consumed SEQ.
// An explicit refusal of a supply request consumes SEQ and allows PAGE selection
// only. It cannot change the plan, extend the lease, or grant RUN or PERMIT.
// Keep renewing a safe local / parent-only plan while investigating a loss.
// Arm with two sequential all-zero payloads. Clear, then prime again after global
// faults. G1 64-bit traffic is deliberately rejected. An EN readback is a logic
// request only: check actual voltage and current with the separate rail monitors.
// To add a load, wait for QUALIFIED (>=20 ms double DRY and ROLE low), assert AUX
// alone, wait for QUALIFIED again (>=5 ms valid ROLE with wet pilot and dry
// MAIN), read IDQ, assert PROVE once, then request MAIN in the next frame.
// Keep the pilot on until removing both rails. One branch can be starting at
// a time. The 240 tick start timeout is independent of the 300 ms SPI lease.
// After a loss, omit the affected bit from all masks, drop RUN and ARM, ACK
// it in a separate frame, then repeat qualification. Extension faults require
// a full frame of stable PWR_FAULT_N before ACK. Run and grant requests
// cannot resume merely by restoring a physical input that was revoked.
module guard_g2_core #(
    parameter integer FIT_POWER = 0,
    parameter integer TICKS_PER_MS = 12000
)(
    input wire clk, sck, sel_n, mosi,
    output wire miso_d, miso_oe, guard_ready_n,
    input wire reset_ok, stop_ok, arm, main_good, fault_n, root_n, pd_ok,
    input wire card_health, id_ok, f3_ok, f5_ok, event_local,
    input wire [3:0] detect_n, selected, aux_fault_n, aux_dry, main_dry, role_ok, main_fault_n,
    output wire [3:0] rx_kill, export_main, export_aux, transmit, receive_n, connect_side,
    output wire enable3, enable5, release_card, permit_out, sync_local, trig_local,
    input wire [3:0] run_i, health_i, sync_i, trig_i, event_i,
    output wire [3:0] down, up, trigger_out,
    output wire run_d, health_d, event_d
);
    localparam [21:0] LEASE_TICKS = 300 * TICKS_PER_MS;
    function automatic [7:0] crc_bit;
        input [7:0] c;
        input d;
        begin crc_bit = {c[6:0],1'b0} ^ ({8{c[7]^d}} & 8'h07); end
    endfunction
    function automatic single;
        input [3:0] v;
        begin single = v==1 || v==2 || v==4 || v==8; end
    endfunction

    // Only external reset and eight clean clocks release the output buffers.
    // No SPI, cold-start role, lock, pilot or downstream feedback dependency.
    (* async_reg = "true" *) reg [7:0] boot=0;
    always @(posedge clk or negedge reset_ok)
        if(!reset_ok) boot<=0;
        else boot<={boot[6:0],1'b1};
    assign guard_ready_n = !reset_ok || !boot[7];
    reg [13:0] divider=0;
    reg [17:0] ms=0;
    wire millisecond = divider==TICKS_PER_MS-1;
    always @(posedge clk) begin
        if(guard_ready_n) begin divider<=0; ms<=0; end
        else if(millisecond) begin divider<=0; ms<=ms+1'b1; end
        else divider<=divider+1'b1;
    end

    // Data/status synchronizers. Fast inhibit paths additionally use raw pins.
    (* async_reg = "true" *) reg [2:0] ck=0, cs=7;
    (* async_reg = "true" *) reg [1:0] din=0;
    (* async_reg = "true" *) reg [39:0] meta=0, sampled=0;
    (* async_reg = "true" *) reg [11:0] side_m=0, side_s=0;
    always @(posedge clk) begin
        ck <= {ck[1:0],sck};
        cs <= {cs[1:0],sel_n};
        din <= {din[0],mosi};
        meta <= {role_ok,main_fault_n,reset_ok,stop_ok,arm,main_good,fault_n,root_n,pd_ok,card_health,
                 id_ok,f3_ok,f5_ok,event_local,~detect_n,selected,aux_fault_n,aux_dry,main_dry};
        sampled <= meta;
        side_m <= {run_i,health_i,event_i};
        side_s <= side_m;
    end
    wire [3:0] role_s=sampled[39:36], attached=sampled[19:16], parent=sampled[15:12];
    wire [3:0] pilot_dry_s=sampled[7:4], dry_s=sampled[3:0];
    wire root=!sampled[26];
    wire [3:0] rx_ok=role_ok & ~detect_n & ~main_dry & ~aux_dry & main_fault_n & aux_fault_n;
    wire [3:0] rx_ok_s=role_s & attached & ~dry_s & ~pilot_dry_s & sampled[35:32] & sampled[11:8];
    wire bus_ok = sampled[28] && (root ? parent==0 && sampled[25] :
                                  single(parent) && !(|(parent & ~rx_ok_s)));
    // PWR_FAULT_N reports the outgoing EXT path, not the local supply.
    // STOP, MAIN_GOOD and the selected parent remain unconditional interlocks.
    wire base_ok = sampled[31] && sampled[30] && (&sampled[23:21]) && bus_ok;
    wire raw_base = !guard_ready_n && stop_ok && main_good && id_ok && f3_ok && f5_ok &&
                    (root_n ? single(selected) && !(|(selected & ~rx_ok)) : pd_ok && selected==0);

    // Avoid decoding a changing multi-bit timer on live asynchronous gates.
    // The one-bit lease flag is maintained with the counter and proven below.
    reg [21:0] lease=0;
    reg leased=0;
    reg [1:0] primed=0;
    reg [7:0] ctl=0, echo=0;
    reg [3:0] owner=0, killed=0;
    reg root_owner=0, fault=0;
    reg [1:0] page=0;
    reg [3:0] aux_cmd=0, out_cmd=0, proven=0, tree=0, listen=0, tx=0, targets=0;
    wire [3:0] used=aux_cmd | out_cmd | tree | listen | tx;
    wire active=|{used,ctl[4:0]};
    wire same_owner = selected==owner && root_n!=root_owner;
    wire raw_path = raw_base && same_owner && (!ctl[2] || card_health);
    wire sample_path = base_ok && owner==parent && root_owner==root && (!ctl[2] || sampled[24]);
    (* async_reg = "true" *) reg [1:0] path_history=0;
    always @(posedge clk or negedge raw_path)
        if(!raw_path) path_history<=0;
        else path_history<={path_history[0],1'b1};
    wire path_ok = raw_path && path_history[1] && sample_path && !killed;
    wire live = path_ok && leased && primed==2 && !fault;
    wire global_trip = (active && !path_ok) || lease==1;
    assign rx_kill = FIT_POWER && !guard_ready_n ? killed : 4'b0;

    // RX and TX share the clock only through synchronized SPI edges. Ignore a
    // partial frame already in progress at power-up. Saturate on excess clocks.
    reg [95:0] request=0;
    reg [87:0] response=0;
    reg [7:0] crc_in=0, crc_out=0;
    reg [6:0] nbits=0;
    reg framing=0;
    wire begin_frame = cs[2] && !cs[1];
    wire end_frame = !cs[2] && cs[1] && framing;
    // Asynchronous veto, synchronized release. A transient invalidates both
    // an in-flight source transaction and the dry/ROLE dwell for every edge.
    (* async_reg = "true" *) reg [1:0] ext_sync=0;
    reg frame_ext=0;
    wire ext_ready = fault_n && sampled[27] && ext_sync[1] && !guard_ready_n;
    wire ext_frame = ext_ready && frame_ext;
    always @(posedge clk or negedge fault_n)
        if(!fault_n) begin ext_sync<=0; frame_ext<=0; end
        else if(guard_ready_n) begin ext_sync<=0; frame_ext<=0; end
        else begin
            ext_sync<={ext_sync[0],1'b1};
            if(begin_frame) frame_ext<=ext_ready;
            else if(end_frame) frame_ext<=0;
        end
    // A fresh command must observe the same safe path from CS assertion
    // through commit, even if the board had no outputs active at the time.
    reg frame_path=0, frame_disarmed=0;
    (* async_reg = "true" *) reg [1:0] disarm_sync=0;
    always @(posedge clk or negedge raw_path)
        if(!raw_path) frame_path<=0;
        else if(begin_frame) frame_path<=path_history[1];
        else if(end_frame) frame_path<=0;
    always @(posedge clk or posedge arm)
        if(arm) begin disarm_sync<=0; frame_disarmed<=0; end
        else begin
            disarm_sync<={disarm_sync[0],1'b1};
            if(begin_frame) frame_disarmed<=disarm_sync[1];
            else if(end_frame) frame_disarmed<=0;
        end
    wire rising = !cs[1] && ck[1] && !ck[2];
    wire falling = !cs[1] && !ck[1] && ck[2];
    wire [7:0] crc_next=crc_bit(crc_out,response[87]);
    wire [87:0] reply;
    assign miso_d=response[87];
    assign miso_oe=!sel_n && !guard_ready_n;
    always @(posedge clk) begin
        if(guard_ready_n) framing<=0;
        else if(begin_frame) begin
            framing<=1; response<=reply; request<=0; nbits<=0; crc_in<=0; crc_out<=0;
        end else if(end_frame) framing<=0;
        else if(framing && rising) begin
            if(nbits<96) request<={request[94:0],din[1]};
            if(nbits<88) crc_in<=crc_bit(crc_in,din[1]);
            if(nbits<97) nbits<=nbits+1'b1;
        end else if(framing && falling) begin
            crc_out<=crc_next;
            if(nbits==88) response<={crc_next,80'b0};
            else response<={response[86:0],1'b0};
        end
    end

    // One edge can be in discovery or soft start. The timeout does not reload
    // on lease renewals. A wet MAIN before authorization is a live-contact fault.
    reg [7:0] wait_ms=0;
    reg wait_expired=0;
    reg [3:0] main_seen=0, role_seen=0;
    wire [3:0] aux_lost, main_lost, det_lost, link_lost, qualified, qualified_start;
    wire [3:0] ext_lost;
    reg [3:0] refused=0;
    wire [3:0] source_blocked=ext_lost | refused;
    wire [3:0] source_cut=aux_cmd & {4{!ext_ready}};
    wire [3:0] waiting=aux_cmd & ~main_seen;
    wire [3:0] timed_out=waiting & {4{wait_expired}};
    wire [3:0] link_bad=timed_out | (aux_cmd & ~out_cmd & ~main_dry) |
                        (((role_seen & aux_cmd) | proven | out_cmd) & (~role_ok | aux_dry)) |
                        (main_seen & out_cmd & main_dry);
    wire [3:0] gone=used & detect_n;
    wire [3:0] edge_blocked=aux_lost | main_lost | det_lost | link_lost;
    wire [3:0] blocked=edge_blocked | (source_blocked & ~owner);
    wire [3:0] allowed=~(blocked | detect_n | link_bad | source_cut) & aux_fault_n & main_fault_n;
    wire [3:0] ready_main=out_cmd & main_seen & allowed;
    wire [3:0] ack;
    always @(posedge clk) begin
        if(guard_ready_n || !(|(waiting & ~blocked))) begin wait_ms<=0; wait_expired<=0; end
        else if(millisecond && !wait_expired) begin wait_ms<=wait_ms+1'b1; wait_expired<=wait_ms==239; end
        if(!live) begin main_seen<=0; role_seen<=0; end
        else begin
            main_seen<=out_cmd & (main_seen | ~dry_s);
            role_seen<=aux_cmd & (role_seen | qualified);
        end
    end

    // Dry and ROLE dwell share a counter, never credit time across a mode
    // transition. The extra tick accounts for an arbitrary prescaler phase.
    // Asynchronous removal clears eligibility even between sample clocks.
    reg [3:0] prior_aux=0;
    always @(posedge clk) prior_aux<=aux_cmd;
    genvar i;
    generate for(i=0; i<4; i=i+1) begin: EDGE
        wire clear=guard_ready_n || ack[i];
        g2_sticky a(clk,aux_fault_n[i],clear,aux_lost[i]);
        g2_sticky m(clk,main_fault_n[i],clear,main_lost[i]);
        g2_sticky d(clk,!gone[i],clear,det_lost[i]);
        g2_sticky l(clk,!link_bad[i],clear,link_lost[i]);
        g2_sticky x(clk,!source_cut[i],clear,ext_lost[i]);
        wire eligible=(!FIT_POWER || ext_ready) && allowed[i] && main_dry[i] && !out_cmd[i] && !guard_ready_n &&
                      (aux_cmd[i] ? (role_ok[i] && !aux_dry[i]) : (!role_ok[i] && aux_dry[i]));
        (* async_reg = "true" *) reg [1:0] good=0;
        reg started=0;
        reg [4:0] age=0;
        always @(posedge clk or negedge eligible)
            if(!eligible) begin good<=0; started<=0; end
            else begin
                good<={good[0],1'b1};
                if(begin_frame) started<=qualified[i];
                else if(end_frame) started<=0;
            end
        assign qualified_start[i]=started;
        always @(posedge clk) begin
            if(!good[1] || prior_aux[i]!=aux_cmd[i]) age<=0;
            else if(millisecond && age<21) age<=age+1'b1;
        end
        assign qualified[i]=eligible && good[1] && prior_aux[i]==aux_cmd[i] &&
                            (aux_cmd[i] ? age>=6 : age==21);
`ifdef G2_CLOCKED
        reg f_edge_valid=0;
        always @(posedge clk) begin
            f_edge_valid<=1;
            assert(age<=21);
            if(qualified[i]) assert(eligible && good[1] && (aux_cmd[i] ? age>=6 : age==21));
            if(f_edge_valid) begin
                if(!$past(eligible)) assert(!good[1] && !started);
                if($past(!good[1] || prior_aux[i]!=aux_cmd[i])) assert(age==0);
                else if($past(millisecond && age<21)) assert(age==$past(age)+1'b1);
                else assert(age==$past(age));
            end
        end
`endif
    end endgenerate

    // A bad branch is held off independently. A new lease or a bouncing plug
    // cannot unmask a latched edge. Other healthy power paths can stay live.
    assign export_aux=FIT_POWER ? aux_cmd & ~selected & allowed & {4{live && ext_ready}} : 0;
    assign export_main=FIT_POWER ? out_cmd & export_aux & role_ok & ~aux_dry & proven : 0;
    assign transmit=tx & allowed & {4{live}};
    assign receive_n=~(listen & allowed & {4{live}});
    assign connect_side=tree & allowed & {4{live}};
    assign enable3=live && ctl[0];
    assign enable5=FIT_POWER && enable3 && ctl[1];
    assign release_card=enable3 && ctl[2] && card_health && sampled[24];
    assign down=connect_side & ~owner;
    assign up=connect_side & owner;

    // HEALTH propagates up without depending on RUN. On loss, RUN must go
    // through a disarmed request and a fresh grant. A failed link cannot make
    // a running tree healthy merely by dropping out of the sideband mask.
    wire [3:0] children=tree & ~owner;
    wire children_up=!(|(children & ~(health_i & side_s[7:4] & allowed)));
    wire parent_run=root_owner || |(up & run_i & side_s[11:8]);
    // A powered child can fail before the MCU has admitted it to TREE.
    // Consume RUN in that case too, without tearing down the upstream link.
    wire source_broken=|(source_cut | (aux_cmd & source_blocked));
    wire run_path=live && children_up && !source_broken && parent_run;
    assign health_d=live && children_up && !source_broken;
    reg run_latched=0, frame_run=0, permit_latched=0, frame_arm=0;
    (* async_reg = "true" *) reg [1:0] run_sync=0, arm_sync=0;
    wire accept;
    wire [7:0] new_ctl=request[87:80];
    wire [3:0] new_tree=request[71:68] & ~blocked;
    always @(posedge clk or negedge run_path)
        if(!run_path) begin run_sync<=0; frame_run<=0; run_latched<=0; end
        else begin
            run_sync<={run_sync[0],1'b1};
            if(begin_frame) frame_run<=run_sync[1];
            else if(end_frame) frame_run<=0;
            if(end_frame)
                run_latched<=accept && frame_run && new_ctl[3] && new_tree==tree &&
                             (!ctl[3] || run_latched);
        end
    assign run_d=run_path && run_latched && ctl[3];
    always @(posedge clk or negedge arm)
        if(!arm) begin arm_sync<=0; frame_arm<=0; permit_latched<=0; end
        else begin
            arm_sync<={arm_sync[0],1'b1};
            if(begin_frame) frame_arm<=arm_sync[1];
            else if(end_frame) frame_arm<=0;
            if(!live) permit_latched<=0;
            else if(end_frame)
                permit_latched<=accept && frame_arm && sampled[29] && frame_run && new_ctl[4] && new_tree==tree;
        end
    assign permit_out=release_card && run_d && ctl[4] && arm && sampled[29] && permit_latched;

    // Events from authorized children are ORed upstream in hardware. The
    // diagnostics count sampled instants with one or more rising edges, not
    // pulses shorter than one clock. Latches persist until explicit CLEAR.
    wire [4:0] events={sampled[20] && release_card,side_s[3:0] & down};
    reg [4:0] previous_events=0, event_sources=0;
    reg [7:0] event_count=0;
    wire clear_fault;
    always @(posedge clk) begin
        previous_events<=events;
        if(guard_ready_n || clear_fault) begin event_sources<=0; event_count<=0; end
        else if(|(events & ~previous_events)) begin
            event_sources<=event_sources | events;
            event_count<=event_count+1'b1;
        end
    end
    assign event_d=(event_local && release_card) || |(event_i & down);
    // 12 cycles = 1 us at 12 MHz. The root generates pulses, other nodes
    // forward through dedicated lines. TRIG is masked separately per edge.
    reg [3:0] pulse_ticks=0;
    reg [1:0] pulse=0;
    wire [1:0] fire=new_ctl[7:6] & ~ctl[7:6];
    always @(posedge clk) begin
        if(!run_d) begin pulse_ticks<=0; pulse<=0; end
        else if(accept && |fire) begin pulse_ticks<=12; pulse<=fire; end
        else if(pulse_ticks!=0) begin
            pulse_ticks<=pulse_ticks-1'b1;
            if(pulse_ticks==1) pulse<=0;
        end
    end
    assign sync_local=run_d && (root_owner ? pulse[0] : |(sync_i & up));
    assign trig_local=run_d && (root_owner ? pulse[1] : |(trig_i & up));
    assign trigger_out={4{trig_local}} & targets;

    wire [7:0] status={leased,root,run_d,permit_out,sampled[24],sampled[30],fault|global_trip,bus_ok};
    wire [7:0] flags={FIT_POWER!=0,parent_run,ctl[3] && !run_d,event_sources};
    wire [15:0] ext_status={ext_ready,sampled[27],|ext_lost,|refused,ext_lost,refused,ready_main};
    wire [15:0] normal_status={pilot_dry_s,dry_s,proven & ~blocked,side_s[7:4] & down};
    reg [63:0] first_cut=0;
    reg diagnostic=0;
    assign reply=diagnostic ? {8'h6d,first_cut,flags,echo} :
                 {page==2 ? 8'h6c : page==1 ? 8'h6b : 8'h6a,
                  status,parent,attached,role_s,qualified,export_aux,export_main,
                  aux_lost,main_lost,det_lost,link_lost | source_blocked,
                  page==2 ? ext_status : page==1 ? {ms[7:0],event_count} : normal_status,flags,echo};

    // A control frame is all-or-nothing, except that blocked ports are always
    // subtracted. A stale full-mask refresh cannot re-enable a faulted branch.
    wire [7:0] seq=request[23:16];
    wire frame_ok=nbits==96 && request[95:88]==8'ha6 && seq==~request[15:8] && request[7:0]==crc_in;
    wire read_cut=nbits==96 && request[95:8]=={8'ha7,64'd3,16'h00ff} && request[7:0]==crc_in;
    wire next_seq=seq==echo+8'd1;
    wire idle=request[87:24]==0;
    wire clearing=request[87:24]==64'h2000000000000000;
    wire killing=request[87:48]==0 && request[47:32]==16'hd74b && request[31:24]=={~owner,owner};
    wire [3:0] new_aux=request[79:76] & ~blocked, new_out=request[75:72] & ~blocked;
    wire [3:0] new_listen=request[67:64] & ~blocked, new_tx=request[63:60] & ~blocked;
    wire [3:0] proof=request[59:56] & ~blocked, new_targets=request[55:52] & ~blocked;
    wire [3:0] clear_edge=request[51:48];
    wire [3:0] intent=request[79:76] | request[75:72] | request[71:68] | request[67:64] |
                      request[63:60] | request[59:56] | request[55:52];
    wire [3:0] add_pilot=new_aux & ~aux_cmd, add_main=new_out & ~out_cmd;
    wire [3:0] matured=qualified_start & qualified;
    wire disarmed=frame_disarmed && !arm && !sampled[29];
    wire can_clear=disarmed && !ctl[3] && !new_ctl[3] && (ext_frame || !(|(clear_edge & source_blocked))) &&
                   !(|(clear_edge & (used | intent | ~aux_fault_n | ~main_fault_n)));
    wire [3:0] source_req=request[79:76] | request[75:72] | request[59:56];
    wire new_power=|{source_req,new_ctl[1]};
    wire format_ok=request[47:26]==0 && request[25:24]!=3 && !new_ctl[5];
    wire controls_ok=format_ok && (FIT_POWER || !new_power) &&
         (clear_edge==0 || can_clear) && !(|(intent & ~blocked & ~(allowed & attached))) &&
         !(|((new_tree | new_tx) & ~new_listen)) && !(|(new_targets & ~(new_tree & ~owner))) &&
         (!FIT_POWER || !(|(new_tree & ~(owner | (ready_main & new_out))))) &&
         !(|(new_aux & owner)) && !(|(new_out & ~new_aux)) &&
         !(|(out_cmd & ~new_out & new_aux)) &&
         !(|(proof & ~(aux_cmd & new_aux & ~out_cmd & ~proven & matured))) &&
         !(|(add_main & ~(proven & aux_cmd & matured))) &&
         !(|(add_pilot & ~matured)) &&
         (!add_pilot || (single(add_pilot) && !(|(waiting & ~blocked)))) &&
         (!proof || single(proof)) && (!add_main || single(add_main)) &&
         !(|add_pilot && |{proof,add_main}) && !(|proof && |add_main);
    wire slot_ok=(!new_ctl[1] || (enable3 && new_ctl[0])) &&
                 (!new_ctl[2] || (enable3 && new_ctl[0] && sampled[24] && card_health)) &&
                 (!new_ctl[4] || (new_ctl[3] && new_ctl[2] && release_card)) &&
                 (!(|new_ctl[7:6]) || (root_owner && new_ctl[3] && ctl[3]));
    wire commit=end_frame && frame_ok && frame_path && next_seq && primed==2 && leased && !global_trip && !guard_ready_n;
    assign clear_fault=commit && clearing && !active && disarmed && path_ok;
    wire kill=FIT_POWER && commit && killing && !fault && !active && disarmed &&
              path_ok && !root_owner && single(owner);
    // A refusal is scoped to extension power. Never let a stale full-mask
    // refresh enable an edge, renew a lease or clear a cut across a brownout.
    wire deny_source=FIT_POWER && commit && live && format_ok &&
                     ((!ext_frame && (|source_req || |(clear_edge & source_blocked))) ||
                      |(source_req & source_blocked));
    assign accept=commit && !idle && live && !deny_source && controls_ok && slot_ok;
    assign ack=accept ? clear_edge : 0;

    // Snapshot only a branch which was requested. An uncovered contact's
    // raw voltage, inactive intake FLTB or deliberate all-off is not a cut.
    // The record has no fanout into the interlock or the command decoder.
    wire [3:0] lost_trunk=aux_cmd & (ext_lost | source_cut);
    wire [3:0] affected=lost_trunk | (edge_blocked & used);
    wire bad_command=end_frame && !read_cut && !(frame_ok && (idle || accept || deny_source));
    wire [6:0] causes={lease==1,!path_ok || bad_command,|lost_trunk,
                       |(aux_lost & used),|(main_lost & used),|(det_lost & used),|(link_lost & used)};
    wire capture_cut=active && |causes && !first_cut[63];
    wire [63:0] record={1'b1,causes,ms,divider,aux_cmd,out_cmd,affected,owner,echo};
    always @(posedge clk) begin
        if(guard_ready_n) diagnostic<=0;
        else if(end_frame) diagnostic<=read_cut;
        if(guard_ready_n || clear_fault) first_cut<=0;
        else if(capture_cut) first_cut<=record;
    end
    always @(posedge clk) begin
        if(guard_ready_n) refused<=0;
        else if(deny_source)
            refused<=refused | (source_req & ~owner & (ext_frame ? source_blocked : 4'hf));
        else refused<=refused & ~ack;
    end

    task automatic isolate;
        begin
            ctl<=0; aux_cmd<=0; out_cmd<=0; proven<=0; leased<=0;
            tree<=0; listen<=0; tx<=0; targets<=0;
        end
    endtask
    always @(posedge clk) begin
        if(leased) lease<=lease-1'b1;
        if(guard_ready_n) begin
            isolate(); primed<=0; lease<=0; echo<=0; fault<=0; owner<=0; root_owner<=0; killed<=0; page<=0;
        end else if(global_trip) begin
            isolate(); primed<=0; lease<=0; page<=0;
            if(active) fault<=1;
        end else if(end_frame && read_cut) begin
            // A peek cannot extend the lease or advance the arming sequence.
            page<=0;
        end else if(end_frame) begin
            page<=0;
            if(!frame_ok) begin
                isolate(); primed<=0; lease<=0; fault<=1;
            end else if(idle) begin
                isolate(); echo<=seq; owner<=parent; root_owner<=root;
                primed<=(primed!=0 && !active && next_seq && frame_path && path_ok) ? 2 : 1;
                lease<=LEASE_TICKS; leased<=1;
            end else if(clear_fault || kill) begin
                isolate(); fault<=kill; primed<=0; lease<=0; echo<=seq;
                if(kill) killed<=owner;
            end else if(deny_source) begin
                page<=request[25:24]; echo<=seq;
            end else if(accept) begin
                ctl<=new_ctl; aux_cmd<=new_aux; out_cmd<=new_out;
                proven<=(proven | proof) & new_aux;
                tree<=new_tree; listen<=new_listen; tx<=new_tx; targets<=new_targets;
                page<=request[25:24]; echo<=seq; lease<=LEASE_TICKS; leased<=1;
            end else begin
                isolate(); primed<=0; lease<=0; fault<=1;
            end
        end
    end

`ifdef FORMAL
    // These checks require no SPI, attachment, role or power assumptions.
    // The independent-register proof checks combinational vetoes even for
    // unreachable register patterns. Clocked checks use the actual timebase.
    wire [3:0] f_enabled = export_aux | export_main | connect_side | transmit | ~receive_n;
    always @* begin
        if(!FIT_POWER) assert({export_main,export_aux,rx_kill,enable5}==0);
        assert(miso_oe==(!guard_ready_n && !sel_n));
        if(!reset_ok) assert(guard_ready_n && !rx_kill);
        if(|{f_enabled,enable3,enable5,release_card,permit_out,run_d,health_d,sync_local,trig_local}) begin
            assert(reset_ok && !guard_ready_n && stop_ok && main_good);
            assert(id_ok && f3_ok && f5_ok && !killed && !fault);
            assert(leased && primed==2 && selected==owner && root_n!=root_owner);
            if(!root_n) assert(selected==0 && pd_ok);
            else begin
                assert(single(selected));
                assert(!(|(selected & (detect_n | ~role_ok | main_dry | aux_dry | ~main_fault_n | ~aux_fault_n))));
            end
        end
        assert(!(|(f_enabled & (blocked | detect_n | ~main_fault_n | ~aux_fault_n | link_bad))));
        if(|{export_aux,export_main}) assert(fault_n && sampled[27] && ext_sync[1]);
        if(!fault_n) begin
            assert(!export_aux && !export_main && !(|(f_enabled & aux_cmd)));
            if(live) begin
                assert(enable3==ctl[0]);
                assert(up==(tree & owner & allowed));
            end
            if(FIT_POWER && !guard_ready_n) assert(rx_kill==killed);
        end
        if(source_broken) assert(!run_d && !permit_out && !health_d);
        if(deny_source) assert(!accept && !ack);
        if(accept && |source_req) assert(ext_frame && !(|(source_req & source_blocked)));
        if(|(ack & source_blocked)) assert(ext_frame && disarmed && !ctl[3] && !new_ctl[3]);
        assert(!(|(export_aux & selected)));
        assert(!(|(export_main & ~(export_aux & proven & role_ok & ~aux_dry))));
        assert((down & up)==0 && (down | up)==connect_side);
        assert((down & selected)==0 && (up & ~selected)==0);
        if(enable5) assert(enable3);
        if(release_card) assert(enable3 && card_health && sampled[24]);
        if(permit_out) assert(release_card && run_d && arm && sampled[29] && permit_latched);
        if(run_d) begin
            assert(run_latched && children_up && !(|(children & ~health_i)));
            assert(!root_n || |(up & run_i));
        end
        if(sync_local || trig_local) assert(run_d);
    end
`ifdef G2_CLOCKED
    wire f_one_pilot=single(add_pilot), f_one_proof=single(proof);
    wire f_one_main=single(add_main), f_one_owner=single(owner);
    reg f_valid=0;
    always @(posedge clk) begin
        f_valid<=1;
        assert(lease<=LEASE_TICKS && leased==(primed!=0) && leased==(lease!=0));
        assert(wait_expired==(wait_ms==240));
        assert(pulse_ticks<=12 && (|pulse)==(pulse_ticks!=0));
        assert(primed<=2 && divider<TICKS_PER_MS && wait_ms<=240);
        assert((out_cmd & ~proven)==0 && (proven & ~aux_cmd)==0 && (aux_cmd & owner)==0);
        assert(((tx | tree) & ~listen)==0 && (targets & ~(tree & ~owner))==0);
        if(FIT_POWER) assert((tree & ~(owner | out_cmd))==0);
        else assert({out_cmd,aux_cmd,proven,killed,ctl[1]}==0);
        if(active) begin
            assert(leased && primed==2 && !fault && !killed);
            if(root_owner) assert(owner==0);
            else assert(single(owner));
        end
        if(ctl[1] || ctl[2]) assert(ctl[0]);
        if(ctl[4]) assert(ctl[3] && ctl[2]);
        if(|killed) assert(single(killed));
        if(f_valid) begin
            if($past(guard_ready_n || global_trip || (end_frame && !frame_ok && !read_cut)))
                assert(!active && !primed && !leased);
            if($past(guard_ready_n || clear_fault)) assert(!first_cut);
            else if($past(capture_cut)) assert(first_cut==$past(record));
            else assert(first_cut==$past(first_cut));
            if($past(end_frame && read_cut && !guard_ready_n && !global_trip)) begin
                assert(diagnostic && echo==$past(echo) && primed==$past(primed));
                assert(lease==($past(leased) ? $past(lease)-1'b1 : $past(lease)));
                assert({fault,killed,ctl,aux_cmd,out_cmd,proven,owner,tree,listen,tx,targets}==
                       $past({fault,killed,ctl,aux_cmd,out_cmd,proven,owner,tree,listen,tx,targets}));
            end
            if(!$past(fault_n)) assert(!ext_frame && !export_aux && !export_main);
            if(!$past(guard_ready_n)) begin
                assert(($past(source_cut) & ~ext_lost)==0);
                assert(($past((edge_blocked | source_blocked) & ~ack) & ~(edge_blocked | source_blocked))==0);
            end
            if($past(deny_source)) begin
                assert({ctl,aux_cmd,out_cmd,proven,tree,listen,tx,targets}==
                       $past({ctl,aux_cmd,out_cmd,proven,tree,listen,tx,targets}));
                assert(lease==$past(lease)-1'b1 && !run_latched && !permit_latched);
                assert(echo==$past(seq) && page==$past(request[25:24]));
            end
            if($past(!fault_n && !guard_ready_n && !global_trip && !end_frame))
                assert({ctl,owner,tree,listen,tx,primed,fault,killed}==$past({ctl,owner,tree,listen,tx,primed,fault,killed}));
            if($past(active && !guard_ready_n && global_trip)) assert(fault);
            if($past(fault) && !fault) assert($past(guard_ready_n || clear_fault));
            if(!$past(guard_ready_n || global_trip || end_frame) && $past(leased))
                assert(lease==$past(lease)-1'b1);
            if($past(guard_ready_n || millisecond)) assert(divider==0);
            else assert(divider==$past(divider)+1'b1);
            if($past(guard_ready_n || !(|(waiting & ~blocked)))) assert(wait_ms==0);
            else if($past(millisecond && wait_ms!=240)) assert(wait_ms==$past(wait_ms)+1'b1);
            else assert(wait_ms==$past(wait_ms));
            if(leased && lease==LEASE_TICKS)
                assert($past(end_frame && frame_ok && (idle || accept)));
            if(primed==2 && $past(end_frame && idle))
                assert($past(!active && next_seq && primed!=0 && frame_path && path_ok));
            if(|(aux_cmd & ~$past(aux_cmd))) begin
                assert($past(accept && ext_frame && f_one_pilot && !(|(waiting & ~blocked))));
                assert($past((add_pilot & ~(qualified & qualified_start & aux_dry & main_dry & ~role_ok))==0));
            end
            if(|(proven & ~$past(proven))) begin
                assert($past(accept && ext_frame && f_one_proof && !add_main));
                assert($past((proof & ~(qualified & qualified_start & aux_cmd & role_ok & ~aux_dry & main_dry))==0));
            end
            if(|(out_cmd & ~$past(out_cmd))) begin
                assert($past(accept && ext_frame && f_one_main && !proof && !add_pilot));
                assert($past((add_main & ~(proven & aux_cmd & qualified & qualified_start &
                                          role_ok & ~aux_dry & main_dry))==0));
            end
            if(killed && !$past(killed))
                assert($past(kill && f_one_owner && !root_owner && !arm && !active));
            if($past(killed && !guard_ready_n)) assert(killed==$past(killed));
            if(run_latched && !$past(run_latched))
                assert($past(accept && !ctl[3] && new_ctl[3] && frame_run && new_tree==tree));
            if(permit_latched && !$past(permit_latched))
                assert($past(accept && new_ctl[4] && arm && frame_arm && frame_run));
            if(!$past(arm)) assert(!permit_latched);
            if(!$past(run_path)) assert(!run_latched);
            if($past(accept)) assert($past(frame_path && frame_ok && next_seq && end_frame));
        end
    end
`endif
`endif
endmodule

// Separate asynchronous set per cause preserves short events. Recovery is
// synchronous and cannot override a still-asserted external fault.
module g2_sticky(input wire clk, ok, clear, output reg q);
    initial q=0;
    always @(posedge clk or negedge ok)
        if(!ok) q<=1;
        else if(clear) q<=0;
endmodule
`default_nettype wire
