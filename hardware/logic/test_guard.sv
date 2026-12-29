`timescale 1ns/1ps
`default_nettype none
`ifndef FORMAL
// Only pins drive the DUT. PACKAGED_TIMERS replays the bench profile with
// normal timer parameters, excluding the shortened lease-expiry test.
module test_guard #(parameter integer FIT_POWER=0);
    reg clk=0, sck=0, sel_n=1, mosi=0;
    reg reset_ok=0, stop_ok=1, arm=0, main_good=1, fault_n=1, root_n=0, pd_ok=1;
    reg card_health=0, id_ok=1, f3_ok=1, f5_ok=1, event_local=0;
    reg [3:0] detect_n=4'b1110, selected=0, aux_fault_n=15, aux_dry=15, main_dry=15;
    wire [3:0] intake,export_main,export_aux,transmit,receive_n,connect_side;
    wire miso,enable3,enable5,release_card,permit_out,sync_local,trig_local;
    tri0 [3:0] run_pin,health_pin,sync_pin,trig_pin,event_pin;
    reg parent_run=0,remote_health=0;
    assign run_pin[0] = selected[0] ? parent_run : 1'bz;
    assign health_pin[0] = !selected[0] ? remote_health : 1'bz;
`ifdef PACKAGED_TIMERS
    guard dut(.*);
