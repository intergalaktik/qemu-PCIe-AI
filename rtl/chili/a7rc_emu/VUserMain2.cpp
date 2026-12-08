// SPDX-License-Identifier: GPL-3.0-or-later
// SPDX-FileCopyrightText: 2026 Intergalaktik d.o.o.
// SPDX-FileCopyrightText: 2025-2026 Chili.CHIPS
//   The A7RC link profile constants (A7RC_*), the start-up sequence in VUserMain2() and the tag and
//   link-time helpers follow openPCIE_BFM 3.sw/a7rc/VUserMain2.cpp, Copyright (c) 2025-2026 Chili.CHIPS,
//   BSD-3-Clause (its notice: THIRD_PARTY_NOTICES.md). This file links pcieVHost and VProc (GPL-3.0-or-later),
//   so it is under GPL-3.0-or-later, see rtl/chili/COPYING.
//==========================================================================
// rtl_sim --top chili: the RC program of the PCIe card emulator (ADR-EMU-0002 §4.2, step 2)
//
// The chili EP (openCologne-PCIE: MAC, DLL, TL, config space, SOC + firmware, BAR2 Burst PIO,
// LitePCIe DMA) runs under Verilator at its PIPE, exactly as in openCologne-PCIE/5.sim
// (make EP=rtl). This file replaces only the program of VProc node 2 (the RC model,
// RCPIPEx1__pcieVHost): instead of the A7RC tester it serves CMP v2 frames from card_vfu.
//
//   card_vfu --CMP v2--> this program --TLPs (pcieVHost)--> PIPE --> chili pcie_top
//     RD/WR bar,off   -> MRd/MWr to the BAR's internal address; RD waits for the CplD
//     CFG_RD/CFG_WR   -> CfgRd0/CfgWr0 (CFG_RD answered by CFG_RD_RESP)
//     IRQ_MODE msi    -> the RTL's MSI capability: sentinel address/data + MSI Enable
//   chili requests (CONFIG_DISABLE_MEM: they reach VUserInput_2, not pcieVHost's memory):
//     MWr to the MSI sentinel  -> IRQ frame (an MSI in the guest)
//     MWr to 0x00200000 (1 DW) -> the firmware's doorbell marker (openPCIE_BFM ep_msi.h): logged only
//     other MWr               -> DMA_WR + payload (card_vfu writes guest RAM)
//     MRd                     -> DMA_RD, wait for DMA_RD_RESP, CplDs split at MPS/RCB (UR if unmapped)
//
// Environment: EMU_CMP=<unix socket path> (required), EMU_LOG=<JSONL witness log>,
//              EMU_ACTIVE_US=<us of simulated time the link keeps running after the last TLP, default 2000>
// The A7RC spec checker (a7rc_check.cpp) watches every TLP and DLLP; its table is printed when
// card_vfu disconnects, which also ends the simulation.
//==========================================================================

#include <errno.h>
#include <fcntl.h>
#include <inttypes.h>
#include <poll.h>
#include <stdarg.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <sys/stat.h>
#include <sys/un.h>
#include <time.h>
#include <unistd.h>

#include <deque>
#include <string>
#include <vector>

#include "VProcClass.h"
#include "pcieModelClass.h"

extern "C"
{
#include "ltssm.h"
}

#include "a7rc_check.h"

// EMU_TOP: the backend name in the console lines ("===> rtl_sim <top>: ..."); rtl/eerie builds this file with "eerie"
#ifndef EMU_TOP
#define EMU_TOP "chili"
#endif

#ifndef LO_NIBBLE_MASK
#define LO_NIBBLE_MASK 0x0f       // pcie.h's GET_TLP_FBE/LBE use it; pcie_utils.h (C only) defines it
#endif

// ---- the Artix-7 RC profile, as openPCIE_BFM 3.sw/a7rc/VUserMain2.cpp sets it
#define A7RC_POLL_ACTIVE_TS1  17
#define A7RC_N_FTS            255
#define A7RC_TS_CTL           0x00
#define A7RC_SKP_INTERVAL     1474
#define A7RC_ACK_TICKS        92
#define A7RC_CFG_IDLE_TICKS   17
#define A7RC_INITFC_TICKS     88
#define A7RC_P_HDR_CR         32
#define A7RC_P_DATA_CR        437
#define A7RC_NP_HDR_CR        12
#define A7RC_NP_DATA_CR       24

#define RC_ID                 0x10ee        // the RC's Requester/Completer ID (as the A7RC firmware)
#define EP_CFG                (1 << 24)     // bus 1, device 0, function 0
#define WINDOW_BASE           0x80000000u   // the internal bus addresses of the BARs
#define NUM_BARS              6
#define CPL_TIMEOUT_NS        2178670       // the A7RC firmware's Completion timeout
#define RCB                   64
#define MSI_ADDR              0xfee00000u   // the sentinel: the RTL's MSI MWr goes here (never guest RAM)
#define MSI_DATA              0x4d51u
#define DOORBELL_MARKER       0x00200000u   // chili firmware's doorbell marker address (3.sw/EP/main.c)

