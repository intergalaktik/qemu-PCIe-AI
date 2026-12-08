// SPDX-License-Identifier: GPL-3.0-or-later
// SPDX-FileCopyrightText: 2026 Intergalaktik d.o.o.
// rtl_sim --top eerie (emulator backend "eerie"): the pci_eerie W8 endpoint (goran-mahovlic/pci_eerie, branch
// gatemate-w8: EERIE_W8, x1 Gen1 on a 64-bit PIPE at 31.25 MHz, BAR0 application eerie_bar0_app) at its PIPE,
// behind openPCIE_BFM's RC model (RCPIPEx1__pcieVHost, VProc node 2) whose program is rtl/chili/a7rc_emu/VUserMain2.cpp
// built with EMU_TOP="eerie" (CMP v2 server, the same program as --backend chili).
//
// The PIPE adapter is openPCIE_BFM's pipe_phy_core, as in openCologne-PCIE's phy_vproc_rc (the chili backend):
// PhyStatus, receiver detection and electrical idle both ways. eerie has no pipe_if, so its raw PIPE ports are wired
// to pipe_phy_core here; the clocks are those of openCologne-PCIE 5.sim/tb.sv (PCLK = 250 MHz * 8 / 64 = 31.25 MHz).
// eerie's own reset is m2_pcie_top's: PHY ready, then 255 PCLK with PhyStatus low. Everything below the PIPE (the
// GateMate CC_SERDES glue eerie_ccs_phy, its elastic buffer and its counters) is not simulated: phy_dbgc = 0.
//
// EMU_EERIE_MSI (make MSI=1, simulation only, NOT the board): the core with its MSI capability on and a doorbell
// in this bench: a 1-DW MWr with data 0x4D534921 ("MSI!") to BAR0 0x3C pulses CFGINTERRUPTN once (see Makefile).
// The module must be "tb" with a task Fatal (pcieVHost calls tb.Fatal).
`timescale 1ns / 10ps
module tb #(
   parameter      RUN_SIM_US     = 10000,
                  PIPE_DATAWIDTH = 64
)();
  localparam HALF_CLK_P_PERIOD_PS = 2_500;
  localparam HALF_PCIE_PERIOD_PS  = 2_000;                       // 250 MHz symbol clock (Gen1)
  localparam HALF_PIPE_PERIOD_PS  = HALF_PCIE_PERIOD_PS * PIPE_DATAWIDTH / 8;
  localparam RST_CYLES            = 10;

  logic rst_n = 1'b0;
  bit   pclk  = 1'b0;

  initial begin
    fork
      begin : board_rst_n
        #(HALF_CLK_P_PERIOD_PS * RST_CYLES * 1ns / 1000.0) rst_n <= 1'b1;
      end
      forever begin : pipe_clock_gen
        #(HALF_PIPE_PERIOD_PS * 1ns / 1000.0) pclk = ~pclk;
      end
      begin : run_sim
        #(RUN_SIM_US * 1us);
        $fatal(1, "time limit of %0d us: no RC MODEL RESULT", RUN_SIM_US);
      end
    join
  end

  openPCIE_BFM_pkg::vh_sym_t    [PIPE_DATAWIDTH/8-1:0] down;
  openPCIE_BFM_pkg::vh_rx_sym_t [PIPE_DATAWIDTH/8-1:0] up;

  // ---------------- EP: pci_eerie W8 + BAR0 application, at its PIPE ----------------
  wire        phy_rdy;
  wire [63:0] rxd, txd;
  wire [7:0]  rxk, txk;
  wire        rxv, rxei, phys, txei, txc, det, pol;
  wire [2:0]  rxs;
  wire [1:0]  pd;
  wire [5:0]  ltssm;
  wire        lnk, phylnk;

  // the PHY: openPCIE_BFM's PIPE PHY core (the chili backend's phy_vproc_rc wraps the same module)
  pipe_phy_core #(
      .LANES        (1),
      .BYTES        (PIPE_DATAWIDTH / 8),
      .RDY_LAT      (15),
      .RCVRDET_LAT  (4)
  ) u_phy (
      .pclk         (pclk),
      .rst_n        (rst_n),
      .phy_rdy      (phy_rdy),
      .mac_reset    (!rst_n),
      .powerdown    (pd),
      .rate         (1'b0),               // Gen1 only (EERIE_W8)
      .tx_detect_rx (det),
      .tx_elec_idle (txei),
      .tx_data      (txd),
      .tx_datak     (txk),
      .phy_status   (phys),
      .rx_status    (rxs),
      .rx_valid     (rxv),
      .rx_elec_idle (rxei),
      .rx_data      (rxd),
      .rx_datak     (rxk),
      .rcvr_present (1'b1),
      .host_rx      (up),
      .host_tx      (down)
  );

  // EP reset as m2_pcie_top: PHY ready, then 255 PCLK with PhyStatus low
  reg [7:0] hold = 8'd0;
  always @(posedge pclk or negedge rst_n)
    if (!rst_n) hold <= 8'd0;
    else if (!phy_rdy || phys && hold != 8'hFF) hold <= 8'd0;
    else if (hold != 8'hFF) hold <= hold + 1'b1;
  wire ep_rst_n = (hold == 8'hFF);

`ifdef EMU_EERIE_MSI
  // simulation-only doorbell (MSI=1): a 1-DW MWr of 0x4D534921 to BAR0 0x3C, seen on the BAR0 application's TRN RX
  // (3DW header beat 2: [63:32] address, [31:0] data, byte-swapped as on the link), pulses CFGINTERRUPTN low until the
  // core acknowledges it (CFGINTERRUPTRDYN low), as a Xilinx 7-series user application does
  logic emu_int_n = 1'b1;
  wire  emu_int_rdy_n;
  reg   emu_hdr2 = 1'b0;
  always @(posedge pclk) begin
    if (ep.rsrc && ep.rdst) emu_hdr2 <= ep.rsof && !ep.reof;
    if (ep.rsrc && ep.rdst && emu_hdr2 && ep.rd[37:34] == 4'hF && ep.rd[31:0] == 32'h2149534D) emu_int_n <= 1'b0;
    else if (!emu_int_n && !emu_int_rdy_n) emu_int_n <= 1'b1;
  end
  always @(negedge emu_int_n) $display("%t tb: MSI doorbell: CFGINTERRUPTN low", $time);
  always @(negedge emu_int_rdy_n) $display("%t tb: MSI doorbell: CFGINTERRUPTRDYN (the core took it)", $time);
