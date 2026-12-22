// Stage 1 smoke design: 8-bit counter with async active-low reset and sync clear.
module counter (
    input  wire       clk,
    input  wire       rst_n,
    input  wire       en,
    input  wire       clr,
    output reg  [7:0] q
);
    always @(posedge clk or negedge rst_n) begin
        if (!rst_n)   q <= 8'd0;
        else if (clr) q <= 8'd0;
        else if (en)  q <= q + 8'd1;
    end
endmodule
