// SPDX-License-Identifier: BSD-3-Clause
// card_bar0 — simulation top of the emulator's RTL backend, step 1 (ADR-EMU-0002 §4.1).
// BAR0 of the card without the PCIe layers: the generated card_io block, and the rest of BAR0 as RAM (what the
// profile's bar0_rest = "ram" says; on the board this is the core's firmware/PIO RAM). The RAM has a valid bit per
// word so a function reset clears it in one cycle, as card_desc.Model.reset() clears its RAM.
// Bus: req (1 cycle) with we/addr/be/wdata; read data comes back registered one cycle later with rvalid.
module card_bar0 #(
    parameter int LEVEL = 0,
    parameter int DEBOUNCE = 4,
    parameter int BAR0_BYTES = 4096,
    parameter bit REST_RAM = 1'b1
) (
    input  logic        clk,
    input  logic        rst_n,
    input  logic        req,
    input  logic        we,
    input  logic [11:2] addr,
    input  logic [3:0]  be,
    input  logic [31:0] wdata,
    output logic [31:0] rdata,
    output logic        rvalid,
    input  logic [2:0]  btn_pin,
    input  logic        link_up,
    input  logic [1:0]  irq_mode,
    output logic [7:0]  led,
    output logic        msi,
    output logic [31:0] msi_bits,
    output logic        intx_assert,
    output logic        intx_deassert,
    output logic        intx,
    output logic [31:0] cnt_write,
    output logic [31:0] cnt_read,
    output logic [31:0] cnt_irq,
    output logic [31:0] cnt_press,
    output logic [31:0] clock_cnt,
    output logic [7:0]  level_id
);
    localparam int WORDS = BAR0_BYTES / 4;
    assign level_id = 8'(LEVEL);

    logic [31:0] cio_rdata;
    logic hit, in_blk, other_ram;
    card_io #(.LEVEL(LEVEL), .DEBOUNCE(DEBOUNCE), .AW(12)) u_card_io (
        .clk, .rst_n, .req, .we, .addr, .be, .wdata, .rdata(cio_rdata), .hit, .in_blk, .other_ram,
        .btn_pin, .led, .link_up, .irq_mode, .msi, .msi_bits, .intx_assert, .intx_deassert, .intx,
        .cnt_write, .cnt_read, .cnt_irq, .cnt_press, .clock_cnt);

    // rest of BAR0: RAM (inside the block: only where the level says 'ram'; outside: REST_RAM)
    logic [31:0] mem [WORDS];
    logic [WORDS-1:0] valid;
    wire in_bar = 32'({addr, 2'b00}) < BAR0_BYTES;
    wire ram_en = in_bar && !hit && (in_blk ? other_ram : REST_RAM);
    wire [31:0] bem = {{8{be[3]}}, {8{be[2]}}, {8{be[1]}}, {8{be[0]}}};
    wire [31:0] ram_old = valid[addr] ? mem[addr] : 32'h0;

    always_ff @(posedge clk or negedge rst_n) begin
        if (!rst_n) begin
            valid <= '0;
            rvalid <= 1'b0;
            rdata <= 32'h0;
        end else begin
            rvalid <= req && !we;
            if (req && !we)
                rdata <= hit ? cio_rdata : (ram_en ? ram_old : 32'h0);
            if (req && we && ram_en) begin
                valid[addr] <= 1'b1;
            end
        end
    end
    always_ff @(posedge clk)
        if (req && we && ram_en) mem[addr] <= (ram_old & ~bem) | (wdata & bem);
endmodule
