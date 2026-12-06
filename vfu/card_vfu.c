// SPDX-License-Identifier: BSD-3-Clause
/*
 * card_vfu — vfio-user server of the PCIe card emulator.
 *
 * QEMU (vfio-user-pci) <-- vfio-user --> card_vfu <-- CMP (24-byte frames) --> card.py (Model)
 *
 * libvfio-user emulates the config space (IDs, class, BAR0, PM/MSI/PCIe capabilities) from the
 * arguments card.py takes from the profile. Every BAR0 access goes to the model over CMP; a read
 * waits for RD_RESP. IRQ frames from the model become vfu_irq_trigger():
 *   - MSI (the guest enabled MSI in the capability): every IRQ frame with addr=0 -> one trigger;
 *   - INTx (level): Status.IS = level; it triggers when the level is 1, INTx is not disabled
 *     (Command.INTX_DISABLE) and not masked; after triggering it masks itself (like the kernel's
 *     vfio-pci), and QEMU unmasks it on EOI -> if the level is still 1 it triggers again.
 *     With KVM, QEMU hands the EOI over as a resample eventfd (SET_IRQS UNMASK + eventfd) that
 *     libvfio-user does not read, so the unmask never arrives: the mask is therefore also lifted
 *     when the level drops to 0 (the guest cleared the event) and when the guest clears
 *     Command.INTX_DISABLE (uio_pci_generic re-enabling INTx after its handler ran).
 *
 * CMP v2 (--cmp-v2, the card's own RTL: rtl_sim --top chili, ADR-EMU-0002 §4.0): the IDs, class, BAR sizes and
 * the MSI capability come from the RTL in the HELLO answer; BAR2 is a second region; the guest's Command
 * register (Memory Space / Bus Master Enable) goes to the RTL as CFG_WR; the RTL's Vendor-Specific capability
 * (its link counters) is passed through; the card's bus-master traffic arrives as DMA_RD/DMA_WR frames and is
 * served from guest RAM with vfu_addr_to_sgl() + vfu_sgl_get() (QEMU shares it: memory-backend-memfd,share=on).
 * DMA frames are served at once, also while a read waits for its RD_RESP (the card may need guest RAM before it
 * can answer; its earlier posted writes must be in guest RAM before the read's data is seen, PCIe 2.1 §2.4.1).
 */
#define _GNU_SOURCE
#include <errno.h>
#include <getopt.h>
#include <poll.h>
#include <signal.h>
#include <stdarg.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <sys/uio.h>
#include <sys/socket.h>
#include <sys/un.h>
#include <time.h>
#include <unistd.h>

#include "libvfio-user.h"
#include "pci_caps/msi.h"
#include "pci_caps/pm.h"
#include "pci_caps/px.h"

/* ---- CMP (see cmproto.py) */
enum {
    CMP_RD = 0x01, CMP_WR = 0x02, CMP_RD_RESP = 0x81, CMP_IRQ = 0x10,
    CMP_IRQ_MODE = 0x11, CMP_RESET = 0x20, CMP_HELLO = 0x30,
    CMP_CFG_RD = 0x40, CMP_CFG_WR = 0x41, CMP_CFG_RD_RESP = 0xC0,
    CMP_DMA_RD = 0x50, CMP_DMA_WR = 0x51, CMP_DMA_RD_RESP = 0xD0,
};
#define CMP_VERSION 1
#define CMP_VERSION2 2
#define DMA_MAX 4096                    /* the largest DMA frame (a MRd of up to 4 KB) */

typedef struct __attribute__((packed)) {
    uint8_t type, bar, size, flags;
    uint32_t seq;
    uint64_t addr, data;
} cmp_t;
_Static_assert(sizeof(cmp_t) == 24, "a CMP frame is 24 bytes");

static int cmp_fd = -1;
static uint32_t seq;
static bool verbose;