// ---- CMP v2 (cmproto.py, vfu/card_vfu.c)
enum
{
    CMP_RD = 0x01, CMP_WR = 0x02, CMP_RD_RESP = 0x81, CMP_IRQ = 0x10, CMP_IRQ_MODE = 0x11, CMP_RESET = 0x20,
    CMP_HELLO = 0x30, CMP_CFG_RD = 0x40, CMP_CFG_WR = 0x41, CMP_CFG_RD_RESP = 0xC0, CMP_DMA_RD = 0x50,
    CMP_DMA_WR = 0x51, CMP_DMA_RD_RESP = 0xD0, CMP_STATS = 0x62, CMP_STATS_RESP = 0xE2,
};
#define CMP_VERSION 2

typedef struct __attribute__((packed))
{
    uint8_t  type, bar, size, flags;
    uint32_t seq;
    uint64_t addr, data;
} cmp_t;
static_assert(sizeof(cmp_t) == 24, "a CMP frame is 24 bytes");

struct Frame
{
    cmp_t                h;
    std::vector<uint8_t> payload;
};

// CRC-32 (IEEE, as zlib's crc32()) of DMA payloads for the log
static unsigned long crc32(unsigned long c, const uint8_t *p, size_t n)
{
    c = ~c & 0xffffffffu;
    while (n--)
    {
        c ^= *p++;
        for (int k = 0; k < 8; k++)
        {
            c = (c >> 1) ^ (0xedb88320u & (0u - (c & 1)));
        }
    }
    return ~c & 0xffffffffu;
}

// ---- state
static int             rc_node = 2;
static pcieModelClass *pcie;
static int             tx_tag  = 0;
static int             errors  = 0;

struct Cpl
{
    bool    seen;
    int     status, bytes;
    uint8_t data[4096];
};
static Cpl cpl[32];

struct EpRd
{
    uint64_t addr;
    int      len_dw, fbe, lbe, tag;
    uint32_t rid;
};
static std::deque<EpRd> ep_rd;

static uint32_t bar_base[NUM_BARS], bar_size[NUM_BARS];
static uint32_t id_dw, class_dw, subsys_dw;
static int      msi_cap, vsc_cap, pcie_cap;
static bool     msi_on;
static uint32_t mps = 128;
static uint64_t last_active_ns;
static uint64_t active_ns = 2000000;

static struct
{
    uint64_t rd, wr, cfg_rd, cfg_wr, dma_rd, dma_rd_bytes, dma_wr, dma_wr_bytes, msi, marker, ur, timeouts, msg;
} st;

// ---- log
static FILE  *wlog;
static double t_start;

static double now_s(void)
{
    struct timespec t;
    clock_gettime(CLOCK_MONOTONIC, &t);
    return t.tv_sec + t.tv_nsec * 1e-9;
}

static void wlogf(const char *op, const char *fmt, ...) __attribute__((format(printf, 2, 3)));
static void wlogf(const char *op, const char *fmt, ...)
{
    if (!wlog)
    {
        return;
    }
    fprintf(wlog, "{\"t\": %.6f, \"sim_ns\": %" PRIu64 ", \"src\": \"rtl\", \"op\": \"%s\"", now_s() - t_start,
            GetLinkTimeNs(rc_node), op);
    va_list ap;
    va_start(ap, fmt);
    vfprintf(wlog, fmt, ap);
    va_end(ap);
    fputs("}\n", wlog);
}

// ---- CMP socket: non-blocking, with an input queue and an output buffer, so that neither side can
//      block the other (card_vfu may write while this program waits for a DMA_RD_RESP, and the reverse)
static int                cfd = -1;
static std::string        outbuf;
static std::vector<char>  inbuf;
static std::deque<Frame>  inq;
static bool               peer_gone;

static void parse_in(void)
{
    size_t pos = 0;
    while (inbuf.size() - pos >= sizeof(cmp_t))
    {
        Frame f;
        memcpy(&f.h, &inbuf[pos], sizeof(cmp_t));
        size_t need = sizeof(cmp_t);
        if (f.h.type == CMP_DMA_RD_RESP && !(f.h.flags & 1))
        {
            need += f.h.data;
        }
        if (inbuf.size() - pos < need)
        {
            break;
        }
        f.payload.assign(inbuf.begin() + pos + sizeof(cmp_t), inbuf.begin() + pos + need);
        inq.push_back(std::move(f));
        pos += need;
    }
    inbuf.erase(inbuf.begin(), inbuf.begin() + pos);
}

