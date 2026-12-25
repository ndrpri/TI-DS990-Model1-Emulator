# TI DS990 Model 1 floppy interface

## Interface observed in the firmware

The main TMS9900 and the second TMS9900 on the A2 I/O processor board
execute their original ROMs. The main processor sends requests a word
at a time over the CRU. A2 reads the words from its local mailbox at
`>C000`. A2 handles the floppy requests and supplies the responses
consumed by the main ROM.

| Step | Main processor | A2 processor |
| --- | --- | --- |
| Start a request | `LDCR` on CRU bits `>50`–`>5F`, then `SBO >49` | Reads `>C000` at PC `>01C4` and sets local CRU bit `>11` |
| Transfer and terminate | `SBZ >4B` hands off intermediate words. `SBZ >49` marks the final word | Reads `>C000` again at `>029C` and acknowledges with `SBO >11` |
| Receive the reply | Reads each word with `STCR`. The model asserts IRQ9 for a pending reply | Publishes the reply length at `>027A` and signals readiness with `SBO >13` at `>0280` |

The A2 ROM reads the byte and word stream from the A3 floppy interface
at `>8010`. Relevant entry points in the source are `emulatore/collegamento_a2.py`
for the handshake, `emulatore/processore_io.py` for the A2 bus, and
`emulatore/lettore_a3.py` for the track stream and write handling.

## Checks and limits

On the `MILL_DS01.dsk` boot case, the instrumented run reached the TX5
date/time prompt after 271 exchanges. All 259 successful reads were
compared byte for byte with the image. FD1000 DSDD tests cover 288-byte
MFM sectors numbered 0–25, crossings between sides and cylinders, and
TX5 `SAVE` and `INTDSK` on writable overlays. FluxEngine independently
read back 4,004 valid sectors from each of three exported DSDD HFE
test images.

The emulator uses disk geometry for the format selection at A2 PC
`>0352` and derives the side from H6 or R6 at the relevant firmware
points. The physical A3 format and side select signals, the source of
the CRC status input on local CRU bit `>12`, and exact controller timing
remain open hardware questions. The FD800 FM boot in the package uses
a 771 compatibility path.

The Model 1 field maintenance manual (TI 2262570-9701A, table 3-1)
documents the controller status codes. The FD1000 depot manual
(TI 2261885-9701, tables 1-15 and 1-16) documents the media formats.