/* IRQ frames received while waiting for RD_RESP: handled after the response */
#define QUEUE_MAX 256
static cmp_t queue[QUEUE_MAX];
static int queue_n;

/* interrupt state */
static int intx_level;           /* level held by the model */
static bool intx_masked;         /* masked after triggering, until unmasked, the level drops or INTx is re-enabled */
static bool intx_disabled_seen;  /* last Command.INTX_DISABLE seen by intx_refresh() */
static int msi_pending;          /* MSI triggers that could not go out yet (MSI not enabled yet) */
static int irq_mode_sent = -1;
static uint8_t msi_pos;
static vfu_ctx_t *ctx;
static bool has_intx, has_msi;
static uint64_t bar0_size = 0x1000;
static uint64_t bar2_size;              /* v2: BAR2 (chili Burst PIO), 0 = none */
static bool v2;                         /* CMP v2: the card's RTL behind rtl_sim */
static uint16_t cmd_sent = 0xFFFF;      /* v2: Command bits last sent to the RTL */
static uint8_t vsc_pos, vsc_rtl;        /* v2: Vendor-Specific capability here and in the RTL */
static uint64_t dma_rd_n, dma_wr_n, dma_bad;

static void debug(const char *fmt, ...)
{
    if (!verbose) return;
    va_list ap;
    va_start(ap, fmt);
    fprintf(stderr, "card_vfu: ");
    vfprintf(stderr, fmt, ap);
    fputc('\n', stderr);
    va_end(ap);
}

static void die(const char *msg)
{
    fprintf(stderr, "card_vfu: %s: %s\n", msg, strerror(errno));
    exit(1);
}

static void write_all(const void *buf, size_t n)
{
    const char *p = buf;
    while (n) {
        ssize_t r = write(cmp_fd, p, n);
        if (r < 0 && errno == EINTR) continue;
        if (r <= 0) die("CMP write");
        p += r; n -= (size_t)r;
    }
}

static void cmp_send_ex(uint8_t type, uint8_t bar, uint8_t size, uint8_t flags, uint64_t addr, uint64_t data,
                        uint32_t sq)
{
    cmp_t k = { .type = type, .bar = bar, .size = size, .flags = flags, .seq = sq, .addr = addr, .data = data };
    write_all(&k, sizeof k);
}

static void cmp_send(uint8_t type, uint8_t size, uint64_t addr, uint64_t data, uint32_t sq)
{
    cmp_send_ex(type, 0, size, 0, addr, data, sq);
}

static int cmp_recv(cmp_t *k)
{
    char *p = (char *)k;
    size_t n = sizeof *k;
    while (n) {
        ssize_t r = read(cmp_fd, p, n);
        if (r < 0 && errno == EINTR) continue;
        if (r == 0) { fprintf(stderr, "card_vfu: the model closed CMP\n"); exit(0); }
        if (r < 0) die("CMP read");
        p += r; n -= (size_t)r;
    }
    return 0;
}

static void read_all(void *buf, size_t n)
{
    char *p = buf;
    while (n) {
        ssize_t r = read(cmp_fd, p, n);
        if (r < 0 && errno == EINTR) continue;
        if (r == 0) { fprintf(stderr, "card_vfu: the model closed CMP\n"); exit(0); }
        if (r < 0) die("CMP read");
        p += r; n -= (size_t)r;
    }
}

/* ---- v2: the card's DMA into guest RAM. Only through memory QEMU shares with us (vfu_sgl_get); a
 *      vfu_sgl_read/write would message QEMU, which is blocked in our region access -> deadlock */
