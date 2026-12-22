// =============================================================================
// apb_fifo formal properties (included into module apb_fifo under `ifdef FORMAL).
//
// Open-source Yosys (no Verific) supports neither `bind` nor clocked concurrent
// assertions (`assert property (@(posedge clk) ...)`), so the properties are
// immediate assert/assume/cover statements in clocked / combinational blocks,
// with $past for temporal relations, and this file is `include`d in the module
// scope (it can therefore name internal signals). Simulation, lint and
// synthesis never define FORMAL.
//
// Run: sby -f formal/apb_fifo.sby <task>   (see formal/README section in docs/formal.md)
//
// Naming: AS_* assumptions (environment), A_* APB protocol, F_* FIFO,
//         R_* registers/status, D_* end-to-end data integrity, C_* covers.
// X-checks are NOT here: formal is 2-valued. They live in the cocotb monitor
// (tb/env.py, Monitor._x_inputs), see docs/xprop_study.md.
// =============================================================================

    // ---- bookkeeping ---------------------------------------------------------
    reg f_past_valid = 1'b0;
    always @(posedge pclk) f_past_valid <= 1'b1;

    // Start in reset.
    always @(*) if (!f_past_valid) assume (!presetn);

    // Both this cycle and the previous one are out of reset. ($past is only
    // allowed in clocked blocks, hence the explicit register.)
    reg f_prev_rstn = 1'b0;
    always @(posedge pclk) f_prev_rstn <= presetn;
    wire f_run = f_past_valid && presetn && f_prev_rstn;

    // ---- AS: APB3 master behaviour (AMBA APB protocol, IHI0024) ----------------
    // (First BMC counterexample: with these assumptions only active after two
    //  cycles out of reset, the "master" could start in ACCESS right at reset
    //  release. A real master is idle during reset.)
    always @(*) if (!presetn) assume (!psel);                       // AS_IDLE_IN_RESET
    always @(*) if (!psel) assume (!penable);                       // AS_PEN_SEL
    always @(posedge pclk) if (f_past_valid && presetn) begin
`ifdef F_ALLOW_ABORT
        // Robustness environment (tasks *_abort): the master may abandon a
        // transfer by dropping PSEL after SETUP (an APB protocol violation the
        // slave must survive, docs/rtl_design.md D1). If PSEL stays, ACCESS follows.
        if ($past(psel && !penable) && psel) assume (penable);      // AS_SETUP_ACCESS_OR_ABORT
`else
        // SETUP is always followed by ACCESS
        if ($past(psel && !penable)) assume (psel && penable);      // AS_SETUP_ACCESS
