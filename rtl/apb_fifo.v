// =============================================================================
// apb_fifo: APB3-programmable 16 x 8 FIFO with a valid/ready push and pop port.
//
// Single clock (pclk), active-low asynchronous reset (presetn).
// Design notes (the "why" behind each choice) are in docs/rtl_design.md;
// the comment tags [Dn] below point to the matching section there.
//
// Register map (32-bit, word-aligned; any other address -> PSLVERR, read data 0):
//   0x00 CTRL     RW   [0] enable  [1] flush (write 1, self-clearing, reads 0)
//                      [7:4] almost_full_thr
//   0x04 STATUS   RO/W1C [0] empty [1] full [2] almost_full
//                        [3] overflow (W1C) [4] underflow (W1C)
//   0x08 COUNT    RO   [4:0] number of entries (0..16)
//   0x0C IRQ_EN   RW   [4:0] one enable per STATUS bit
//   0x10 SCRATCH  RW   [31:0]
// irq = |(STATUS[4:0] & IRQ_EN[4:0])
// =============================================================================
`default_nettype none

module apb_fifo (
    input  wire        pclk,
    input  wire        presetn,

    // APB3 slave
    input  wire        psel,
    input  wire        penable,
    input  wire        pwrite,
    input  wire [7:0]  paddr,
    input  wire [31:0] pwdata,
    output wire [31:0] prdata,
    output wire        pready,
    output wire        pslverr,

    // Push side (upstream producer)
    input  wire        in_valid,
    input  wire [7:0]  in_data,
    output wire        in_ready,

    // Pop side (downstream consumer)
    output wire        out_valid,
    output wire [7:0]  out_data,
    input  wire        out_ready,

    output wire        irq
`ifdef DFT_TM
    ,
    // E3 test-mode input: 0 in functional operation; 1 in scan test, where it
    // switches in the launch registers and the read-data observe point. [D10]
    input  wire        test_mode
`endif
);

    // -------------------------------------------------------------------------
    // Reset values and register-select indices
    // -------------------------------------------------------------------------
    localparam [3:0] THR_RESET = 4'd12;          // [D6] almost_full at 12 of 16

    // Register-select index (one bit per register, one-hot); equals the word
    // index c_paddr[4:2] of the register.
    localparam R_CTRL = 0, R_STATUS = 1, R_COUNT = 2, R_IRQ_EN = 3, R_SCRATCH = 4;

    // =========================================================================
    // 0. Core inputs                                                    [D10]
    //    The logic below reads c_<input>. Normally c_<input> IS the pin. In the
    //    E3 test-mode variants (docs/dft_rules.md) selected groups get a launch
    //    register: in test mode the core sees the register, which is loaded by
    //    the scan chain (V1) and then takes the pin value on the launch clock,
    //    so launch-on-capture can launch transitions from inputs that the scan
    //    wrapper's boundary cells hold constant. The registers have no reset:
    //    in functional mode (test_mode=0) the mux blocks them, so their power-up
    //    X never reaches the core (X-bounding).
    // =========================================================================
`ifdef DFT_LAUNCH_CTRL
    reg  [4:0] lch_ctrl_q;
    always @(posedge pclk) lch_ctrl_q <= {psel, penable, pwrite, in_valid, out_ready};
    wire [4:0] c_ctrl = test_mode ? lch_ctrl_q : {psel, penable, pwrite, in_valid, out_ready};
`else
    wire [4:0] c_ctrl = {psel, penable, pwrite, in_valid, out_ready};
`endif
`ifdef DFT_LAUNCH_ADDR
    reg  [7:0] lch_addr_q;
    always @(posedge pclk) lch_addr_q <= paddr;
    wire [7:0] c_paddr = test_mode ? lch_addr_q : paddr;
`else
    wire [7:0] c_paddr = paddr;
`endif
`ifdef DFT_LAUNCH_DATA
    reg  [39:0] lch_data_q;
    always @(posedge pclk) lch_data_q <= {pwdata, in_data};
    wire [39:0] c_data = test_mode ? lch_data_q : {pwdata, in_data};