static int dma_access(uint64_t addr, void *buf, size_t len, bool is_write)
{
    enum { MAX_SG = 8 };
    dma_sg_t *sg = alloca(dma_sg_size() * MAX_SG);
    struct iovec iov[MAX_SG];
    int n = vfu_addr_to_sgl(ctx, (vfu_dma_addr_t)addr, len, sg, MAX_SG, is_write ? PROT_WRITE : PROT_READ);
    if (n <= 0 || n > MAX_SG) return -1;
    if (vfu_sgl_get(ctx, sg, iov, (size_t)n, 0) < 0) return -1;
    size_t done = 0;
    for (int i = 0; i < n && done < len; i++) {
        size_t m = iov[i].iov_len < len - done ? iov[i].iov_len : len - done;
        if (is_write) memcpy(iov[i].iov_base, (char *)buf + done, m);
        else memcpy((char *)buf + done, iov[i].iov_base, m);
        done += m;
    }
    vfu_sgl_put(ctx, sg, iov, (size_t)n);
    return done == len ? 0 : -1;
}

/* A DMA frame from the card (its payload, if any, still in the socket) */
static void handle_dma(const cmp_t *k)
{
    static uint8_t buf[DMA_MAX];
    size_t len = (size_t)k->data;
    if (len > DMA_MAX) { fprintf(stderr, "card_vfu: DMA frame of %zu bytes\n", len); exit(1); }
    if (k->type == CMP_DMA_WR) {
        read_all(buf, len);
        dma_wr_n++;
        if (!ctx || dma_access(k->addr, buf, len, true) < 0) {
            dma_bad++;
            fprintf(stderr, "card_vfu: DMA write to unmapped guest address %#llx (%zu B) dropped\n",
                    (unsigned long long)k->addr, len);
        }
    } else {
        dma_rd_n++;
        if (ctx && dma_access(k->addr, buf, len, false) == 0) {
            cmp_send_ex(CMP_DMA_RD_RESP, 0, 0, 0, k->addr, len, k->seq);
            write_all(buf, len);
        } else {
            dma_bad++;
            fprintf(stderr, "card_vfu: DMA read from unmapped guest address %#llx (%zu B): UR\n",
                    (unsigned long long)k->addr, len);
            cmp_send_ex(CMP_DMA_RD_RESP, 0, 0, 1, k->addr, len, k->seq);
        }
    }
}

static bool is_dma(const cmp_t *k) { return k->type == CMP_DMA_RD || k->type == CMP_DMA_WR; }

/* Waits for the answer to request `s`: DMA frames are served at once, IRQ frames queued */
static cmp_t wait_answer(uint8_t type, uint32_t s)
{
    for (;;) {
        cmp_t k;
        cmp_recv(&k);
        if (k.type == type && k.seq == s) return k;
        if (is_dma(&k)) { handle_dma(&k); continue; }
        if (queue_n < QUEUE_MAX) queue[queue_n++] = k;
    }
}

/* ---- interrupts */
static bool msi_enabled(void)
{
    if (!msi_pos) return false;
    struct msicap *m = (struct msicap *)((uint8_t *)vfu_pci_get_config_space(ctx) + msi_pos);
    return m->mc.msie;
}

static void report_mode(void)
{
    /* INTX_DISABLE does not change the mode: the model keeps holding the level (Status.IS is visible
     * even while INTx is disabled, PCI 3.0 §6.2.3) and intx_refresh() prevents the trigger */
    int n = msi_enabled() ? 2 : (has_intx ? 1 : 0);
    if (n != irq_mode_sent) {
        irq_mode_sent = n;
        debug("IRQ mode -> %s", n == 2 ? "msi" : n == 1 ? "intx" : "none");
        cmp_send(CMP_IRQ_MODE, 0, 0, n, 0);
    }
}

static void intx_refresh(void)
{
    vfu_pci_config_space_t *cfg = vfu_pci_get_config_space(ctx);
    if (!has_intx) return;
    cfg->hdr.sts.is = intx_level ? 1 : 0;       /* uio_pci_generic reads Status.IS */
    if (intx_disabled_seen && !cfg->hdr.cmd.id && intx_masked) {
        intx_masked = false;                    /* INTx re-enabled by the guest: the previous one was handled */
        debug("INTx re-enabled by the guest");
    }
    intx_disabled_seen = cfg->hdr.cmd.id;
    if (msi_enabled()) return;
    if (intx_level && !cfg->hdr.cmd.id && !intx_masked) {
        if (vfu_irq_trigger(ctx, 0) == 0) {
            intx_masked = true;
            debug("INTx triggered");
        } else {
            debug("INTx: the guest has not set up the eventfd yet (%s)", strerror(errno));
        }
    }
}