// Moves bytes both ways. wait_ms: how long poll() may sleep when there is nothing to do
static void pump(int wait_ms)
{
    if (peer_gone)
    {
        return;
    }
    struct pollfd p = {cfd, (short)(POLLIN | (outbuf.empty() ? 0 : POLLOUT)), 0};
    if (poll(&p, 1, wait_ms) <= 0)
    {
        return;
    }
    if (p.revents & (POLLIN | POLLHUP | POLLERR))
    {
        char    b[65536];
        ssize_t r = read(cfd, b, sizeof b);
        if (r > 0)
        {
            inbuf.insert(inbuf.end(), b, b + r);
            parse_in();
        }
        else if (r == 0 || (errno != EAGAIN && errno != EINTR))
        {
            peer_gone = true;
            return;
        }
    }
    if ((p.revents & POLLOUT) && !outbuf.empty())
    {
        ssize_t w = write(cfd, outbuf.data(), outbuf.size());
        if (w > 0)
        {
            outbuf.erase(0, (size_t)w);
        }
        else if (w < 0 && errno != EAGAIN && errno != EINTR)
        {
            peer_gone = true;
        }
    }
}

static void flush_out(void)
{
    while (!outbuf.empty() && !peer_gone)
    {
        pump(100);
    }
}

static void send_frame(uint8_t type, uint64_t addr, uint64_t data, uint32_t seq = 0, uint8_t size = 0,
                       const uint8_t *payload = nullptr, size_t n = 0, uint8_t flags = 0)
{
    cmp_t k = {type, 0, size, flags, seq, addr, data};
    outbuf.append((const char *)&k, sizeof k);
    if (n)
    {
        outbuf.append((const char *)payload, n);
    }
    pump(0);
}

// ---- requests to the EP
static int next_tag(void)
{
    int tag = tx_tag++ & 0x1f;
    for (int n = 1; ChkTagLive(tag); n++)
    {
        if (n % 32 == 0)
        {
            LinkIdle(1, rc_node);
        }
        tag = tx_tag++ & 0x1f;
    }
    return tag;
}

static void serve_ep(void);

// Runs the link until the Completion with 'tag' is in; false after the timeout
static bool wait_cpl(int tag)
{
    uint64_t t0 = GetLinkTimeNs(rc_node);
    while (!cpl[tag].seen)
    {
        if (GetLinkTimeNs(rc_node) > t0 + CPL_TIMEOUT_NS)
        {
            return false;
        }
        LinkIdle(1, rc_node);
        serve_ep();
    }
    return true;
}

// One non-posted request (MRd, CfgRd0, CfgWr0) with its Completion. Returns the status (8: timeout);
// the data, in address order, in buf (n bytes from the byte at 'addr')
#define ST_TIMEOUT 8
static int request(int type, uint64_t addr, int n, const uint8_t *wdata, uint8_t *buf)
{
    PktData_t pw[8] = {};
    for (int i = 0; wdata && i < n && i < 8; i++)
    {
        pw[i] = wdata[i];
    }
    for (int retry = 0; retry < 100; retry++)
    {
        int tag        = next_tag();
        cpl[tag].seen  = false;
        switch (type)
        {
        case TL_CFGRD0:
            pcie->cfgRead(addr, n, tag, RC_ID, SEND);
            break;
        case TL_CFGWR0:
            pcie->cfgWrite(addr, pw, n, tag, RC_ID, SEND);
            break;
        default:
            pcie->memRead(addr, n, tag, RC_ID, SEND);
            break;
        }
        if (!wait_cpl(tag))
        {
            st.timeouts++;
            if (buf)
            {
                memset(buf, 0xff, n);
            }
            return ST_TIMEOUT;
        }
        if (cpl[tag].status == CPL_CRS)
        {
            LinkIdle(25000, rc_node);
            continue;
        }
        if (buf)
        {
            if (cpl[tag].status == CPL_SUCCESS)
            {
                memcpy(buf, cpl[tag].data + (addr & 3), n);
            }
            else
            {
                memset(buf, 0xff, n);    // UR/CA: what a real RC returns
            }
        }
        last_active_ns = GetLinkTimeNs(rc_node);
        return cpl[tag].status;
    }
    return CPL_CRS;
}

static uint32_t cfg_rd32(int reg)
{
    uint8_t b[4];
    if (request(TL_CFGRD0, EP_CFG | (reg & ~3), 4, nullptr, b) != CPL_SUCCESS)
    {
        VPrint("**** ERROR: rtl_sim " EMU_TOP ": CfgRd 0x%03x failed\n", reg);
        errors++;
        return 0xffffffff;
    }
    return b[0] | (b[1] << 8) | (b[2] << 16) | ((uint32_t)b[3] << 24);
}

