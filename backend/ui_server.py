"""The WebSocket server the desktop UI connects to.

Security rules are in docs/ARCHITECTURE.md ("Security: who may connect"):
127.0.0.1 only, a new random token at every start, an Origin allow-list,
and the token must arrive as the first message within 3 seconds.

This runs on its own thread with its own asyncio loop. The voice code runs on
normal threads and calls send(), which hands the message to the loop safely.
"""

import asyncio
import http
import json
import os
import secrets
import socket
import threading
from pathlib import Path

from websockets.asyncio.server import broadcast, serve
from websockets.exceptions import ConnectionClosed

from backend import config

APP_ORIGIN = "app://das"
DEV_ORIGIN = "http://localhost:5173"
BAD_TOKEN_CODE = 4401
MAX_MESSAGE_BYTES = 64 * 1024


def default_token_path():
    base = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
    return Path(base) / "DAS" / "ws_token"


class PortInUseError(RuntimeError):
    """Another program (usually another DAS) already owns the UI port."""


class UiServer:
    def __init__(self, on_approve, waiting_approvals, get_levels,
                 dev=None, token_path=None, host=None, port=None, get_notice=None, get_usage=None,
                 on_alert_action=None, get_alerts=None, on_text=None, on_choose=None, on_wifi_on=None,
                 on_conversation_end=None, on_conversation_setting=None, get_memory=None,
                 on_memory_forget_all=None, get_dashboard=None, get_startup=None):
        """
        on_approve(id, ok): called when the UI sends approve
        waiting_approvals(): list of {"id","text"} to show again after a (re)connect
        get_levels(): returns (mic, speech), each 0..1, about 30 times a second
        get_notice(): optional; returns a sentence to show as a banner (or None). Asked every
        time a UI connects, so a fresh login clears it.
        get_usage(): optional; returns the "usage" message for the side panel.
        on_alert_action(id, "stop"/"snooze") and get_alerts(): optional, for reminders and alarms.
        on_text(text, speak): optional; a typed request. speak: say the reply out loud too.
        on_choose(id, value): optional; a choice button ("morning").
        on_wifi_on(): optional; the tray item "Turn Wi-Fi on".
        on_conversation_end(): optional; the window was closed: stop listening for follow-ups.
        on_conversation_setting(on): optional; "Keep listening after a reply".
        get_memory(): optional; returns the "memory" message (how many are saved).
        on_memory_forget_all(): optional; "Forget everything", confirmed in Settings.
        get_dashboard(): optional; every dashboard panel, for a UI that has just connected.
        get_startup(): optional; the startup steps, for the loading screen.
        """
        self._on_approve = on_approve
        self._waiting_approvals = waiting_approvals
        self._get_levels = get_levels
        self._get_notice = get_notice
        self._get_usage = get_usage
        self._on_alert_action = on_alert_action     # Stop / Snooze pressed
        self._get_alerts = get_alerts               # () -> messages about ringing / missed alerts
        self._on_text = on_text                     # a typed request
        self._on_choose = on_choose                 # a choice button
        self._on_wifi_on = on_wifi_on               # tray: "Turn Wi-Fi on"
        self._on_conversation_end = on_conversation_end          # the window was closed
        self._on_conversation_setting = on_conversation_setting  # the Settings switch
        self._get_memory = get_memory
        self._on_memory_forget_all = on_memory_forget_all
        self._get_dashboard = get_dashboard
        self._get_startup = get_startup
        self.dev = config.DEV if dev is None else dev
        self.token_path = Path(token_path) if token_path else default_token_path()
        self.host = host or config.WS_HOST
        self.port = config.WS_PORT if port is None else port
        self.token = None
        self.on_client_change = None            # optional: called with the client count

        self._loop = None
        self._thread = None
        self._stop = None                       # asyncio.Event, made on the loop
        self._clients = set()                   # authenticated connections only
        self._state_lock = threading.Lock()
        self._last_state = {"type": "state", "state": "sleeping", "tool": None}
        self._startup_error = None
        self._ready = threading.Event()

    # ---------- start and stop ----------
    def start(self):
        sock = self._bind()
        try:
            self._write_token()           # before the port is used, as the spec says
        except OSError:
            sock.close()
            raise
        self._thread = threading.Thread(target=self._run, args=(sock,), name="ui-server", daemon=True)
        self._thread.start()
        if not self._ready.wait(10) or self._startup_error:
            self._remove_token()
            raise RuntimeError(f"The UI server could not start: {self._startup_error}")

    def stop(self):
        if self._loop is not None and self._stop is not None:
            self._loop.call_soon_threadsafe(self._stop.set)
        if self._thread is not None:
            self._thread.join(timeout=5)
        self._remove_token()

    def _bind(self):
        """Take the port ourselves first, so a busy port fails before we touch the token."""
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            # Windows: no other program may share this port with us.
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        try:
            sock.bind((self.host, self.port))
        except OSError as e:
            sock.close()
            raise PortInUseError(
                f"Port {self.port} is already in use ({e}). Is another Sahayi running? "
                "Close it and start again."
            ) from None
        if self.port == 0:
            self.port = sock.getsockname()[1]    # tests ask for any free port
        return sock

    def _write_token(self):
        self.token = secrets.token_urlsafe(32)
        self.token_path.parent.mkdir(parents=True, exist_ok=True)
        temp = self.token_path.with_name(self.token_path.name + ".tmp")
        temp.write_text(self.token, encoding="utf-8")
        os.replace(temp, self.token_path)        # the UI never sees half a token

    def _remove_token(self):
        try:
            if self.token and self.token_path.read_text(encoding="utf-8") == self.token:
                self.token_path.unlink()          # only our own token, never a newer backend's
        except OSError:
            pass

    # ---------- sending (any thread) ----------
    def send(self, message):
        if message.get("type") == "state":
            with self._state_lock:
                self._last_state = message
        loop = self._loop
        if loop is None:
            return
        text = json.dumps(message, ensure_ascii=False)
        try:
            loop.call_soon_threadsafe(self._broadcast, text)
        except RuntimeError:
            pass    # the loop is closing

    def _broadcast(self, text):
        broadcast(self._clients, text)

    def client_count(self):
        return len(self._clients)

    # ---------- the server (loop thread) ----------
    def _run(self, sock):
        try:
            asyncio.run(self._serve(sock))
        except Exception as e:      # startup problems are reported to start()
            self._startup_error = e
            self._ready.set()

    async def _serve(self, sock):
        self._loop = asyncio.get_running_loop()
        self._stop = asyncio.Event()
        origins = [APP_ORIGIN] + ([DEV_ORIGIN] if self.dev else [])
        async with serve(
            self._handler,
            sock=sock,
            origins=origins,            # a missing Origin, "null" and file:// are all refused
            process_request=self._only_ws_path,
            max_size=MAX_MESSAGE_BYTES,
        ):
            self._ready.set()
            ticker = asyncio.create_task(self._send_levels())
            await self._stop.wait()
            ticker.cancel()
            for client in list(self._clients):
                await client.close()
        self._loop = None

    @staticmethod
    def _only_ws_path(connection, request):
        if request.path != "/ws":
            return connection.respond(http.HTTPStatus.NOT_FOUND, "Not found\n")
        return None

    async def _handler(self, ws):
        if not await self._authenticate(ws):
            return
        # From here on the client is trusted. Add it, then catch it up.
        self._clients.add(ws)
        self._client_changed()
        try:
            with self._state_lock:
                state = self._last_state
            await ws.send(json.dumps(state, ensure_ascii=False))
            if self._get_startup:        # first: the loading screen is what is on screen now
                await ws.send(json.dumps(self._get_startup(), ensure_ascii=False))
            notice = await asyncio.to_thread(self._get_notice) if self._get_notice else None
            if isinstance(notice, str) and notice:
                await ws.send(json.dumps({"type": "notice", "text": notice}, ensure_ascii=False))
            if self._get_usage:
                usage = await asyncio.to_thread(self._get_usage)
                await ws.send(json.dumps(usage, ensure_ascii=False))
            if self._get_memory:
                memory = await asyncio.to_thread(self._get_memory)
                await ws.send(json.dumps(memory, ensure_ascii=False))
            if self._get_dashboard:
                panels = await asyncio.to_thread(self._get_dashboard)
                await ws.send(json.dumps(panels, ensure_ascii=False))
            if self._get_alerts:
                for message in await asyncio.to_thread(self._get_alerts):
                    await ws.send(json.dumps(message, ensure_ascii=False))
            for approval in self._waiting_approvals():
                await ws.send(json.dumps({"type": "approval", **approval}, ensure_ascii=False))
            async for raw in ws:
                self._handle_message(raw)
        except ConnectionClosed:
            pass
        finally:
            self._clients.discard(ws)
            self._client_changed()

    async def _authenticate(self, ws):
        """The first message must be {"type":"auth","token":...} within 3 seconds."""
        try:
            raw = await asyncio.wait_for(ws.recv(), config.WS_AUTH_SECONDS)
            message = json.loads(raw) if isinstance(raw, str) else None
            token = message.get("token") if isinstance(message, dict) else None
            good = (
                isinstance(message, dict)
                and message.get("type") == "auth"
                and isinstance(token, str)
                and secrets.compare_digest(token.encode(), self.token.encode())
            )
        except (asyncio.TimeoutError, ValueError, ConnectionClosed):
            good = False
        if not good:
            try:
                await ws.close(BAD_TOKEN_CODE)
            except ConnectionClosed:
                pass
            return False
        await ws.send('{"type":"auth_ok"}')
        return True

    def _handle_message(self, raw):
        if not isinstance(raw, str):
            return
        try:
            message = json.loads(raw)
        except ValueError:
            return
        if not isinstance(message, dict):
            return
        if message.get("type") == "approve" and isinstance(message.get("id"), str):
            self._on_approve(message["id"], message.get("ok"))   # the gate checks ok is True
        elif (message.get("type") == "choose" and isinstance(message.get("id"), str)
              and isinstance(message.get("value"), str) and self._on_choose):
            self._on_choose(message["id"], message["value"])     # the gate checks it was offered
        elif message.get("type") == "wifi_on" and self._on_wifi_on:
            self._on_wifi_on()
        elif message.get("type") == "conversation_end" and self._on_conversation_end:
            self._on_conversation_end()
        elif (message.get("type") == "conversation" and isinstance(message.get("on"), bool)
              and self._on_conversation_setting):
            self._on_conversation_setting(message["on"])
        elif (message.get("type") == "memory_forget_all" and message.get("confirmed") is True
              and self._on_memory_forget_all):
            self._on_memory_forget_all()
        elif (message.get("type") == "alert_action" and isinstance(message.get("id"), str)
              and message.get("action") in ("stop", "snooze") and self._on_alert_action):
            self._on_alert_action(message["id"], message["action"])
        elif message.get("type") == "text" and isinstance(message.get("text"), str) and self._on_text:
            text = message["text"].strip()
            if 0 < len(text) <= config.MAX_TYPED_CHARS:
                self._on_text(text, message.get("speak") is True)
        # "settings" and unknown types are ignored for now

    def _client_changed(self):
        if self.on_client_change:
            self.on_client_change(len(self._clients))

    async def _send_levels(self):
        """About 30 times a second. Silent stretches send one zero, then nothing."""
        interval = 1.0 / config.LEVELS_PER_SECOND
        sent_silence = False
        while True:
            await asyncio.sleep(interval)
            if not self._clients:
                continue
            mic, speech = self._get_levels()
            silent = mic <= 0.001 and speech <= 0.001
            if silent and sent_silence:
                continue
            sent_silence = silent
            broadcast(self._clients, json.dumps(
                {"type": "levels", "mic": round(mic, 3), "speech": round(speech, 3)}))