static void msi_refresh(void)
{
    while (msi_pending && msi_enabled()) {
        if (vfu_irq_trigger(ctx, 0) != 0) break;
        msi_pending--;
        debug("MSI triggered");
    }
}

static void handle_frame(const cmp_t *k)
{
    if (is_dma(k)) { handle_dma(k); return; }
    if (k->type != CMP_IRQ) return;
    if (k->addr == 0) {
        if (has_msi && msi_enabled()) { msi_pending++; msi_refresh(); }
    } else {
        intx_level = (k->addr == 1);
        if (!intx_level) intx_masked = false;   /* the next assertion is a new interrupt (no unmask with KVM) */
        intx_refresh();
    }
}

static void handle_queue(void)
{
    for (int i = 0; i < queue_n; i++) handle_frame(&queue[i]);
    queue_n = 0;
}

static void intx_state(vfu_ctx_t *c, uint32_t start, uint32_t count, bool mask)
{
    (void)c; (void)start; (void)count;
    intx_masked = mask;
    debug("INTx %s", mask ? "masked" : "unmasked");
    if (!mask) intx_refresh();
}

static void msi_state(vfu_ctx_t *c, uint32_t start, uint32_t count, bool mask)
{
    (void)c; (void)start; (void)count;
    debug("MSI %s", mask ? "masked" : "unmasked");
}

/* ---- v2: the guest's Command register to the RTL (Memory Space, Bus Master Enable) */
static void report_cmd(void)
{
    if (!v2 || !ctx) return;
    uint16_t cmd = *(uint16_t *)((uint8_t *)vfu_pci_get_config_space(ctx) + 4) & 0x0006;
    if (cmd != cmd_sent) {
        cmd_sent = cmd;
        debug("Command -> RTL: %#x", cmd);
        cmp_send_ex(CMP_CFG_WR, 0, 2, 0, 4, cmd, ++seq);
    }
}

/* ---- BARs */
static ssize_t bar_access(uint8_t bar, uint64_t size, char *const buf, size_t count, loff_t off, const bool is_write)
{
    if (off < 0 || (uint64_t)off > size || count > size - (uint64_t)off) {
        errno = EINVAL;
        return -1;
    }
    report_cmd();
    report_mode();
    size_t done = 0;
    while (done < count) {
        /* the access is split into naturally aligned pieces of <= 8 bytes */
        size_t size = 8;
        uint64_t o = (uint64_t)off + done;
        while (size > 1 && (size > count - done || (o & (size - 1)))) size >>= 1;
        uint64_t v = 0;
        if (is_write) {
            memcpy(&v, buf + done, size);
            cmp_send_ex(CMP_WR, bar, (uint8_t)size, 0, o, v, ++seq);
        } else {
            uint32_t s = ++seq;
            cmp_send_ex(CMP_RD, bar, (uint8_t)size, 0, o, 0, s);
            v = wait_answer(CMP_RD_RESP, s).data;
            memcpy(buf + done, &v, size);
        }
        done += size;
    }
    handle_queue();
    return (ssize_t)count;
}

static ssize_t bar0(vfu_ctx_t *c, char *const buf, size_t count, loff_t off, const bool is_write)
{
    (void)c;
    return bar_access(0, bar0_size, buf, count, off, is_write);
}

static ssize_t bar2(vfu_ctx_t *c, char *const buf, size_t count, loff_t off, const bool is_write)
{
    (void)c;
    return bar_access(2, bar2_size, buf, count, off, is_write);
}

