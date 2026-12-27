"""SSH transport worker.

An :class:`SshWorker` is a QObject moved to a dedicated ``QThread``. All
paramiko blocking work (connect, auth, shell pump, forwards) happens there;
the GUI thread talks to it through queued slots and receives Qt signals.

FIX: The original pump blocked the QThread event loop, so queued
``write_input`` slots never fired — typing appeared frozen after connect.
Now ``connect_and_shell`` starts the pump in a dedicated Python thread and
returns immediately, leaving the QThread event loop free.  ``write_input``
and ``resize_pty`` are thread-safe and callable directly from any thread.
"""

from __future__ import annotations

import os
import select
import socket
import threading
import time
from collections import deque
from pathlib import Path

import paramiko
from PySide6.QtCore import QObject, Signal, Slot

from ...core.log import debug_ratelimited, get_logger, redact_secret
from ...core.models import Forward
from .forwarding import TunnelError, TunnelManager
from .knownhosts import KnownHostsVerifier

log = get_logger("ssh.worker")

_MAX_PENDING_WRITES = 8 * 1024 * 1024  # cap buffered user input
# Output is coalesced into emissions of at most this size / this age, which
# cuts the number of cross-thread Qt signals (and pyte re-entrances) on
# chatty sessions without adding perceptible latency.
_MAX_OUT_CHUNK = 65536
_OUT_EMIT_DELAY = 0.008
# Flow-control sizes every channel on a transport inherits (shell, SFTP,
# jump forwards, user tunnels). These match OpenSSH's own defaults: a 2 MiB
# window keeps the pipe full on high-latency links, and 32 KiB packets cut
# per-packet framing/crypto/Python overhead ~8x versus the 4 KiB default of
# paramiko 3.x/4.x. paramiko >= 5 already ships these values, so the tuning
# is a no-op there; exotic or mocked transports without the attributes are
# simply skipped.
SSH_WINDOW_SIZE = 2 * 1024 * 1024
SSH_MAX_PACKET_SIZE = 32 * 1024


class AuthMaterial:
    """Everything the worker may need to authenticate one hop.

    ``jump`` chains to another AuthMaterial for the *previous* hop
    (ProxyJump-style): hopN's transport is opened through hop(N-1)'s.
    """

    def __init__(
        self,
        host: str = "",
        port: int = 22,
        username: str = "",
        password: str | None = None,
        key_path: str = "",
        key_passphrase: str | None = None,
        allow_agent: bool = True,
        forward_agent: bool = False,
        jump: AuthMaterial | None = None,
    ) -> None:
        self.host = host
        self.port = port
        self.username = username
        self.password = password
        self.key_path = key_path
        self.key_passphrase = key_passphrase
        self.allow_agent = allow_agent
        # ssh -A style forwarding of the *local* agent to the remote host.
        # Explicit opt-in only (Session.agent_forwarding): a compromised or
        # malicious server could otherwise use the client's keys.
        self.forward_agent = forward_agent
        self.jump = jump


def _tune_transport(transport: paramiko.Transport) -> None:
    """Raise transport-level channel defaults to OpenSSH-sized flow control.

    Every channel opened on this transport afterwards — the interactive
    shell, SFTP, jump ``direct-tcpip`` forwards and user tunnels — inherits
    ``default_window_size`` / ``default_max_packet_size``.  paramiko 3.x/4.x
    default to 4 KiB packets, which multiplies per-packet framing, crypto
    and Python-loop overhead roughly 8x on bulk output and downloads;
    paramiko >= 5 already defaults to the values used here (no-op).  Best
    effort: a mocked or exotic transport without these attributes keeps
    working untouched.
    """
    try:
        if int(getattr(transport, "default_max_packet_size", 0) or 0) < SSH_MAX_PACKET_SIZE:
            transport.default_max_packet_size = SSH_MAX_PACKET_SIZE
        if int(getattr(transport, "default_window_size", 0) or 0) < SSH_WINDOW_SIZE:
            transport.default_window_size = SSH_WINDOW_SIZE
    except Exception as exc:  # noqa: BLE001 — tuning must never break a session
        debug_ratelimited(log, "tune-transport", "transport tuning skipped: %s", exc)


