// G1 hardware guard. The clock is an independent 12 MHz oscillator.
// 64 bits per active-low CS interval, MSB first, SPI mode 0, <= 500 kHz.
// The reply is a snapshot of the state BEFORE the request on the same frame.
// Never use a management command as the only protection against a short.
`default_nettype none
module guard #(
    parameter integer LEASE_TICKS = 3600000, // 300 ms, 22-bit counter
    parameter integer DRY_TICKS = 60000,    // 5 ms minimum before closing a new path
    // Kept false in the bench image. Deliberate separate synthesis for power-fixture work.
    parameter integer FIT_POWER = 0
)(
    input wire clk, sck, sel_n, mosi,
    output wire miso,
    input wire reset_ok, stop_ok, arm, main_good, fault_n, root_n, pd_ok,
    input wire card_health, id_ok, f3_ok, f5_ok, event_local,
    input wire [3:0] detect_n, selected, aux_fault_n, aux_dry, main_dry,
    output wire [3:0] intake, export_main, export_aux, transmit, receive_n, connect_side,
    output wire enable3, enable5, release_card, permit_out, sync_local, trig_local,
    inout wire [3:0] run_pin, health_pin, sync_pin, trig_pin, event_pin
);
    function automatic [7:0] crc_bit;
        input [7:0] c;
        input d;
        begin crc_bit = {c[6:0],1'b0} ^ ({8{c[7]^d}} & 8'h07); end
    endfunction
    function automatic single;
        input [3:0] v;
        begin single = (v==1) || (v==2) || (v==4) || (v==8); end
    endfunction

    // Use independent synchronizers, then snapshot all status into a single response.
    // Raw hardware faults also gate the outputs combinationally below.
    reg [2:0] ck=0, cs=7;
    reg [1:0] din=0;
    reg [31:0] meta=0, sampled=0;
    reg [7:0] side_m=0, side_s=0;
    wire [3:0] run_wire, health_wire, sync_wire, trig_wire, event_wire;
    always @(posedge clk) begin
        ck <= {ck[1:0],sck};
        cs <= {cs[1:0],sel_n};
        din <= {din[0],mosi};
        meta <= {reset_ok,stop_ok,arm,main_good,fault_n,root_n,pd_ok,card_health,
                 id_ok,f3_ok,f5_ok,event_local,~detect_n,selected,~aux_fault_n,aux_dry,main_dry};
        sampled <= meta;
        side_m <= {run_wire,health_wire};
        side_s <= side_m;
    end
    wire [3:0] attached=sampled[19:16], parent=sampled[15:12], aux_bad=sampled[11:8];
    wire [3:0] aux_clear=sampled[7:4], main_clear=sampled[3:0];
    wire root=!sampled[26];
    wire valid_role = root ? parent==0 : single(parent) && !(|(parent & ~attached));
    wire bus_ok = sampled[28] && (!root || sampled[25]) && valid_role;
    wire raw_bus = main_good && (root_n || pd_ok);
    wire monitored_ok = sampled[31] && sampled[30] && sampled[27] && (&sampled[23:21]) && !(|aux_bad);
    wire raw_ok = reset_ok && stop_ok && fault_n && id_ok && f3_ok && f5_ok && (&aux_fault_n);
    wire begin_frame = cs[2] && !cs[1];
    wire end_frame = !cs[2] && cs[1];
    wire rising = !cs[1] && ck[1] && !ck[2];
    wire falling = !cs[1] && !ck[1] && ck[2];

    reg [63:0] request=0;
    reg [55:0] response=0;
    reg [7:0] crc_in=0,crc_out=0,echo=0;
    reg [6:0] nbits=0;
    reg [21:0] lease=0;
    reg [1:0] primed=0;
    reg fault=0;
    reg [7:0] ctl=0;
    reg [3:0] in_cmd=0, out_cmd=0, aux_cmd=0, listen_cmd=0, tree=0, tx_cmd=0;
    reg [3:0] owner=0;
    reg root_owner=0;
    reg [15:0] dry_a[0:3],dry_m[0:3];
    wire [3:0] dry_a_ok,dry_m_ok;
    wire leased=(lease!=0);
    wire [3:0] children=tree & ~parent;
    wire [3:0] run_read=side_s[7:4] & parent & tree;
    wire [3:0] health_read=side_s[3:0] & children;
    wire parent_run = root || (|(run_read & parent));
    wire raw_run = root || (|(run_wire & parent & tree));
    wire children_up = (children & ~health_read)==0;
    wire conf_live = (parent==owner) && (root==root_owner);
    wire [3:0] requested_ports = in_cmd | out_cmd | aux_cmd | tx_cmd | tree;
    wire any_drive = (|requested_ports) || (|ctl[4:0]);
    wire lost_edge = |(requested_ports & ~attached);
    wire dropped = any_drive && (!valid_role || !conf_live || lost_edge || !monitored_ok ||
                   (((|out_cmd) || (|aux_cmd) || (|ctl[4:0])) && !bus_ok) ||
                   (ctl[2] && !sampled[24]) || (ctl[4] && (!parent_run || !children_up)));
    // The release of an asynchronous interlock cannot immediately restore an old request.
    // An asserted cut with a live request is latched through the next clock edge.
    wire raw_role = (selected==owner) && (root_n!=root_owner);
    wire cut_n = raw_ok && raw_role && !(|(detect_n & requested_ports)) &&
                 (!(|{out_cmd,aux_cmd,ctl[4:0]}) || raw_bus) &&
                 (!ctl[2] || card_health) && (!ctl[4] || raw_run);
    reg cut_seen=1'b0;
    always @(posedge clk or negedge cut_n) begin
        if (!cut_n) cut_seen<=1'b1;
        else cut_seen<=1'b0;
    end
    wire trip=(cut_seen && any_drive) || dropped;
    wire live=leased && (primed==2) && !fault && monitored_ok && valid_role && conf_live &&
              raw_ok && raw_role && !trip && !(|(detect_n & requested_ports));
    wire powered=live && bus_ok && raw_bus;
    // During card ramp, HEALTH may stay low for 280 ms. The base remains
    // healthy until it actually releases the slot from reset.
    wire upstream_healthy=powered && children_up && (!ctl[2] || (card_health && sampled[24]));
    wire running=powered && ctl[3] && parent_run && raw_run && children_up;
    assign intake = FIT_POWER ? in_cmd & selected & ~detect_n & {4{live}} : 4'b0;
    assign export_main = FIT_POWER ? out_cmd & ~selected & ~detect_n & {4{powered}} : 4'b0;
    assign export_aux = FIT_POWER ? aux_cmd & ~selected & ~detect_n & {4{powered}} : 4'b0;
    assign transmit = tx_cmd & ~detect_n & {4{live}};
    assign receive_n = ~(listen_cmd & ~detect_n & {4{live}});
    assign connect_side = tree & ~detect_n & {4{powered}};
    assign enable3 = ctl[0] && powered;
    assign enable5 = FIT_POWER && ctl[1] && powered;
    assign release_card = enable3 && ctl[2] && card_health && sampled[24];
    (* keep *) reg permit_latched=0;
    assign permit_out = release_card && running && ctl[4] && arm && sampled[29] && permit_latched;
    // Each pin has at most one active driver in a valid tree. Redundant edges
    // are physically disconnected by TMUX even when the management UART is live.
    reg [1:0] pulse=0;
    wire event_up = event_local || (|(event_wire & children));
    assign sync_local = running && (root ? pulse[0] : |(sync_wire & parent));
    assign trig_local = running && (root ? pulse[1] : |(trig_wire & parent));
    genvar i;
    generate for (i=0;i<4;i=i+1) begin: SIDE
        // A brief wet or detached interval can end before its sampled copy
        // reaches the counters. Invalidate immediately and release through
        // two stages. Only the second stage qualifies a count or a new edge.
        wire dry_aux=aux_dry[i] && !detect_n[i];
        wire dry_main=main_dry[i] && !detect_n[i];
        (* async_reg = "true" *) reg [1:0] aq=0, mq=0;
        always @(posedge clk or negedge dry_aux)
            if(!dry_aux) aq<=0;
            else aq<={aq[0],1'b1};
        always @(posedge clk or negedge dry_main)
            if(!dry_main) mq<=0;
            else mq<={mq[0],1'b1};
        wire count_a=aq[1] && attached[i] && aux_clear[i];
        wire count_m=mq[1] && attached[i] && main_clear[i];
        initial begin dry_a[i]=0; dry_m[i]=0; end
        always @(posedge clk) begin
            if(!count_a) dry_a[i]<=0;
            else if(dry_a[i]<DRY_TICKS) dry_a[i]<=dry_a[i]+1'b1;
            if(!count_m) dry_m[i]<=0;
            else if(dry_m[i]<DRY_TICKS) dry_m[i]<=dry_m[i]+1'b1;
        end
        assign dry_a_ok[i]=(dry_a[i]==DRY_TICKS) && count_a && dry_aux;
        assign dry_m_ok[i]=(dry_m[i]==DRY_TICKS) && count_m && dry_main;
`ifdef GUARD_INDUCTION
        // Independent age model on the raw pins, in sampled clock periods.
        // Strengthen the induction with the two release stages. An asserted
        // cut can reset either stage earlier than this sampled model.
        reg [16:0] age_a=0, age_m=0;
        always @(posedge clk) begin
            if(detect_n[i] || !aux_dry[i]) age_a<=0;
            else if(age_a<DRY_TICKS+2) age_a<=age_a+1'b1;
            if(detect_n[i] || !main_dry[i]) age_m<=0;
            else if(age_m<DRY_TICKS+2) age_m<=age_m+1'b1;
        end
        always @* begin
            assert(!aq[0] || age_a>=1);
            assert(!mq[0] || age_m>=1);
            assert(!aq[1] || age_a>=2);
            assert(!mq[1] || age_m>=2);
            assert(dry_a[i]<=DRY_TICKS && (!dry_a[i] || age_a>=dry_a[i]+2));
            assert(dry_m[i]<=DRY_TICKS && (!dry_m[i] || age_m>=dry_m[i]+2));
            if(dry_a_ok[i]) assert(age_a>=DRY_TICKS+2 && aux_dry[i] && !detect_n[i]);
            if(dry_m_ok[i]) assert(age_m>=DRY_TICKS+2 && main_dry[i] && !detect_n[i]);
        end
