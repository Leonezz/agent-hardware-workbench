`timescale 1ns/1ps
`default_nettype none
// Pin-only tests. CLK/SCK = 24, with two dozen guard clocks on each side
// of CS. Reduced timebase speeds up the fault matrix, not the SPI framing.
module test_guard_g2 #(parameter integer FIT_POWER=0, parameter integer TICKS_PER_MS=512,
                       parameter integer CLOCK_SMOKE=0);
    reg clk=0, sck=0, sel_n=1, mosi=0;
    reg reset_ok=0, stop_ok=1, arm=0, main_good=1, fault_n=1, root_n=0, pd_ok=1;
    reg card_health=0, id_ok=1, f3_ok=1, f5_ok=1, event_local=0;
    reg [3:0] detect_n=0, selected=0, aux_fault_n=15, aux_dry=15, main_dry=15;
    reg [3:0] role_ok=0, main_fault_n=15;
    wire [3:0] rx_kill, export_main, export_aux, transmit, receive_n, connect_side;
    wire miso, guard_ready_n, enable3, enable5, release_card, permit_out, sync_local, trig_local;
    tri0 [3:0] run_pin, health_pin, sync_pin, trig_pin, event_pin;
    reg [3:0] remote_health=0, remote_event=0;
    reg parent_run=0, parent_sync=0, parent_trig=0;
    for(genvar i=0;i<4;i++) begin: PLUG
        assign run_pin[i] = selected[i] ? parent_run : 1'bz;
        assign sync_pin[i] = selected[i] ? parent_sync : 1'bz;
        assign trig_pin[i] = selected[i] ? parent_trig : 1'bz;
        assign health_pin[i] = !selected[i] ? remote_health[i] : 1'bz;
        assign event_pin[i] = !selected[i] ? remote_event[i] : 1'bz;
    end
    guard_g2 #(.FIT_POWER(FIT_POWER), .TICKS_PER_MS(TICKS_PER_MS)) dut(.*);
    always #41.667 clk=!clk; // 12 MHz nominal, rounded to the nearest picosecond
    reg [95:0] result;
    reg [7:0] seq=0;
    integer checks=0, frames=0;
    function automatic [7:0] crc(input reg [87:0] payload);
        integer j;
        begin
            crc=0;
            for(j=87;j>=0;j=j-1)
                crc=(crc[7]^payload[j]) ? (crc<<1)^7 : (crc<<1);
        end
    endfunction
    function automatic [95:0] frame(input reg [63:0] cmd,input reg [7:0] serial);
        reg [87:0] body;
        begin
            body={8'ha6,cmd,serial,~serial};
            frame={body,crc(body)};
        end
    endfunction
    function automatic [63:0] plan(input reg [7:0] ctl,input reg [3:0] pilot,main,tree,proof,targets,ack);
        plan={ctl,pilot,main,tree,tree,tree,proof,targets,ack,24'd0};
    endfunction
    task automatic check(input logic value,input string why);
        begin
            if(value!==1'b1)
                $fatal(1,"at %t, check=%0d seq=%h rx=%h: %s",$time,checks,seq,result,why);
            checks=checks+1;
        end
    endtask
    task automatic clocks(input integer n);
        repeat(n) @(negedge clk);
    endtask
    task automatic wait_ms(input integer n);
        clocks(n*TICKS_PER_MS);
    endtask
    task automatic raw(input reg [95:0] packet,input integer count);
        integer j;
        begin
            sel_n=0; clocks(24); result=0;
            for(j=0;j<count;j=j+1) begin
                mosi=packet[95-(j%96)];
                clocks(12); sck=1; result={result[94:0],miso};
                clocks(12); sck=0;
            end
            clocks(24); sel_n=1; clocks(24);
            check(miso===1'bz,"unselected MISO must be high impedance");
            if(count==96) begin
                check(result[95:89]===7'h35 || result[95:89]===7'h36,"invalid reply code");
                check(result[7:0]===crc(result[95:8]),"reply CRC");
                check(result[23]===FIT_POWER[0],"readable build profile");
                frames=frames+1;
            end
        end
    endtask
    task automatic read_cut;
        reg [87:0] query;
        begin
            query={8'ha7,64'd3,16'h00ff};
            raw({query,crc(query)},96);
            raw({query,crc(query)},96);
            check(result[95:88]===8'h6d,"first-cut diagnostic header");
            check(result[61:48]<TICKS_PER_MS,"capture phase within local millisecond");
            check(result[15:8]===seq,"read does not consume sequence");
        end
    endtask
    task automatic send(input reg [63:0] cmd);
        begin
            seq=seq+1;
            raw(frame(cmd,seq),96);
        end
    endtask
    task automatic prime;
        begin
            send(0); send(0);
            check(result[15:8]===seq-8'd1 && result[87],"idle re-synchronization and prior sequence");
        end
    endtask
    task automatic off;
        begin
            check({export_main,export_aux,transmit,connect_side,enable3,enable5,release_card,
                   permit_out,sync_local,trig_local}===22'b0,"working power, drives and links off");
            check(receive_n===4'hf,"all receivers disabled");
        end
    endtask
    task automatic clear_global;
        begin
            arm=0; prime(); send(64'h2000000000000000); prime();
            check(!result[81],"clear requires disarm and re-prime");
        end
    endtask
    task automatic boot_at(input reg [3:0] owner, input reg extension);
        begin
            reset_ok=0; stop_ok=1; fault_n=extension; main_good=1; id_ok=1; f3_ok=1; f5_ok=1;
            selected=owner; root_n=|owner; pd_ok=!root_n; role_ok=owner;
            aux_fault_n=15; main_fault_n=15; detect_n=0; aux_dry=~owner; main_dry=~owner;
            arm=0; card_health=0; remote_health=0; remote_event=0; parent_run=0;
            parent_sync=0; parent_trig=0; event_local=0;
            clocks(12); off();
            check(guard_ready_n && !rx_kill,"held reset isolates FPGA");
            reset_ok=1; clocks(7);
            check(guard_ready_n,"no early gate release");
            clocks(1);
            check(!guard_ready_n,"clock-qualified output gate");
            clocks(6); prime(); off();
            check(result[86]===!root_n && result[79:76]===owner && result[80],"root or autonomous sink");
        end
    endtask
    task automatic boot(input reg [3:0] owner);
        boot_at(owner,1);
    endtask
    task automatic observe_cut;
        reg [63:0] saved;
        reg [87:0] bad;
        begin
            boot(0);
            send(plan(1,0,0,0,0,0,0));
            wait_ms(145); read_cut();
            check(enable3 && !result[87:24],"observing a healthy path is non-destructive");
            wait_ms(156); off(); read_cut();
            check(result[87:80]===8'hc0 && result[31:24]===seq,"diagnostics never renew the lease");
            check(result[79:62]>=300,"time is in milliseconds since start, not just the low byte");
            saved=result[87:24];
            stop_ok=0; clocks(8); read_cut();
            check(result[87:24]===saved,"later fault cannot overwrite first cut");
            stop_ok=1; clocks(8); clear_global(); read_cut();
            check(!result[87:24],"disarmed global CLEAR releases the snapshot");
            boot(1); send(plan(1,0,0,1,0,0,0));
            stop_ok=0; clocks(8); off(); read_cut();
            check(result[87:80]===8'ha0 && result[35:32]===1,"stopped child can still report parent");
            boot(0); send(plan(1,0,0,0,0,0,0));
            bad={8'ha7,64'd3,16'h00ff};
            raw({bad,crc(bad)^8'h01},96); off(); read_cut();
            check(result[87:80]===8'ha0,"bad diagnostic CRC still trips the guard");
            boot(0); send(plan(1,0,0,0,0,0,0));
            bad={8'ha7,64'd2,16'h00ff};
            raw({bad,crc(bad)},96); off(); read_cut();
            check(result[87:80]===8'ha0,"unknown diagnostic opcode fails closed");
            boot(0);
        end
    endtask
    task automatic permitted_child;
        begin
            boot(1); parent_run=1;
            send(plan(1,0,0,1,0,0,0));
            check(connect_side==1 && enable3 && !release_card && health_pin[0],"upstream start");
            card_health=1; clocks(6); send(plan(13,0,0,1,0,0,0));
            check(release_card && !permit_out,"ready before PERMIT");
            arm=1; clocks(6); send(plan(29,0,0,1,0,0,0));
            check(permit_out && !rx_kill,"fresh local permit");
            send(plan(29,0,0,1,0,0,0));
            check(result[85:83]==3'b111 && result[22],"run, permit, health and upstream RUN");
        end
    endtask
    task automatic probe(input reg [3:0] add,existing,monitored);
        begin
            wait_ms(22);
            send(plan(0,existing|add,existing,monitored,0,0,0));
            check(export_aux===(existing|add) && export_main===existing,"pilot only, healthy branches retained");
            aux_dry=~(selected|existing|add);
            // The pilot window fault blanking is external (10 nF, ~57.6 ms
            // typical). The FPGA sees FAULT_N and independently times 240 ms.
            wait_ms(61);
            check(export_aux===(existing|add) && export_main===existing,"waiting for cold ROLE");
            role_ok=selected|existing|add;
            wait_ms(7);
        end
    endtask
    task automatic start_edge(input reg [3:0] add,existing,monitored);
        reg [3:0] all_sources;
        begin
            all_sources=existing|add;
            probe(add,existing,monitored);
            send(plan(0,all_sources,existing,monitored,add,0,0));
            check((result[67:64] & add)==add && export_main===existing,"qualified ID before MAIN");
            send(plan(0,all_sources,all_sources,monitored,0,0,0));
            check((result[31:28] & add)==add && export_main===all_sources,"distinct MAIN grant");
            main_dry=~(selected|all_sources); clocks(8);
            send(plan(0,all_sources,all_sources,monitored,0,0,0));
            check(result[63:56]==={all_sources,all_sources} && export_main===all_sources,"wet active output retained");
        end
    endtask
    task automatic test_run_loss(input integer kind);
        begin
            permitted_child();
            case(kind)
                0: stop_ok=0;
                1: card_health=0;
                2: detect_n=1;
                3: main_fault_n=14;
                4: aux_fault_n=14;
                5: main_good=0;
                6: selected=3;
                7: role_ok=0;
                8: root_n=0;
                9: aux_dry=15;
               10: main_dry=15;
               11: reset_ok=0;
               12: id_ok=0;
               13: f3_ok=0;
               14: f5_ok=0;
            endcase
            #1; off();
            case(kind)
                0: stop_ok=1;
                1: card_health=1;
                2: detect_n=0;
                3: main_fault_n=15;
                4: aux_fault_n=15;
                5: main_good=1;
                6: selected=1;
                7: role_ok=1;
                8: root_n=1;
                9: aux_dry=14;
               10: main_dry=14;
               11: reset_ok=1;
               12: id_ok=1;
               13: f3_ok=1;
               14: f5_ok=1;
            endcase
            #1; off(); clocks(16); off();
        end
    endtask
    task automatic no_extension;
        begin
            boot_at(1,0); parent_run=1;
            send(plan(1,0,0,1,0,0,0) | 2);
            check(enable3 && connect_side==1 && transmit==1 && receive_n==14 && health_pin[0],
                  "parent diagnostics start without EXT");
            card_health=1; clocks(6); send(plan(13,0,0,1,0,0,0));
            check(result[95:88]==8'h6c && result[39:24]==0 && !result[81] && result[80],
                  "independent supply status while EXT absent");
            arm=1; clocks(6); send(plan(29,0,0,1,0,0,0));
            check(permit_out && release_card,"healthy local slot without downstream branches");
            fault_n=1; clocks(6); fault_n=0; #1;
            check(permit_out && release_card && health_pin[0],"unused EXT loss has no local effect");
            if(FIT_POWER) begin
                send(plan(31,0,0,1,0,0,0));
                check(enable5 && permit_out,"local 5 V does not require EXT");
            end
            arm=0; prime(); send(64'h0000000000d74be1);
            check(rx_kill==(FIT_POWER ? 1 : 0),"explicit upstream cut remains available");
        end
    endtask
    task automatic cross_extension(input integer where_cut);
        begin
            boot(0); send(plan(1,0,0,0,0,0,0)); wait_ms(22);
            fork
                send(plan(3,1,0,0,0,0,0) | 2);
                begin
                    case(where_cut)
                        0: begin @(negedge sel_n); clocks(1); end
                        1: repeat(42) @(posedge sck);
                        2: begin @(posedge sel_n); clocks(1); end
                    endcase
                    fault_n=0; #1; fault_n=1;
                end
            join
            check(enable3 && !enable5 && !export_aux,"refused frame cannot modify local or outgoing power");
            send(plan(1,0,0,0,0,0,0));
            check(result[95:88]==8'h6c && result[39:24]==16'hd010 && result[40] && !result[81],
                  "separate refused and previously powered masks");
            wait_ms(22); send(plan(1,1,0,0,0,0,0));
            check(enable3 && !export_aux,"fresh supply alone cannot clear refused source");
            send(plan(1,0,0,0,0,0,1));
            wait_ms(22); send(plan(1,1,0,0,0,0,0));
            check(export_aux==1 && enable3,"fresh ACK then DRY then pilot");
            fault_n=0; #1; check(!export_aux && enable3,"pilot loss before ROLE");
            fault_n=1; clocks(6); check(!export_aux && enable3,"pilot cannot self-recover");
        end
    endtask
    task automatic extension_tree;
        reg [63:0] previous_plan, local_plan;
        begin
            boot(1); parent_run=1;
            start_edge(2,0,1); start_edge(4,2,1);
            remote_health=6; send(plan(1,6,6,7,0,0,0));
            card_health=1; clocks(6); send(plan(13,6,6,7,0,0,0));
            previous_plan=plan(29,6,6,7,0,0,0);
            local_plan=plan(5,0,0,1,0,0,0);
            arm=1; clocks(6); send(previous_plan);
            check(permit_out && run_pin==7 && health_pin[0] && export_main==6,"two outputs behind a parent");
            fault_n=0; #1;
            check(!export_main && !export_aux && connect_side==1 && receive_n==14 && transmit==1,
                  "EXT cut removes every powered child, keeps upstream link");
            check(!permit_out && run_pin==1 && !health_pin[0] && release_card,"withdraw tree RUN, keep card diagnosis");
            fault_n=1; #1;
            check(!export_main && !export_aux && !permit_out,"subclock EXT rebound consumed");
            clocks(6); send(previous_plan | 2); send(previous_plan);
            check(result[95:88]==8'h6c && result[39:24]==16'hf660 && result[43:40]==6 && !result[81],
                  "both lost branches survive a stale full-plan refresh");
            check(!export_main && !export_aux && !permit_out && connect_side==1,"replay never restores tree");
            arm=0; send(local_plan); main_dry=14; aux_dry=14; role_ok=1;
            fault_n=0; clocks(6); send(local_plan | 64'h06000000 | 2); send(local_plan);
            check(result[39:24]==16'h3660 && result[43:40]==6 && release_card,"ACK while EXT low is ineffective");
            fault_n=1; clocks(6);
            fork
                send(local_plan | 64'h06000000 | 2);
                begin repeat(42) @(posedge sck); fault_n=0; #1; fault_n=1; end
            join
            send(local_plan);
            check(result[39:24]==16'hf660 && release_card && !permit_out,"ACK cannot cross EXT loss");
            send(local_plan | 64'h06000000 | 2); send(local_plan);
            check(result[39:24]==16'hc000 && !result[43:40] && !permit_out && health_pin[0],
                  "explicitly cleared isolated links leave local diagnosis healthy");
            start_edge(2,0,1);
            check(export_main==2 && !permit_out,"only the explicitly reprobed branch returns");
        end
    endtask
    task automatic armed_cut(input integer where_cut);
        begin
            fork
                send(plan(29,0,0,1,0,0,0));
                begin
                    case(where_cut)
                        0: begin @(negedge sel_n); clocks(1); end
                        1: repeat(42) @(posedge sck);
                        2: begin @(posedge sel_n); clocks(1); end
                    endcase
                    arm=0; #1; check(!permit_out,"ARM cut in transaction"); arm=1;
                end
            join
            check(!permit_out && release_card,"in-flight command cannot restore ARM");
            send(plan(29,0,0,1,0,0,0));
            check(permit_out,"fresh ARM after pulse");
        end
    endtask
    task automatic isolate_edge(input integer kind);
        reg [3:0] victim, remain;
        reg [63:0] saved;
        begin
            victim=1 << (kind%4); remain=4'b1111 ^ victim;
            boot(0);
            start_edge(1,0,0); start_edge(2,1,0); start_edge(4,3,0); start_edge(8,7,0);
            remote_health=15; send(plan(0,15,15,15,0,0,0)); send(plan(8,15,15,15,0,0,0));
            check(run_pin==15,"downstream RUN before hot fault");
            case(kind)
                0: detect_n=victim;
                1: main_fault_n=remain;
                2: aux_fault_n=remain;
                3: role_ok=remain;
                4: aux_dry=victim;
                5: main_dry=victim;
            endcase
            #1;
            check(export_main===remain && export_aux===remain && run_pin==0,"bad edge only, operational RUN withdrawn");
            detect_n=0; main_fault_n=15; aux_fault_n=15; role_ok=15; aux_dry=0; main_dry=0;
            #1; check(export_main===remain && run_pin==0,"no bounce recovery");
            clocks(8); send(plan(8,15,15,15,0,0,0));
            check(export_main===remain && export_aux===remain && run_pin==0,"stale request cannot revive bad edge");
            case(kind)
                0: check(result[47:44]===victim,"DET cause");
                1: check(result[51:48]===victim,"MAIN cause");
                2: check(result[55:52]===victim,"pilot cause");
                default: check(result[43:40]===victim,"ROLE or rail consistency cause");
            endcase
            check(result[21] && !result[81],"explicit RUN rearm, no total blackout");
            read_cut();
            check(result[47:40]===8'hff && result[39:36]===victim &&
                  result[31:24]===seq-8'd1,"original grants, affected port and pre-cut sequence");
            check(result[87:80]===(kind==0 ? 8'h82 : kind==1 ? 8'h84 : kind==2 ? 8'h88 : 8'h81),
                  "first edge loss class");
            saved=result[87:24];
            main_dry=victim; aux_dry=victim; role_ok=remain;
            send(plan(0,remain,remain,remain,0,0,0));
            send(plan(0,remain,remain,remain,0,0,victim));
            send(plan(0,remain,remain,remain,0,0,0));
            check(!result[55:40] && export_main===remain,"ack cannot reconnect removed edge");
            read_cut(); check(result[87:24]===saved,"port ACK preserves frozen diagnostic evidence");
            start_edge(victim,remain,remain);
        end
    endtask
    integer j;
    initial begin
        boot(0);
        if(CLOCK_SMOKE) begin
            // Exact tick constants and a nominal 500 kHz SPI clock. Simulate
            // comparator transitions here, not the analog receiver delays.
            check(FIT_POWER && TICKS_PER_MS==12000,"clock smoke parameters");
            detect_n=1; clocks(3); detect_n=0;
            wait_ms(19); send(plan(0,1,0,0,0,0,0)); off();
            check(!result[64],"at 19 ms the contact is still unqualified");
            clear_global(); wait_ms(2); send(plan(0,1,0,0,0,0,0));
            check(result[64] && export_aux==1 && !export_main,"dry dwell admits pilot");
            aux_dry=14; role_ok=1;
            wait_ms(4); send(plan(0,1,0,0,0,0,0));
            check(!result[64] && export_aux==1 && !export_main,"4 ms of ROLE is insufficient");
            wait_ms(2); send(plan(0,1,0,0,1,0,0));
            check(result[64] && !export_main,"qualified fresh proof before MAIN");
            send(plan(0,1,1,0,0,0,0));
            check(export_main==1 && result[28],"separate 20 V request at full timing");

            // With no pilot requested the MAIN alarm is still observable.
            // A held FLTB or ALERT must prevent a spurious ACK and retry.
            boot(0);
            main_fault_n=14; clocks(6); send(plan(1,0,0,0,0,0,0));
            check(result[48] && !result[81] && enable3 && !export_aux,"idle alarm visible without pilot");
            send(plan(1,0,0,0,0,0,1));
            off(); prime(); check(result[48] && result[81],"held raw alarm forbids ACK");
            main_fault_n=15; clocks(6); clear_global();
            send(plan(0,0,0,0,0,0,1)); send(plan(1,0,0,0,0,0,0));
            check(!result[48] && !result[81] && !export_aux,"alarm ACK never starts source");

            // Schedule a late ROLE, then allow local identity and budget work.
            // MAIN must go wet before the independent pilot timer expires.
            boot(0); wait_ms(22); send(plan(0,1,0,0,0,0,0)); aux_dry=14;
            wait_ms(205); check(export_aux===1 && !export_main,"slow receiver within pilot timeout");
            role_ok=1; wait_ms(7); send(plan(0,1,0,0,0,0,0)); check(result[64],"role dwell");
            wait_ms(18); send(plan(0,1,0,0,1,0,0)); send(plan(0,1,1,0,0,0,0));
            check(export_main===1,"late proof before 240 ms");
            wait_ms(4); main_dry=14; wait_ms(12);
            check(export_main===1,"wet before cutoff retained");
            $display("PASS FIT_POWER=%0d clocks_per_ms=%0d frames=%0d checks=%0d",FIT_POWER,TICKS_PER_MS,frames,checks);
            $finish;
        end
        observe_cut();
        send(64'h00000f0000000000); check(receive_n==0 && transmit==0,"listen-only");
        send(64'h00000ff000000000); check(transmit==15 && !connect_side,"point-to-point management");
        // Deliberate rejection of old G1 frames and malformed G2 frames.
        raw({64'ha50000000001fe00,32'b0},64); off(); clear_global();
        for(j=0;j<6;j=j+1) begin
            send(plan(1,0,0,0,0,0,0)); check(enable3,"card rail before frame error");
            case(j)
                0: raw(frame(0,seq+1)^1,96);
                1: raw(frame(0,seq+1),95);
                2: raw(frame(0,seq+1),97);
                3: raw(frame(plan(1,0,0,0,0,0,0),seq),96);
                4: send(64'h0000000000000003);
                5: send(64'h0000000000d74bf0);
            endcase
            off(); prime(); check(result[81],"malformed request latches global inhibit"); clear_global();
        end
        send(plan(1,0,0,0,0,0,0)); pd_ok=0; #1; off(); pd_ok=1; #1; off(); clocks(8); off();
        clear_global();
        fork
            send(plan(1,0,0,0,0,0,0));
            begin repeat(20) @(posedge sck); stop_ok=0; #1; stop_ok=1; end
        join
        off(); prime(); check(result[81],"STOP during first command consumes authorization");
        clear_global();
        send(plan(1,0,0,0,0,0,0)); send(0); send(plan(1,0,0,0,0,0,0)); off();
        prime(); check(result[81],"one idle after an active command is insufficient"); clear_global();
        send(plan(1,0,0,0,0,0,0)); wait_ms(299);
        check(enable3,"live before lease expiry"); wait_ms(1); off(); clear_global();
        send(plan(3,0,0,0,0,0,0)); off(); clear_global(); // no simultaneous F3/F5 rise
        send(plan(1,0,0,0,0,0,0)); send(plan(3,0,0,0,0,0,0));
        if(FIT_POWER) check(enable3 && enable5,"separate card power steps");
        else off();
        clear_global();
        if(FIT_POWER) begin
            for(j=0;j<3;j=j+1) cross_extension(j);
            extension_tree();
            boot(0); start_edge(1,0,0); send(plan(1,1,1,0,0,0,0));
            card_health=1; clocks(6); send(plan(13,1,1,0,0,0,0));
            arm=1; clocks(6); send(plan(29,1,1,0,0,0,0)); check(permit_out,"pre-TREE local permit");
            fault_n=0; #1; check(!permit_out && release_card,"loss before TREE consumes RUN");
            fault_n=1; clocks(8); check(!permit_out && !export_main,"unmonitored source cannot bounce back");
            boot_at(0,0); send(plan(1,0,0,0,0,0,0)); wait_ms(150);
            send(plan(1,1,0,0,0,0,0)); check(enable3,"unavailable extension preserves diagnosis");
            wait_ms(151); off(); // refused power frame did not renew the lease
            boot(0);
            // Qualification cannot predate a plug, survive a subclock pulse,
            // or be earned by a wet connector.
            detect_n=1; clocks(10); detect_n=0; wait_ms(18); send(plan(0,1,0,0,0,0,0)); off(); clear_global();
            wait_ms(22);
            fork
                send(plan(0,1,0,0,0,0,0));
                begin @(posedge sel_n); main_dry=14; #1; main_dry=15; end
            join
            off(); clear_global();
            aux_dry=14; wait_ms(22); send(plan(0,1,0,0,0,0,0)); off(); clear_global();
            aux_dry=15; role_ok=1; wait_ms(22); send(plan(0,1,0,0,0,0,0)); off(); clear_global();
            role_ok=0;
            aux_dry=15; wait_ms(22); send(plan(0,3,0,0,0,0,0)); off(); clear_global();
            probe(1,0,0); send(plan(0,1,1,0,0,0,0)); off(); clear_global(); // no proof
            boot(0); probe(1,0,0); send(plan(0,1,1,0,1,0,0)); off(); clear_global();
            boot(0); probe(1,0,0);
            send(plan(0,1,0,0,1,0,0)); send(plan(0,1,0,0,1,0,0)); off();
            boot(0); probe(1,0,0); role_ok=0; #1; role_ok=1; wait_ms(7);
            send(plan(0,1,0,0,1,0,0)); off();
            check(result[40],"ROLE lost between qualification and ID proof");
            boot(0); probe(1,0,0); role_ok=0; clocks(6); role_ok=1; wait_ms(3);
            send(plan(0,1,0,0,1,0,0)); off(); clear_global();
            boot(0); probe(1,0,0);
            fork
                send(plan(0,1,0,0,1,0,0));
                begin @(posedge sel_n); role_ok=0; #1; role_ok=1; end
            join
            off(); clear_global();
            boot(0); wait_ms(22); send(plan(0,1,0,0,0,0,0));
            aux_dry=14; wait_ms(121); send(plan(0,1,0,0,0,0,0)); wait_ms(122);
            check(!export_aux && !export_main,"pilot timeout survives renewals");
            send(0); check(result[40],"missing ROLE timeout captured");
            boot(0); probe(1,0,0); main_dry=14; #1; off();
            boot(0); start_edge(1,0,0); send(0);
            main_dry=15; aux_dry=15; role_ok=0; clocks(8); prime();
            check(!result[55:40],"commanded shutdown is not a link fault");
            boot(0); start_edge(1,0,0);
            send(plan(0,1,0,0,0,0,0)); off(); // must revoke pilot too
            for(j=0;j<6;j=j+1) isolate_edge(j);
            boot(1); wait_ms(22); send(plan(0,1,0,0,0,0,0)); off();
            boot(0); start_edge(1,0,0); start_edge(2,1,0);
        end else begin
            wait_ms(22); send(plan(0,1,0,0,0,0,0)); off(); clear_global();
            send(plan(0,1,1,0,1,0,0)); off(); clear_global();
        end
        // Root-generated one-shot SYNC, selective TRIG, and hardware event tally.
        remote_health=3;
        send(plan(0,FIT_POWER?3:0,FIT_POWER?3:0,3,0,2,0));
        send(plan(8,FIT_POWER?3:0,FIT_POWER?3:0,3,0,2,0));
        check(run_pin===3,"root RUN");
        fork
            send(plan(8'hc8,FIT_POWER?3:0,FIT_POWER?3:0,3,0,2,0));
            begin
                @(posedge sel_n); clocks(3);
                repeat(12) begin
                    check(sync_pin==3 && trig_pin==2 && sync_local && trig_local,"one microsecond pulse on selected children");
                    clocks(1);
                end
                check(!sync_pin && !trig_pin,"pulse ended");
            end
        join
        fork
            send(plan(8'hc8,FIT_POWER?3:0,FIT_POWER?3:0,3,0,2,0));
            begin @(posedge sel_n); repeat(20) begin clocks(1); check(!trig_pin && !sync_pin,"no retrigger on hold"); end end
        join
        remote_event=1; clocks(5); remote_event=0; clocks(5);
        remote_event=3; clocks(5); remote_event=0; clocks(5);
        send(plan(8,FIT_POWER?3:0,FIT_POWER?3:0,3,0,2,0) | 1);
        check(result[20:16]==3,"source bitmap");
        send(plan(8,FIT_POWER?3:0,FIT_POWER?3:0,3,0,2,0));
        check(result[95:88]==8'h6b && result[31:24]==2,"one count per rising sample");
        remote_health=2; #1; check(!run_pin,"raw child health loss");
        remote_health=3; #1; check(!run_pin,"HEALTH bounce cannot rearm RUN");
        send(plan(8,FIT_POWER?3:0,FIT_POWER?3:0,3,0,2,0)); check(!run_pin,"RUN must drop before rearm");
        send(plan(0,FIT_POWER?3:0,FIT_POWER?3:0,3,0,2,0));
        send(plan(8,FIT_POWER?3:0,FIT_POWER?3:0,3,0,2,0)); check(run_pin==3,"fresh RUN after disarm");
        permitted_child();
        parent_sync=1; parent_trig=1; event_local=1; #1;
        check(sync_local && trig_local && event_pin[0],"upstream and downstream forwarding");
        parent_sync=0; parent_trig=0; event_local=0;
        for(j=0;j<3;j=j+1) armed_cut(j);
        arm=0; #1; check(!permit_out,"asynchronous ARM release");
        arm=1; #1; check(!permit_out,"short ARM pulse cannot restore old grant");
        clocks(8); send(plan(29,0,0,1,0,0,0)); check(permit_out,"fresh grant");
        parent_run=0; #1; check(!permit_out,"asynchronous parent RUN loss");
        parent_run=1; #1; check(!permit_out,"upstream RUN bounce");
        clocks(8); send(plan(29,0,0,1,0,0,0)); check(!permit_out,"held RUN cannot rearm");
        for(j=0;j<15;j=j+1) test_run_loss(j);
        no_extension();
        boot(4);
        fork
            send(64'h0000000000d74bb4);
            begin repeat(44) @(posedge sck); arm=1; #1; arm=0; end
        join
        off(); check(!rx_kill,"ARM pulse cancels in-flight receiver cut");
        boot(4); send(64'h0000000000d74be1); off(); check(!rx_kill,"kill must name actual parent");
        boot(4); send(64'h0000000000d74bb4); off();
        if(FIT_POWER) begin
            check(rx_kill==4,"explicit parent drop authorization");
            selected=0; role_ok=0; clocks(8); prime(); check(rx_kill==4,"grandfathered kill cannot be undone");
        end else check(!rx_kill,"no KILL in bench profile");
        reset_ok=0; #1;
        check(guard_ready_n && !rx_kill,"reset guard and cold boot outputs");
        $display("PASS FIT_POWER=%0d clocks_per_ms=%0d frames=%0d checks=%0d",FIT_POWER,TICKS_PER_MS,frames,checks);
        $finish;
    end
endmodule
`default_nettype wire