class SshWorker(QObject):
    # --- lifecycle ------------------------------------------------------
    connected = Signal(dict)        # info: banner, cipher, remote_version...
    disconnected = Signal(str)      # reason ("" when user-requested)
    failed = Signal(str)            # fatal error text
    stateInfo = Signal(str)         # transient human status ("authenticating…")

    # --- terminal --------------------------------------------------------
    output = Signal(bytes)
    ptyClosed = Signal(str)

    # --- forwards ---------------------------------------------------------
    forwardEvent = Signal(dict)     # {"event": started|stopped|error, ...}

    def __init__(self, host: str, port: int, material: AuthMaterial,
                 known_hosts_path: Path, host_key_policy: str,
                 prompter,  # PromptProvider, must be thread-safe
                 keepalive: int = 30, compression: bool = True,
                 timeout: int = 10, term_size: tuple[int, int] = (80, 24),
                 startup_command: str = "", x11_forwarding: bool = False) -> None:
        super().__init__()
        self.host = host
        self.port = port
        self.material = material
        self.known_hosts_path = known_hosts_path
        self.host_key_policy = host_key_policy
        self.prompter = prompter
        self.keepalive = keepalive
        self.compression = compression
        self.timeout = timeout
        self.term_size = term_size
        self.startup_command = startup_command
        self.x11_forwarding = x11_forwarding

        self._client: paramiko.SSHClient | None = None
        self._hop_clients: list[paramiko.SSHClient] = []
        self._chan: paramiko.Channel | None = None
        self._tunnels: TunnelManager | None = None
        self._writes: deque[bytes] = deque()
        self._write_bytes = 0
        self._write_lock = threading.Lock()
        self._stop = threading.Event()
        self._shell_requested = False
        self._pty_size = term_size
        self._pump_thread: threading.Thread | None = None
        self._disconnected_emitted = False
        # bytearray (not bytes): coalesced output is appended per recv and
        # the immutable-bytes rebuild per append re-copied the whole buffer
        # on bulk transfers.
        self._out_buf = bytearray()
        # Self-pipe so queued keystrokes wake the pump immediately instead
        # of waiting for the next select() expiry (this is what made typing
        # on idle Linux VMs feel laggy).
        self._wake_r: socket.socket | None = None
        self._wake_w: socket.socket | None = None

    # ------------------------------------------------------------------
    # Public API — thread-safe where noted. Qt slots remain for queued
    # connections, but direct calls are now preferred for input/resize.
    # ------------------------------------------------------------------
    @Slot()
    def connect_and_shell(self) -> None:
        """Connect (incl. jump chain + auth), open PTY shell, start pump thread.

        The old implementation called ``_pump()`` directly here, which blocked
        the QThread's event loop forever — queued ``write_input`` slots (i.e.
        typing) never fired, so the terminal appeared frozen after connect.
        Now we spin the pump off into a dedicated Python thread and return
        immediately, leaving the QThread event loop free to dispatch slots.
        """
        try:
            self._client = self._connect(self.material, self.host, self.port)
        except Exception as exc:  # noqa: BLE001
            log.exception("connect failed")
            self.failed.emit(str(exc))
            self._cleanup()
            return

        if self._stop.is_set():
            # A graceful shutdown may arrive while connect() is blocked. Once
            # it returns, release the newly-created client rather than
            # leaving an authenticated transport behind with no pump thread.
            self._cleanup()
            return
        try:
            self._open_shell()
        except Exception as exc:  # noqa: BLE001
            self.failed.emit(f"could not open shell: {exc}")
            self._cleanup()
            return

        # Pump in its own thread — QThread event loop stays alive.
        try:
            self._wake_r, self._wake_w = socket.socketpair()
            self._wake_r.setblocking(False)
            self._wake_w.setblocking(False)
        except OSError:  # pragma: no cover - exotic platforms
            self._wake_r = self._wake_w = None
        self._pump_thread = threading.Thread(
            target=self._pump, name=f"ssh-pump-{self.host}", daemon=True
        )
        self._pump_thread.start()

    def write_input(self, data: bytes) -> None:
        """Thread-safe: can be called from GUI thread directly or via queued slot."""
        if not data:
            return
        with self._write_lock:
            if self._write_bytes < _MAX_PENDING_WRITES:
                self._write_bytes += len(data)
                self._writes.append(data)
            else:
                log.warning("dropping input: pending write buffer full")
                return
        self._wake_pump()

    def _wake_pump(self) -> None:
        """Kick the pump thread so queued input is sent without waiting out
        its select() timeout (≤150 ms of typing latency otherwise)."""
        wake_w = self._wake_w
        if wake_w is None:
            return
        try:
            os.write(wake_w.fileno(), b".")
        except (OSError, ValueError):
            # Pipe full (many wakeups queued) or closed — the pump drains it
            # or is exiting; either way input is already in the deque.
            pass

    def _drain_wake(self) -> None:
        wake_r = self._wake_r
        if wake_r is None:
            return
        while True:
            try:
                if not wake_r.recv(65536):
                    break
            except (OSError, BlockingIOError):
                break

    @Slot(bytes)
    def write_input_slot(self, data: bytes) -> None:
        # Kept as a Qt slot for queued connections — delegates to thread-safe impl.
        self.write_input(data)

    def resize_pty(self, cols: int, rows: int) -> None:
        """Thread-safe resize — stores size and tries to resize live channel."""
        self._pty_size = (cols, rows)
        chan = self._chan
        if chan is not None:
            try:
                chan.resize_pty(cols, rows)
            except Exception as exc:  # noqa: BLE001 — channel may be closing
                debug_ratelimited(log, "resize-pty", "resize during teardown: %s", exc)

    @Slot(int, int)
    def resize_pty_slot(self, cols: int, rows: int) -> None:
        self.resize_pty(cols, rows)

    @Slot(dict)
    def start_forward(self, fwd_dict: dict) -> None:
        fwd = Forward.from_dict(fwd_dict)
        try:
            port = self.tunnels().start(fwd)
            self.forwardEvent.emit({"event": "bound", "requested": fwd.listen_port, "port": port})
        except TunnelError as exc:
            self.forwardEvent.emit({"event": "error", "label": fwd.label(), "error": str(exc)})

    @Slot(int)
    def stop_forward(self, port: int) -> None:
        if self._tunnels:
            self._tunnels.stop_port(port)

    @Slot(str)
    def shutdown(self, reason: str = "") -> None:
        self._stop.set()
        chan = self._chan
        if chan is not None:
            try:
                chan.close()
            except Exception as exc:  # noqa: BLE001 — already closing is fine
                debug_ratelimited(log, "shutdown-close", "channel close: %s", exc)
        # Give pump thread a moment to exit gracefully
        pt = self._pump_thread
        if pt is not None and pt is not threading.current_thread():
            pt.join(timeout=1.0)
        self._cleanup()
        self._emit_disconnected(reason if reason else "")

    def request_stop(self) -> None:
        """Thread-safe, non-blocking stop request from any thread."""
        self._stop.set()
        chan = self._chan
        if chan is not None:
            try:
                chan.close()  # unblocks the pump immediately
            except Exception as exc:  # noqa: BLE001 — already closing is fine
                debug_ratelimited(log, "stop-close", "channel close: %s", exc)

    # ------------------------------------------------------------------
    # internals
    # ------------------------------------------------------------------
    def tunnels(self) -> TunnelManager:
        assert self._client is not None
        if self._tunnels is None:
            transport = self._client.get_transport()
            assert transport is not None
            self._tunnels = TunnelManager(transport, on_event=self._on_tunnel_event)
        return self._tunnels

    def transport(self) -> paramiko.Transport | None:
        if self._client is not None:
            return self._client.get_transport()
        return None

    def _on_tunnel_event(self, kind: str, payload: dict) -> None:
        payload = dict(payload)
        payload["event"] = kind
        self.forwardEvent.emit(payload)

    def _connect(self, material: AuthMaterial, host: str | None = None, port: int | None = None) -> paramiko.SSHClient:
        host = host or material.host
        port = port or material.port
        # Register secrets for log redaction up front: a saved plain
        # password / key passphrase may otherwise surface in error text.
        # (Answers to interactive prompts are registered where asked.)
        for _secret in (material.password, material.key_passphrase):
            if _secret:
                redact_secret(_secret)
        sock = None
        if material.jump is not None:
            self.stateInfo.emit("connecting via jump host…")
            hop = self._connect(material.jump)
            self._hop_clients.append(hop)
            hop_transport = hop.get_transport()
            assert hop_transport is not None
            sock = hop_transport.open_channel(
                "direct-tcpip", (host, port), ("rdpstudio-jump", 0), timeout=self.timeout
            )
        client = paramiko.SSHClient()
        verifier = KnownHostsVerifier(self.known_hosts_path, self.host_key_policy, self.prompter)
        client.set_missing_host_key_policy(verifier)
        # Load the same cache the policy uses so a known matching key is not
        # treated as missing (SR-09). Best-effort only: paramiko's loader
        # raises on lines it cannot parse (e.g. OpenSSH @revoked markers),
        # which must not fail the connection — the policy verifies anyway.
        if self.known_hosts_path.exists():
            try:
                client.load_host_keys(str(self.known_hosts_path))
            except Exception:  # noqa: BLE001 — cache preload is best-effort
                log.debug("could not preload known_hosts cache", exc_info=True)
        kwargs: dict = dict(
            hostname=host,
            port=port,
            timeout=self.timeout,
            allow_agent=False,
            look_for_keys=False,
            sock=sock,
        )
        if material.username:
            kwargs["username"] = material.username
        if self.compression:
            kwargs["compress"] = True

        password_attempts = 0
        while True:
            # Build a candidate list for this round.
            pkey = None
            if material.key_path:
                from .keys import load_key

                passphrase = material.key_passphrase
                while True:
                    try:
                        pkey = load_key(material.key_path, passphrase)
                        break
                    except paramiko.PasswordRequiredException:
                        answer = self.prompter.ask_secret(
                            "Key passphrase",
                            f"Passphrase for {material.key_path}:",
                            secret=True,
                        )
                        if answer is None:
                            raise paramiko.AuthenticationException(
                                "passphrase entry cancelled"
                            ) from None
                        passphrase = answer
                        material.key_passphrase = answer
                    except Exception as exc:
                        raise paramiko.AuthenticationException(
                            f"cannot load key {material.key_path}: {exc}"
                        ) from exc
            agent_pkeys: list[paramiko.PKey] = []
            agent = None
            if material.allow_agent:
                try:
                    agent = paramiko.Agent()
                    agent_pkeys = list(agent.get_keys() or ())
                except Exception:  # noqa: BLE001
                    agent_pkeys = []
                    if agent is not None:
                        try:
                            agent.close()
                        except Exception:  # noqa: BLE001
                            pass
                        agent = None

            try:
                tried = []
                for candidate in [*agent_pkeys, *([pkey] if pkey else [])]:
                    kwargs["pkey"] = candidate
                    kwargs.pop("password", None)
                    tried.append(candidate.get_name())
                    try:
                        client.connect(**kwargs)
                        self._announce(client)
                        return client
                    except paramiko.AuthenticationException:
                        continue
                    except Exception:
                        raise
                kwargs.pop("pkey", None)
                if material.password:
                    redact_secret(material.password)
                    kwargs["password"] = material.password
                    try:
                        client.connect(**kwargs)
                        self._announce(client)
                        return client
                    except paramiko.AuthenticationException:
                        material.password = None

                # Nothing worked: interactive password prompt (max 3 rounds).
                if password_attempts >= 3:
                    tried_txt = ", ".join(dict.fromkeys(tried)) or "none"
                    raise paramiko.AuthenticationException(
                        f"authentication failed (tried: {tried_txt})"
                    )
                password_attempts += 1
                self.stateInfo.emit("authentication required…")
                answer = self.prompter.ask_secret(
                    "SSH password", f"Password for {material.username or 'user'}@{host}:{port}",
                    secret=True,
                )
                if answer is None:
                    raise paramiko.AuthenticationException("password entry cancelled")
                redact_secret(answer)
                material.password = answer
                kwargs["password"] = answer
            finally:
                if agent is not None:
                    try:
                        agent.close()
                    except Exception:  # noqa: BLE001
                        pass

    def _announce(self, client: paramiko.SSHClient) -> None:
        transport = client.get_transport()
        assert transport is not None
        # Tune before any channel is opened on this transport (shell, SFTP,
        # tunnels and — for jump hops — the direct-tcpip forward all inherit
        # these defaults).
        _tune_transport(transport)
        info = {
            "host": f"{self.host}:{self.port}",
            "username": transport.get_username() or "",
            "cipher": transport.local_cipher or "",
            "remote_version": transport.remote_version or "",
            "banner": transport.get_banner() or "",
        }
        self.connected.emit(info)

    def _open_shell(self) -> None:
        assert self._client is not None
        transport = self._client.get_transport()
        assert transport is not None
        transport.set_keepalive(max(5, self.keepalive))
        chan = transport.open_session(timeout=self.timeout)
        chan.get_pty("xterm-256color", self._pty_size[0], self._pty_size[1])
        chan.invoke_shell()
        self._chan = chan
        self._shell_requested = True
        if self.material.forward_agent:
            self._request_agent_forwarding(chan)
        if self.x11_forwarding:
            self._request_x11_forwarding(chan)
        if self.startup_command:
            self.write_input(self.startup_command.encode("utf-8") + b"\n")

    def _request_agent_forwarding(self, chan) -> None:
        """Best-effort ssh -A: forward the local agent over the shell channel.

        Never fatal — a server may refuse ``auth-agent-req``. A refused
        forward must not break the shell the user just opened.
        """
        try:
            from paramiko.agent import AgentRequestHandler

            AgentRequestHandler(chan)
        except Exception as exc:  # noqa: BLE001
            log.warning("agent forwarding unavailable for %s: %s", self.host, exc)
            try:
                self.stateInfo.emit("agent forwarding unavailable")
            except RuntimeError:
                pass

    def _request_x11_forwarding(self, chan) -> None:
        """Best-effort ssh -X: ask the server to forward X11 to the local display.

        Like agent forwarding this is never fatal; a server without
        ``X11Forwarding yes`` (or a machine with no local display) must not
        stop the shell from opening.
        """
        from .x11 import handle_connection, local_display

        display = local_display()
        if display is None:
            self.stateInfo.emit("X11 forwarding skipped: no local DISPLAY")
            return
        try:
            chan.request_x11(handler=handle_connection)
            self.stateInfo.emit(f"X11 forwarding enabled (DISPLAY {display[0] or 'unix'}:{display[1]})")
        except Exception as exc:  # noqa: BLE001 — opt-in feature, never fatal
            log.warning("X11 forwarding unavailable for %s: %s", self.host, exc)
            try:
                self.stateInfo.emit(f"X11 forwarding refused: {exc}")
            except RuntimeError:
                pass

    def run_command(self, command: str, timeout: float = 8.0) -> str:
        """Run a one-shot command on a fresh channel (remote monitoring).

        Thread-safe: the monitor dialog calls this from its own thread.  The
        client reference is resolved once so a concurrent reconnect cannot
        turn it into ``None`` mid-call.
        """
        client = self._client
        if client is None:
            raise RuntimeError("session is not connected")
        transport = client.get_transport()
        if transport is None or not transport.is_active():
            raise RuntimeError("connection is down")
        chan = transport.open_session(timeout=min(timeout, 5.0))
        try:
            chan.settimeout(timeout)
            chan.exec_command(command)
            buf = bytearray()
            while len(buf) < 256 * 1024:
                chunk = chan.recv(65536)
                if not chunk:
                    break
                buf += chunk
            return bytes(buf).decode("utf-8", "replace")
        finally:
            try:
                chan.close()
            except Exception:  # noqa: BLE001 - already closing
                pass

    def _pump(self) -> None:
        """select() loop: channel -> output signal, queued writes -> channel.

        Three performance fixes live here:

        * **input latency** — the select also watches a self-pipe that
          :meth:`write_input` pings, so a keystroke is sent within a few ms
          even when the remote host is otherwise idle (previously the loop
          slept up to 150 ms between write flushes).
        * **burst draining** — when the channel is readable, everything the
          transport has already buffered is drained in one pass (bounded by
          the coalescing cap) instead of paying a select() round trip per
          64 KiB chunk; bulk output like ``cat bigfile`` needs a fraction of
          the loop iterations.
        * **output coalescing** — received chunks are batched into a
          bytearray and emitted in larger, less frequent signals, which
          cuts cross-thread event overhead (and pyte entry points) on
          chatty sessions without re-copying the buffer per append.
        """
        chan = self._chan
        if chan is None:
            return
        chan.settimeout(0.0)
        wake = self._wake_r
        last_emit = time.monotonic()
        last_alive = last_emit
        # Defensive: test doubles / exotic channels may lack recv_ready().
        recv_ready = getattr(chan, "recv_ready", None)
        while not self._stop.is_set():
            self._flush_writes(chan)
            # Short timeout while coalesced output is pending, so a small
            # chunk from an otherwise-idle remote ships within ~8 ms.
            timeout = _OUT_EMIT_DELAY if self._out_buf else 0.15
            try:
                if wake is not None:
                    rlist, _, _ = select.select([chan, wake], [], [], timeout)
                else:
                    rlist, _, _ = select.select([chan], [], [], timeout)
            except (OSError, ValueError):
                break
            if wake is not None and wake in rlist:
                self._drain_wake()
                self._flush_writes(chan)
            if chan in rlist:
                eof = False
                try:
                    while True:
                        data = chan.recv(65536)
                        if not data:
                            eof = True
                            break
                        self._out_buf += data
                        # Stop draining at the coalescing cap so the GUI
                        # keeps receiving its regular frames (and stays
                        # interleaved with typing) under sustained load.
                        if len(self._out_buf) >= _MAX_OUT_CHUNK:
                            break
                        if recv_ready is None or not recv_ready():
                            break
                except Exception as exc:  # noqa: BLE001
                    self._end(str(exc))
                    return
                if eof:
                    self._end("connection closed by remote host")
                    return
            now = time.monotonic()
            if self._out_buf and (
                len(self._out_buf) >= _MAX_OUT_CHUNK or now - last_emit >= _OUT_EMIT_DELAY
            ):
                self.output.emit(bytes(self._out_buf))
                self._out_buf.clear()
                last_emit = now
            if not chan.active:
                transport = self._client.get_transport() if self._client else None
                if transport is None or not transport.is_active():
                    self._end("connection lost")
                    return
            if now - last_alive > 1.0:
                last_alive = now
                self._flush_writes(chan)
        self._flush_output()
        if self._stop.is_set():
            self._cleanup()
            self._emit_disconnected("")

    def _flush_output(self) -> None:
        """Emit any coalesced tail so no terminal output is dropped."""
        if self._out_buf:
            self.output.emit(bytes(self._out_buf))
            self._out_buf.clear()

    def _emit_disconnected(self, reason: str) -> None:
        """Emit ``disconnected`` exactly once — the pump thread and the
        shutdown slot can both reach the end of a session, and a duplicate
        signal would double-count reconnect attempts."""
        if self._disconnected_emitted:
            return
        self._disconnected_emitted = True
        self.disconnected.emit(reason)

    def _flush_writes(self, chan: paramiko.Channel) -> None:
        while True:
            with self._write_lock:
                if not self._writes:
                    return
                data = self._writes[0]
            try:
                if not chan.send_ready():
                    return
                n = chan.send(data)
            except Exception:  # noqa: BLE001
                return
            if n <= 0:
                # Nothing was accepted right now; retry on the next pump tick
                # instead of spinning here forever.
                return
            with self._write_lock:
                self._write_bytes -= n
                if n >= len(data):
                    self._writes.popleft()
                else:
                    self._writes[0] = data[n:]

    def _end(self, reason: str) -> None:
        self._flush_output()  # don't drop the final bytes of remote output
        self._cleanup()
        self._emit_disconnected(reason)

    def _cleanup(self) -> None:
        if self._tunnels is not None:
            try:
                self._tunnels.stop_all()
            except Exception as exc:  # noqa: BLE001 — teardown must not raise
                debug_ratelimited(log, "tunnels-stop", "tunnel stop: %s", exc)
            self._tunnels = None
        for closer, obj in ((lambda c: c.close(), self._chan),):
            if obj is not None:
                try:
                    closer(obj)
                except Exception as exc:  # noqa: BLE001 — teardown must not raise
                    debug_ratelimited(log, "chan-close", "channel close: %s", exc)
        self._chan = None
        for sock in (self._wake_r, self._wake_w):
            if sock is not None:
                try:
                    sock.close()
                except Exception as exc:  # noqa: BLE001 — teardown must not raise
                    debug_ratelimited(log, "wake-close", "wake pipe close: %s", exc)
        self._wake_r = self._wake_w = None
        for client in [*self._hop_clients, self._client]:
            if client is not None:
                try:
                    client.close()
                except Exception as exc:  # noqa: BLE001 — teardown must not raise
                    debug_ratelimited(log, "client-close", "client close: %s", exc)
        self._hop_clients = []
        self._client = None
        self._pump_thread = None
