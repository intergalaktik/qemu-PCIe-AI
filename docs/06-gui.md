# 6. The GUI: PCIe card and M.2 module

Open **http://127.0.0.1:8765/** (with WSL2 or Lima: **http://localhost:8765/** on the host).

![GUI right after start](images/gui_pcie_start.png)

| Area | Meaning |
|---|---|
| title | board name from the profile |
| **PCIe card / M.2 module** | profile switch |
| `ID` | vendor:device ID the guest sees |
| `level` | register level (`target`, `led_only`, `led_blink`) |
| `guest` dot | green while QEMU is connected to the card |
| `IRQ` | interrupt mode the guest has enabled: `intx`, `msi` or `none` |
| board | the board image; LEDs light up from the LED register, buttons can be held with the mouse |
| `LED 0x..` and 8 dots | the LED register as a number and as bits (LED7 … LED0) |
| `buttons` | which buttons are pressed right now |
| `interrupt` | flashes on every INTx assert / MSI |
| counters | register writes, reads, interrupts and button presses (the same counters as in the register map) |
| log | every register access, click and interrupt, live ([the log](09-log.md)) |

## PCIe card

![PCIe card, LEDs 0xA5](images/gui_pcie_led_a5.png)

## M.2 module

Click **M.2 module**. The PCI ID of a device cannot change while the guest is running, so the card process and
QEMU restart with the other profile (the GUI reconnects by itself) and the guest boots again:

![switching to the M.2 module](images/gui_switch_to_m2.png)

![M.2 module, LEDs 0xA5](images/gui_m2_led_a5.png)

Both boards have the same register map and the same LED and button pins (`IO_EB_A7…B3` and
`IO_EB_B7/B8/A8`), so the same guest software runs on both.

Next: [LEDs from the guest](07-leds.md).