static void cfg_wr(int reg, uint32_t v, int n = 4)
{
    uint8_t b[4] = {(uint8_t)v, (uint8_t)(v >> 8), (uint8_t)(v >> 16), (uint8_t)(v >> 24)};
    if (request(TL_CFGWR0, EP_CFG | reg, n, b, nullptr) != CPL_SUCCESS)
    {
        VPrint("**** ERROR: rtl_sim " EMU_TOP ": CfgWr 0x%03x failed\n", reg);
        errors++;
    }
}

static int find_cap(int id)
{
    for (int ptr = cfg_rd32(0x34) & 0xfc, n = 0; ptr >= 0x40 && n < 48; n++)
    {
        uint32_t h = cfg_rd32(ptr);
        if ((h & 0xff) == (uint32_t)id)
        {
            return ptr;
        }
        ptr = (h >> 8) & 0xfc;
    }
    return 0;
}

// The RTL's MSI capability: the sentinel address/data and MSI Enable from the guest's IRQ mode
static void set_msi(bool on)
{
    if (!msi_cap)
    {
        return;
    }
    uint32_t ctl = cfg_rd32(msi_cap);
    bool     b64 = (ctl >> 23) & 1;
    if (on)
    {
        cfg_wr(msi_cap + 4, MSI_ADDR);
        if (b64)
        {
            cfg_wr(msi_cap + 8, 0);
        }
        cfg_wr(msi_cap + (b64 ? 12 : 8), MSI_DATA);
    }
    cfg_wr(msi_cap, (ctl & ~0x00710000u) | (on ? 0x00010000u : 0));
    msi_on = on;
    wlogf("msi_enable", ", \"v\": %d", on);
}

// ---- the EP's requests
static void VUserInput_2(pPkt_t pkt, int status, void *usrptr)
{
    (void)status;
    (void)usrptr;
    if (pkt->seq != DLLP_SEQ_ID)
    {
        PktData_t *d    = pkt->data;
        int        type = GET_TLP_TYPE(d) & TLP_TYPE_MASK;
        last_active_ns  = GetLinkTimeNs(rc_node);

        if (type == TL_CPL || type == TL_CPLD || type == TL_CPLLK || type == TL_CPLDLK)
        {
            int tag          = GET_CPL_TAG(d) & 0x1f;
            cpl[tag].status  = GET_CPL_STATUS(d);
            cpl[tag].bytes   = pkt->ByteCount;
            for (int i = 0; i < (int)pkt->ByteCount && i < (int)sizeof cpl[tag].data; i++)
            {
                cpl[tag].data[i] = GET_TLP_PAYLOAD_PTR(d)[i];
            }
            cpl[tag].seen = true;
        }
        else if (type == TL_MWR32 || type == TL_MWR64)
        {
            uint64_t addr = (type == TL_MWR32) ? GET_TLP_3DW_ADDRESS(d) : GET_TLP_4DW_ADDRESS(d);
            addr &= ~3ull;
            int      len  = GET_TLP_LENGTH(d);
            int      fbe  = GET_TLP_FBE(d), lbe = GET_TLP_LBE(d);
            const PktData_t *p = GET_TLP_PAYLOAD_PTR(d);
            if (msi_on && addr == MSI_ADDR && len == 1)
            {
                uint32_t v = p[0] | (p[1] << 8);
                st.msi++;
                wlogf("msi", ", \"v\": \"0x%x\", \"n\": %" PRIu64, v, st.msi);
                if (v != MSI_DATA)
                {
                    VPrint("**** ERROR: rtl_sim " EMU_TOP ": MSI with data 0x%x, programmed 0x%x\n", v, MSI_DATA);
                    errors++;
                }
                send_frame(CMP_IRQ, 0, 1);
            }
            else if (addr == DOORBELL_MARKER && len == 1)
            {
                uint32_t v = p[0] | (p[1] << 8) | (p[2] << 16) | ((uint32_t)p[3] << 24);
                st.marker++;
                wlogf("msi_marker", ", \"adr\": \"0x%" PRIx64 "\", \"v\": \"0x%08x\"", addr, v);
            }
            else
            {
                // the enabled bytes: from the first set bit of fbe to the last of lbe (contiguous, as LitePCIe sends)
                int first = __builtin_ctz(fbe ? fbe : 1);
                int last  = (len == 1) ? 31 - __builtin_clz(fbe ? fbe : 1) : 4 * (len - 1) + 31 - __builtin_clz(lbe ? lbe : 1);
                int n     = last - first + 1;
                std::vector<uint8_t> buf(p + first, p + first + n);
                for (size_t i = 0; i < buf.size(); i++)
                {
                    buf[i] = p[first + i] & 0xff;
                }
                st.dma_wr++;
                st.dma_wr_bytes += n;
                wlogf("dma_wr", ", \"adr\": \"0x%" PRIx64 "\", \"len\": %d, \"crc32\": \"0x%08lx\"", addr + first, n,
                      crc32(0, buf.data(), n));
                send_frame(CMP_DMA_WR, addr + first, (uint64_t)n, 0, 0, buf.data(), buf.size());
            }
        }
        else if (type == TL_MRD32 || type == TL_MRD64)
        {
            EpRd r;
            r.addr   = ((type == TL_MRD32) ? GET_TLP_3DW_ADDRESS(d) : GET_TLP_4DW_ADDRESS(d)) & ~3ull;
            r.len_dw = GET_TLP_LENGTH(d);
            r.fbe    = GET_TLP_FBE(d);
            r.lbe    = GET_TLP_LBE(d);
            r.tag    = GET_TLP_TAG(d);
            r.rid    = GET_TLP_RID(d);
            ep_rd.push_back(r);
        }
        else if ((type & 0x38) == 0x30)
        {
            st.msg++;
            wlogf("msg", ", \"code\": \"0x%02x\"", d[TLP_TYPE_BYTE_OFFSET + 7]);
        }
        else
        {
            VPrint("**** ERROR: rtl_sim " EMU_TOP ": unexpected TLP of type 0x%02x from the endpoint\n", type);
            errors++;
        }
    }
    DISCARD_PACKET(pkt);
}

