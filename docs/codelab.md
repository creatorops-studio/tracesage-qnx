# Codelab: Measure QNX 8.0 Scheduling — Capture a Trace in QEMU, Find the Priority Inversion, Fix It, Measure Again

> **For the QNX Global Hackathon 2026 — Best Codelab/Tutorial bonus entry.**
> Written 2026-12-04 during the hackathon. Teaches one skill: using the
> QNX kernel tracer to find and fix a real-time scheduling problem.
>
> **Verification status — read this first.** Each step is marked
> ✅ **Verified** (run by the TraceSage team on 2026-12-04) or
> ⏳ **Not yet verified** (depends on QNX SDP 8.0 access, which the team
> does not have yet — the steps come from QNX's official documentation
> and the community tutorial cited below, and are labelled as such).
> Nothing in this codelab claims a result that was not actually run.
> The host-tool steps (install, analyze, report) are ✅ verified; the
> QNX-target steps (build image, boot QEMU, capture) are ⏳ not yet
> verified and will be updated once the team has SDP access. (QEMU
> itself is ✅ installed and verified — see the table below; only the
> SDP-dependent steps remain unverified.)

**Time:** ~90 minutes once the SDP is installed (about 30 minutes of it
is downloading and building). **Level:** intermediate — you should be
comfortable on the Linux command line and know what a thread priority is.

**What you will learn**

1. How to capture a kernel trace on QNX 8.0 with `tracelogger`.
2. How to convert it to readable text with `traceprinter`.
3. How to read that text: what `THREADY`, `THRUNNING` and `THMUTEX`
   actually mean.
4. How to spot a priority inversion in the trace — and prove it with numbers.
5. How to fix it (priority inheritance on the mutex) and prove the fix
   worked by capturing a second trace.

**What you need**

| Item | Notes |
|---|---|
| Linux host (Ubuntu 24.04 used here) | ✅ Verified host |
| QNX SDP 8.0 (QNX Everywhere, free non-commercial licence) | ⏳ Requires a myQNX account; ~6.4 GB download via QNX Software Center |
| QEMU x86_64 | ✅ Installed — `qemu-system-x86_64` 8.2.2 (Debian 1:8.2.2+ds-0ubuntu1.20), verified 2026-12-10 on the team host (`qemu-system-x86_64 --version`, `/usr/bin/qemu-system-x86_64`; `qemu-system-aarch64` 8.2.2 also present). No `/dev/kvm` on this host, so QEMU runs in TCG mode. Booting QNX in QEMU + capturing a real trace are still ⏳ not yet verified (need SDP 8.0). If QEMU is missing on your machine, install with `sudo apt-get install qemu-system-x86` and confirm with `qemu-system-x86_64 --version`. |
| Python 3.12+ on the host | ✅ Verified (3.12.3) |
| TraceSage (the companion tool for this codelab) | ✅ Verified — see step 5 |

---

## Part 1 — Set up QNX 8.0 in QEMU ⏳ Not yet verified

> These steps follow the official QNX 8.0 documentation and the
> community tutorial "Run QNX 8.0 on Windows with WSL2 and capture your
> first kernel trace" (dev.to, written for this hackathon). The TraceSage
> team has not run them yet because SDP access is pending; the exact
> commands will be confirmed and this section updated once they have.

### Step 1.1 — Get QNX SDP 8.0

1. Create a free myQNX account and accept + deploy the **QNX Everywhere**
   licence (non-commercial).
2. Install QNX Software Center on your Linux host and use it to install
   SDP 8.0 (about 6.4 GB) into `~/qnx800`.
3. Load the environment in every new shell:

```bash
source ~/qnx800/qnxsdp-env.sh
```

### Step 1.2 — Build a QEMU x86_64 image

Build a minimal image with the community codelab's approach (the exact
build command will be confirmed once the team has run it):

```bash
mkqnximage --type=qemu --arch=x86_64 --build
```

### Step 1.3 — Boot it in QEMU

```bash
qemu-system-x86_64 -cpu max -m 384 -drive file=...,format=raw,if=ide
```

(The exact drive argument depends on the image `mkqnximage` produces;
confirm it from the build output.) Note: without hardware KVM, QEMU
runs in TCG emulation mode, which is slower — a minimal QNX image still
boots, but be patient on the first boot.

**Checkpoint:** you have a QNX shell prompt in the QEMU window.

---

## Part 2 — Create a priority inversion on purpose ⏳ Not yet verified