/* ---- v2: config space outside the header and the library's capabilities: the RTL's Vendor-Specific capability
 *      (its link counters, read and cleared by ep-link-test) and the extended space; the rest reads 0 */
static ssize_t cfg_cb(vfu_ctx_t *c, char *const buf, size_t count, loff_t off, const bool is_write)
{
    (void)c;
    int64_t rtl = -1;
    if (vsc_pos && off >= vsc_pos && off + (loff_t)count <= vsc_pos + 16) rtl = vsc_rtl + (off - vsc_pos);
    else if (off >= 0x100) rtl = off;
    if (rtl < 0) {
        if (!is_write) memset(buf, 0, count);
        return (ssize_t)count;
    }
    for (size_t i = 0; i < count;) {
        size_t n = count - i >= 4 && !((rtl + i) & 3) ? 4 : (count - i >= 2 && !((rtl + i) & 1) ? 2 : 1);
        if (is_write) {
            uint64_t v = 0;
            memcpy(&v, buf + i, n);
            cmp_send_ex(CMP_CFG_WR, 0, (uint8_t)n, 0, (uint64_t)(rtl + i), v, ++seq);
        } else {
            uint32_t s = ++seq;
            cmp_send_ex(CMP_CFG_RD, 0, (uint8_t)n, 0, (uint64_t)(rtl + i), 0, s);
            uint64_t v = wait_answer(CMP_CFG_RD_RESP, s).data;
            memcpy(buf + i, &v, n);
        }
        i += n;
    }
    /* the capability's ID and next pointer are the library's chain, not the RTL's */
    if (!is_write && vsc_pos && off < vsc_pos + 2 && off >= vsc_pos) {
        uint8_t *cs = (uint8_t *)vfu_pci_get_config_space(ctx);
        for (loff_t o = off; o < vsc_pos + 2 && o < off + (loff_t)count; o++) buf[o - off] = (char)cs[o];
    }
    handle_queue();
    return (ssize_t)count;
}

static int reset_cb(vfu_ctx_t *c, vfu_reset_type_t type)
{
    (void)c;
    debug("reset (%d)", type);
    intx_level = 0; intx_masked = false; intx_disabled_seen = false; msi_pending = 0; irq_mode_sent = -1;
    cmp_send(CMP_RESET, 0, type, 0, 0);
    return 0;
}

static void no_dma(vfu_ctx_t *c, vfu_dma_info_t *i) { (void)c; (void)i; }

static uint64_t parse_num(const char *s)
{
    char *end;
    errno = 0;
    unsigned long long v = strtoull(s, &end, 0);
    if (errno || end == s || *end) { fprintf(stderr, "card_vfu: not a number: %s\n", s); exit(2); }
    return v;
}

static volatile sig_atomic_t stop;
static void on_signal(int s) { (void)s; stop = 1; }

