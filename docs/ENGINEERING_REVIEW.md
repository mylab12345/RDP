# Engineering review and refactoring plan

## Rolling repository assessment — 2026-12-12

**Baseline:** `7a267d98073c10c79eb416058b363183fd05c1c3` (`main`, merged mRemoteNG-inspired UI)
**Scope:** current `src/rdpstudio`, tests, build/CI metadata, and existing architecture, security, protocol, UI, and test documentation.
**Method and limits:** source inspection, AST/LOC inventory, regression-test review, Ruff, a bounded headless test selection, and installed-entry-point smoke checks. This is not a penetration test or a proof of platform compatibility. No external host was contacted.

This rolling entry supersedes stale size/status claims in the historical review below; it does **not** erase the prior findings or imply they are all fixed. The October 2026 hardening tests and current source confirm several old findings have since been addressed, while the open items below remain source-traced and should be characterized with focused tests before being called defects.

### Current baseline

- **Code size:** 102 Python modules / 34,341 lines under `src/rdpstudio`; 56 Python test files / 12,941 lines; 1,508 source functions/methods, 159 classes, and 606 test functions by AST scan.
- **Largest modules:** `ui/main_window.py` 2,489 lines; `ui/theme_qss.py` 1,993; `ui/terminal.py` 1,871; `ui/widgets.py` 1,739; `tools/share_server.py` 1,277; `protocols/rdp/session.py` 1,244; `ui/settings_dialog.py` 1,102; `ui/native_terminal.py` 1,061; `ui/session_dialog.py` 976; `ui/sidebar.py` 787.
- **Static checks:** `ruff check src tests scripts` passed.
- **Tests:** the focused 12-file, headless core/security/persistence/RDP unit selection and all 11 new SFTP editor-engine read/write tests passed. The full suite stops during collection on three GUI modules, and the new UI tests cannot run here, because Qt import fails when the system library `libGL.so.1` is missing. This is an environment block, not a green full-suite result.
- **Installed entry point:** editable import resolves to this checkout; `kb-remote --version` and `--help` pass. GUI startup is **not verified** because the same missing `libGL.so.1` prevents Qt from loading.
- **Repository status at review start:** clean on the active branch.

### What already exists — preserve it; do not rebuild it

- SSH, SFTP/SCP, RDP, and local-shell implementations; explicit built-in and entry-point protocol discovery; TOFU/strict host-key policy; reconnect logic; SSH tunnels; embedded/external RDP paths; and native/pyte terminal rendering.
- An mRemoteNG-inspired three-pane desktop layout, connection folders, search, tags, quick connect, tabbed sessions, several themes, configurable toolbar labels, dockable sidebars/tab strips, status surfaces, and keyboard shortcuts. Saved connections can be duplicated, imported/exported, tagged, grouped, and restored through named tab snapshots.
- SFTP/SCP transfer queues, retries, cancellation, `.part` staging/resume, drag-and-drop, transfer history, and an in-app file editor; an opt-in SFTP share service; single-session SSH monitoring; and MultiExec broadcast input.
- A single AES-GCM/PBKDF2 credential vault, detached credential reads, autolock, private atomic JSON/state writes, and transactional individual session updates/upserts/deletes. These are substantial foundations, but not equivalent to the broader enterprise scope below.

### Verified gaps and risks to characterize

Severity here is a prioritization aid, not a claim that each item is exploitable in every deployment.