static uint32_t dma_seq;

// The EP's memory reads: guest RAM through card_vfu, then CplDs no longer than MPS, split on MPS-aligned
// (so RCB-aligned) boundaries; an unmapped address gets an Unsupported Request Completion
static void serve_ep(void)
{
    while (!ep_rd.empty())
    {
        EpRd r = ep_rd.front();
        ep_rd.pop_front();
        uint32_t n   = 4 * r.len_dw;
        uint32_t seq = ++dma_seq;
        send_frame(CMP_DMA_RD, r.addr, n, seq);
        Frame resp;
        bool  got = false;
        while (!got && !peer_gone)
        {
            for (auto it = inq.begin(); it != inq.end(); ++it)
            {
                if (it->h.type == CMP_DMA_RD_RESP && it->h.seq == seq)
                {
                    resp = std::move(*it);
                    inq.erase(it);
                    got = true;
                    break;
                }
            }
            if (!got)
            {
                pump(100);
            }
        }
        st.dma_rd++;
        if (!got || (resp.h.flags & 1) || resp.payload.size() != n)
        {
            st.ur++;
            wlogf("dma_rd", ", \"adr\": \"0x%" PRIx64 "\", \"len\": %u, \"ur\": 1", r.addr, n);
            pcie->partCompletion(0, nullptr, CPL_UNSUPPORTED, 0, 0, 0, 0, r.tag, RC_ID, r.rid, SEND);
            continue;
        }
        st.dma_rd_bytes += n;
        wlogf("dma_rd", ", \"adr\": \"0x%" PRIx64 "\", \"len\": %u, \"crc32\": \"0x%08lx\"", r.addr, n,
              crc32(0, resp.payload.data(), n));
        std::vector<PktData_t> pd(resp.payload.begin(), resp.payload.end());
        uint64_t cur = r.addr, end = r.addr + n;
        bool     first = true;
        while (cur < end)
        {
            uint64_t stop = (cur & ~(uint64_t)(mps - 1)) + mps;
            if (stop > end)
            {
                stop = end;
            }
            int rlength = (int)((end - cur) / 4), length = (int)((stop - cur) / 4);
            int fbe = first ? r.fbe : 0xf;
            int lbe = (r.len_dw == 1) ? 0 : r.lbe;
            pcie->partCompletion(cur, pd.data() + (cur - r.addr), CPL_SUCCESS, fbe, lbe,
                                 rlength, length, r.tag, RC_ID, r.rid, SEND);
            first = false;
            cur   = stop;
        }
        last_active_ns = GetLinkTimeNs(rc_node);
    }
}