`else
    wire [39:0] c_data = {pwdata, in_data};
`endif
    wire        c_psel    = c_ctrl[4];
    wire        c_penable = c_ctrl[3];
    wire        c_pwrite  = c_ctrl[2];
    wire        c_in_valid  = c_ctrl[1];
    wire        c_out_ready = c_ctrl[0];
    wire [31:0] c_pwdata  = c_data[39:8];
    wire [7:0]  c_in_data = c_data[7:0];

    // =========================================================================
    // 1. APB slave state machine: one-hot, three states        [D1]
    //
    //   S_IDLE   : no transfer, or the bus is in its SETUP phase this cycle.
    //   S_WAIT   : first cycle of the ACCESS phase. PREADY=0. The address is
    //              decoded and the read data is captured into a register.
    //   S_ACCESS : second ACCESS cycle. PREADY=1, registered PRDATA/PSLVERR are
    //              driven and a write commits on this clock edge.
    //
    // Every transfer therefore takes SETUP + 2 ACCESS cycles (one wait state).
    // The `default` branch sends an illegal (non-one-hot or X) state to IDLE.
    // =========================================================================
    localparam [2:0] S_IDLE   = 3'b001;
    localparam [2:0] S_WAIT   = 3'b010;
    localparam [2:0] S_ACCESS = 3'b100;

    reg  [2:0] state;
    reg  [2:0] state_nxt;

    always @(*) begin
        case (state)
            S_IDLE:   state_nxt = (c_psel && !c_penable) ? S_WAIT   : S_IDLE;
            // A master that drops PSEL/PENABLE mid-transfer (protocol error)
            // aborts the transfer: nothing is written.
            S_WAIT:   state_nxt = (c_psel &&  c_penable) ? S_ACCESS : S_IDLE;
            // The cycle after ACCESS is either idle or the SETUP phase of a
            // back-to-back transfer; S_IDLE handles both.
            S_ACCESS: state_nxt = S_IDLE;
            default:  state_nxt = S_IDLE;
        endcase
    end

    always @(posedge pclk or negedge presetn) begin
        if (!presetn) state <= S_IDLE;
        else          state <= state_nxt;
    end

    wire st_wait   = state[1];
    wire st_access = state[2];

    // =========================================================================
    // 2. Address decode: casez priority encoder                 [D2]
    //    Item order is the priority (casez takes the first match):
    //      1. unaligned address (c_paddr[1:0] != 0)  -> error
    //      2. register window 0x00-0x1F            -> word index c_paddr[4:2]
    //      3. anything else                        -> error
    //    The window pattern also matches unaligned addresses (e.g. 0x11 would
    //    select SCRATCH), so item 1 MUST come first: the priority is functional.
    // =========================================================================
    reg  [4:0] sel;        // one-hot register select
    reg        addr_err;   // -> PSLVERR

    always @(*) begin
        sel      = 5'b00000;
        addr_err = 1'b0;
        // Overlap between items 1 and 2 is the intended priority (see above).
        /* verilator lint_off CASEOVERLAP */
        casez (c_paddr)
            8'b????_???1,
            8'b????_??1?: addr_err = 1'b1;              // not word aligned
            8'b000?_????: begin                         // 0x00-0x1F window
                case (c_paddr[4:2])
                    3'd0:    sel[R_CTRL]    = 1'b1;     // 0x00
                    3'd1:    sel[R_STATUS]  = 1'b1;     // 0x04
                    3'd2:    sel[R_COUNT]   = 1'b1;     // 0x08
                    3'd3:    sel[R_IRQ_EN]  = 1'b1;     // 0x0C
                    3'd4:    sel[R_SCRATCH] = 1'b1;     // 0x10
                    default: addr_err       = 1'b1;     // 0x14-0x1C unmapped
                endcase
            end
            default:      addr_err = 1'b1;              // 0x20-0xFC unmapped
        endcase
        /* verilator lint_on CASEOVERLAP */
    end

    // =========================================================================
    // 3. Control and status registers
    // =========================================================================
    reg        enable_q;
    reg  [3:0] thr_q;
    reg        ovf_q, udf_q;     // sticky, W1C
    reg  [4:0] irq_en_q;
    reg [31:0] scratch_q;

    // Decode captured in S_WAIT and used in S_ACCESS.                  [D3]
    reg  [4:0] sel_q;
    reg        err_q;
    reg [31:0] rdata_q;

    // A write commits on the clock edge at the end of S_ACCESS.
    wire wr_fire    = st_access & c_psel & c_penable & c_pwrite & ~err_q;
    wire wr_ctrl    = wr_fire & sel_q[R_CTRL];
    wire wr_status  = wr_fire & sel_q[R_STATUS];
    wire wr_irq_en  = wr_fire & sel_q[R_IRQ_EN];
    wire wr_scratch = wr_fire & sel_q[R_SCRATCH];
    // COUNT is read-only: a write to it is accepted (no PSLVERR) and ignored.

    // Self-clearing flush: a pulse in the write cycle itself, no storage. [D4]
    wire flush = wr_ctrl & c_pwdata[1];

    // FIFO state (declared here because STATUS reads it)
    reg  [3:0] wr_ptr, rd_ptr;
    reg  [4:0] count;            // 0..16 needs 5 bits                   [D5]

    wire empty       = (count == 5'd0);
    wire full        = count[4];                 // count == 16
    wire almost_full = (count >= {1'b0, thr_q}); // thr 0 -> always set  [D6]

    wire [4:0] status = {udf_q, ovf_q, almost_full, full, empty};

    // Event detection for the sticky bits                              [D7]
    //   overflow : a push attempt (c_in_valid while in_ready) while full: dropped.
    //   underflow: a pop attempt (c_out_ready) while enabled and empty.
    wire ovf_set = enable_q & c_in_valid & full;
    wire udf_set = enable_q & c_out_ready & empty;

    always @(posedge pclk or negedge presetn) begin
        if (!presetn) begin
            enable_q <= 1'b0;
            thr_q    <= THR_RESET;
            ovf_q    <= 1'b0;
            udf_q    <= 1'b0;
            irq_en_q <= 5'd0;
        end else begin
            if (wr_ctrl) begin
                enable_q <= c_pwdata[0];
                thr_q    <= c_pwdata[7:4];
            end
            if (wr_irq_en)
                irq_en_q <= c_pwdata[4:0];
            // Set wins over a same-cycle W1C clear, so no event is lost.  [D7]
            ovf_q <= ovf_set | (ovf_q & ~(wr_status & c_pwdata[3]));
            udf_q <= udf_set | (udf_q & ~(wr_status & c_pwdata[4]));
        end
    end

    // SCRATCH: reset by default. XPROP_NO_SCRATCH_RST removes the reset for
    // the X-propagation study (Stage 7) only.                          [D8]
`ifdef XPROP_NO_SCRATCH_RST
    always @(posedge pclk) begin
        if (wr_scratch) scratch_q <= c_pwdata;
    end
`else
    always @(posedge pclk or negedge presetn) begin
        if (!presetn)        scratch_q <= 32'd0;
        else if (wr_scratch) scratch_q <= c_pwdata;
    end
`endif

    // Read mux: AND-OR over the one-hot select (no priority needed).
    wire [31:0] rd_mux =
          ({32{sel[R_CTRL]}}    & {24'd0, thr_q, 3'b000, enable_q})
        | ({32{sel[R_STATUS]}}  & {27'd0, status})
        | ({32{sel[R_COUNT]}}   & {27'd0, count})
        | ({32{sel[R_IRQ_EN]}}  & {27'd0, irq_en_q})
        | ({32{sel[R_SCRATCH]}} & scratch_q);

    // Capture decode + read data in S_WAIT.                            [D3]
    // DFT_OBS_RDATA (E3 observe point, docs/dft_rules.md): in test mode the
    // read-data register captures the read mux on every clock, for reads and
    // writes alike, so the register/status logic behind the mux is observable
    // in the cycle after launch without a full SETUP/WAIT APB sequence.
`ifdef DFT_OBS_RDATA
    wire rd_cap  = st_wait | test_mode;
    wire rd_zero = c_pwrite & ~test_mode;
`else
    wire rd_cap  = st_wait;
    wire rd_zero = c_pwrite;
`endif
    always @(posedge pclk or negedge presetn) begin
        if (!presetn) begin
            sel_q   <= 5'd0;
            err_q   <= 1'b0;
            rdata_q <= 32'd0;
        end else if (rd_cap) begin
            sel_q   <= sel;
            err_q   <= addr_err;
            rdata_q <= rd_zero ? 32'd0 : rd_mux;    // error reads return 0 (sel=0)
        end
    end

    assign pready  = ~st_wait;
    assign pslverr = st_access & err_q;
    assign prdata  = st_access ? rdata_q : 32'd0;

    // =========================================================================
    // 4. FIFO core
    // =========================================================================
    // Handshake rules                                                  [D7]
    assign in_ready  = enable_q;                 // does not drop when full
    assign out_valid = enable_q & ~empty;

    wire push = c_in_valid & in_ready & ~full;     // accepted and stored
    wire pop  = out_valid & c_out_ready;

    // Storage: plain flops, deliberately NOT reset (area).              [D9]
    // An entry is only observable after it has been written, but at power-up
    // every entry (and therefore out_data while empty) is X.
    reg [7:0] mem [0:15];

`ifdef DRC_BUG_GATED_CLK
    // E3 seeded DFT violation (rule CLK): storage clocked by a gated clock.
    wire mem_clk = pclk & push;
    always @(posedge mem_clk) mem[wr_ptr] <= c_in_data;
`else
    always @(posedge pclk) begin
        if (push) mem[wr_ptr] <= c_in_data;
    end
`endif

    // First-word fall-through: the head entry is on out_data while out_valid.
    // Valid-qualified (Stage 7 fix, docs/xprop_study.md): while out_valid is
    // low, out_data is 0 instead of a stale or never-written (X) entry. Cost:
    // 8 AND gates. XPROP_UNGATED_OUT_DATA restores the original output for
    // the X study only.                                                 [D9]
`ifdef XPROP_UNGATED_OUT_DATA
    assign out_data = mem[rd_ptr];
`else
    assign out_data = mem[rd_ptr] & {8{out_valid}};
`endif

    // Pointers and count: async reset, synchronous flush.               [D4]
`ifdef DRC_BUG_LOGIC_RESET
    // E3 seeded DFT violation (rule RST): flush used as an async reset, so
    // the reset pin is driven by internal logic and fires during capture.
    wire ptr_rst_n = presetn & ~flush;
`else
    wire ptr_rst_n = presetn;
`endif
    always @(posedge pclk or negedge ptr_rst_n) begin
        if (!ptr_rst_n) begin
            wr_ptr <= 4'd0;
            rd_ptr <= 4'd0;
            count  <= 5'd0;
        end else if (flush) begin
            // Flush wins over a same-cycle push or pop.
            wr_ptr <= 4'd0;
            rd_ptr <= 4'd0;
            count  <= 5'd0;
        end else begin
            if (push) wr_ptr <= wr_ptr + 4'd1;   // wraps 15 -> 0
            if (pop)  rd_ptr <= rd_ptr + 4'd1;
            count <= count + {4'd0, push} - {4'd0, pop};
        end
    end

    // =========================================================================
    // 5. Interrupt
    // =========================================================================
`ifdef DRC_BUG_LATCH
    // E3 seeded DFT violation (rule SEQ): a level-sensitive latch on irq.
    reg irq_lat;
    always @(*) if (pclk) irq_lat = |(status & irq_en_q);
    assign irq = irq_lat;
`elsif DRC_BUG_COMB_LOOP
    // E3 seeded DFT violation (rule LOOP): a cross-coupled NAND pair (an
    // unclocked SR latch) set by overflow, cleared by underflow.
    wire lp_q, lp_qn;
    assign lp_q  = ~(~ovf_q & lp_qn);
    assign lp_qn = ~(~udf_q & lp_q);
    assign irq = |(status & irq_en_q) | (lp_q & irq_en_q[3]);
`else
    assign irq = |(status & irq_en_q);
`endif

    // =========================================================================
    // 6. Formal properties (SymbiYosys only; FORMAL is never defined for
    //    simulation, lint or synthesis). See sva/apb_fifo_props.svh.
    // =========================================================================
`ifdef FORMAL
    `include "apb_fifo_props.svh"
`endif

endmodule

`default_nettype wire