`endif

  eerie_w8_ep #(.FAST_TRAIN("FALSE"), .ADDR_XOR(4'd8)) ep (
    .pclk(pclk), .uclk(pclk), .sys_rst_n(ep_rst_n),
    .pipe_rxdata(rxd), .pipe_rxdatak(rxk), .pipe_rxvalid(rxv), .pipe_rxelecidle(rxei),
    .pipe_rxstatus(rxs), .pipe_phystatus(phys),
    .pipe_txdata(txd), .pipe_txdatak(txk), .pipe_txelecidle(txei), .pipe_txcompliance(txc),
    .pipe_powerdown(pd), .pipe_txdetectrx(det), .pipe_rxpolarity(pol), .pipe_rate(),
    .ltssm(ltssm), .phy_lnk_up(phylnk), .lnk_up(lnk)
`ifdef EERIE_DBGCNT
   ,.phy_dbgc(64'd0)                     // the CC_SERDES glue's counters: below the PIPE, not simulated
`endif
  );

  // ---------------- host: RCPIPEx1__pcieVHost at VProc node 2 ----------------
  RCPIPEx1__pcieVHost #(
    .NodeNum   (2),
    .DataWidth (PIPE_DATAWIDTH),
    .DllBytes  (PIPE_DATAWIDTH / 8)
  ) u_rc (
    .pclk(pclk), .nreset(rst_n),
    .Tx(down), .Rx(up),
    .pipe_dn_pclk(), .pipe_dn_data(), .pipe_dn_datak(), .pipe_up_pclk(), .pipe_up_data(), .pipe_up_datak(),
    .dll_clk(pclk), .dll_rx_data(), .dll_rx_tlp_valid(), .dll_rx_tlp_first(), .dll_rx_tlp_last(),
    .dll_rx_hdr_credit(), .dll_rx_data_credit(), .dll_rx_update_type(), .dll_rx_packet_type(), .dll_rx_dllp_valid(),
    .dllp_clk(), .dllp_dn_data(), .dllp_dn_valid(), .dllp_up_data(), .dllp_up_valid(),
    .tx_clk(), .tx_tlp_data(), .tx_tlp_sop(), .tx_tlp_eop(), .tx_tlp_valid(),
    .tx_peer_data(), .tx_peer_sop(), .tx_peer_eop(), .tx_peer_valid(),
    .rx_clk(), .rx_tlp_data(), .rx_tlp_sop(), .rx_tlp_eop(), .rx_tlp_valid(),
    .rx_peer_data(), .rx_peer_sop(), .rx_peer_eop(), .rx_peer_valid()
  );

  task Fatal;
    $fatal(1, "pcieVHost fatal: the RC model's FAIL, or a bad VProc access");
  endtask

  // ---------------- monitors (rtl_sim.log) ----------------
  reg [5:0] ltq = 6'h3F;
  always @(posedge pclk) if (ltssm != ltq) begin ltq <= ltssm; $display("%t tb: EP LTSSM 0x%02h", $time, ltssm); end
  always @(lnk) $display("%t tb: EP DL up = %b", $time, lnk);
  int rxerr_l0 = 0, l0_exits = 0;
  reg l0q = 1'b0;
  always @(posedge pclk) begin
    l0q <= (ltssm == 6'h16);
    if (l0q && ltssm != 6'h16) l0_exits++;
    if (ep.core.eerie.rx_err && phylnk && ltssm == 6'h16) rxerr_l0++;
  end
  final $display("tb: eerie end: LTSSM 0x%02h lnk_up %b; rx_err in L0 %0d; L0 exits %0d", ltssm, lnk, rxerr_l0, l0_exits);
endmodule
