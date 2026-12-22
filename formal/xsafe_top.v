// E4: formal X-safety of apb_fifo (exact, all input sequences).
//
// Two copies of the design get the same inputs; every register starts with an arbitrary,
// independent value in each copy (SymbiYosys leaves uninitialised state free). After the
// first-cycle reset, the reset registers agree, and only the non-reset storage (the FIFO
// entries, and any XPROP_* variant's unreset register) may still differ. If any output can
// differ between the copies, that output depends on power-up state, i.e. it can be X in
// silicon. Proving the outputs always equal is therefore an exact X-safety proof: stronger
// than X-propagating simulation (no pessimism, no sampled stimulus) and than the E3 XSAFE
// random check. The inputs are completely free: no APB protocol assumptions.
`default_nettype none
module xsafe_top (
    input  wire        pclk,
    input  wire        presetn,
    input  wire        psel,
    input  wire        penable,
    input  wire        pwrite,
    input  wire [7:0]  paddr,
    input  wire [31:0] pwdata,
    input  wire        in_valid,
    input  wire [7:0]  in_data,
    input  wire        out_ready
);
    wire [31:0] a_prdata, b_prdata;
    wire        a_pready, b_pready, a_pslverr, b_pslverr, a_in_ready, b_in_ready;
    wire        a_out_valid, b_out_valid, a_irq, b_irq;
    wire [7:0]  a_out_data, b_out_data;

    apb_fifo a (.pclk(pclk), .presetn(presetn), .psel(psel), .penable(penable), .pwrite(pwrite),
                .paddr(paddr), .pwdata(pwdata), .prdata(a_prdata), .pready(a_pready),
                .pslverr(a_pslverr), .in_valid(in_valid), .in_data(in_data),
                .in_ready(a_in_ready), .out_valid(a_out_valid), .out_data(a_out_data),
                .out_ready(out_ready), .irq(a_irq));
    apb_fifo b (.pclk(pclk), .presetn(presetn), .psel(psel), .penable(penable), .pwrite(pwrite),
                .paddr(paddr), .pwdata(pwdata), .prdata(b_prdata), .pready(b_pready),
                .pslverr(b_pslverr), .in_valid(in_valid), .in_data(in_data),
                .in_ready(b_in_ready), .out_valid(b_out_valid), .out_data(b_out_data),
                .out_ready(out_ready), .irq(b_irq));

    reg f_past_valid = 1'b0;
    always @(posedge pclk) f_past_valid <= 1'b1;
    always @(*) if (!f_past_valid) assume (!presetn);       // reset in the first cycle

    always @(*) if (f_past_valid) begin
        assert (a_prdata    == b_prdata);
        assert (a_pready    == b_pready);
        assert (a_pslverr   == b_pslverr);
        assert (a_in_ready  == b_in_ready);
        assert (a_out_valid == b_out_valid);
        assert (a_out_data  == b_out_data);
        assert (a_irq       == b_irq);
    end
endmodule
`default_nettype wire
