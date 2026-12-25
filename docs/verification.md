# Alpha verification

Local verification on macOS with Python 3.11 in a fresh virtual environment
and a clean checkout. The integration checks used locally supplied copies of
the floppy images. The browser test used Chrome with synthetic BASIC programs.

| Check | Result | Observation |
| --- | --- | --- |
| Installation | PASS | `pip install -r requirements.txt` completed in a new virtual environment. |
| Server start | PASS | The web console opened on `127.0.0.1` with empty drives. |
| Boot and TX5 menu | PASS | Mounting a system image on DS01 reached the original TX5 menu. |
| BASIC Development mode | PASS | Setting the date and time led to TI BASIC 4.3.0. |
| BASIC arithmetic | PASS | `PRINT 1+1` and `PRINT 6*7` displayed `2` and `42`. |
| Program and `LIST` | PASS | `10 PRINT 123` printed `123` under `RUN`, and `LIST` returned line 10. |
| LP01 printer | PASS | A BASIC program opened LP01, printed a test line and closed it. The browser rendering contained that line. |
| Restart | PASS | Restart returned to the TX5 menu and retained the mounted data overlay. |
| Floppy writes | PASS | `SAVE` wrote to the data overlay and produced an exportable HFE. |
| Source images | PASS | All four source floppy SHA-256 values matched before and after the checks. |
| Configuration | PASS | The clean checkout ran with repository-relative paths and read no private credentials. |
| Physical printer | NOT TESTED | LP01 uses the browser print dialog. No paper was printed in this check. |
| A3 electrical timing and serial hardware | NOT TESTED | These require additional hardware measurements. |

See [floppy interface notes](floppy-interface.md) for what the emulated
controller traces establish and which hardware details remain open.
