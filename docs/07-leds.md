# 7. LEDs from the guest

The 8 LEDs are bits 7:0 of the **LED** register at **BAR0 + 0x100**. A guest program maps BAR0 through sysfs
(`/sys/bus/pci/devices/<BDF>/resource0`) and writes the register — the GUI updates immediately.

```sh
cd /opt/emu
python3 blink.py --hz 1 --count 3          # LED0 on/off
python3 led_chaser.py --step 0.8           # 0x01, 0x03, … 0xFF, 0xA5, 0x5A, 0x00, then leaves 0xA5
```

![LED commands in the guest](images/term_pcie_leds.png)

`blink.py` with LED0 on:

![blink.py: LED0 on](images/gui_pcie_blink_led0_on.png)

`led_chaser.py` half way (`0x1F`):

![led_chaser.py at 0x1F](images/gui_pcie_chaser_0x1f.png)

and at the end (`0xA5` = LEDs 7, 5, 2 and 0):

![LEDs 0xA5](images/gui_pcie_led_a5.png)

Close-up of the LED row (D0 is on the right), `0x1F` and `0xA5`:

![LED close-up 0x1F](images/gui_pcie_leds_0x1f_zoom.png) ![LED close-up 0xA5](images/gui_pcie_leds_0xa5_zoom.png)

The same on the M.2 module:

![M.2 module, chaser at 0x1F](images/gui_m2_chaser_0x1f.png)

![M.2 LED close-up 0xA5](images/gui_m2_leds_0xa5_zoom.png)

## Writing the register yourself

```python
import ctypes, mmap, os
fd = os.open("/sys/bus/pci/devices/0000:01:00.0/resource0", os.O_RDWR | os.O_SYNC)
mm = mmap.mmap(fd, 4096)
regs = (ctypes.c_uint32 * 1024).from_buffer(mm)
regs[0x100 // 4] = 0xA5          # one aligned 32-bit store = one PCIe memory write
```

Use single aligned 32-bit accesses (as `guest/bar.py` does). On arm64 hosts with KVM some instructions
cannot be emulated on MMIO and the guest gets `SIGBUS` ([arm64 notes](02-install-raspberry-pi.md)).

The **BLINK** register (`0x104`) lets the card blink LEDs by itself: bits 7:0 select the LEDs, bits 31:8 the
period in units of 256 cycles of 31.25 MHz, e.g. 1 Hz on LED0: `(31250000 & ~0xFF) | 0x01`.

Next: [button click → event in the guest](08-buttons.md).