// ---- start-up: train, enumerate, place the BARs
static void enumerate(void)
{
    id_dw = cfg_rd32(0x00);
    VPrint("===> rtl_sim " EMU_TOP ": Vendor/Device ID 0x%08x\n", id_dw);
    cfg_wr(0x04, 0);
    uint32_t next = 0;
    for (int i = 0; i < NUM_BARS; i++)
    {
        int reg = 0x10 + 4 * i;
        cfg_wr(reg, 0xffffffff);
        uint32_t lo = cfg_rd32(reg);
        if (lo == 0 || (lo & 1))
        {
            cfg_wr(reg, 0);
            continue;
        }
        bool     is64 = ((lo >> 1) & 3) == 2;
        uint32_t size = ~(lo & 0xfffffff0) + 1;
        uint32_t base = (next + size - 1) & ~(size - 1);
        cfg_wr(reg, WINDOW_BASE + base);
        if (is64)
        {
            cfg_wr(reg + 4, 0);
        }
        bar_base[i] = WINDOW_BASE + base;
        bar_size[i] = size;
        next        = base + size;
        VPrint("===> rtl_sim " EMU_TOP ": BAR%d %u KiB at 0x%08x\n", i, size >> 10, bar_base[i]);
        if (is64)
        {
            i++;
        }
    }
    cfg_wr(0x04, 0x2);    // Memory Space Enable; Bus Master Enable follows the guest's Command register
    class_dw  = cfg_rd32(0x08);
    subsys_dw = cfg_rd32(0x2c);
    msi_cap   = find_cap(0x05);
    vsc_cap   = find_cap(0x09);
    pcie_cap  = find_cap(0x10);
    if (pcie_cap)
    {
        // Max_Payload_Size: the largest the EP supports, 256 bytes at most (the A7RC tester's SetMps)
        uint32_t sup = 128u << (cfg_rd32(pcie_cap + 4) & 7);
        uint32_t want = sup > 256 ? 256 : sup;
        if (want != 128)
        {
            uint32_t v = cfg_rd32(pcie_cap + 8);
            cfg_wr(pcie_cap + 8, (v & 0x0000ff1f) | ((want == 256 ? 1u : 0u) << 5));
            ChkMps(want);
            SetMaxPayload(want, rc_node);
        }
        mps = want;
    }
    VPrint("===> rtl_sim " EMU_TOP ": class 0x%08x, subsystem 0x%08x, MSI cap 0x%02x, VSC 0x%02x, PCIe cap 0x%02x, MPS %u\n",
           class_dw, subsys_dw, msi_cap, vsc_cap, pcie_cap, mps);
}

static void stats_print(double wall)
{
    uint64_t mmio = st.rd + st.wr;
    VPrint("===> rtl_sim " EMU_TOP ": %" PRIu64 " MMIO reads, %" PRIu64 " writes, %" PRIu64 " config reads, %" PRIu64
           " writes; DMA %" PRIu64 " reads (%" PRIu64 " B), %" PRIu64 " writes (%" PRIu64 " B); %" PRIu64
           " MSI, %" PRIu64 " doorbell markers, %" PRIu64 " UR, %" PRIu64 " timeouts\n",
           st.rd, st.wr, st.cfg_rd, st.cfg_wr, st.dma_rd, st.dma_rd_bytes, st.dma_wr, st.dma_wr_bytes, st.msi,
           st.marker, st.ur, st.timeouts);
    VPrint("===> rtl_sim " EMU_TOP ": %.1f s wall, %.3f ms simulated (%.3f ms/s), %.0f MMIO/s\n", wall,
           GetLinkTimeNs(rc_node) / 1e6, GetLinkTimeNs(rc_node) / 1e6 / (wall > 0 ? wall : 1), mmio / (wall > 0 ? wall : 1));
}

static int listen_on(const char *path)
{
    int s = socket(AF_UNIX, SOCK_STREAM | SOCK_CLOEXEC, 0);
    struct sockaddr_un a = {};
    a.sun_family = AF_UNIX;
    if (s < 0 || strlen(path) >= sizeof a.sun_path)
    {
        return -1;
    }
    snprintf(a.sun_path, sizeof a.sun_path, "%s", path);
    unlink(path);
    mode_t old = umask(077);
    int    r   = bind(s, (struct sockaddr *)&a, sizeof a);
    umask(old);
    if (r < 0 || listen(s, 1) < 0)
    {
        return -1;
    }
    return s;
}