| Priority | Current evidence | Consequence / next acceptance test |
|---|---|---|
| **P1 — remote editor write integrity** | The SFTP editor now sends a request ID through the worker and waits for the correlated result before clearing its dirty state; edits made during upload remain dirty. Reads enforce the 16 MiB cap, detect growth beyond it, and reject a byte count that differs from a known remote size rather than exposing a truncated prefix. Writes now use an exclusive same-directory temporary, preserve ordinary rwx mode bits, reject symlink/missing targets, and require POSIX atomic replace; they do not fall back to truncating the original. If the connection drops during rename, the final outcome can still be unknown and must be verified. | Run the GUI acknowledgement tests in Qt-enabled CI; finish close-while-pending and more fault-injection coverage. Characterize ACL/ownership preservation, and verify atomic rename behavior across supported SFTP servers and filesystems. |
| **P1 — SFTP dialog shutdown is not a bounded worker contract** | `SftpDialog.closeEvent()` calls `thread.quit()` then `wait(2000)` but does not cancel active transfer jobs or check whether the thread actually stopped. A blocking transfer slot does not return merely because the Qt event loop was asked to quit. | Close during stalled DNS/connect/read/write and large transfers; prove cancellation reaches the operation, the owner remains alive until worker exit, and no `QThread` is destroyed while running. |
| **P1/P2 — resumed downloads are not bound to remote-file identity** | Existing `.part` files are size-checked and protected against symlinks, and final size is validated, but resume selection is based on size alone. | A stale partial from a different remote file at the same path can be combined with a new suffix. Bind resume metadata to session/host, path, and server file identity where available, or restart rather than resume when identity cannot be established. Test changed sources and concurrent same-name transfers. |
| **P2 — tool-dialog cache validation** | The working tree now keys cached monitor, Files, and Tunnels dialogs by `(controller_id, tool_kind)`, and session teardown closes all kinds. A regression test covers separate entries and close cleanup, but the Qt test module could not be run in this environment because `libGL.so.1` is missing. | Run the GUI regression in a PySide-enabled CI environment; extend coverage to opening Files→Tunnels and Tunnels→Files through their public actions and closing the session while both are open. |
| **P2 — state migration/recovery is incomplete** | `SessionStore` writes format 1 but does not reject or migrate a future format value. Corrupt session/settings JSON loads defaults/empty state without preserving a recoverable copy. `SnippetStore` exposes mutable entries and its basic upsert/delete/reset paths mutate memory before persistence without rollback. | Add explicit version checks and additive migrations; preserve corrupt/future-version originals; transactional snippet operations and fault-injection tests; define a multi-process writer policy before enterprise use. |
| **P2 — profile and credential scope are narrower than the requested product** | Sessions are flat group strings with tags; there is no parent-folder inheritance, first-class favorites/templates, bulk edit, or named workspace profile model. The vault is one `vault.bin` unlocked by one master passphrase; OS keyring integration, multiple vaults, credential profiles/inheritance, and rotation workflows are absent. | Add these as versioned models and migrations after persistence semantics are stable; never silently activate inherited security-sensitive options. Keep the existing vault/session formats readable. |
| **P2 — operations tooling is useful but not fleet-wide** | The monitor follows one active SSH controller, and MultiExec broadcasts keystrokes to connected shell tabs. Transfer/share logs exist, but there is no consolidated fleet health dashboard, structured application audit trail, or multi-server result-oriented terminal workspace. | Define event schemas, retention/redaction, cancellation, host authorization and concurrency budgets before adding dashboards or bulk execution. |
| **P2 — lifecycle and UI composition remain concentrated** | Main-window orchestration, terminal painting/input, and session/server controllers remain large; teardown and exception behavior is uneven. `core.plugin` imports Qt `QObject`/signals even though the architecture guide says `core` is runtime-pure. | Characterize the existing public contracts first, then extract in small compatibility-preserving steps. Keep parsing, transfer policy and persistence independent of widgets. |
| **Release gate — CI does not match the documented support claim** | The checked-in `.github/workflows/ci.yml` currently tests only Ubuntu/Python 3.10 and 3.12. The installable `packaging/ci/ci.yml` copy also lacks the Windows smoke job described in the changelog; neither workflow has an explicit job timeout or a Windows GUI/ConPTY gate. | Synchronize workflow templates, add bounded CI timeouts and Windows core/package smoke, and separately qualify real Windows, X11/XWayland/FreeRDP, and native terminal paths. Do not label an OS “qualified” based only on import tests. |

The current source already fixes several September/October findings: read-only SFTP open flags include create/truncate/append; writes through already-open share handles re-check current write policy; `.rdp` string values reject control characters; PPK export uses the specified v2 MAC, rejects unsupported encryption requests and writes privately; vault reads are detached and the vault dialog purges fields on lock; host-key matches are loaded/accepted and accepted changes replace stale trust; and current dependency floors are raised. These should stay covered by their regression tests.

### Phased transformation and exit criteria

Deliver one independently testable slice at a time. Preserve existing saved data, APIs, and working protocol paths; add characterization/regression tests before changing behavior; update docs with each completed phase. Do not attempt a wholesale rewrite.

