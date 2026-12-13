# SPDX-License-Identifier: AGPL-3.0-or-later
"""The work the PC patcher's window asks for, done by the console program, and the protocol between
the two (docs/patchers/pc-patcher.md, "The window and the console program").

The window (``k2c.pcgui``, ``K2C_Patcher_gui.exe``) does no work itself: for each job it starts the
console program (``K2C_Patcher_cli.exe``, ``python -m k2c.pcpatcher`` from a checkout) as

    <console program> frontend <job>         job: find, prepare, server, build, updates or patch

and talks to it in JSON lines, one object per line, UTF-8:

  window to program, on its stdin
    first line   {"protocol": 3, "spec": <the engine>, "args": <the job's arguments>}
    then         {"answer": <id>, "value": ...} or {"answer": <id>, "eof": true}   a question's answer
                 {"answer": <id>, "value": false, "delete": true}  to a ``decide``: delete the old copy
                 {"stop": true}                    stop the job (the end of the input says the same)
                 {"release": <name>}               the stand-in engine's holds (the self-test)
  program to window, on its stdout
    {"event": "hello", "protocol": 3, "version": ...}        first
    {"event": "line", "text": ...}  {"event": "moving", "text": ...}    the console's lines
    {"event": "engine", "kind": ..., "fields": {...}}        the engine's events (``Console.event``)
    {"event": "ask", "id": n, "prompt": ..., "secret": bool}  a question (the Steam sign-in's)
    {"event": "decide", "id": n, "checked": {...}}           use files that did not pass the check?
                                                             ``checked.delete.bytes``: the copy is in the
                                                             patcher's folder and may be deleted instead
    {"event": "update", "notice": {...}}                     a newer patcher or patch, or too old to build (the updates job);
                                                             "update" true: a patch this patcher can download (the patch job)
    {"event": "result", "value": ...}  {"event": "stopped"}
    {"event": "error", "kind": "tool" | "eof" | "crash", "text": ..., "trace": ...}     last

The program's own stdin and stdout belong to the protocol alone: the programs a job starts read the
null device and write into stderr, which the window shows in its log. Stop: the running stage's
processes are ended with the engine's own kill path and the job stops at its next line; the window
ends the whole process tree when that takes too long. A job whose window went away (the end of its
input) stops the same way and ends its own process tree after a grace time.
"""
from __future__ import annotations

import io
import json
import os
import queue
import signal
import subprocess
import sys
import threading
import time
import traceback
from pathlib import Path

from . import pcpatcher, pcsteam
from .androidsdk import ToolError

#: The protocol's version: the window refuses a console program that speaks another. 2: the
#: ``updates`` job and its ``update`` event (2026-12-09). 3: the ``patch`` job, the notice's
#: ``update`` and ``offer`` (2026-12-10).
PROTOCOL = 3
JOBS = ("find", "prepare", "server", "build", "updates", "patch")
#: Seconds a job whose window went away gets to stop before it ends its own process tree.
ORPHAN_GRACE = 30.0


# -- the engine: real and made up -------------------------------------------------------------------

