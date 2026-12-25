# Texas Instruments DS990 Model 1 Emulator

An early alpha emulator of the Texas Instruments DS990 Model 1 for historical
preservation and research. The Model 1 uses separate TMS9900 processors for
the main system and I/O. Both run the original firmware in this emulator, which
provides a local browser console for the CRT, keyboard, floppy drives and printer.

![Browser console running TI BASIC 4.3.0 and evaluating two arithmetic expressions](docs/console.png)

## Features

- Boot TX5 and TI BASIC 4.3.0 from an FD1000 disk image. The original TX5 menu
  handles mode selection and asks for the date and time.
- Mount FD1000 DSDD and FD800 SSSD media using sector images (`.img`, `.dsk`) and
  HFE images. Writable mounts use an overlay, which can be exported as a new HFE.
- Use the full on-screen TI keyboard, including separate ENTER and RETURN keys,
  and watch the keyboard LEDs respond to the firmware.
- Open the browser's print dialog when TX5 software sends output to `LP01`.
  The printable document contains the tabular output from the emulated printer.
- Boot TI-771 software through the FD800 compatibility path, including the FMT diagnostic.

## Requirements and installation

Use Python 3.11 or later and a current browser. The emulator uses the Python
standard library. Run these commands from the repository directory on macOS
or Linux.

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
```

On Windows, run `py -3 -m venv .venv` and
`.\.venv\Scripts\python.exe -m pip install -r requirements.txt` in PowerShell.

## Firmware and local floppy images

The five dumps below are included at these paths relative to the repository.
The loader expects separate dumps for the high and low byte parts. The
[ROM provenance note](Model%201%20Roms/README.md) records their source.

| File | Size | Part |
| --- | ---: | --- |
| `Model 1 Roms/RAM/2267371-1.u63` | 512 bytes | Main boot ROM, high byte |
| `Model 1 Roms/RAM/2267371-2.u64` | 512 bytes | Main boot ROM, low byte |
| `Model 1 Roms/IO Processor/2267377-1.u11` | 4,096 bytes | A2 I/O ROM, high byte |
| `Model 1 Roms/IO Processor/2267377-2.u9` | 4,096 bytes | A2 I/O ROM, low byte |
| `Model 1 Roms/VDU/TMS4710NL.BIN` | 1,024 bytes | Character generator |

Download [b430_fe.img](https://github.com/ndrpri/TI-DS990-Model1-Emulator/releases/download/v0.1.0-alpha/b430_fe.img)
to boot TX5 3.2.0 and TI BASIC 4.3.0. This FD1000 SYS1 disk is a modified copy
of the original system disk from Piero Andreini's collection. It retains
the volume name `MILL` and contains the system software and utilities.
See the [release notes](https://github.com/ndrpri/TI-DS990-Model1-Emulator/releases/tag/v0.1.0-alpha)
for the image checksum.

A raw FD1000 DSDD image has 77 cylinders, two sides, 26 sectors per track
and 288 bytes per sector. An FD800 SSSD sector image has 77 cylinders, one
side, 26 sectors per track and 128 bytes per sector. The browser file picker
accepts local images from any directory.

## Start the emulator

```sh
.venv/bin/python prove/browser.py --porta 9901 --apri
```

On Windows, run `.\.venv\Scripts\python.exe prove/browser.py --porta 9901 --apri`.
On macOS, `Avvia DS990 Browser.command` can also open the browser using
`python3` on your shell path.

The server listens on `127.0.0.1`. Open `http://127.0.0.1:9901/` in your
browser. The `--porta 0` option chooses a free local port and prints its URL.
Keep the terminal open while using the emulator. `Ctrl+C` shuts it down.

1. Select **DS01 · Avvio** in **Unità floppy**. Pick `b430_fe.img` with
   **Scegli file**, then click **Monta file**.
2. Click the CRT, type `D` to select Development and press Return. Enter the
   date and time at the TX5 prompt, for example `01/01/80 12:00:00`.
3. Type `PRINT 6*7` at the BASIC prompt and press Return. It should display `42`.
4. Enter `10 PRINT 123` and run `RUN`. Use `LIST` to inspect the program.

To exercise LP01, enter `NEW` followed by these lines, pressing Return after
each one. Keep the console in the foreground when you run the program.

```basic
10 OPEN #1:"LP01"
20 PRINT #1:"DS990 MODEL 1 PRINT TEST"
30 CLOSE #1
RUN
```

The dialog opens after a short pause in printer output. Use the dialog to
print, save as PDF or cancel. **Max Speed** lets the host run the emulator
at full speed. With the box clear, the clock is calibrated against timings
from a restored DS990 Model 1.

## Tests and reference media

Run the public tests with `.venv/bin/python -m unittest discover -s tests -v`.
This command uses synthetic test data. To also exercise the original A2 ROM
and character generator, run
`DS990_INTEGRATION_TESTS=1 .venv/bin/python -m unittest discover -s tests -v`.

For the disk integration suite, place your matching reference TX5 disk image
at `dischi/MILL_DS01.dsk`. The reference
image used to establish the expected boot trace has SHA-256
`919fdfbf452542a965520e112d10ae9c32e0b95321045186d87c5fd3b3909cff`.
The optional FMT case uses `dischi/prove_hfe/FMT_OK.hfe` with SHA-256
`d89040fbc78ea6f0b9adbcdab4c13f2584fe3e267b62fd8bbeb3e43d45f6f09b`.
Run `.venv/bin/python -m unittest discover -s tests/integration -v`.
Other valid disk images can boot and still produce different trace counts
or RAM snapshots.

See [floppy interface notes](docs/floppy-interface.md) for what the ROM trace
demonstrates and where the hardware model still uses approximations.

## Alpha limits and contributions

The A3 controller uses a functional track model. Physical format and side
signals, CRC status wiring, and exact controller timing need further hardware
verification. The 771 boot path includes a compatibility handoff. TX5 Run Only
and return from the Communications screen have been exercised. External serial
communications, the separate U51 PROM logic and Model 1 TPL compatibility remain open.

GitHub Issues are welcome. Include the emulator version, host Python version,
floppy geometry, a SHA-256 hash of your own input image and reproduction steps.

## Help preserve the DS990 Model 1

Piero Andreini is looking for **TPL for the DS990 Model 1**,
including compiler or runtime disks, program listings and manuals. Other
unpublished Model 1 material is also welcome, especially system and diagnostic
floppies, applications, firmware revisions, service manuals and schematics.

If you have any of this material, please get in touch through
[GitHub Issues](https://github.com/ndrpri/TI-DS990-Model1-Emulator/issues/new).
A brief description, a disk label or a catalogue listing is enough to start.

## Credits and licensing

Piero Andreini supplied the restored machine, firmware captures, floppy images
and hardware comparisons. The emulator was developed with assistance from
OpenAI Codex. Thanks to David Pitts for earlier guidance on the Model 1 floppy
interface. TI documentation, MAME and FluxEngine provided behavioral references.

The [MIT license](LICENSE) covers the original emulator code and documentation.
The ROM dumps and the TX5 BASIC system disk contain Texas Instruments firmware
and software from Piero Andreini's collection. The disk retains its Texas
Instruments copyright notice.