1. **Integrity first (in progress):** the remote editor has correlated asynchronous save acknowledgements, bounded/validated reads, and exclusive staged writes with POSIX atomic replacement; SFTP engine fault tests cover failure cleanup and preservation of the old file. Files/Tunnels/monitor dialogs use separate cache keys, with GUI regression coverage added but not executable here. Still pending: close-while-save-pending coverage and safe transfer identity/resume policy. Exit when simulated permission denial, disconnect, short read, stale partial, and tool-open ordering all leave truthful UI and unchanged data.
2. **Lifecycle supervision:** explicit session/operation state transitions, cancellation tokens and deadlines, transfer ownership beyond dialogs, bounded shutdown, stale callback suppression, and thread/process leak tests. Exit when close/reconnect/app shutdown under fault injection terminates every owned worker without `QThread.terminate()`.
3. **Transactional state and upgrades:** versioned settings/session/snippet/vault envelopes, migration registry, backups/quarantine and recovery UI, transactional group/import/snippet edits, and concurrent-writer detection. Exit when old fixtures migrate byte-for-byte where possible and write failures never leave memory ahead of disk.
4. **Connection-management model/UI:** add favorites, templates, folder inheritance, bulk edit, and named workspace profiles on top of the characterized store; then polish the connection tree, toolbar customization and shortcuts. Inherited behavior must be previewable and security-sensitive values (auth, forwarding, clipboard, redirection) opt-in/explicit. Exit with UI and migration tests for precedence, overrides, duplicate/import, and rollback.
5. **Credential enterprise features:** multiple encrypted vaults, OS keyring-backed unlock options, credential profiles/inheritance, rotation/expiry metadata and secure delivery; retain the current vault as a migration source. Exit with threat-model review, key lifecycle tests, lock/revoke behavior, and no plaintext secret exposure in logs, exports, arguments, or stale UI.
6. **Protocol and operations scale:** tighten RDP/SSH/SFTP/SCP policy, add structured audit events, fleet health views, safe multi-server command/result sessions, and a versioned plugin compatibility/capability boundary. Exit with per-protocol conformance/fault tests and explicit operator authorization/concurrency budgets.
7. **Release qualification:** Windows GUI/ConPTY, Linux X11 and Wayland/XWayland, FreeRDP/mstsc policy checks, dependency/artifact audits, packaging, accessibility/DPI, and reproducible upgrade tests. Exit only when all supported platform gates pass; document remaining external-client limitations.

**File-scope constraint:** this transformation continues to update existing files only. A genuinely necessary new module should be proposed for approval before it is added. This may limit clean extraction; do not disguise a major refactor as a monolithic edit.

---

**Historical review date:** 2026-09-07
**Baseline:** `ec7519b` (`main`)
**Scope:** all tracked Python under `src/rdpstudio`, tests, build metadata,
CI, developer scripts, and architecture/security documentation.

This is a risk-based review, not a claim that static inspection can prove the
absence of every defect. Findings are tracked below so a later review can
reproduce the evidence and continue the plan rather than starting over.

## Executive summary

The application already has good foundations: protocol controllers are behind
a plugin contract, blocking SSH/SFTP work is generally off the GUI thread,
state paths are private, and the baseline contained 204 test functions. The
highest immediate risks were not missing features; they were policy code mixed
into Qt controllers, four independent implementations of atomic writes,
unbounded scanner scheduling, and malformed state that could bypass defaults
or crash during startup.

This pass addresses those risks without changing persisted formats or public
session-controller behavior:

- RDP certificate verification now honors the existing opt-in: TOFU by default,
  ignore only when selected. The same policy is emitted for FreeRDP and mstsc.
- FreeRDP discovery/argument policy moved from the 1,284-line Qt controller to
  the pure `protocols/rdp/client.py` module. Historical imports from
  `protocols.rdp.session` remain available.
- Built-in plugins are loaded explicitly. Importing pure RDP/SSH helpers no
  longer initializes the Qt plugin graph.
- Settings, sessions, snippets, vault, and known-hosts writes share one private,
  flushed, atomic persistence primitive.
- The port scanner keeps at most `2 × max_workers` futures in flight and Cancel
  no longer waits for the full target matrix to be submitted or completed.
- State coercion, vault envelope validation, import isolation, and failure
  rollback gained regression coverage. The suite now contains 231 test
  functions (247 collected cases).

## Method

1. Read every package boundary and the architecture, security, protocol, and
   install documentation.
2. Established objective hotspots with file/function line counts.
3. Searched blocking I/O, subprocess/socket use, broad exception handlers,
   persistence calls, TODO markers, and state deserializers.
4. Ran Ruff and the existing tests before changes. The initial sandbox lacked
   the system OpenGL libraries required to import Qt; pure checks were run
   first, then the missing runtime libraries were supplied and the complete
   offscreen suite was used as the regression gate.
5. Made small compatibility-preserving extractions, with focused tests before
   proceeding to the next area.

### Baseline indicators