// One frame from card_vfu (not a DMA_RD_RESP: those are taken by serve_ep())
static void handle(const Frame &f)
{
    const cmp_t &k = f.h;
    switch (k.type)
    {
    case CMP_WR:
    {
        uint64_t addr = bar_base[k.bar < NUM_BARS ? k.bar : 0] + k.addr;
        PktData_t b[8];
        for (int i = 0; i < 8; i++)
        {
            b[i] = (k.data >> (8 * i)) & 0xff;
        }
        pcie->memWrite(addr, b, k.size, next_tag(), RC_ID, SEND);
        st.wr++;
        last_active_ns = GetLinkTimeNs(rc_node);
        wlogf("wr", ", \"bar\": %d, \"off\": \"0x%04" PRIx64 "\", \"size\": %d, \"v\": \"0x%" PRIx64 "\"", k.bar, k.addr,
              k.size, k.data);
        break;
    }
    case CMP_RD:
    {
        uint64_t addr = bar_base[k.bar < NUM_BARS ? k.bar : 0] + k.addr;
        uint8_t  b[8] = {};
        uint64_t t0 = GetLinkTimeNs(rc_node);
        double   w0 = now_s();
        int      s  = request(TL_MRD32, addr, k.size, nullptr, b);
        uint64_t v  = 0;
        memcpy(&v, b, k.size);
        st.rd++;
        wlogf("rd", ", \"bar\": %d, \"off\": \"0x%04" PRIx64 "\", \"size\": %d, \"v\": \"0x%" PRIx64
              "\", \"st\": %d, \"lat_sim_ns\": %" PRIu64 ", \"lat_us\": %.0f",
              k.bar, k.addr, k.size, v, s, GetLinkTimeNs(rc_node) - t0, (now_s() - w0) * 1e6);
        send_frame(CMP_RD_RESP, k.addr, v, k.seq, k.size);
        break;
    }
    case CMP_CFG_RD:
    {
        uint32_t v = cfg_rd32((int)k.addr);
        int      sh = 8 * (k.addr & 3);
        uint64_t r = (k.size >= 4) ? v : ((v >> sh) & ((1u << (8 * k.size)) - 1));
        st.cfg_rd++;
        wlogf("cfg_rd", ", \"off\": \"0x%03" PRIx64 "\", \"v\": \"0x%" PRIx64 "\"", k.addr, r);
        send_frame(CMP_CFG_RD_RESP, k.addr, r, k.seq, k.size);
        break;
    }
    case CMP_CFG_WR:
        // the guest's Command (Memory Space / Bus Master Enable), Device Control, link counter clears
        cfg_wr((int)k.addr, (uint32_t)k.data, k.size ? k.size : 4);
        st.cfg_wr++;
        wlogf("cfg_wr", ", \"off\": \"0x%03" PRIx64 "\", \"size\": %d, \"v\": \"0x%" PRIx64 "\"", k.addr, k.size, k.data);
        break;
    case CMP_IRQ_MODE:
        set_msi(k.data == 2);
        break;
    case CMP_RESET:
        // the core has no FLR; QEMU resets the device at every guest boot. The link and the
        // BARs stay as enumerated (a cold reset = restart rtl_sim)
        wlogf("reset", ", \"type\": %" PRIu64, k.addr);
        break;
    case CMP_STATS:
    {
        uint64_t v[] = {st.rd, st.wr, st.dma_rd, st.dma_wr, st.msi, st.ur, st.dma_rd_bytes, st.dma_wr_bytes,
                        GetLinkTimeNs(rc_node), st.marker, st.timeouts, (uint64_t)errors};
        send_frame(CMP_STATS_RESP, k.addr, k.addr < sizeof v / sizeof v[0] ? v[k.addr] : 0, k.seq);
        break;
    }
    default:
        VPrint("**** ERROR: rtl_sim " EMU_TOP ": unexpected CMP frame type 0x%02x\n", k.type);
        errors++;
        break;
    }
}