int main(int argc, char **argv)
{
    const char *vfu_sock = NULL, *cmp_sock = NULL;
    uint64_t vid = 0xCC00, did = 0xCC00, rev = 0, class_code = 0xFF0000, ssvid = 0, ssid = 0;
    uint64_t speed = 1, width = 1;
    static const struct option o[] = {
        {"vfu", 1, 0, 's'}, {"cmp", 1, 0, 'k'}, {"vid", 1, 0, 'V'}, {"did", 1, 0, 'D'},
        {"rev", 1, 0, 'r'}, {"class", 1, 0, 'c'}, {"ssvid", 1, 0, 'S'}, {"ssid", 1, 0, 'I'},
        {"bar0", 1, 0, 'b'}, {"intx", 0, 0, 'x'}, {"msi", 0, 0, 'm'}, {"speed", 1, 0, 'g'},
        {"width", 1, 0, 'w'}, {"verbose", 0, 0, 'v'}, {"cmp-v2", 0, 0, '2'}, {"bar2", 1, 0, 'B'},
        {0, 0, 0, 0}};
    int c;
    while ((c = getopt_long(argc, argv, "", o, NULL)) != -1) {
        switch (c) {
        case 's': vfu_sock = optarg; break;
        case 'k': cmp_sock = optarg; break;
        case 'V': vid = parse_num(optarg); break;
        case 'D': did = parse_num(optarg); break;
        case 'r': rev = parse_num(optarg); break;
        case 'c': class_code = parse_num(optarg); break;
        case 'S': ssvid = parse_num(optarg); break;
        case 'I': ssid = parse_num(optarg); break;
        case 'b': bar0_size = parse_num(optarg); break;
        case 'x': has_intx = true; break;
        case 'm': has_msi = true; break;
        case 'g': speed = parse_num(optarg); break;
        case 'w': width = parse_num(optarg); break;
        case 'v': verbose = true; break;
        case '2': v2 = true; break;
        case 'B': bar2_size = parse_num(optarg); break;
        default:
            fprintf(stderr, "usage: %s --vfu SOCK --cmp SOCK [--vid --did --rev --class --ssvid --ssid "
                            "--bar0 --bar2 --intx --msi --speed 1|2 --width N --cmp-v2 -v]\n", argv[0]);
            return 2;
        }
    }
    if (!vfu_sock || !cmp_sock) { fprintf(stderr, "card_vfu: --vfu and --cmp are required\n"); return 2; }
    if (bar0_size < 16 || (bar0_size & (bar0_size - 1)) || bar0_size > (1ULL << 30)) {
        fprintf(stderr, "card_vfu: --bar0 must be a power of 2 between 16 B and 1 GiB\n");
        return 2;
    }

    struct sigaction sa = { .sa_handler = on_signal };
    sigaction(SIGINT, &sa, NULL);
    sigaction(SIGTERM, &sa, NULL);
    signal(SIGPIPE, SIG_IGN);

    /* CMP: connect to the model and say hello */
    cmp_fd = socket(AF_UNIX, SOCK_STREAM | SOCK_CLOEXEC, 0);
    if (cmp_fd < 0) die("CMP socket");
    struct sockaddr_un a = { .sun_family = AF_UNIX };
    if (strlen(cmp_sock) >= sizeof a.sun_path) { fprintf(stderr, "card_vfu: --cmp path too long\n"); return 2; }
    snprintf(a.sun_path, sizeof a.sun_path, "%s", cmp_sock);
    if (connect(cmp_fd, (struct sockaddr *)&a, sizeof a) < 0) die("CMP connect");
    cmp_send(CMP_HELLO, 0, v2 ? CMP_VERSION2 : CMP_VERSION, (vid << 16) | did, 0);
    cmp_t k;
    cmp_recv(&k);
    if (k.type != CMP_HELLO || k.addr != (v2 ? CMP_VERSION2 : CMP_VERSION) || k.data != ((vid << 16) | did)) {
        fprintf(stderr, "card_vfu: CMP hello does not match (type %#x ver %llu id %#llx; asked for %04llx:%04llx)\n",
                k.type, (unsigned long long)k.addr, (unsigned long long)k.data,
                (unsigned long long)vid, (unsigned long long)did);
        return 1;
    }
    uint64_t rtl_class = 0, rtl_subsys = 0;
    if (v2) {
        /* the RTL's BAR sizes, MSI capability, class/revision, subsystem and Vendor-Specific capability: the
         * profile cannot drift from the bitstream's RTL (ADR-EMU-0002 §4.2) */
        cmp_t b, c;
        cmp_recv(&b);
        cmp_recv(&c);
        if (b.type != CMP_HELLO || c.type != CMP_HELLO) { fprintf(stderr, "card_vfu: CMP v2 hello incomplete\n"); return 1; }
        if ((bar0_size != 0x1000 && bar0_size != b.addr) || (bar2_size && bar2_size != b.data)) {
            fprintf(stderr, "card_vfu: the profile's BARs (%#llx, %#llx) differ from the RTL's (%#llx, %#llx)\n",
                    (unsigned long long)bar0_size, (unsigned long long)bar2_size,
                    (unsigned long long)b.addr, (unsigned long long)b.data);
            return 1;
        }
        bar0_size = b.addr;
        bar2_size = b.data;
        has_msi = b.flags != 0;
        has_intx = false;                       /* the core has no INTx */
        rtl_class = c.addr >> 32;
        rtl_subsys = c.addr & 0xFFFFFFFF;
        vsc_rtl = (uint8_t)(c.data >> 8);
        rev = rtl_class & 0xFF;
        class_code = rtl_class >> 8;
        ssvid = rtl_subsys & 0xFFFF;
        ssid = rtl_subsys >> 16;
        fprintf(stderr, "card_vfu: CMP v2: RTL %04llx:%04llx class %06llx rev %02llx subsystem %04llx:%04llx, BAR0 %llu KiB, "
                "BAR2 %llu KiB, MSI %s, VSC at %#x\n", (unsigned long long)vid, (unsigned long long)did,
                (unsigned long long)class_code, (unsigned long long)rev, (unsigned long long)ssvid,
                (unsigned long long)ssid, (unsigned long long)(bar0_size >> 10), (unsigned long long)(bar2_size >> 10),
                has_msi ? "yes" : "no", vsc_rtl);
    }

    ctx = vfu_create_ctx(VFU_TRANS_SOCK, vfu_sock, LIBVFIO_USER_FLAG_ATTACH_NB, NULL, VFU_DEV_TYPE_PCI);
    if (!ctx) die("vfu_create_ctx");
    if (vfu_pci_init(ctx, VFU_PCI_TYPE_EXPRESS, PCI_HEADER_TYPE_NORMAL, 0) < 0) die("vfu_pci_init");
    vfu_pci_set_id(ctx, (uint16_t)vid, (uint16_t)did, (uint16_t)ssvid, (uint16_t)ssid);
    vfu_pci_set_class(ctx, (uint8_t)(class_code >> 16), (uint8_t)(class_code >> 8), (uint8_t)class_code);
    vfu_pci_config_space_t *cfg = vfu_pci_get_config_space(ctx);
    cfg->hdr.rid = (uint8_t)rev;
    cfg->hdr.intr.ipin = has_intx ? 1 : 0;      /* INTA# */
    if (v2 && vfu_setup_region(ctx, VFU_PCI_DEV_CFG_REGION_IDX, 4096, cfg_cb, VFU_REGION_FLAG_RW, NULL, 0, -1, 0) < 0)
        die("config region");

    /* capability chain as on the card: PM -> (MSI) -> PCIe */
    struct pmcap pm = { .hdr.id = PCI_CAP_ID_PM, .pc.vs = 3 };
    if (vfu_pci_add_capability(ctx, 0, 0, &pm) < 0) die("PM cap");
    if (has_msi) {
        struct msicap msi = { .hdr.id = PCI_CAP_ID_MSI, .mc.c64 = 1 };
        ssize_t p = vfu_pci_add_capability(ctx, 0, 0, &msi);
        if (p < 0) die("MSI cap");
        msi_pos = (uint8_t)p;
    }
    struct pxcap px = { .hdr.id = PCI_CAP_ID_EXP, .pxcaps.ver = 2, .pxcaps.dpt = 0 };
    px.pxlcap.stuff = (uint32_t)(speed & 0xF) | (uint32_t)((width & 0x3F) << 4);
    px.pxls.stuff = (uint16_t)((speed & 0xF) | ((width & 0x3F) << 4));
    if (vfu_pci_add_capability(ctx, 0, 0, &px) < 0) die("PCIe cap");
    if (v2 && vsc_rtl) {
        /* the RTL's Vendor-Specific capability (16 bytes: link counters), every access forwarded (cfg_cb) */
        uint8_t vsc[16] = { PCI_CAP_ID_VNDR, 0, 16, 1 };
        ssize_t p = vfu_pci_add_capability(ctx, 0, VFU_CAP_FLAG_CALLBACK, vsc);
        if (p < 0) die("VSC cap");
        vsc_pos = (uint8_t)p;
    }

    if (vfu_setup_region(ctx, VFU_PCI_DEV_BAR0_REGION_IDX, bar0_size, bar0,
                         VFU_REGION_FLAG_RW | VFU_REGION_FLAG_MEM, NULL, 0, -1, 0) < 0)
        die("BAR0");
    if (bar2_size && vfu_setup_region(ctx, VFU_PCI_DEV_BAR2_REGION_IDX, bar2_size, bar2,
                                      VFU_REGION_FLAG_RW | VFU_REGION_FLAG_MEM, NULL, 0, -1, 0) < 0)
        die("BAR2");
    if (vfu_setup_device_nr_irqs(ctx, VFU_DEV_INTX_IRQ, has_intx ? 1 : 0) < 0) die("INTx");
    if (vfu_setup_device_nr_irqs(ctx, VFU_DEV_MSI_IRQ, has_msi ? 1 : 0) < 0) die("MSI");
    if (has_intx) vfu_setup_irq_state_callback(ctx, VFU_DEV_INTX_IRQ, intx_state);
    if (has_msi) vfu_setup_irq_state_callback(ctx, VFU_DEV_MSI_IRQ, msi_state);
    if (vfu_setup_device_reset_cb(ctx, reset_cb) < 0) die("reset cb");
    /* vfio-user requires DMA support for the QEMU client. v1 models do no DMA; with v2 the RTL's DMA is served
     * by dma_access() through these registrations (the callbacks only need to exist for vfu_sgl_get) */
    if (vfu_setup_device_dma(ctx, 64, no_dma, no_dma) < 0) die("DMA");
    if (vfu_realize_ctx(ctx) < 0) die("vfu_realize_ctx");

    fprintf(stderr, "card_vfu: %04llx:%04llx waiting for QEMU on %s\n",
            (unsigned long long)vid, (unsigned long long)did, vfu_sock);

    bool attached = false;
    while (!stop) {
        if (!attached) {
            if (vfu_attach_ctx(ctx) == 0) {
                attached = true;
                fprintf(stderr, "card_vfu: QEMU connected\n");
            } else if (errno != EAGAIN && errno != EWOULDBLOCK) {
                die("vfu_attach_ctx");
            }
        }
        struct pollfd p[2] = { { .fd = cmp_fd, .events = POLLIN },
                               { .fd = vfu_get_poll_fd(ctx), .events = POLLIN } };
        int r = poll(p, 2, 5);
        if (r < 0 && errno != EINTR) die("poll");
        if (p[0].revents & (POLLIN | POLLHUP)) {
            cmp_recv(&k);
            handle_frame(&k);
        }
        if (attached) {
            r = vfu_run_ctx(ctx);
            if (r < 0 && errno != EAGAIN && errno != EWOULDBLOCK && errno != EINTR) {
                if (errno == ENOTCONN || errno == ESHUTDOWN) {
                    fprintf(stderr, "card_vfu: QEMU disconnected, waiting for a new one\n");
                    reset_cb(ctx, VFU_RESET_LOST_CONN);
                    attached = false;
                    continue;
                }
                die("vfu_run_ctx");
            }
            report_cmd();
            report_mode();
            intx_refresh();
            msi_refresh();
        }
    }
    if (v2) fprintf(stderr, "card_vfu: DMA %llu reads, %llu writes, %llu to unmapped addresses\n",
                    (unsigned long long)dma_rd_n, (unsigned long long)dma_wr_n, (unsigned long long)dma_bad);
    vfu_destroy_ctx(ctx);
    return 0;
}