| Indicator | Baseline observation |
|---|---:|
| Python source | about 21,500 lines |
| Test functions | 204 |
| Largest modules | `ui/theme.py` 1,917; `ui/main_window.py` 1,808; `ui/terminal.py` 1,675; `ui/widgets.py` 1,310; `protocols/rdp/session.py` 1,284 |
| Longest functions | several UI constructors/builders over 120 lines; largest 172 lines |
| Ruff | clean |
| CI | Python 3.10/3.12 on Ubuntu; offscreen Qt; local sshd integration; Linux PyInstaller build |

## Finding register

Severity is based on user/security impact and likelihood. “Resolved” means a
regression test exists in this branch.

| ID | Severity | Finding and impact | Disposition |
|---|---|---|---|
| SEC-01 | High | `build_freerdp_args` always emitted `/cert:ignore`, so the existing “Accept any certificate” checkbox had no effect and the documented secure default was bypassed. | **Resolved:** `/cert:tofu` by default; explicit ignore maps to FreeRDP and mstsc settings. |
| PERF-01 | High | `PortScanner` materialized and submitted the entire host×port matrix (up to roughly 512,000 futures under UI parser limits). Memory grew with the whole scan and Cancel was delayed by submission/context-manager shutdown. | **Resolved:** lazy task generator, bounded in-flight futures, event cancellation, callback isolation. |
| REL-01 | High | Settings, sessions, snippets, and vault each had subtly different temp-write logic; none flushed file data before rename. `known_hosts` was written in place, so interruption could erase trust state. | **Resolved:** shared 0600 write+flush+fsync+replace primitive and filename-writer adapter. |
| SEC-02 | High | FreeRDP argument files accepted newline/NUL-bearing values. Imported or hand-edited fields could become additional options when parsed one-per-line. Failed writes also left secret-bearing temp files behind. | **Resolved:** reject ambiguous control characters, fsync successful files, clean every failure path. |
| SEC-03 | Medium/High | Vault envelope parsing assumed object-shaped JSON and allowed an attacker-controlled, effectively unbounded PBKDF2 iteration count. Corrupt structures raised incidental exceptions or could consume CPU for an excessive period. | **Resolved:** structural checks, 10M hard ceiling (well above UI maximum), minimum GCM-tag length, uniform `CryptoError`. |
| REL-02 | Medium | A failed vault create/put/delete could leave in-memory state claiming a change that was not durable. Explicit `save(new_key)` did not update the key used by the next auto-save. | **Resolved:** rollback collection state and update the in-memory master only after successful persistence. |
| REL-03 | Medium | Non-object settings JSON and invalid UTF-8 could crash load. Python interpreted the string `"false"` as true, including security-sensitive session booleans. Structured values could reach Qt APIs. | **Resolved:** shared finite/bounded scalar coercion and safe fallbacks; JSON `null` retains prior false semantics. |
| ARCH-01 | Medium | Importing a pure helper such as `rdp.negotiate` executed package registration, imported Qt, and recursively loaded every built-in plugin. This contradicted the documented “testable without GUI” boundary. | **Resolved:** side-effect-free protocol packages and explicit built-in specs. Subprocess tests assert no PySide import. |
| DATA-01 | Medium | Session import stored caller-owned objects, mutated ids/names in place, and generated duplicate `name (imported)` labels on repeated imports. Duplicate groups survived file load. | **Resolved:** deep-copy on import, collision-safe ids, deterministic unique suffixes, ordered group de-duplication. |
| ARCH-02 | Medium | Four UI modules exceed 1,300 lines and combine construction, state, styling, and event orchestration. Changes have a wide regression radius. | **Open:** staged extraction plan below; avoid a single rewrite. |
| REL-04 | Medium | `SessionStore.get()` exposes mutable internal models, and most mutating methods update memory before persistence. A failed save can therefore leave process state ahead of disk. | **Partially resolved:** `update()`, `delete()` and `upsert()` are now transactional (2026-09-22); remaining mutating methods and copy-returning read APIs still open. |
| FEAT-01 | Medium | `Session.agent_forwarding` and `Settings.default_download_dir` are persisted but not wired to runtime/UI behavior. They appear supported at model level but are inert. | **Open:** either implement with explicit security UX/tests or remove through a versioned migration; do not silently activate agent forwarding. |
| TEST-01 | Medium | CI has no Windows job, native X11/Wayland smoke test, FreeRDP compatibility matrix, or coverage trend. Linux offscreen tests cannot validate native embedding/input end to end. | **Partially resolved:** Windows import/CLI/core smoke job added (2026-09-22, first pass); native X11/Wayland smoke, FreeRDP matrix, and coverage trend remain open. |
| REL-05 | Medium | Full offscreen suite can complete its results and then hang in Qt/worker teardown for tens of minutes (observed 2026-09-22, `pytest tests`); a CI gate would time out. | **Open:** bisect the integration-tail fixture teardown; add a CI-level timeout as a guard. |
| SEC-04 | Medium | FreeRDP 2 lacks `/args-from:file:`; its compatibility fallback still puts a password in process argv. The UI warns about command-line exposure, but automatic fallback has the same local disclosure risk. | **Open:** prefer FreeRDP 3; investigate a supported file descriptor/credential helper for v2 or refuse password automation by policy. |
| PERF-02 | Low/Medium | A completed large scan retains every result for UI/export, and resolver calls cannot be interrupted below the socket timeout. Bounded futures fix the spike, not total result volume. | **Open:** optional streaming/export mode and configurable result cap. |
| OBS-01 | Low/Medium | Numerous broad catches are justified at process/UI boundaries, but several silently discard optional-backend errors. Diagnosis depends on reproducing with debug logging. | **Partially resolved:** rate-limited debug records applied across SSH worker/session teardown paths; remaining modules to be covered as they are touched. |

