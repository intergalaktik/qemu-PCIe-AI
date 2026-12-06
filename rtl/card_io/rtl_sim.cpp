// SPDX-License-Identifier: BSD-3-Clause
// rtl_sim — the card's RTL (generated card_io.sv inside card_bar0.sv) under Verilator, speaking CMP on a unix
// socket so card.py can use it in place of card_desc.Model (ADR-EMU-0002 §3, step 1).
//
//   rtl_sim --cmp PATH [--time step|real] [--idle N] [--log FILE.jsonl]
//
// card.py (RtlBackend) connects as the only client. Frames are the 24-byte CMP frames of cmproto.py:
//   HELLO 0x30   -> HELLO (data echoed; bar = LEVEL of this binary)
//   RD    0x01   -> RD_RESP 0x81; size 1/2/4/8 at any alignment that stays within 8 bytes (bus cycles per dword)
//   WR    0x02   posted; flags != 0: flags[3:0] = byte enables, addr dword-aligned, data already in lane position
//   IRQ_MODE 0x11, RESET 0x20 (rst_n low 16 cycles)
//   PINS  0x60   addr 0: data = button vector (bit i = BTN i+1 pressed); addr 1: data bit 0 = link up
//   SYNC  0x31   -> IRQ frames produced so far, then SYNC_RESP 0xB1 with the same seq
//   PEEK  0x61   -> PEEK_RESP 0xE1: addr 0..3 = counters write/read/irq/press, 4 = LED vector, 5 = LEVEL,
//                   6 = INTx level, 7 = cycle counter (low 32 bits of the simulator's own count)
// The RTL reports interrupts as pulses (msi / intx_assert / intx_deassert); they become IRQ frames
// (addr 0 = MSI with data = new bits, 1 = INTx assert, 2 = INTx deassert), sent before the answer to the request
// that caused them.
//
// Time: --time step (default) runs the clock only while a request is handled plus --idle cycles after it, so the
// same request sequence gives the same RTL behaviour every run. --time real also ticks between requests, never
// ahead of wall time (31.25 MHz), so BLINK blinks in the GUI.
#include "Vcard_bar0.h"
#include "verilated.h"

#include <cerrno>
#include <chrono>
#include <cinttypes>
#include <cstdarg>
#include <csignal>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <deque>
#include <poll.h>
#include <string>
#include <sys/socket.h>
#include <sys/stat.h>
#include <sys/un.h>
#include <unistd.h>

