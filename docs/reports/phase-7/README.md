# Phase 7 load-test reports

These are the original reports behind the load-test findings in the
[README](../../../README.md#performance-under-load),
[ARCHITECTURE.md](../../ARCHITECTURE.md#audio-forwarding-and-the-windows-timer) and
[DEPLOYMENT.md](../../DEPLOYMENT.md#windows-and-linux). They were copied unchanged
from the development machine on 22 December 2026, except that its temporary
folder path is replaced by `<scratchpad>`. Nothing here was recreated or edited
by hand.

## What is not here

- **Per-second data.** Each run's `.raw/` and `.diag/` folders (per-second server
  series, event-loop wake-up times, GC and database timings) are not copied. The
  `*-analysis.txt` files were computed from them.
- **Diagnostic scripts.** The measurement hooks, the pre-run checks, the batch
  scripts and the pump model are not in the repository. Only their outputs are.
- **Phase 7A runs.** The earlier scenario runs are not included.

## Conditions

All runs used the load test in [`backend/loadtest/`](../../../backend/loadtest)
with local stand-ins for every provider (no real provider calls).

- **Machine.** One Windows 11 development machine (16 logical CPUs), Python 3.14.10.
  `linux-25` ran on WSL2 on the same machine.
- **Workload.** 25 sessions, history on, and the language-model stand-in at
  300 ms.
- **Code.** Commit `329bd99` plus the uncommitted Phase 7 changes of the time.
  The **Code** column below says which.
- **Times.** Times inside the JSON files are UTC. The logs use local time
  (UTC+5:30).

**Validity.**
- Before each batch, a check required:
  - mains power;
  - no sleep, standby or power-source events in the previous 10 minutes;
  - no thermal throttling.
- During each run, a watchdog repeated the check every 15 seconds (`watchdog.log`).
- A run that lost a condition was stopped and marked INVALID
  (`*.INVALID.txt`, `STOP.txt`). Its results are not used.

**Measures.**
- **Pace** is audio sent to speech recognition as a share of real time.
- **Dropped** is frames dropped from a full queue.
- **Markers lost** counts marked phrases whose transcript never came back in
  time.
- **Transcript** latency is p50 / p95 in milliseconds.

## Runs

| Folder | Run | Purpose | Code | Length | Pace | Dropped | Markers lost | Transcript | Valid |
|---|---|---|---|---|---|---|---|---|---|
| `subset/` | `win-25-r1`, `-r2`, `-r3` | Diagnosis baseline | Before the cache fix | 600 s | 61.7 / 63.1 / 70.4% | 37.6 / 36.2 / 28.9% | 3958 / 3665 / 3890 of 5000 | p95 about 4,000 ms | Yes |
| `subset/` | `win-timer1ms` | Same, server at 1 ms timer | Before the cache fix | 600 s | 68.3% | 31.1% | 3186 of 5000 | 31.6 / 3,741 | Yes |
| `subset/` | `win-profile` | Same, with the stack sampler (not a timing result) | Before the cache fix | 600 s | 64.1% | 35.2% | 3890 of 5000 | 406.8 / 4,024 | Yes |
| `subset/` | `linux-25` | Same on WSL2 | Before the cache fix | 600 s | 34.5% | 64.8% | 3691 of 5000 | 2,445 / 3,990 | Yes |
| `ab/` | `A-deflate-on`, `B-deflate-off` | Rule out WebSocket compression | Before the cache fix | 600 s | 63.0 / 67.7% | 36.3 / 31.6% | 3888 / 3667 of 5000 | p95 about 4,020 ms | Yes |
| `ab2/` | `C-prune-on` | Control | Before the cache fix | 600 s | 62.3% | 37.0% | 3755 of 5000 | 143.8 / 4,032 | Yes |
| `ab2/` | `D-prune-off` | Cache pruning disabled by a diagnostic hook | Before the cache fix | 600 s | 100.0% | 0 | 0 of 5000 | 38.5 / 90.2 | Yes |
| `fix/` | `E-fix` | First cache-fix version | Cache index, first version | 600 s | 99.8% | 0 | 0 of 5000 | 55.0 / 372.4 | Yes |
| `fix2/` | `F1-fix` | Repeat of E with measurement hooks | Cache index, first version | 600 s | 98.7% | 0.62% | 1222 of 5000 | 63.6 / 3,490 | Yes |
| `fix2/` | `F2-fix` | Repeat | Cache index, first version | stopped | — | — | — | — | **INVALID**: mains power lost at 20:57:31 local time |
| `fixG/` | `G1-fix`, `G2-fix` | Validation of the final cache code | Final cache index | 600 s | 100.0 / 100.0% | 0 | 0 of 5000 each | 66.2 / 260.8 and 52.3 / 99.1 | Yes |
| `pump2/` | `P1-base` | Normal timer | Final cache index | 180 s | 98.5% | 0 | 75 of 1500 | 2,195 / 2,914 | Yes |
| `pump2/` | `P2-timer1ms` | 1 ms timer via the load-test switch | Final cache index | 180 s | 100.0% | 0 | 0 of 1500 | 27.3 / 32.5 | Yes |
| `pump2r/` | `R1-base` | Repeat of P1 | Final cache index | 180 s | 97.6% | 0.20% | 174 of 1500 | 2,111 / 3,858 | Yes |
| `pump2r/` | `R2-timer1ms` | Repeat of P2 | Final cache index | 180 s | 100.0% | 0 | 0 of 1500 | 28.9 / 33.3 | Yes |
| `pump2v/` | `V1-app1ms` | The server's own 1 ms request | Final cache index + timer request in `app/main.py` | 180 s | 100.0% | 0 | 0 of 1500 | 156.3 / 538.7 | Yes |
| `pump2v/` | `V2-control-harness1ms` | Control: load-test switch, same conditions | Same as V1 | 180 s | 99.7% | 0 | 0 of 1500 | 203.7 / 525.0 | Yes |

The figures are read from each run's JSON report. Dropped frames are the sum over
its 30-second buckets.

## Other files

| File | What it is |
|---|---|
| `fixG/G-analysis.txt` | E, F1, G1 and G2 per 30 seconds and per minute: pace, drops, queue, timer state, cache size and store time, CPU, memory, threads. In G1 and G2 the cache peaked at 151.8 MB, with 0 evictions and no periodic rescan. E has no per-second data |
| `pump2/P-analysis.txt`, `pump2r/R-analysis.txt` | Event-loop wake-up lateness of the audio forwarding, against pace, queue, resets, GC pauses and database writes |
| `pump2v/V-analysis.txt`, `pump2v/V-control-analysis.txt` | The same for V1 and V2, compared with P1, P2, R1 and R2 |
| `pump2v/lifecycle-check.json`, `.log` | The real `make_app()` and `web.run_app()` on Windows, stopped as Ctrl+C stops it: one `timeBeginPeriod(1)` call, one `timeEndPeriod(1)` call, and sleep lateness before, during and after |
| `pump_model.out` | Output of a deterministic model of the forwarding schedule under coarse wake-ups. A model, not a measurement |
| `*/watchdog*.log`, `*/batch*.out`, `fixG/wait.log` | The validity checks for each batch |
| `fixG/timer-*.log`, `fix2/timer-res-F2.log` | System timer resolution sampled before or during runs. Other programs change it |
| `*.log` beside each JSON | The load test's own console summary of that run |

## Limits of this evidence

- **Narrow conditions.** There is one machine, stand-in providers only, and each
  configuration was run once or twice.
- **Linux untested since the fix.** The only Linux run predates the cache fix.
- **Eviction not exercised.** The speech cache's 200 MB eviction and its
  ten-minute rescan were never reached under load.
- **The timer result is inconclusive.** In V1 and V2, Windows honoured the 1 ms
  request for only about 30 seconds per run. Why has not been established.
