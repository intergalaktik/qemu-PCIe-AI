# 8. Button click → event in the guest

Hold a board button with the mouse: it is **pressed while you hold it** and released when you let go. The card
latches both the press and the release in **BTN_EVENT** (`0x10C`, write-1-to-clear) and, if the guest enabled
them in **IRQ_MASK** (`0x110`), raises an interrupt.

## With an interrupt (INTx)

```sh
python3 button_event.py --count 2
```

`button_event.py` binds the card to the kernel's `uio_pci_generic` driver, enables press and release
interrupts, and waits on `/dev/uioN`. Holding **BTN2** in the GUI:

![BTN2 held, INTx raised](images/gui_pcie_btn2_pressed.png)

The `interrupt` box flashes `INTx ↑`, the button sprite is pressed and the log shows the click and the interrupt.
In the guest every interrupt wakes the program, which reads and clears `BTN_EVENT`:

![events in the guest](images/term_pcie_button_events.png)

## Without an interrupt (polling)

```sh
python3 button_event.py --mode poll --count 2
```

reads `BTN_EVENT` every 10 ms instead (second half of the console above, **BTN3**). Polling needs no
interrupt support from the guest kernel or driver.

After both runs the counters show the presses and interrupts:

![counters after the events](images/gui_pcie_after_events.png)

The same on the M.2 module:

![M.2 module, BTN2 held](images/gui_m2_btn2_pressed.png)

![M.2 module, events in the guest](images/term_m2_button_events.png)

## How the interrupt works

INTx is level-triggered: `IRQ_STATUS = BTN_EVENT & IRQ_MASK`, and INTA# is asserted while `IRQ_STATUS != 0`.
Writing the event bits back to `BTN_EVENT` clears them and deasserts INTA#. `card_vfu` forwards the level to
QEMU, masks INTx after each trigger and unmasks it on EOI, like the kernel's vfio-pci. With MSI enabled the
card sends one message per newly set bit. Details: [ARCHITECTURE.md](ARCHITECTURE.md).

Clicks without a browser: `python3 gui_click.py --port 8765 --btn 2 [--hold 0.5]`.

Next: [the log](09-log.md).