`else
    guard #(.LEASE_TICKS(5500),.DRY_TICKS(60),.FIT_POWER(FIT_POWER)) dut(.*);
`endif
    always #5 clk=!clk;
    reg [63:0] result;
    reg [7:0] serial=0;
    integer checks=0;
    function automatic [7:0] crc(input reg [55:0] bytes);
        integer j;
        begin
            crc=0;
            for(j=55;j>=0;j=j-1)
                crc=(crc[7]^bytes[j]) ? (crc<<1)^7 : crc<<1;
        end
    endfunction
    task automatic check(input logic value,input string reason);
        begin
            if(value!==1'b1) $fatal(1,"check %0d at %t: %s, seq=%h result=%h",checks,$time,reason,serial,result);
            checks=checks+1;
        end
    endtask
    task automatic clocks(input integer count);
        repeat(count) @(negedge clk);
    endtask
    task automatic raw(input reg [63:0] pkt,input integer count);
        integer j;
        begin
            sel_n=0; clocks(10);result=0;
            for(j=0;j<count;j=j+1) begin
                mosi=pkt[63-(j%64)];clocks(8);
                sck=1;result={result[62:0],miso};clocks(8);sck=0;
            end
            clocks(8);sel_n=1;clocks(10);
            check(miso===1'bz,"NOR must own MISO when unselected");
            if(count==64) begin
                check(result[63:56]===8'h5a,"reply sync");
                check(result[7:0]===crc(result[63:8]),"reply CRC");
                $display("EXCHANGE %016h %016h",pkt,result);
            end
        end
    endtask
    task automatic send(input reg [31:0] cmd);
        reg [55:0] message;
        begin
            serial=serial+1;
            message={8'ha5,cmd,serial,~serial};
            raw({message,crc(message)},64);
        end
    endtask
    task automatic prime;
        begin
            send(0);send(0);
            check(result[15:8]===serial-8'd1,"full-duplex reply echoes prior frame");
            check(result[55]===1'b1,"lease indicator");
        end
    endtask
    task automatic off;
        begin
            check({export_main,export_aux,intake,transmit,connect_side,enable3,enable5,permit_out,release_card,sync_local,trig_local}===26'b0,
                  "all gates disabled");
            check(receive_n===4'hf,"transceiver disabled");
        end
    endtask
    task automatic clear_fault;
        begin
            arm=0;prime();send(32'h20000000);prime();
            check(result[49]===1'b0,"explicit clear while disarmed");
        end
    endtask
    // The synchronized CS rising edge commits on the third following clock.
    // Bounce immediately before it, with the old dry counter already full.
    // AUX source, MAIN source, presence and MAIN receiver respectively.
    task automatic bounce(input integer line,input integer ticks);
        begin
            fork
                send(line==1 ? 32'h00111110 : line==3 ? 32'h00000111 : 32'h00100100);
                begin
                    @(posedge sel_n);
                    case(line)
                        0: aux_dry[0]=0;
                        1,3: main_dry[0]=0;
                        2: detect_n[0]=1;
                    endcase
                    if(ticks==0) #2; else clocks(ticks);
                    case(line)
                        0: aux_dry[0]=1;
                        1,3: main_dry[0]=1;
                        2: detect_n[0]=0;
                    endcase
                end
            join
            off();
            clear_fault();
        end
    endtask
    task automatic qualify(input logic main,input integer prior_clocks);
        begin
            if(main) main_dry=14; else aux_dry=14;
            fork
                send(main ? 32'h00111110 : 32'h00100100);
                begin
                    @(negedge sel_n);
                    repeat(60) @(negedge sck);
                    // Four remaining bits, CS hold and two synchronizer clocks.
                    clocks(4*16+8+2-prior_clocks);
                    if(main) main_dry=15; else aux_dry=15;
                end
            join
        end
    endtask
    task automatic revoke_in_frame(input integer phase);
        begin
            fork
                send(32'h1d001110);
                begin
                    case(phase)
                        0: begin @(negedge sel_n); clocks(1); end
                        1: repeat(32) @(posedge sck);
                        2: begin @(posedge sel_n); clocks(1); end
                    endcase
                    arm=0;#1;check(!permit_out,"ARM cut during frame");
                    if(phase==1) #1; else clocks(1);
                    arm=1;
                end
            join
            check(!permit_out && release_card,"in-flight frame cannot restore a revoked grant");
            send(32'h1d001110);
            check(permit_out,"new frame after in-flight cut");
        end
    endtask
    task automatic ready_parent;
        begin
            card_health=0;remote_health=0;parent_run=1;selected=1;root_n=1;pd_ok=0;
            aux_dry=14;main_dry=14;detect_n=14;
            reset_ok=0;clocks(8);reset_ok=1;clocks(12);prime();
            check(result[54]===0 && result[47:40]==8'h11 && result[48],"non-root accepts parent rail without local PD");
            send(32'h00001110);
            check(connect_side==1 && health_pin[0] && transmit==1,"parent selected and measured");
            send(32'h09001110);
            check(enable3 && !release_card && health_pin[0],"card ramp must not disconnect upstream health");
            card_health=1;clocks(12);send(32'h0d001110);
            check(release_card && !permit_out,"ready without authorization");
            arm=1;clocks(8);send(32'h1d001110);
            check(permit_out && enable3 && release_card,"active lease and parent run authorize card");
            send(32'h1d001110);
            check(result[53:51]==3'b111 && result[23:20]==1,"RUN PERMIT HEALTH readback");
        end
    endtask
    initial begin
        clocks(12);off();reset_ok=1;clocks(12);prime();
        check(result[54] && result[48] && result[50],"core with measured PD");
        send(32'h00000110);check(transmit==1 && receive_n==14,"management before tree");
        send(32'h08001110);check(!run_pin[0],"child health required before run");
        remote_health=1;clocks(10);check(run_pin[0],"run to child");
        pd_ok=0;#1;off();clocks(10);pd_ok=1;clocks(10);off();clear_fault();
        // Excess bits, missing bits, CRC failure and stale frames revoke.
        send(32'h08001110);raw(64'ha50800111004fb00,64);off();clear_fault();
        send(32'h08001110);raw(64'h1234,63);off();clear_fault();
        send(32'h08001110);raw(0,65);off();clear_fault();
        send(32'h08001110);serial=serial-1;send(32'h08001110);off();clear_fault();
`ifndef PACKAGED_TIMERS
        send(32'h08001110);clocks(5510);off();clear_fault();
`endif
        send(32'h10000000);off();clear_fault(); // drive without reset/run
        send(32'h00000001);off();clear_fault(); // root may not sink
        send(32'h03000000);
        if(FIT_POWER) begin
            check(enable3 && enable5 && !release_card,"power fixture card rails");
            prime();
            bounce(0,2); // even when the synchronized low arrives at commit
            bounce(0,1); // low still in the first synchronizer stage
            bounce(0,0); // between clocks
            bounce(2,2); // same window on presence
            bounce(2,0);
            send(32'h00100100);check(export_aux==1,"prepare MAIN bounce");
            bounce(1,2);
            send(32'h00100100);check(export_aux==1,"prepare short MAIN bounce");
            bounce(1,0);
            qualify(0,61);off();clear_fault();
            qualify(0,62);check(export_aux==1,"AUX requires two synchronizer clocks plus 60 dry counts");
            qualify(1,61);off();clear_fault();
            send(32'h00100100);check(export_aux==1,"prepare MAIN boundary");
            qualify(1,62);check(export_main==1,"MAIN requires two synchronizer clocks plus 60 dry counts");
            prime();
        end else begin
            off();clear_fault();
        end
        send(32'h00100100);
        if(FIT_POWER) begin
            check(export_aux==1 && export_main==0,"only dry AUX probe first");
            aux_dry=14;send(32'h00111110);
            check(export_aux==1 && export_main==1,"separate MAIN grant");
            main_dry=14;send(32'h00111110);
            check(export_main==1,"dry predicate applies only to rising edges");
            fault_n=0;#1;off();clocks(10);fault_n=1;clear_fault();
            send(32'h00100100);off();clear_fault(); // wet AUX
            detect_n=12;aux_dry=15;main_dry=15;clocks(90);
            send(32'h00300300);off();clear_fault(); // two probes at once
        end else begin
            off();clear_fault(); // bench image hard-disables both source rails
        end
        ready_parent();
        revoke_in_frame(0);revoke_in_frame(1);revoke_in_frame(2);
        arm=0;clocks(4);arm=1;send(32'h1d001110);
        check(permit_out,"ARM high on first selected clock qualifies");
        arm=0;clocks(4);
        fork
            send(32'h1d001110);
            begin @(negedge sel_n);clocks(1);arm=1;end
        join
        check(!permit_out && release_card,"late ARM waits for another frame");
        send(32'h1d001110);check(permit_out,"fresh request after late ARM");
        arm=0;#1;check(!permit_out,"ARM immediate release");clocks(4);
        arm=1;clocks(8);check(!permit_out,"ARM bounce must not restore stale output");
        send(32'h1d001110);check(permit_out,"new permit after explicit frame");
        parent_run=0;#1;check(!permit_out,"parent run loss releases immediately");
        clocks(5);parent_run=1;clocks(8);off();clear_fault();
        ready_parent();
        arm=0;#1;check(!permit_out,"subcycle ARM cut");arm=1;#1;
        check(!permit_out,"subcycle ARM return does not reauthorize");
        clocks(4);check(!permit_out,"fresh frame still required after ARM pulse");
        send(32'h1d001110);check(permit_out,"reauthorize after ARM pulse");
        stop_ok=0;#1;off();stop_ok=1;#1;off();clocks(3);off();
        ready_parent();card_health=0;#1;check(!permit_out,"card brownout");clocks(6);off();
        ready_parent();stop_ok=0;#1;off();clocks(6);stop_ok=1;clocks(6);off();
        ready_parent();detect_n=15;#1;off();clocks(6);detect_n=14;clocks(6);off();
        ready_parent();aux_fault_n=14;#1;off();clocks(6);aux_fault_n=15;off();
        ready_parent();selected=3;#1;off();clocks(6);selected=1;off();
        ready_parent();main_good=0;#1;off();clocks(6);main_good=1;off();
        ready_parent();reset_ok=0;#1;off();clocks(8);reset_ok=1;arm=0;clocks(10);off();
        main_dry=15;main_good=0;prime();
        if(FIT_POWER) bounce(3,2);
        send(32'h00000111);
        if (FIT_POWER) begin
            check(intake==1 && !enable3,"prepare MAIN receiver on selected AUX only");
            send(32'h00000312);off();
        end else off();
        $display("PASS power_profile=%0d checks=%0d",FIT_POWER,checks);
        $finish;
    end
endmodule
`else
// Only used by the formal runs. Each input buffer sees an unconstrained pin,
// even when its own output driver is enabled. There is no digital feedback
// assumption about another board, pulls or external contention.
module SB_IO #(parameter [5:0] PIN_TYPE=0, parameter PULLUP=0)(
    input wire PACKAGE_PIN,OUTPUT_ENABLE,D_OUT_0,CLOCK_ENABLE, output wire D_IN_0);
    assign D_IN_0=PACKAGE_PIN;
endmodule

module guard_proof(
    input wire clk,sck,sel_n,mosi,reset_ok,stop_ok,arm,main_good,fault_n,root_n,pd_ok,
    input wire card_health,id_ok,f3_ok,f5_ok,event_local,
    input wire [3:0] detect_n,selected,aux_fault_n,aux_dry,main_dry,
    input wire [3:0] run_pin,health_pin,sync_pin,trig_pin,event_pin,
    output wire [3:0] intake,export_main,export_aux,transmit,receive_n,connect_side,
    output wire enable3,enable5,release_card,permit_out,sync_local,trig_local
);
    wire miso;
    // The verification script exposes these existing register Q nets on
    // both RTL and synthesized netlists. They are observations only.
    wire [31:0] sampled;
    wire [21:0] lease;
    wire [7:0] side_s,ctl;
    wire [3:0] owner,tree,in_cmd,out_cmd,aux_cmd,tx_cmd,listen_cmd;
    wire [1:0] primed;
    wire permit_latched,frame_armed;
    wire root_owner,fault,cut_seen;

    wire [3:0] source_ports=export_main|export_aux;
    wire [3:0] active_ports=intake|source_ports|transmit|~receive_n|connect_side;
    wire active=|{active_ports,enable3,enable5,release_card,permit_out,sync_local,trig_local};
    wire [3:0] used=in_cmd|out_cmd|aux_cmd|tx_cmd|tree;
    wire raw_valid=reset_ok && stop_ok && fault_n && id_ok && f3_ok && f5_ok && &aux_fault_n;
    wire sample_valid=sampled[31] && sampled[30] && sampled[27] && &sampled[23:21] && !(|sampled[11:8]);
    wire bus_valid=main_good && (root_n || pd_ok) && sampled[28] && (root_n || sampled[25]);
    wire parent_ok=!root_n || |(run_pin & side_s[7:4] & selected & connect_side);
    wire children_ok=!(|(connect_side & ~selected & ~side_s[3:0]));
    always @* begin
        if(!`GUARD_POWER)
            assert({intake,export_main,export_aux,enable5}==13'd0);
        assert(~|(active_ports & detect_n));
        assert(~|(intake & ~selected));
        assert(~|(source_ports & selected));
        assert(~|(intake & source_ports));
        if(active) begin
            assert(raw_valid && sample_valid && !fault && lease!=0 && primed==2);
            assert(selected==owner && selected==sampled[15:12] && root_n!=root_owner && root_n==sampled[26]);
            assert(root_n ? $onehot(selected) : selected==0);
            assert(~|(used & (detect_n | ~sampled[19:16])));
            if(|{used,ctl[4:0]}) assert(!cut_seen);
        end
        // Management and an authorized receiver may precede MAIN_GOOD.
        if(|{source_ports,connect_side,enable3,enable5,release_card,permit_out,sync_local,trig_local})
            assert(bus_valid);
        if(release_card)
            assert(enable3 && card_health && sampled[24] && ctl[2]);
        if(permit_out)
            assert(release_card && arm && sampled[29] && ctl[4] && permit_latched);
        if(permit_out || sync_local || trig_local)
            assert(ctl[3] && parent_ok && children_ok);
    end
`ifdef GUARD_MAPPED
    // Read the actual SB_IO enable and data nets, indexed by the package
    // ports. No assumptions about pin feedback.
    wire miso_oe;
    wire [63:0] count_a,count_m;
    wire [3:0] run_oe,health_oe,sync_oe,trig_oe,event_oe;
    wire [3:0] run_data,health_data,sync_data,trig_data,event_data;
    wire [3:0] down=connect_side & ~selected, up=connect_side & selected;
    always @* begin
        assert(miso_oe==!sel_n);
        assert(run_oe==down && sync_oe==down && trig_oe==down);
        assert(health_oe==up && event_oe==up);
        assert((sync_data & down)==(sync_local ? down : 0));
        assert((trig_data & down)==(trig_local ? down : 0));
        assert((event_data & up)==((event_local || |(event_pin & down)) ? up : 0));
        if(|(run_data & down)) assert(ctl[3] && parent_ok && children_ok);
        if(|(health_data & up)) assert(children_ok && (!ctl[2] || (card_health && sampled[24])));
    end
`endif
`ifdef GUARD_CLOCKED
    // These properties apply from the initialized state. Reconstruct the
    // frame boundary from CS independently of the DUT's decoder.
    wire [63:0] request;
    wire [7:0] crc_in,echo;
    wire [6:0] nbits;
    reg [2:0] cs_history=7;
    reg previous=0,selected_since_arm=0,grant_since_arm=0;
    wire complete=cs_history[1] && !cs_history[2];
    wire valid=nbits==64 && request[63:56]==8'ha5 && request[23:16]==~request[15:8] && request[7:0]==crc_in;
    wire fresh=complete && valid && request[23:16]==echo+8'd1;
    wire driving=|{used,ctl[4:0]};
    wire [28:0] command={ctl[4:0],aux_cmd,out_cmd,tree,listen_cmd,tx_cmd,in_cmd};
    wire cut=cut_seen || !raw_valid || (|(detect_n & used)) || selected!=owner || root_n==root_owner;
    wire revoke=lease==1 || (complete && !valid) || (cut && driving);
    wire clear_allowed=fresh && primed==2 && !driving && !arm && raw_valid && sample_valid &&
                       request[55:24]==32'h20000000;
    always @* begin
        if(frame_armed) assert(arm && selected_since_arm);
        if(permit_latched) assert(arm && grant_since_arm);
        if(driving) assert(!fault && lease!=0 && primed==2);
        assert(~|(out_cmd & ~(tree & aux_cmd)));
        assert(~|((tree|tx_cmd) & ~listen_cmd));
        assert(~|(in_cmd & ~owner));
        assert(~|((out_cmd|aux_cmd) & owner));
        assert(!ctl[2] || ctl[0]);
        assert(!ctl[4] || (ctl[2] && ctl[3]));
        if(!`GUARD_POWER) assert({in_cmd,out_cmd,aux_cmd,ctl[1]}==0);
    end
    always @(posedge clk) begin
        previous<=1;
        if(!arm) begin
            selected_since_arm<=0;
            grant_since_arm<=0;
        end else begin
            if(cs_history[0] && !sel_n) selected_since_arm<=1;
            if(complete) grant_since_arm<=selected_since_arm && fresh && request[52] &&
                                            sampled[29] && release_card;
        end
        cs_history<={cs_history[1:0],sel_n};
        if(previous) begin
            if($past(!reset_ok || revoke))
                assert(!driving && !listen_cmd && !lease && !primed);
            if($past(reset_ok && driving && revoke)) assert(fault);
            if(!$past(arm)) assert(!permit_latched && !permit_out);
            if(permit_out && !$past(permit_out))
                assert($past(fresh && arm && selected_since_arm && sampled[29] && release_card && request[52]));
            if($past(fault) && !fault) assert($past(!reset_ok || clear_allowed));
            if(!$past(complete) && lease) assert($past(lease)>1 && lease==$past(lease)-1'b1);
            if($past(complete) && lease) assert(lease==3600000);
            if(driving && !$past(complete)) assert(command==$past(command));
            if(driving && $past(complete)) begin
                assert($past(fresh && primed==2 && lease>1 && !fault && raw_valid && sample_valid));
                assert(command==$past(request[52:24]));
            end
            assert(~|(out_cmd & ~$past(aux_cmd)));
            assert($onehot0({aux_cmd & ~$past(aux_cmd),in_cmd & ~$past(in_cmd),out_cmd & ~$past(out_cmd)}));
        end
    end
`endif
`ifdef GUARD_INDUCTION
    // These additional observations are available before logic mapping.
    wire [3:0] dry_a_ok,dry_m_ok;
    always @(posedge clk) if(previous) begin
        assert(~|((aux_cmd & ~$past(aux_cmd)) & ~$past(dry_a_ok)));
        assert(~|(((in_cmd & ~$past(in_cmd)) | (out_cmd & ~$past(out_cmd))) & ~$past(dry_m_ok)));
    end
`endif
`ifdef GUARD_DRY_NETLIST
    // The fixture retains both 16-bit counters for every edge. Check the
    // real mapped increments, reset and count at each command transition.
    for(genvar i=0;i<4;i=i+1) begin
        wire [15:0] ca=count_a[16*i+:16], cm=count_m[16*i+:16];
        always @(posedge clk) if(previous) begin
            if(ca) assert($past(aux_dry[i] && !detect_n[i]) && ca<=60000 &&
                       (ca==$past(ca)+1 || (ca==60000 && $past(ca)==60000)));
            if(cm) assert($past(main_dry[i] && !detect_n[i]) && cm<=60000 &&
                       (cm==$past(cm)+1 || (cm==60000 && $past(cm)==60000)));
            if(aux_cmd[i] && !$past(aux_cmd[i]))
                assert($past(ca==60000 && aux_dry[i] && !detect_n[i]));
            if((out_cmd[i] && !$past(out_cmd[i])) || (in_cmd[i] && !$past(in_cmd[i])))
                assert($past(cm==60000 && main_dry[i] && !detect_n[i]));
        end
    end
`endif
    guard dut(.*);
endmodule
`endif
`default_nettype wire