class Engine:
    """The window's engine calls, done here. ``storage``, ``parts`` and ``steam_command`` replace the
    patcher's folder, its parts and the Steam tool (the tests: the made-up Steam); ``update_check``
    False makes the version check ask nobody whatever the settings say (the tests' real engine)."""

    def __init__(self, storage: Path | None = None, parts: Path | None = None, steam_command=None,
                 update_check: bool = True):
        self.storage, self.parts, self.steam_command = storage, parts, steam_command
        self.update_check = update_check

    def _home(self) -> Path:
        return Path(self.storage) if self.storage else pcpatcher.home()

    def release(self, name: str) -> None:
        pass

    def find_source(self) -> dict | None:
        return pcpatcher.find_source()

    def prepare(self, route: str, files: str, console, ask, ask_secret, decide) -> dict:
        """Step 2: the route's copy, checked; for the sign-in also downloaded and its DLC list written."""
        home = Path(self.storage) if self.storage else pcpatcher.home()
        report: dict = {}
        extra = {"steam_command": self.steam_command} if self.steam_command else {}
        source, _ = pcpatcher.prepare_source(Path(files.strip().strip('"')) if route == "files" else None, home,
                                             Path(self.parts) if self.parts else pcpatcher.default_parts(), console,
                                             decide, report, steam=route == "steam", tools_root=home / "tools", ask=ask,
                                             ask_secret=ask_secret, **extra)
        return {"source": str(source), "report": report}

    def check_server(self, text: str) -> tuple[bool, str]:
        relay, key = pcpatcher.split_server(text)
        return pcpatcher.check_server(relay, key=key) if relay else (False, "No server")

    def build(self, choices: dict, console) -> dict:
        from . import pcupdates
        if self.update_check:
            # The window's start screen refuses already; this is the second guard, on the answer the
            # start screen's check kept (no request here). A build that runs is never stopped by it.
            refused = pcupdates.kept_refusal(home=self._home())
            if refused:
                raise ToolError(pcupdates.console_line(dict(refused, too_old=True)))
        pcupdates.remember_server(choices.get("server"), self._home())     # the next check asks it
        return pcpatcher.build(console=console, accept_terms=True, ask=_closed, ask_secret=_closed, **choices)

    def updates(self, force: bool = False) -> dict | None:
        """The version check (``k2c.pcupdates``): what to tell, or None. Off: no request."""
        if not self.update_check:
            return None
        from . import pcupdates
        return pcupdates.Check(self._home()).notice(force=force)

    def update_patch(self, console) -> dict:
        """The window's Update: download and install the patch the kept release file offers
        (``k2c.pcpatches``), with ``download`` events. Returns ``{"patch", "text"}``; a ToolError
        with the reason when the patch is refused (the patch in use stays)."""
        from . import pcpatches, pcupdates
        if not self.update_check:
            raise ToolError("the daily check is off, so no patch is offered")
        check = pcupdates.Check(self._home())
        told = check.notice_of(check.run())
        if not told or not told.get("update"):
            raise ToolError((told or {}).get("text") or "no newer patch is on offer")
        manifest = pcupdates.install_offer(
            told, check.home, console.line,
            progress=lambda done, total: console.event("download", done=done, total=total, text="the patch"))
        return {"patch": manifest["patch_version"], "text": pcpatches.installed_text(manifest)}


def _closed(prompt: str = "") -> str:
    """The build asks nothing; a question here means something is wrong, so it ends."""
    raise EOFError