namespace {
enum : uint8_t {
    RD = 0x01, WR = 0x02, RD_RESP = 0x81, IRQ = 0x10, IRQ_MODE = 0x11, RESET = 0x20, HELLO = 0x30,
    SYNC = 0x31, SYNC_RESP = 0xB1, PINS = 0x60, PEEK = 0x61, PEEK_RESP = 0xE1
};
constexpr double CLOCK_HZ = 31250000.0;
constexpr int DEBOUNCE_SETTLE = 8;   // 2 synchroniser stages + DEBOUNCE (4 in the sim build) + margin

#pragma pack(push, 1)
struct Frame {
    uint8_t type, bar, size, flags;
    uint32_t seq;
    uint64_t addr, data;
};
#pragma pack(pop)
static_assert(sizeof(Frame) == 24, "CMP frame is 24 bytes");

VerilatedContext* ctx;
Vcard_bar0* top;
uint64_t cycles = 0;
int fd = -1;
FILE* wlog = nullptr;
std::deque<Frame> irq_out;

void wlogf(const char* op, const char* fmt, ...) __attribute__((format(printf, 2, 3)));
void wlogf(const char* op, const char* fmt, ...) {
    if (!wlog) return;
    fprintf(wlog, "{\"sim_ns\": %" PRIu64 ", \"src\": \"rtl\", \"op\": \"%s\"", cycles * 32, op);
    va_list ap;
    va_start(ap, fmt);
    vfprintf(wlog, fmt, ap);
    va_end(ap);
    fputs("}\n", wlog);
    fflush(wlog);
}

void tick() {
    top->clk = 0;
    top->eval();
    top->clk = 1;
    top->eval();
    ++cycles;
    // pulses are combinational in the cycle before the edge that consumes them; sample after the edge's eval
    // they belong to the *new* state, so sample before the next falling edge: here, after posedge eval.
    if (top->msi) {
        irq_out.push_back(Frame{IRQ, 0, 0, 0, 0, 0, top->msi_bits});
        wlogf("msi", ", \"v\": \"0x%x\"", top->msi_bits);
    }
    if (top->intx_assert) {
        irq_out.push_back(Frame{IRQ, 0, 0, 0, 0, 1, 0});
        wlogf("intx", ", \"v\": 1");
    }
    if (top->intx_deassert) {
        irq_out.push_back(Frame{IRQ, 0, 0, 0, 0, 2, 0});
        wlogf("intx", ", \"v\": 0");
    }
}

void ticks(int n) {
    for (int i = 0; i < n; i++) tick();
}

uint32_t bus_read(uint32_t off) {
    top->req = 1;
    top->we = 0;
    top->addr = (off >> 2) & 0x3FF;
    top->be = 0xF;
    tick();
    top->req = 0;
    tick();     // rdata registered: valid after the next edge
    uint32_t v = top->rdata;
    wlogf("rd", ", \"off\": \"0x%03x\", \"v\": \"0x%x\"", off, v);
    return v;
}

void bus_write(uint32_t off, uint32_t v, uint8_t be) {
    top->req = 1;
    top->we = 1;
    top->addr = (off >> 2) & 0x3FF;
    top->be = be & 0xF;
    top->wdata = v;
    tick();
    top->req = 0;
    top->we = 0;
    wlogf("wr", ", \"off\": \"0x%03x\", \"be\": \"0x%x\", \"v\": \"0x%x\"", off, be & 0xF, v);
}

void do_reset() {
    top->rst_n = 0;
    ticks(16);
    top->rst_n = 1;
}

bool send_all(const void* p, size_t n) {
    const char* c = static_cast<const char*>(p);
    while (n) {
        ssize_t k = send(fd, c, n, MSG_NOSIGNAL);
        if (k < 0 && errno == EINTR) continue;
        if (k <= 0) return false;
        c += k;
        n -= size_t(k);
    }
    return true;
}

bool recv_frame(Frame& f) {
    char* c = reinterpret_cast<char*>(&f);
    size_t n = sizeof f;
    while (n) {
        ssize_t k = recv(fd, c, n, 0);
        if (k < 0 && errno == EINTR) continue;
        if (k <= 0) return false;
        c += k;
        n -= size_t(k);
    }
    return true;
}

bool flush_irq() {
    while (!irq_out.empty()) {
        if (!send_all(&irq_out.front(), sizeof(Frame))) return false;
        irq_out.pop_front();
    }
    return true;
}

bool reply(uint8_t type, const Frame& rq, uint64_t data) {
    if (!flush_irq()) return false;
    Frame r{type, rq.bar, rq.size, 0, rq.seq, rq.addr, data};
    return send_all(&r, sizeof r);
}

uint64_t cmp_read(uint64_t addr, int size) {
    if (size != 1 && size != 2 && size != 4 && size != 8) size = 4;
    uint32_t first = uint32_t(addr) & ~3u;
    uint32_t sh = uint32_t(addr & 3) * 8;
    uint64_t v = bus_read(first);
    if (sh + uint32_t(size) * 8 > 32) v |= uint64_t(bus_read(first + 4)) << 32;
    v >>= sh;
    return size == 8 ? v : v & ((1ull << (size * 8)) - 1);
}

void cmp_write(const Frame& f) {
    if (f.flags) {                                        // RtlBackend: one dword, explicit byte enables
        bus_write(uint32_t(f.addr) & ~3u, uint32_t(f.data), f.flags & 0xF);
        return;
    }
    int size = f.size;
    if (size == 8 && (f.addr & 3) == 0) {
        bus_write(uint32_t(f.addr), uint32_t(f.data), 0xF);
        bus_write(uint32_t(f.addr) + 4, uint32_t(f.data >> 32), 0xF);
        return;
    }
    if (size != 1 && size != 2 && size != 4) size = 4;
    uint32_t sh = uint32_t(f.addr & 3);
    uint8_t be = uint8_t(((1u << size) - 1) << sh) & 0xF;
    bus_write(uint32_t(f.addr) & ~3u, uint32_t(f.data << (8 * sh)), be);
}

uint64_t peek(uint64_t what) {
    switch (what) {
    case 0: return top->cnt_write;
    case 1: return top->cnt_read;
    case 2: return top->cnt_irq;
    case 3: return top->cnt_press;
    case 4: return top->led;
    case 5: return top->level_id;
    case 6: return top->intx;
    case 7: return cycles & 0xFFFFFFFFu;
    default: return 0;
    }
}

int usage() {
    fprintf(stderr, "usage: rtl_sim --cmp PATH [--time step|real] [--idle N] [--log FILE.jsonl]\n");
    return 2;
}
}  // namespace