## Refactoring strategy

The rule for every stage is: preserve file formats and public imports, add a
characterization test first, keep one conceptual change per patch, and retain a
straightforward revert path.

### Stage 0 — characterize and secure boundaries (completed here)

1. Pin certificate, malformed-state, scanner, import, and persistence failure
   behavior with regression tests.
2. Add shared `core.coerce` and `core.persistence` utilities.
3. Extract pure RDP command policy and make plugin loading explicit.
4. Keep compatibility aliases in `protocols.rdp.session`.

**Rollback:** each consumer can return to its local writer; `client.py` exports
have the same function signatures as the former controller helpers.

### Stage 1 — make core mutations transactional

1. Inventory every caller that mutates a model returned by `SessionStore.get()`.
2. Add `update(session_id, mutator)` with snapshot→save→commit semantics.
3. Add copy-returning read APIs, migrate call sites one feature at a time, then
   deprecate mutable reads.
4. Add concurrent-reader/writer and disk-failure tests.

Do not combine this with a JSON format migration.

### Stage 2 — split UI composition from orchestration

Prioritize by churn and size:

1. `main_window.py`: extract menu/toolbar action catalog, dashboard factory,
   and tab lifecycle coordinator.
2. `terminal.py`: keep `TerminalCore` pure; split key encoding, palette/style
   run creation, clipboard/OSC handling, and QWidget painting.
3. `theme.py`: split palette data, stylesheet generation, icons, and runtime
   theme notifications.
4. `widgets.py`: one module per coherent widget family.

Every extraction should leave a forwarding import for one release and run the
GUI smoke/regression suite before the next extraction.

### Stage 3 — formalize worker lifecycles

1. Model SSH/local/RDP lifecycle transitions as explicit state tables.
2. Give every worker a cancellation token and bounded shutdown contract.
3. Replace silent cleanup catches with structured diagnostic events.
4. Add fault-injection tests for connect, authentication, process startup,
   channel close, and application shutdown.

Thread ownership rules in `ARCHITECTURE.md` remain invariants, not refactoring
targets.

### Stage 4 — broaden compatibility gates

1. Add Python 3.11/3.13 as support policy dictates and cache dependencies.
2. Add Windows unit/GUI smoke and package-build jobs.
3. Add an Xvfb+FreeRDP command/embedding smoke job; keep Wayland/XWayland
   decision logic as pure tests.
4. Track branch coverage without initially enforcing a disruptive threshold;
   establish a baseline, then ratchet only upward.
5. Add dependency auditing and a scheduled (not every-PR) live compatibility
   matrix for supported Paramiko/FreeRDP versions.

## Architectural decisions from this pass

- **Persistence is a core service, not store-specific plumbing.** All sensitive
  state replacements use a private same-directory temporary file, file fsync,
  atomic replace, and best-effort directory fsync.
- **Protocol policy is pure; protocol runtime may use Qt.** Detection, parsing,
  and argument construction must be importable without PySide. Widgets,
  `QProcess`, and controller signals stay in runtime modules.
- **Plugin discovery is explicit.** Package import does not mutate a global
  registry. Built-ins and entry points are loaded only when `registry()` is
  requested.
- **Cancellation bounds work, not just callbacks.** Producers must stop
  scheduling promptly and cap queued tasks; suppressing UI updates alone is
  not cancellation.
- **Persisted data is untrusted.** Deserializers validate shape, coerce only
  documented scalar forms, bound expensive parameters, and choose secure
  defaults.

See [TESTING.md](TESTING.md) for the verification matrix and commands.