`endif
        // A transfer starts with SETUP (PENABLE low in the first PSEL cycle)
        if (!$past(psel)) assume (!penable);                        // AS_START_SETUP
        // ACCESS holds, with stable control/address/data, until PREADY
        if ($past(psel && penable && !pready))
            assume (psel && penable && paddr == $past(paddr)
                    && pwrite == $past(pwrite) && pwdata == $past(pwdata));   // AS_HOLD
        // Address/control are also stable from SETUP into ACCESS
        if ($past(psel && !penable))
            assume (paddr == $past(paddr) && pwrite == $past(pwrite)
                    && pwdata == $past(pwdata));                    // AS_SETUP_STABLE
        // After a completed transfer, PENABLE drops (idle or a new SETUP)
        if ($past(psel && penable && pready)) assume (!penable);   // AS_END
    end

    // ---- A: APB protocol (slave side) ----------------------------------------
    wire f_illegal = (paddr[1:0] != 2'b00) || (paddr > 8'h10);
    wire f_done    = psel && penable && pready;                     // transfer completes this cycle

    always @(*) if (presetn) begin
        assert (state == S_IDLE || state == S_WAIT || state == S_ACCESS); // A_ONEHOT
        assert (!pslverr || pready);                                 // A_ERR_WITH_READY
        if (!st_access) assert (prdata == 32'd0);                    // A_PRDATA_IDLE_ZERO
        if (f_done) assert (pslverr == f_illegal);                   // A_PSLVERR_DECODE
    end

    always @(posedge pclk) if (f_run) begin
        // exactly one wait state: first ACCESS cycle not ready, second ready
        if ($past(psel && !penable)) assert (!pready);               // A_WAIT_STATE
        if ($past(psel && penable && !pready)) assert (pready);      // A_READY_NEXT
        // a completed read returns the register value seen at the capture edge
        if (f_done && !pwrite && paddr == 8'h10) assert (prdata == $past(scratch_q));  // A_RD_SCRATCH
        if (f_done && !pwrite && paddr == 8'h0C) assert (prdata == {27'd0, $past(irq_en_q)}); // A_RD_IRQEN
        if (f_done && !pwrite && paddr == 8'h08) assert (prdata == {27'd0, $past(count)});    // A_RD_COUNT
        // registers change only through a completed, error-free write to their address
        if (scratch_q != $past(scratch_q))
            assert ($past(f_done && pwrite && paddr == 8'h10));       // A_SCRATCH_ONLY_BY_WRITE
        if (irq_en_q != $past(irq_en_q))
            assert ($past(f_done && pwrite && paddr == 8'h0C));       // A_IRQEN_ONLY_BY_WRITE
        if (enable_q != $past(enable_q) || thr_q != $past(thr_q))
            assert ($past(f_done && pwrite && paddr == 8'h00));       // A_CTRL_ONLY_BY_WRITE
        if ($past(f_done && pwrite && paddr == 8'h10)) assert (scratch_q == $past(pwdata)); // A_SCRATCH_WRITE
        if ($past(f_done && pwrite && paddr == 8'h00))
            assert (enable_q == $past(pwdata[0]) && thr_q == $past(pwdata[7:4]));      // A_CTRL_WRITE
    end

    // ---- F: FIFO -----------------------------------------------------------------
    always @(*) if (presetn) begin
        assert (count <= 5'd16);                                     // F_COUNT_MAX
        assert (count[3:0] == wr_ptr - rd_ptr);                      // F_PTR_COUNT (mod 16)
        assert (out_valid == (enable_q && count != 5'd0));           // F_OUT_VALID
        assert (in_ready == enable_q);                               // F_IN_READY
        if (!out_valid) assert (out_data == 8'd0);                   // F_OUT_DATA_QUALIFIED (Stage 7)
        assert (empty == (count == 5'd0) && full == (count == 5'd16)); // F_FLAGS
        assert (almost_full == (count >= {1'b0, thr_q}));            // F_AFULL
    end

    always @(posedge pclk) if (f_run) begin
        // spec: "a push while full is dropped": with no pop/flush the count stays 16
        if ($past(full && in_valid && enable_q && !pop && !flush))
            assert (count == 5'd16);                                 // F_PUSH_FULL_DROPPED
        // spec: "writing 1 to flush empties the FIFO in one cycle"
        if ($past(flush)) assert (count == 5'd0 && empty);           // F_FLUSH_ONE_CYCLE
        // count moves by at most one per cycle unless flushed
        if (!$past(flush))
            assert (count == $past(count) || count == $past(count) + 5'd1
                    || count == $past(count) - 5'd1);                // F_COUNT_STEP
    end

    // ---- R: sticky status, W1C, interrupt -----------------------------------------
    always @(*) if (presetn) assert (irq == |(status & irq_en_q));   // R_IRQ_EQUATION

    // Reset values (spec register table + docs/rtl_design.md D6). Added after
    // the formal mutation check: mutants M10 (thr reset 11) and M20 (enable not
    // reset) survived because no property looked at reset values.
    always @(posedge pclk) if (f_past_valid && $past(!presetn)) begin
        assert (state == S_IDLE && enable_q == 1'b0 && thr_q == 4'd12
                && irq_en_q == 5'd0 && scratch_q == 32'd0 && !ovf_q && !udf_q
                && count == 5'd0 && wr_ptr == 4'd0 && rd_ptr == 4'd0);       // R_RESET_VALUES
    end
    always @(posedge pclk) if (f_run) begin
        if ($past(ovf_set)) assert (ovf_q);                          // R_OVF_SET
        if ($past(udf_set)) assert (udf_q);                          // R_UDF_SET
        if ($past(ovf_q && !(wr_status && pwdata[3]))) assert (ovf_q);   // R_OVF_STICKY
        if ($past(udf_q && !(wr_status && pwdata[4]))) assert (udf_q);   // R_UDF_STICKY
        if ($past(wr_status && pwdata[3] && !ovf_set)) assert (!ovf_q);  // R_OVF_W1C
        if ($past(wr_status && pwdata[4] && !udf_set)) assert (!udf_q);  // R_UDF_W1C
        if (ovf_q && !$past(ovf_q)) assert ($past(enable_q && in_valid && full)); // R_OVF_CAUSE
        if (udf_q && !$past(udf_q)) assert ($past(enable_q && out_ready && empty)); // R_UDF_CAUSE
    end

    // ---- D: end-to-end data integrity (one arbitrary tracked byte) -------------------
    // The solver picks any push (f_pick) to track. We remember its data and how
    // many entries are ahead of it; when it reaches the head it must be on
    // out_data, unchanged, and it must leave on exactly that pop. This proves
    // order + integrity for every byte, because the tracked one is arbitrary.
    (* anyseq *) reg f_pick;
    reg       f_armed = 1'b0;
    reg [7:0] f_data;
    reg [4:0] f_ahead;          // entries in front of the tracked one

    always @(posedge pclk or negedge presetn) begin
        if (!presetn) begin
            f_armed <= 1'b0;
            f_data  <= 8'd0;
            f_ahead <= 5'd0;
        end else if (flush) begin
            f_armed <= 1'b0;
        end else if (!f_armed) begin
            if (push && f_pick) begin
                f_armed <= 1'b1;
                f_data  <= in_data;
                f_ahead <= count - {4'd0, pop};
            end
        end else if (pop) begin
            if (f_ahead == 5'd0) f_armed <= 1'b0;     // the tracked byte left
            else                 f_ahead <= f_ahead - 5'd1;
        end
    end

    always @(*) if (presetn && f_armed) begin
        assert (f_ahead < count);                                    // D_AHEAD_IN_RANGE
        assert (mem[rd_ptr + f_ahead[3:0]] == f_data);               // D_STORED_UNCHANGED
        if (f_ahead == 5'd0 && out_valid) assert (out_data == f_data); // D_DELIVERED_IN_ORDER
    end

    // ---- C: covers (reachability; a property that cannot be triggered proves nothing)
    always @(posedge pclk) if (f_run) begin
        cover (full);                                                // C_FULL
        cover (ovf_q && $past(!ovf_q));                              // C_OVF_SET
        cover (udf_q && $past(!udf_q));                              // C_UDF_SET
        cover ($past(flush) && $past(full));                         // C_FLUSH_WHEN_FULL
        cover (f_done && $past(f_done, 3));                          // C_BACK_TO_BACK
        cover (f_done && pslverr);                                   // C_SLVERR
        cover (irq && $past(!irq));                                  // C_IRQ_RISE
        cover (f_armed && f_ahead == 5'd15 && pop);                  // C_TRACK_DEEP
        cover (rd_ptr == 4'd15 && pop);                              // C_RD_WRAP
    end