int main(int argc, char** argv) {
    std::string cmp, log_path;
    bool real = false;
    int idle = 16;
    for (int i = 1; i < argc; i++) {
        std::string a = argv[i];
        auto next = [&]() -> const char* { return i + 1 < argc ? argv[++i] : nullptr; };
        const char* v = nullptr;
        if (a == "--cmp" && (v = next())) cmp = v;
        else if (a == "--time" && (v = next())) real = std::string(v) == "real";
        else if (a == "--idle" && (v = next())) idle = atoi(v);
        else if (a == "--log" && (v = next())) log_path = v;
        else return usage();
    }
    if (cmp.empty() || idle < 0) return usage();
    if (!log_path.empty() && !(wlog = fopen(log_path.c_str(), "w"))) {
        perror(log_path.c_str());
        return 1;
    }
    signal(SIGPIPE, SIG_IGN);
    ctx = new VerilatedContext;
    top = new Vcard_bar0{ctx};
    top->clk = 0;
    top->req = 0;
    top->btn_pin = 0;
    top->link_up = 0;
    top->irq_mode = 0;
    do_reset();
    ticks(idle);
    irq_out.clear();

    int srv = socket(AF_UNIX, SOCK_STREAM, 0);
    sockaddr_un sa{};
    sa.sun_family = AF_UNIX;
    if (cmp.size() >= sizeof sa.sun_path) {
        fprintf(stderr, "rtl_sim: socket path too long\n");
        return 2;
    }
    strcpy(sa.sun_path, cmp.c_str());
    unlink(cmp.c_str());
    mode_t old = umask(077);
    if (bind(srv, reinterpret_cast<sockaddr*>(&sa), sizeof sa) || listen(srv, 1)) {
        perror("rtl_sim: bind/listen");
        return 1;
    }
    umask(old);
    fprintf(stderr, "rtl_sim: LEVEL %d, time %s, idle %d, CMP %s\n", int(top->level_id), real ? "real" : "step",
            idle, cmp.c_str());
    fd = accept(srv, nullptr, nullptr);
    close(srv);
    unlink(cmp.c_str());
    if (fd < 0) {
        perror("rtl_sim: accept");
        return 1;
    }
    const auto t0 = std::chrono::steady_clock::now();
    const uint64_t c0 = cycles;
    Frame f{};
    for (;;) {
        if (real) {      // tick between requests, never ahead of wall time
            pollfd p{fd, POLLIN, 0};
            int r = poll(&p, 1, 0);
            if (r == 0) {
                double el = std::chrono::duration<double>(std::chrono::steady_clock::now() - t0).count();
                uint64_t want = c0 + uint64_t(el * CLOCK_HZ);
                if (cycles < want) {
                    uint64_t n = want - cycles;
                    ticks(int(n > 1000 ? 1000 : n));   // small chunks: a request waits <= ~0.2 ms
                    if (!flush_irq()) break;
                } else {
                    poll(&p, 1, 2);
                }
                continue;
            }
        }
        if (!recv_frame(f)) break;
        bool ok = true;
        switch (f.type) {
        case HELLO: {
            Frame r{HELLO, top->level_id, 0, 0, f.seq, f.addr, f.data};
            ok = send_all(&r, sizeof r);
            break;
        }
        case RD: {
            uint64_t v = cmp_read(f.addr, f.size);
            ticks(idle);
            ok = reply(RD_RESP, f, v);
            break;
        }
        case WR:
            cmp_write(f);
            ticks(idle);
            break;
        case IRQ_MODE:
            top->irq_mode = uint8_t(f.data & 3);
            wlogf("irq_mode", ", \"v\": %d", int(f.data & 3));
            ticks(idle);
            break;
        case RESET:
            wlogf("reset", ", \"v\": %" PRIu64, f.addr);
            do_reset();
            ticks(idle);
            irq_out.clear();
            break;
        case PINS:
            if (f.addr == 0) {
                top->btn_pin = uint8_t(f.data & 7);
                wlogf("btn", ", \"v\": \"0x%x\"", unsigned(f.data & 7));
            } else if (f.addr == 1) {
                top->link_up = uint8_t(f.data & 1);
            }
            ticks(idle + DEBOUNCE_SETTLE);
            break;
        case SYNC:
            ticks(idle);
            ok = reply(SYNC_RESP, f, 0);
            break;
        case PEEK:
            ok = reply(PEEK_RESP, f, peek(f.addr));
            break;
        default:
            fprintf(stderr, "rtl_sim: unknown CMP frame type 0x%02x\n", f.type);
            break;
        }
        if (!ok) break;
    }
    close(fd);
    top->final();
    if (wlog) fclose(wlog);
    delete top;
    delete ctx;
    return 0;
}