`endif
        wire down=connect_side[i] && !parent[i];
        wire up=connect_side[i] && parent[i];
        guard_io run_io(run_pin[i],down,running,run_wire[i]);
        guard_io health_io(health_pin[i],up,upstream_healthy,health_wire[i]);
        guard_io sync_io(sync_pin[i],down,sync_local,sync_wire[i]);
        guard_io trig_io(trig_pin[i],down,trig_local,trig_wire[i]);
        guard_io event_io(event_pin[i],up,event_up,event_wire[i]);
    end endgenerate

    wire [7:0] status={leased,root,running,permit_out,sampled[24],sampled[30],fault|trip,bus_ok};
    wire [55:0] reply={8'h5a,status,parent,attached,aux_bad,aux_clear,export_main,main_clear,run_read,health_read,echo};
    guard_io miso_io(miso,!sel_n,response[55],);
    wire [7:0] crc_next=crc_bit(crc_out,response[55]);
    always @(posedge clk) begin
        if(begin_frame) begin
            response<=reply; request<=0; nbits<=0; crc_in<=0; crc_out<=0;
        end else if(rising) begin
            if(nbits<64) request<={request[62:0],din[1]};
            if(nbits<56) crc_in<=crc_bit(crc_in,din[1]);
            if(nbits<65) nbits<=nbits+1'b1;
        end else if(falling) begin
            crc_out<=crc_next;
            if(nbits==56) response<={crc_next,48'b0};
            else response<={response[54:0],1'b0};
        end
    end
    wire [7:0] new_ctl=request[55:48],seq=request[23:16];
    wire [3:0] new_out=request[43:40],new_aux=request[47:44],new_tree=request[39:36];
    wire [3:0] new_listen=request[35:32],new_tx=request[31:28],new_in=request[27:24];
    wire is_idle = request[55:24]==0;
    wire clear_cmd = request[55:24]==32'h20000000;
    wire [3:0] new_a_edge=new_aux & ~aux_cmd;
    wire [3:0] new_m_edge=(new_in & ~in_cmd) | (new_out & ~out_cmd);
    wire [3:0] remote = new_out|new_aux|new_tx|new_tree|new_in;
    wire frame_ok=(nbits==64) && request[63:56]==8'ha5 && (seq==~request[15:8]) && (crc_in==request[7:0]);
    wire next_seq = seq==echo+8'd1;
    wire allowed_power = FIT_POWER || !(|{new_out,new_aux,new_in,new_ctl[1]});
    wire valid_masks=!(|(remote & ~attached)) && !(|(new_tree & ~new_listen)) &&
        !(|(new_tx & ~new_listen)) && !(|(new_in & ~parent)) && !(|((new_aux|new_out) & parent)) &&
        !(|(new_out & ~(new_tree & new_aux & aux_cmd))) &&
        !(|(new_m_edge & ~dry_m_ok)) && !(|(new_a_edge & ~dry_a_ok)) &&
        (new_a_edge==0 || single(new_a_edge)) && (new_m_edge==0 || single(new_m_edge)) &&
        !(|new_a_edge && |new_m_edge);
    wire slot_ok=(!new_ctl[2] || (new_ctl[0] && enable3 && sampled[24])) &&
        (!new_ctl[4] || (new_ctl[3] && new_ctl[2] && release_card && parent_run && children_up && sampled[29])) &&
        (!new_ctl[3] || root || (new_tree & parent)!=0) &&
        (!(|new_ctl[7:6]) || (root && new_ctl[3])) && !new_ctl[5];
    wire request_ok=allowed_power && slot_ok && valid_masks && valid_role && monitored_ok && raw_ok &&
        (!(|{new_out,new_aux,new_ctl[4:0]}) || (bus_ok && raw_bus));
    // ARM going low consumes the grant. Reassertion requires a fresh command.
    // Capture ARM at the first sampled CS-low cycle, aligned to begin_frame.
    // A low pulse anywhere through commit cancels this frame as well as
    // the old grant. Reassertion alone cannot revalidate either of them.
    (* async_reg = "true" *) reg [1:0] arm_sync=0;
    (* keep *) reg frame_armed=0;
    always @(posedge clk or negedge arm)
        if(!arm) arm_sync<=0;
        else arm_sync<={arm_sync[0],1'b1};
    always @(posedge clk or negedge arm) begin
        if(!arm) frame_armed<=0;
        else if(begin_frame) frame_armed<=arm_sync[1];
        else if(end_frame) frame_armed<=0;
    end
    always @(posedge clk or negedge arm) begin
        if(!arm) permit_latched<=0;
        else if(!live) permit_latched<=0;
        else if(end_frame) permit_latched<=frame_armed && frame_ok && next_seq && request_ok && new_ctl[4];
    end

    // Only a clean disarm may resynchronize sequence numbers. Two consecutive
    // idle frames are required before any active frame. Fault clear is a distinct
    // disarmed transaction; neither clearing a fault nor a fresh lease restores outputs.
    task automatic isolate;
        begin
            in_cmd<=0;out_cmd<=0;aux_cmd<=0;tx_cmd<=0;listen_cmd<=0;tree<=0;
            ctl<=0;pulse<=0;
        end
    endtask
    always @(posedge clk) begin
        pulse<=0;
        if(lease!=0) lease<=lease-1'b1;
        if(!reset_ok) begin
            isolate();lease<=0;primed<=0;fault<=0;echo<=0;owner<=0;root_owner<=0;
        end else if(trip || lease==1) begin
            isolate();lease<=0;primed<=0;
            if(any_drive) fault<=1;
        end else if(end_frame) begin
            if(!frame_ok) begin
                isolate();lease<=0;primed<=0;
                if(any_drive) fault<=1;
            end else if(is_idle) begin
                isolate();echo<=seq;owner<=parent;root_owner<=root;
                primed<=(primed!=0 && next_seq) ? 2 : 1;
                lease<=LEASE_TICKS;
            end else if(clear_cmd && !any_drive && !arm && raw_ok && monitored_ok && next_seq && primed==2) begin
                isolate();fault<=0;echo<=seq;lease<=LEASE_TICKS;primed<=0;
            end else if(next_seq && primed==2 && leased && !fault && request_ok && conf_live && raw_role) begin
                ctl<=new_ctl;in_cmd<=new_in;out_cmd<=new_out;aux_cmd<=new_aux;
                tx_cmd<=new_tx;tree<=new_tree;listen_cmd<=new_listen;
                pulse<=new_ctl[7:6] & ~ctl[7:6];echo<=seq;lease<=LEASE_TICKS;
            end else begin
                isolate();lease<=0;primed<=0;fault<=1;
            end
        end
    end
endmodule

// Define the physical input and tri-state output separately. This prevents
// synthesis from treating a shared bidirectional wire as a local logic loop.
module guard_io(inout wire pad,input wire oe,input wire d,output wire sense);
`ifdef SYNTHESIS
    SB_IO #(.PIN_TYPE(6'b101001),.PULLUP(1'b0)) cell_io (
        .PACKAGE_PIN(pad),.OUTPUT_ENABLE(oe),.D_OUT_0(d),.D_IN_0(sense)
    );
`else
    assign pad=oe ? d : 1'bz;
    assign sense=pad;
`endif
endmodule
`default_nettype wire