extern "C" void VUserMain2(int node)
{
    rc_node = node;
    VProc *vp = new VProc(node);
    pcie      = new pcieModelClass(node);
    t_start   = now_s();

    const char *sock = getenv("EMU_CMP");
    const char *logp = getenv("EMU_LOG");
    const char *act  = getenv("EMU_ACTIVE_US");
    if (act && *act)
    {
        active_ns = strtoull(act, nullptr, 10) * 1000;
    }
    if (logp && *logp)
    {
        wlog = fopen(logp, "w");
        if (wlog)
        {
            setvbuf(wlog, nullptr, _IOLBF, 0);
        }
    }

    pcie->initialisePcie(VUserInput_2, NULL);
    ChkInit(node);

    vp->write(LINK_STATE, 0xffff);
    pcie->configurePcie(CONFIG_DISABLE_8B10B);    // at the PIPE; our EP scrambles there too (A7RC_PIPE_SCRAMBLE)
    pcie->configurePcie(CONFIG_DISABLE_MEM);      // the EP's requests reach VUserInput_2: guest RAM, not pcieVHost's
    SetLinkProfile(LTSSM_PROFILE_ARTIX7_RC, node);
    pcie->configurePcie(CONFIG_LTSSM_POLL_ACTIVE_TX_COUNT, A7RC_POLL_ACTIVE_TS1);
    pcie->configurePcie(CONFIG_LTSSM_N_FTS, A7RC_N_FTS);
    pcie->configurePcie(CONFIG_LTSSM_TS_CTL, A7RC_TS_CTL);
    pcie->configurePcie(CONFIG_ENABLE_SKIPS, A7RC_SKP_INTERVAL);
    pcie->configurePcie(CONFIG_ENABLE_ACK, A7RC_ACK_TICKS);
    pcie->configurePcie(CONFIG_POST_HDR_CR, A7RC_P_HDR_CR);
    pcie->configurePcie(CONFIG_POST_DATA_CR, A7RC_P_DATA_CR);
    pcie->configurePcie(CONFIG_NONPOST_HDR_CR, A7RC_NP_HDR_CR);
    pcie->configurePcie(CONFIG_NONPOST_DATA_CR, A7RC_NP_DATA_CR);
    pcie->pcieSeed(node);

    unsigned lanes;
    vp->read(LANESADDR, &lanes);
    for (unsigned rst = 1; rst & 1;)
    {
        pcie->sendOs(IDL);
        vp->read(RESET_STATE, &rst, 1);
    }

    InitLinkGen(lanes, TS_DATA_RATE_GEN1 | TS_DATA_RATE_GEN2, node);
    LinkIdle(A7RC_CFG_IDLE_TICKS, node);
    pcie->sendOs(SKP);
    LinkIdle(A7RC_INITFC_TICKS, node);
    pcie->initFc();
    LinkIdle(20000, node);    // the firmware boots (CRS until then)
    VPrint("===> rtl_sim " EMU_TOP ": link up, Gen%d x%u, %.3f ms simulated\n", GetLinkSpeed(node), lanes,
           GetLinkTimeNs(node) / 1e6);
    enumerate();
    wlogf("start", ", \"id\": \"0x%08x\", \"bar0\": %u, \"bar2\": %u, \"msi_cap\": \"0x%02x\", \"wall_s\": %.2f", id_dw,
          bar_size[0], bar_size[2], msi_cap, now_s() - t_start);

    if (!sock || !*sock)
    {
        VPrint("**** ERROR: rtl_sim " EMU_TOP ": EMU_CMP is not set\n");
        vp->write(PVH_FATAL, 0, 0);
        return;
    }
    int ls = listen_on(sock);
    if (ls < 0)
    {
        VPrint("**** ERROR: rtl_sim " EMU_TOP ": cannot listen on %s: %s\n", sock, strerror(errno));
        vp->write(PVH_FATAL, 0, 0);
        return;
    }
    VPrint("===> rtl_sim " EMU_TOP ": ready after %.1f s, CMP v2 on %s\n", now_s() - t_start, sock);
    cfd = accept4(ls, nullptr, nullptr, SOCK_CLOEXEC);
    close(ls);
    if (cfd < 0)
    {
        vp->write(PVH_FATAL, 0, 0);
        return;
    }
    fcntl(cfd, F_SETFL, fcntl(cfd, F_GETFL) | O_NONBLOCK);

    // HELLO: the client's version and VID:DID, then ours (from the RTL) and the BAR sizes
    while (inq.empty() && !peer_gone)
    {
        pump(100);
    }
    if (peer_gone || inq.front().h.type != CMP_HELLO)
    {
        VPrint("**** ERROR: rtl_sim " EMU_TOP ": no HELLO from the client\n");
        vp->write(PVH_FATAL, 0, 0);
        return;
    }
    Frame hello = inq.front();
    inq.pop_front();
    uint64_t rtl_id = ((uint64_t)(id_dw & 0xffff) << 16) | (id_dw >> 16);
    send_frame(CMP_HELLO, CMP_VERSION, rtl_id, hello.h.seq);
    send_frame(CMP_HELLO, bar_size[0], bar_size[2], hello.h.seq, 0, nullptr, 0, (uint8_t)msi_cap);
    send_frame(CMP_HELLO, ((uint64_t)class_dw << 32) | subsys_dw, (uint64_t)vsc_cap << 8 | pcie_cap, hello.h.seq);
    flush_out();
    wlogf("hello", ", \"client\": %" PRIu64 ", \"want\": \"0x%08" PRIx64 "\", \"rtl\": \"0x%08" PRIx64 "\"",
          hello.h.addr, hello.h.data, rtl_id);
    double t_conn = now_s();

    // The loop: requests in order; between them the link keeps running while anything is under way
    while (!peer_gone)
    {
        serve_ep();
        bool done = false;
        for (auto it = inq.begin(); it != inq.end(); ++it)
        {
            if (it->h.type != CMP_DMA_RD_RESP)
            {
                Frame f = std::move(*it);
                inq.erase(it);
                handle(f);
                done = true;
                break;
            }
        }
        if (done)
        {
            continue;
        }
        bool active = GetLinkTimeNs(node) < last_active_ns + active_ns;
        if (active)
        {
            LinkIdle(64, node);
            pump(0);
        }
        else
        {
            pump(outbuf.empty() ? 5 : 0);    // nothing under way: sleep in poll(), simulated time stands
        }
    }
    flush_out();
    stats_print(now_s() - t_conn);
    errors += ChkReport();
    VPrint("===> rtl_sim " EMU_TOP ": %s, %d errors\n", errors ? "FAIL" : "PASS", errors);
    if (wlog)
    {
        wlogf("end", ", \"errors\": %d, \"mmio\": %" PRIu64 ", \"dma_rd\": %" PRIu64 ", \"dma_wr\": %" PRIu64
              ", \"msi\": %" PRIu64, errors, st.rd + st.wr, st.dma_rd, st.dma_wr, st.msi);
        fclose(wlog);
    }
    vp->write(PVH_FINISH, 0, 0);
}