class StandInEngine(Engine):
    """A made-up engine for the self-test and the tests: the real texts and events, no download, no
    build. ``holds`` names points where it waits until :meth:`release` (the self-test takes a picture
    there; ``released`` were let go before); ``fail`` maps a build's attempt number to the stage that
    fails in it. ``state``: a file that carries the attempts and the stages done from one job's
    process to the next (none: kept in this object)."""

    STEAM_SUMMARY = ("Signed in. This account owns Kingdom Two Crowns and 2 of 6 DLC: Norse Lands, Pharaoh Lands. "
                     "The build will have exactly these.")
    RIGHT_CODE = "24680"

    def __init__(self, found: bool = True, pace: float = 0.002, holds=(), fail: dict | None = None,
                 server_answers: bool = False, released=(), state: Path | None = None, release: dict | None = None):
        self.found = found
        self.release_file = release
        self.pace = pace
        self.holds = {name: threading.Event() for name in holds}
        for name in released:
            self.release(name)
        self.fail = {int(attempt): stage for attempt, stage in dict(fail or {}).items()}
        self.state = Path(state) if state else None
        self.attempt = 0
        self.done_stages: set[str] = set()
        self.server_answers = server_answers
        if self.state is not None and self.state.is_file():
            saved = json.loads(self.state.read_text(encoding="utf-8"))
            self.attempt, self.done_stages = int(saved.get("attempt", 0)), set(saved.get("done", []))

    def _save(self) -> None:
        if self.state is not None:
            self.state.write_text(json.dumps({"attempt": self.attempt, "done": sorted(self.done_stages)}),
                                  encoding="utf-8")

    def release(self, name: str) -> None:
        if name in self.holds:
            self.holds[name].set()

    def _hold(self, name: str) -> None:
        if name in self.holds:
            self.holds[name].wait(120)

    def _sleep(self) -> None:
        if self.pace:
            time.sleep(self.pace)

    def find_source(self) -> dict | None:
        if not self.found:
            return None
        return {"depot": Path(r"C:\Program Files (x86)\Steam\steamapps\content\app_701160\depot_701162"),
                "version": "2.5.0", "dlc": []}

    def _check(self, console, state: str, decide=None) -> dict:
        for index in range(1, 212, 10):
            console.event("check", done=index, total=211, text="")
            self._sleep()
        texts = {"ok": "This is Kingdom Two Crowns 2.5.0. All files match.",
                 "differs": "3 files differ from version 2.5.0 and 1 are missing. The build may fail, or the game "
                            "may not work.",
                 "not-the-game": "This is not the Mac version of Kingdom Two Crowns."}
        names = ["KingdomTwoCrowns.app/Contents/Resources/Data/level0", "KingdomTwoCrowns.app/Contents/Resources/Data/"
                 "sharedassets0.assets", "KingdomTwoCrowns.app/Contents/Resources/Data/globalgamemanagers",
                 "KingdomTwoCrowns.app/Contents/Info.plist"] if state == "differs" else []
        console.line(texts[state])
        console.event("verdict", state=state, text=texts[state], names=names)
        if state == "not-the-game":
            raise ToolError(texts[state])
        if state == "differs" and not decide({"state": state}):
            raise ToolError("the game files did not pass the check. Use --use-anyway to build with them all the same.")
        return {"state": state}

    def prepare(self, route: str, files: str, console, ask, ask_secret, decide) -> dict:
        if route == "steam":
            console.line(pcsteam.SIGN_IN_TEXT)
            account = ask(pcsteam.ACCOUNT_PROMPT)
            password = ask_secret(pcsteam.PASSWORD_PROMPT)
            if not account or not password:
                raise pcsteam.SteamError("cancelled", "No account name was given. Nothing was downloaded.")
            if account == "wrong-player":
                raise pcsteam.SteamError("wrong-password", "Steam did not accept the account name or the password.")
            if account.startswith("approve"):
                while ask_secret(pcsteam.APPROVAL_PROMPT) not in ("", self.RIGHT_CODE):
                    console.line(pcsteam.APPROVAL_WAITING_TEXT)
            else:
                for _ in range(5):
                    if ask_secret(pcsteam.CODE_PROMPTS["email" if "email" in account else "app"]) == self.RIGHT_CODE:
                        break
                    console.line(pcsteam.WRONG_CODE_TEXT)
                else:
                    raise pcsteam.SteamError("wrong-code", "Steam did not accept the code five times. Nothing was "
                                                           "downloaded.")
            del password
            console.line(self.STEAM_SUMMARY)
            for done in range(0, 2801, 140):
                console.event("game", done=done, total=2800, text="downloading")
                if done == 840:
                    self._hold("game")
                self._sleep()
            console.line("Downloaded 2,800 MB (2,800 MB now, 0 MB kept from before).")
            self._check(console, "ok")
            return {"source": r"C:\Users\you\AppData\Local\k2c-patcher\steam\depot"}
        if route == "found":
            self._check(console, "ok")
            return {"source": str(self.find_source()["depot"])}
        state = "differs" if "differs" in files else "not-the-game" if "not-the-game" in files else "ok"
        self._check(console, state, decide)
        return {"source": files}

    def check_server(self, text: str) -> tuple[bool, str]:
        relay, key = pcpatcher.split_server(text)
        if self.server_answers:
            return pcpatcher.describe_health({"service": pcpatcher.RELAY_SERVICE, "version": "0.1.0",
                                              "protocol": pcpatcher.versions.RELAY_PROTOCOL, "open": True}, bool(key))
        return False, "No answer from this address"

    def updates(self, force: bool = False) -> dict | None:
        """The check's decision on ``release`` (a release file's contents), asked of nobody."""
        from . import pcupdates
        return pcupdates.notice(self.release_file, key_id=STAND_IN_KEY_ID)

    def update_patch(self, console) -> dict:
        """A made-up download of the patch its release file offers: the events, nothing fetched."""
        from . import pcupdates
        told = pcupdates.notice(self.release_file, key_id=STAND_IN_KEY_ID)
        if not told or not told.get("update"):
            raise ToolError((told or {}).get("text") or "no newer patch is on offer")
        offer = told["offer"]
        console.line(f"Downloading patch {offer['patch']} from {offer['url']}")
        for step in range(1, 9):
            console.event("download", done=offer["bytes"] * step // 8, total=offer["bytes"], text="the patch")
            self._sleep()
        return {"patch": offer["patch"], "text": f"Patch {offer['patch']} is installed. Builds use it from now on."}

    def build(self, choices: dict, console) -> dict:
        from . import phonebuild, phoneweb
        self.attempt += 1
        self._save()
        failing = self.fail.get(self.attempt)
        target = choices["target"]
        console.event("phase", name="source")
        self._check(console, "ok")
        console.event("phase", name="server")
        console.line(f"server {choices['server']}: No answer from this address")
        report: dict = {"target": target}
        out = Path(choices["out_apk"])
        for part in (["android", "web"] if target == "both" else [target]):
            module = phoneweb if part == "web" else phonebuild
            console.event("phase", name="tools", target=part)
            if self.attempt == 1:
                for done in range(0, 231, 23):
                    console.event("download", done=done * 2**20, total=230 * 2**20, text="the tools")
                    self._sleep()
            plan = list(module.STAGES)
            total = sum(stage.weight for stage in plan)
            console.event("plan", stages=[(stage.id, stage.title) for stage in plan], web=part == "web")
            weight = 0
            for number, stage in enumerate(plan, 1):
                key = f"{part}:{stage.id}"
                console.event("stage", id=stage.id, title=stage.title, number=number, count=len(plan), state="running")
                if key in self.done_stages:
                    console.event("stage", id=stage.id, title=stage.title, number=number, count=len(plan),
                                  state="skipped", seconds=0.4)
                    console.line(f"[{number}/{len(plan)}] {stage.title}: already done")
                    weight += stage.weight
                    console.event("progress", overall=weight / total, done=0, total=0, text="")
                    continue
                steps = 40 if stage.id == "compile" else 4
                for step in range(1, steps + 1):
                    console.event("progress", overall=(weight + stage.weight * step / steps) / total,
                                  done=step * (1363 // steps) if stage.id == "compile" else step, total=1363
                                  if stage.id == "compile" else steps, text="")
                    if stage.id == "compile" and step == steps // 2:
                        self._hold(f"{part}:compile")
                    self._sleep()
                if failing == key:
                    console.event("stage", id=stage.id, title=stage.title, number=number, count=len(plan),
                                  state="failed", seconds=12.0)
                    console.line(f"[{number}/{len(plan)}] {stage.title}: failed after 12 s")
                    console.line("  error: the linker ran out of memory (made up by the self-test)")
                    raise ToolError(f"the build stopped at '{stage.title}' (log: C:\\Users\\you\\AppData\\Local\\"
                                    f"k2c-patcher\\work\\logs\\stage-{stage.id}.log). Run the same command again to "
                                    "go on from this stage.")
                self.done_stages.add(key)
                self._save()
                weight += stage.weight
                console.event("stage", id=stage.id, title=stage.title, number=number, count=len(plan), state="done",
                              seconds=8.0)
                console.line(f"[{number}/{len(plan)}] {stage.title}: done in 8 s")
                console.event("progress", overall=weight / total, done=0, total=0, text="")
            if part == "android":
                path = out / pcpatcher.APK_NAME if target == "both" else out
                (report.setdefault("android", {}) if target == "both" else report)["apk"] = {
                    "path": str(path), "bytes": 3_083_325_629}
            else:
                path = out / pcpatcher.BUNDLE_NAME if target == "both" else out
                (report.setdefault("web", {}) if target == "both" else report)["bundle"] = {
                    "path": str(path), "bytes": 1_658_744_667}
        return report


#: The stand-in's key: a release file whose ``bundle.key_id`` is this (or none) offers its patch.
STAND_IN_KEY_ID = "5" * 64


def make_engine(spec: dict | None) -> Engine:
    """The engine a job's ``spec`` names: ``{"engine": "real", "storage", "parts", "steam_prefix",
    "update_check"}`` or ``{"engine": "stand-in", "found", "pace", "holds", "fail", "server_answers",
    "released", "state", "release"}``."""
    spec = dict(spec or {})
    kind = spec.pop("engine", "real")
    if kind == "stand-in":
        return StandInEngine(**spec)
    if kind != "real":
        raise ToolError(f"unknown engine {kind!r}")
    prefix = spec.get("steam_prefix")
    return Engine(storage=Path(spec["storage"]) if spec.get("storage") else None,
                  parts=Path(spec["parts"]) if spec.get("parts") else None,
                  steam_command=(lambda *arguments: [*prefix, *arguments]) if prefix else None,
                  update_check=spec.get("update_check", True) is not False)


# -- the program's side of the protocol ---------------------------------------------------------------

class Stopped(KeyboardInterrupt):
    """The window asked to stop: raised in the job at its next line or event. A KeyboardInterrupt, so
    the engine's own Ctrl+C path (``run_stages``: kill the stage's processes) runs."""


class Channel:
    """The protocol's two streams: JSON objects, one per line. Sending is safe from any thread."""

    def __init__(self, reader, writer):
        self.reader, self.writer = reader, writer
        self._lock = threading.Lock()
        self.broken = False

    @classmethod
    def standard(cls) -> "Channel":
        """This process's stdin and stdout, taken for the protocol alone: copies of the two are the
        channel's (not inherited by programs started later), the null device becomes stdin and stderr
        becomes stdout, so that what a started program or a stray ``print`` writes lands in stderr."""
        sys.stdout.flush()
        reader = os.fdopen(os.dup(0), "rb")
        writer = os.fdopen(os.dup(1), "wb")
        null = os.open(os.devnull, os.O_RDONLY)
        os.dup2(null, 0)
        os.close(null)
        os.dup2(2, 1)
        sys.stdout = sys.stderr
        return cls(reader, writer)

    def send(self, message: dict) -> None:
        data = (json.dumps(message, ensure_ascii=False, default=str) + "\n").encode("utf-8")
        with self._lock:
            if self.broken:
                return
            try:
                self.writer.write(data)
                self.writer.flush()
            except (OSError, ValueError):
                self.broken = True

    def read(self) -> dict | None:
        """The next object, or None at the end of the input. A line that is not an object is skipped."""
        while True:
            raw = self.reader.readline()
            if not raw:
                return None
            try:
                message = json.loads(raw.decode("utf-8"))
            except ValueError:
                continue
            if isinstance(message, dict):
                return message


class MachineConsole(pcpatcher.Console):
    """The engine's console in a job: every line and event goes to the window; nothing is printed.
    :meth:`stop` kills the running stage's processes and stops the job at its next line."""

    def __init__(self, channel: Channel):
        super().__init__(stream=io.StringIO())
        self.channel = channel
        self.stopping = False
        self.process = None

    def _check(self) -> None:
        if self.stopping:
            raise Stopped()

    def line(self, text: str) -> None:
        self._check()
        self.channel.send({"event": "line", "text": str(text)})

    def moving(self, text: str, force: bool = False) -> None:
        self._check()
        self.channel.send({"event": "moving", "text": str(text)})

    def event(self, kind: str, **fields) -> None:
        if kind == "process":
            self.process = fields.get("process")
            if self.stopping:
                self.stop()
            return
        self._check()
        self.channel.send({"event": "engine", "kind": kind, "fields": fields})

    def stop(self) -> None:
        self.stopping = True
        proc = self.process
        if proc is not None and proc.poll() is None:
            threading.Thread(target=pcpatcher._kill_tree, args=(proc,), daemon=True).start()


class Questions:
    """The job's questions, asked in the window: each has an id, its answer comes back on stdin."""

    def __init__(self, channel: Channel):
        self.channel = channel
        self._waiting: dict[int, queue.Queue] = {}
        self._lock = threading.Lock()
        self._next = 0
        self.closed = False

    def _ask(self, message: dict):
        with self._lock:
            if self.closed:
                raise EOFError
            self._next += 1
            number, box = self._next, queue.Queue()
            self._waiting[number] = box
        self.channel.send(dict(message, id=number))
        reply = box.get()
        if reply is None:
            raise EOFError
        return reply[0]

    def ask(self, prompt: str) -> str:
        return str(self._ask({"event": "ask", "prompt": prompt, "secret": False}))

    def ask_secret(self, prompt: str) -> str:
        return str(self._ask({"event": "ask", "prompt": prompt, "secret": True}))

    def decide(self, checked: dict) -> bool | str:
        """True (use the files anyway), False (stop) or ``pcpatcher.DELETE`` (delete the old copy,
        only when ``checked`` offers it)."""
        try:
            reply = self._ask({"event": "decide", "checked": checked})
        except EOFError:
            return False
        if reply == pcpatcher.DELETE:
            return pcpatcher.DELETE if checked.get("delete") else False
        return reply is True

    def give(self, number, message: dict) -> None:
        with self._lock:
            box = self._waiting.pop(number, None)
        if box is not None:
            # A window older than the delete answer sends no "delete": it stays a plain no.
            box.put(None if message.get("eof") else (pcpatcher.DELETE,) if message.get("delete") is True
                    else (message.get("value"),))

    def close(self) -> None:
        with self._lock:
            self.closed = True
            boxes, self._waiting = list(self._waiting.values()), {}
        for box in boxes:
            box.put(None)


def _end_own_tree() -> None:
    """The last resort of a job whose window went away: this process and every one it started."""
    if os.name == "nt":
        subprocess.run(["taskkill", "/PID", str(os.getpid()), "/T", "/F"], capture_output=True, check=False,
                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    elif os.getpgid(0) == os.getpid():
        os.killpg(0, signal.SIGKILL)
    os._exit(130)


def run_job(job: str, request: dict, channel: Channel, console: MachineConsole, questions: Questions,
            engine: Engine):
    """One job's work; its result as the window gets it."""
    args = dict(request.get("args") or {})
    if job == "find":
        return engine.find_source()
    if job == "server":
        return list(engine.check_server(str(args.get("text", ""))))
    if job == "prepare":
        return engine.prepare(str(args.get("route")), str(args.get("files") or ""), console, questions.ask,
                              questions.ask_secret, questions.decide)
    if job == "updates":
        told = engine.updates(bool(args.get("force")))
        if told:
            channel.send({"event": "update", "notice": told})
        return told
    if job == "patch":
        return engine.update_patch(console)
    if job == "build":
        choices = dict(args.get("choices") or {})
        for name in ("out_apk", "depot"):
            if choices.get(name):
                choices[name] = Path(choices[name])
        return engine.build(choices, console)
    raise ToolError(f"unknown job {job!r} (one of: {', '.join(JOBS)})")


def serve(job: str, channel: Channel | None = None) -> int:
    """``frontend <job>``: one job for the window, over this process's stdin and stdout."""
    channel = channel or Channel.standard()
    channel.send({"event": "hello", "protocol": PROTOCOL, "version": pcpatcher.PATCHER_VERSION, "job": job})
    request = channel.read()
    if request is None:
        return 130
    console = MachineConsole(channel)
    questions = Questions(channel)
    if request.get("protocol") != PROTOCOL:
        channel.send({"event": "error", "kind": "tool", "text": f"the window speaks protocol {request.get('protocol')}, "
                                                                f"this program {PROTOCOL}: use the two from one package"})
        return 1
    try:
        engine = make_engine(request.get("spec"))
    except (ToolError, TypeError, KeyError) as error:
        channel.send({"event": "error", "kind": "tool", "text": f"the window asked for an engine this program "
                                                                f"does not have: {error}"})
        return 1

    def stop(orphaned: bool) -> None:
        questions.close()
        console.stop()
        for name in list(getattr(engine, "holds", {})):     # a held stand-in goes on, to its next line
            engine.release(name)
        if orphaned:
            timer = threading.Timer(ORPHAN_GRACE, _end_own_tree)
            timer.daemon = True
            timer.start()

    def listen() -> None:
        while True:
            message = channel.read()
            if message is None:
                stop(orphaned=True)
                return
            if "answer" in message:
                questions.give(message["answer"], message)
            elif message.get("stop"):
                stop(orphaned=False)
            elif message.get("release"):
                engine.release(str(message["release"]))
    threading.Thread(target=listen, daemon=True, name="k2c-frontend-input").start()
    try:
        result = run_job(job, request, channel, console, questions, engine)
    except (Stopped, KeyboardInterrupt):
        channel.send({"event": "stopped"})
        return 130
    except EOFError:
        channel.send({"event": "stopped"} if console.stopping else
                     {"event": "error", "kind": "eof", "text": "a question got no answer"})
        return 130 if console.stopping else 1
    except ToolError as error:
        channel.send({"event": "stopped"} if console.stopping else {"event": "error", "kind": "tool", "text": str(error)})
        return 130 if console.stopping else 1
    except Exception as error:                              # shown in the window, never swallowed
        channel.send({"event": "error", "kind": "crash", "text": repr(error), "trace": traceback.format_exc()})
        return 1
    channel.send({"event": "result", "value": result})
    return 0
