# Security design

## Threat model

KB-Remote holds credentials for many machines and speaks to untrusted
servers. We assume:

- The workstation may be inspected by an attacker **after** a session
  (protect at-rest secrets).
- The network path to servers is hostile (verify host keys; prefer TOFU with
  loud change warnings).
- Local logs may be shared for debugging (never write secrets).

## Credential vault

- **KDF**: PBKDF2-HMAC-SHA256, ≥310,000 iterations by default (OWASP 2023),
  128-bit random salt per vault. Iterations are configurable for
  future-proofing; the AAD binds them to the ciphertext so an attacker cannot
  downgrade parameters (`crypto._aad`). Envelope parsing imposes a 10,000,000
  ceiling (well above the UI maximum) so a corrupt file cannot request an
  effectively unbounded CPU operation.
- **Cipher**: AES-256-GCM via `cryptography` — authenticated encryption;
  tampering or wrong passphrase both yield `CryptoError` without
  distinguishing which occurred.
- **At rest**: single `vault.bin`, written through the shared durable
  transaction (private temp file, file `fsync`, atomic replace) with `0600`
  permissions. Only the encrypted envelope exists on disk.
- **In memory**: the master passphrase is held only while unlocked, and wiped
  on lock/auto-lock (15 min inactivity default). Secrets are registered with
  the redaction filter and removed on lock.
- **Session store** contains no vault secrets — sessions reference vault
  entries by id. The one exception is a *plain password the user explicitly
  saves on a session* (the simple no-vault flow): it is written as-is to the
  local sessions file, surfaced with a tooltip that it is plain text, and is
  **stripped from JSON exports**. Use the vault instead for shared machines.
- **Autolock**: `Vault.lock_if_due()` runs on a 30 s UI timer.

Known limitation: while unlocked, the master key exists in process memory —
the same trade-off every password manager makes for auto-save.

## Host key verification

- Own `known_hosts` file, separate from the system one.
- Policy `accept-new` (default, TOFU): unknown keys → dialog showing
  SHA256 fingerprint → user consent → persisted.
- Policy `strict`: unknown keys are rejected; they must be provisioned in the
  application's known-hosts file out of band.
- **Changed keys are always a hard stop**: the dialog states the MITM risk
  explicitly and requires re-consent; refusal aborts the connection. The
  fingerprint is surfaced (SHA256 + MD5 in the key manager) so it can be
  compared out-of-band.
- Trust updates use the same private, atomic persistence transaction as other
  state; interruption cannot replace `known_hosts` with a partial file.

## Logging

`core.log._RedactingFilter` masks any registered secret in both file and
console sinks before formatting. Passwords are additionally registered via
`redact_secret()` the moment they enter the process (vault unlock, auth
prompt, material resolution).

## Process hygiene

- RDP passwords on **FreeRDP 3** are placed in a private `0600`
  `/args-from:file:` file and removed shortly after process startup. The
  secret does not appear in `argv`/`ps`; newline/NUL-bearing fields are
  rejected before that file is created. The explicit `rdp_pass_on_cmdline`
  option remains documented as unsafe.
- **FreeRDP 2 limitation:** it has no `/args-from:file:` support and its
  non-interactive compatibility path uses `/p:` in `argv`. Prefer FreeRDP 3
  on multi-user workstations. `mstsc` never receives a password via CLI;
  Windows credential UI is used.
- FreeRDP certificate checking defaults to TOFU (`/cert:tofu`), while mstsc
  keeps authentication warnings enabled. “Accept any certificate” explicitly
  switches to `/cert:ignore` / mstsc authentication level 0 and is labelled
  “not recommended”.
- Tunnels bind to `127.0.0.1` by default, never `0.0.0.0`.
- No telemetry, no network calls except the sessions you open.

## Built-in SFTP share server

KB-Remote can *serve* local folders to remote machines (Windows boxes reached
over RDP have no SSH daemon, so the files are served from here). That is a
real inbound network service, so it is constrained deliberately:

- **Off by default.** The socket is bound only by explicit user action, or by
  the opt-in *Start the share server when KB-Remote opens* setting. A listener
  that fails to bind is reported and never blocks a session from connecting.
- **Password auth only.** No `none`, no keyboard-interactive, no agent
  forwarding. The password is stored as PBKDF2-HMAC-SHA256 (310k iterations,
  per-user salt) in `settings.json` (`0600`) — never in clear text — and is
  compared with `hmac.compare_digest`. A login attempt for an unknown user
  still runs a full PBKDF2 against a dummy hash, so timing does not disclose
  which usernames exist.
- **File transfer only.** The only permitted subsystem is `sftp`; shell,
  exec, pty, X11, agent and port-forwarding requests are refused and logged.
  `check_channel_request` accepts `session` channels and nothing else.