A priority inversion needs three threads. The scenario used in this
codelab (and in TraceSage's synthetic demo trace) is:

| Thread | Priority | Job |
|---|---|---|
| `control` | 20 (high) | Wakes every 10 ms, needs a mutex, must finish in 500 µs |
| `logger` | 10 (low) | Holds the same mutex while writing a log entry |
| `worker` | 15 (medium) | CPU-bound loop, never touches the mutex |

What happens: `control` wakes, finds the mutex held by `logger`, and
goes READY. The scheduler runs `worker` (priority 15 beats 10) instead
of `logger` (priority 10), so `logger` cannot finish its critical
section — and `control` (priority 20) waits for a thread it should
always outrank. That is the inversion: the high-priority thread is
blocked by a medium-priority thread it has nothing to do with.

You can reproduce it with any small QNX program that creates these
three threads with `pthread_create` and the priorities above, with
`logger` holding a default mutex (no priority inheritance yet — that is
the bug we will fix in Part 5).

---

## Part 3 — Capture the trace ⏳ Not yet verified

### Step 3.1 — Capture on the target

On the QNX target shell, run your test program, then capture:

```bash
tracelogger -w -s 3 -f /tmp/run.kev
```

**The `-w` flag matters and is easy to forget.** Only wide mode records
`priority:` and `policy:` on thread events:

```
# without -w:
t:0x486e342fc13 CPU:00 THREAD :THRUNNING  pid:1 tid:3
# with -w:
t:0x4df2976264c CPU:00 THREAD :THRUNNING  pid:1 tid:3 priority:255 policy:8
```

Without `-w`, no tool — TraceSage included — can tell which thread
outranks which, and the priority-inversion detector cannot run. If you
see a report that says "no priority fields", you captured without `-w`:
capture again. (`-s 3` captures for 3 seconds; adjust to your test.)

### Step 3.2 — Convert to text on the host

Copy `run.kev` to the host, then:

```bash
source ~/qnx800/qnxsdp-env.sh
traceprinter -f run.kev > run.txt
```

Note: `traceprinter` checks for a valid QNX licence key before doing
anything, even on the host — this step needs the SDP installed.

### Step 3.3 — Read the text yourself first

Open `run.txt`. The structure is:

```
TRACEPRINTER version ...
-- HEADER FILE INFORMATION --
TRACE_CYCLES_PER_SEC: ...
TRACE_CPU_NUM: ...
-- KERNEL EVENTS --
t:0x4f81e320 CPU:00 THREAD :THCREATE pid:1 tid:1
t:0x...      CPU:00 THREAD :THREADY  pid:3 tid:2 priority:20 policy:8
t:0x...      CPU:00 THREAD :THRUNNING pid:4 tid:1 priority:10 policy:8
```

The events that matter for scheduling:

| Event | Meaning |
|---|---|
| `THCREATE` / `THDESTROY` | thread created / destroyed (churn) |
| `THREADY` | thread can run, waiting for a CPU |
| `THRUNNING` | thread is running on this CPU |
| `THSTOPPED` | thread blocked (on a mutex, message, sleep…) |
| `THMUTEX` | thread is waiting on a mutex |
| `INT_ENTR` / `INT_EXIT` | interrupt handler entered / exited |

**Exercise:** find one `THREADY` for your high-priority thread and the
next `THRUNNING` for the same `pid`/`tid`. The gap between their
timestamps is the READY→RUNNING latency. Convert from cycles to
microseconds with `TRACE_CYCLES_PER_SEC` from the header:
`latency_us = cycles / cycles_per_sec * 1,000,000`. If that gap is
hundreds of microseconds while a lower-priority thread was `THRUNNING`,
you are looking at the inversion with your own eyes.

---

## Part 4 — Let TraceSage explain it ✅ Verified (host tool)

### Step 4.1 — Install (no QNX needed for this part)

```bash
git clone https://github.com/creatorops-studio/tracesage-qnx.git
cd tracesage-qnx
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt   # no extra packages: stdlib only
```

✅ Verified 2026-12-04: Python 3.12.3, no dependencies to install.

### Step 4.2 — Analyse your trace

```bash
python3 -m tracesage analyze run.txt --output report.html
```

✅ Verified 2026-12-04 on the bundled synthetic findings
(`--demo` and the `examples/findings-*.json` fixtures — the trace
parser is being built in parallel, so the demo path analyses findings
JSON; the command above is the same once the parser lands):

```bash
python3 -m tracesage analyze --demo --output report.html
# exit code 1 = issues found; open report.html in a browser
```

**Expected output** for the Part 2 scenario (numbers will differ on
your trace; the finding types should match):

```
Findings: 1 high, 1 medium
  [HIGH    ] PI-001: Priority inversion: control thread blocked by logger
  [MEDIUM  ] RL-001: READY-to-RUNNING latency over budget for control thread
```

### Step 4.3 — Read the report

Open `report.html` — it is a single self-contained file, no server and
no network needed. Each finding has: severity, the measured numbers,
the evidence (the exact events), a plain-language explanation, and a
suggested fix. For the inversion you should see the fix:

> Enable priority inheritance on the mutex
> (`pthread_mutexattr_setprotocol(&attr, PTHREAD_PRIO_INHERIT)`)…

That is exactly the fix we apply in Part 5.

### Step 4.4 — Try the no-trace demo (no QNX needed at all)

```bash
PYTHONPATH=src python3 -m tracesage analyze --findings-json examples/findings-mixed.json --output mixed.html --llm off
# exit 1; report shows priority inversion + long IRQ handler + thread churn
PYTHONPATH=src python3 -m tracesage analyze --findings-json examples/findings-healthy.json --output healthy.html --llm off
# exit 0; "No scheduling problems found"
```

Exit codes are designed for CI: `0` = clean, `1` = issues found,
`2` = input error.

### Step 4.5 — Optional: AI explanations with Gemini (free tier)

Without an API key, TraceSage explains every finding with built-in
rules — the report above is what you get. With a free Google AI Studio
key, the explanations come from Gemini instead:

```bash
export GEMINI_API_KEY=your-key-here
python3 -m tracesage analyze run.txt --output report.html --llm gemini
```

Gemini only receives a structured summary of the findings — never the
raw trace. If the API is unreachable or the key is missing, TraceSage
falls back to the rule-based explanations automatically (with
`--llm auto`, the default); it never fails just because the AI is down.

---

## Part 5 — Fix it: priority inheritance ⏳ Not yet verified on QNX

The one-line fix in your program — create the mutex with priority
inheritance:

```c
pthread_mutexattr_t attr;
pthread_mutexattr_init(&attr);
pthread_mutexattr_setprotocol(&attr, PTHREAD_PRIO_INHERIT);
pthread_mutex_init(&mutex, &attr);
```

Now when the high-priority `control` thread blocks on the mutex, the
kernel temporarily boosts `logger` to priority 20 until it releases
the mutex, so `worker` (priority 15) can no longer preempt it. The
critical section finishes promptly, and `control` runs on time.

Also consider (TraceSage's report lists these): shorten the critical
section — move logging and message-passing out of the mutex hold — and
check that no medium-priority thread can preempt the holder.

---

## Part 6 — Measure again and prove the fix ⏳ Not yet verified

1. Rebuild the program with the fix and reboot / restart it in QEMU.
2. Capture a second trace exactly as in Part 3:
   `tracelogger -w -s 3 -f /tmp/run-fixed.kev`, then `traceprinter`.
3. Analyse it:
   ```bash
   python3 -m tracesage analyze run-fixed.txt --output report-fixed.html
   ```
4. **Expected result:** no priority-inversion finding; the
   READY→RUNNING p95 for `control` drops back inside the 500 µs budget.
   If the inversion finding is gone and the numbers are down, the fix
   worked — and you have two reports that prove it.

**If the inversion is still there**, check: did the mutex actually get
the `PTHREAD_PRIO_INHERIT` attribute (a second `pthread_mutex_init`
with default attributes elsewhere would silently undo it)? Is the
critical section still long? Is another medium-priority thread holding
a different lock? The evidence lines in the new report name the threads
involved — start there.

---

## Troubleshooting

| Symptom | Cause / fix |
|---|---|
| Report says "no priority fields" | Captured without `-w`. Re-capture with `tracelogger -w -s 3`. |
| `traceprinter` refuses to run | It needs a valid QNX SDP licence key, even on the host. Source `qnxsdp-env.sh` and check the licence is deployed. |
| QEMU is very slow | No KVM on this host — QEMU runs in TCG mode. Use a minimal image and be patient; the trace capture itself is unaffected. |
| `tracesage analyze run.txt` says the analyzer is not built yet | You have a TraceSage checkout from before the parser landed. Pull the latest code, or analyse a findings JSON file with `--findings-json` (see step 4.4). |
| Gemini explains nothing | No key, or the API failed — the report still has rule-based explanations. Set `GEMINI_API_KEY` and use `--llm gemini` to require the AI path. |

## Sources

- QNX 8.0 documentation: `traceprinter` and "Using traceprinter and
  interpreting the output" (qnx.com, docs 8.0).
- Community tutorial: "Run QNX 8.0 on Windows with WSL2 and capture
  your first kernel trace" (dev.to) — the `-w` capture command and the
  QEMU/SDP setup this codelab follows.
- QNX Global Hackathon 2026 rules: https://qnx.devpost.com/rules
- TraceSage repository: `README.md` in the same repo (install, exit
  codes, detector list).

## What to do next

- Run TraceSage on a trace from your own system — the most common
  second finding is a long interrupt handler (see `INT_ENTR`→`INT_EXIT`
  in your trace; the fix is to move work out of the ISR into a thread).
- If you improve the codelab — a verified QEMU boot log, a real
  before/after report pair — please contribute it back; the
  "not yet verified" labels above are exactly the parts that need it.