- **Jailed to the shares.** Every operation resolves through
  `ShareRegistry.resolve`, which compares *real* paths, so `../` traversal and
  symlinks that point outside a share resolve to nothing (CWE-22, CWE-59).
  `symlink`/`readlink` are refused outright. Writes can be disabled globally
  (read-only shares).
- **Server identity.** A generated RSA-3072 host key authenticates the server
  to clients; it is written `0600` before first use and its SHA256 fingerprint
  is displayed so the remote side can verify what it accepted.
- **Bounded.** At most 16 concurrent connections, an auth timeout, and a
  capped in-memory activity log (200 entries) that records peer, operation and
  path — useful for audit, and containing no file contents.

## Reporting

Please open a private security advisory on GitHub (Security tab) rather than a
public issue for vulnerabilities.


## Hardening notes

These properties are covered by regression tests in
`tests/test_security_hardening.py`:

| Area | Property |
|---|---|
| RDP credentials | FreeRDP 3 receives the password through a short-lived `0600` argument file, not normal `argv`; direct command-line exposure is an explicit opt-in. FreeRDP 2's documented compatibility fallback remains process-visible (CWE-214). |
| RDP certificates | TOFU/warnings are the default on FreeRDP/mstsc; certificate ignore is emitted only for the explicit per-session opt-in. |
| Vault envelope | Wrong container shapes, malformed AEAD fields and excessive PBKDF2 work factors fail as `CryptoError` before expensive decryption. Vault reads return detached copies, so an editor cannot bypass the rollback of a failed save; locking the vault empties the credential dialog's list, editor fields and reveal state. |
| State on disk | The config directory is `0700` and `sessions.json` is `0600`; pre-existing lax permissions are tightened at startup. A saved session password is plain text by design, so the file must stay private (CWE-276). |
| `.rdp` files | Written `0600` with `O_EXCL|O_NOFOLLOW`, in a per-user directory that is verified to be a real directory owned by this user; the filename derived from the session name is **sanitised** so it cannot traverse out of the target directory (CWE-22, CWE-377/CWE-59). |
| SFTP/SCP transfers | Remote-supplied names are reduced to their basename and re-checked against the destination root, so a hostile server cannot write outside it ("Zip-Slip"). Tree walks use `lstat`: symlinks are never followed on download, upload, sizing, or recursive remove (a symlink is unlinked as a link and its target left untouched), and non-regular files (devices, FIFOs) are skipped. Modes copied from a remote header are masked to `0o777`, so setuid/setgid/sticky bits never survive a download (CWE-732). |
| Session/snippet imports | Imported sessions are sanitised at the store boundary: a saved password, vault `credential_id`, `startup_command`, local-shell `command`, jump chain, auto-start forwards/shares, or weakened security toggle (certificate-ignore, password-on-command-line, gateway redirection, agent/X11 forwarding, drive/printer sharing) from an untrusted file is stripped — re-enter it deliberately in the editor. Import files are size-capped. Known-hosts loading tolerates OpenSSH marker lines, and accepting a changed key replaces every pin for that host. |
| Share server (inbound) | Off by default; password-only auth against a PBKDF2 hash with constant-time compare and uniform timing for unknown users, plus a per-peer delay after repeated failures; `sftp` is the only subsystem; every path is jailed to a share's real path so `..` and symlink escapes fail closed; client-requested modes are masked to `0o777`; a write handle opened before a share is made read-only stops writing; the pre-auth banner does not enumerate shares; host key written `0600`; connection count bounded. Covered by `tests/test_share_server.py` and `tests/test_security_regressions_2026_10.py`. |
| Terminal | OSC-52 clipboard writes are **off by default** (opt in via Settings → Copy & Paste) so a remote host cannot plant text in the local clipboard unconfirmed (pastejacking); when enabled, payloads are applied **once**, only when freshly received, are size-bounded, and are strictly base64-validated. Pastes are confirmed when they contain newlines, control bytes/escape sequences or are bulk, and bracketed-paste markers inside a payload are stripped so it cannot break out of paste mode. Session transcripts are created `0600` and never follow a symlink. |
| Dependencies | Floors exclude known CVEs as of 2026-10: `paramiko>=5.0.0` (CVE-2023-48795 "Terrapin", CVE-2026-44405 SHA-1 RSA signatures), `cryptography>=50.0.0` (GHSA-g6cj-pr64-35w5 PKCS#7 Bleichenbacher, GHSA-jwv3-5hgf-82ww, GHSA-m2h6-j472-rp4c, GHSA-537c-gmf6-5ccf bundled OpenSSL, GHSA-r6ph-v2qm-q3c2). `PySide6-Essentials` and `pyte` have no open pip advisories. |
