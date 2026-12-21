"""One stdio app-server connection per turn, with a private steering socket."""
import asyncio
from contextlib import suppress
import json
import os
from pathlib import Path
import signal
import shutil
import stat
import sys
import tempfile

RPC_TIMEOUT = 10
SEND_TIMEOUT = RPC_TIMEOUT + 2
LIMIT = 8 * 1024 * 1024
FILTER = "This content was flagged for possible cybersecurity risk"


class Refused(Exception):
    pass


def packet(value):
    return (json.dumps(value, ensure_ascii=False) + "\n").encode()


def user_input(text):
    return [{"type": "text", "text": text, "text_elements": []}]


def owned(info, kind, mode=None):
    if (info.st_uid != os.getuid() or stat.S_IFMT(info.st_mode) != kind
            or (mode is not None and stat.S_IMODE(info.st_mode) != mode)):
        raise Refused("宛先の所有者・種類・権限が不正です")


def read_owned(path, mode=None):
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)) as stream:
        owned(os.fstat(stream.fileno()), stat.S_IFREG, mode)
        return stream.read(LIMIT)


async def send(directory, run, text):
    if Path(run).name != run or run in ("", ".", "..") or not run.isprintable() or not text.strip():
        raise Refused("run ID または本文が不正です")
    state = dict(line.split("=", 1) for line in read_owned(directory / (run + ".state")).splitlines()
                 if "=" in line)
    if state.get("transport") != "app-server" or state.get("run_id") != run:
        raise Refused("この run は途中送信対象外です")
    pid = int(state.get("pid", "0"))
    if pid <= 0 or "run_exit" in state:
        raise Refused("run が準備中または終了済みです")
    os.kill(pid, 0)
    address = json.loads(read_owned(directory / (run + ".steer"), 0o600))
    path = Path(address["socket"])
    owned(path.parent.lstat(), stat.S_IFDIR, 0o700)
    owned(path.lstat(), stat.S_IFSOCK)
    reader, writer = await asyncio.wait_for(asyncio.open_unix_connection(path), RPC_TIMEOUT)
    try:
        writer.write(packet({"target": address["target"], "text": text}))
        await asyncio.wait_for(writer.drain(), SEND_TIMEOUT)
        reply = await asyncio.wait_for(reader.readline(), SEND_TIMEOUT)
        if not reply:
            raise EOFError
    except (TimeoutError, OSError, EOFError):
        raise Refused("受付不明（再送しません）") from None
    finally:
        writer.close()
    status = json.loads(reply)
    print(status["message"])
    return int(not status["ok"])


class Connection:
    def __init__(self, child):
        self.child = child
        self.pending = {}
        self.serial = 0
        self.thread = self.turn = self.started = None
        self.buffer = []
        self.done = asyncio.get_running_loop().create_future()
        self.answers = {}
        self.stage = "initialize"

    def write(self, **message):
        self.child.stdin.write(packet(message))

    async def rpc(self, method, **params):
        self.serial += 1
        rid = self.serial
        future = self.pending[rid] = asyncio.get_running_loop().create_future()
        try:
            self.write(id=rid, method=method, params=params)
            message = await asyncio.wait_for(future, RPC_TIMEOUT)
            if message.get("disconnected"):
                raise ConnectionError("app-server の接続が切れました")
            if "error" in message:
                raise Refused(message["error"]["message"])
            return message["result"]
        finally:
            self.pending.pop(rid, None)

    async def receive(self):
        try:
            while line := await self.child.stdout.readline():
                event = json.loads(line)
                method, rid = event.get("method"), event.get("id")
                if method and rid is not None:
                    if method == "item/permissions/requestApproval":
                        self.write(id=rid, result={"permissions": {}, "scope": "turn"})
                    elif method in ("item/commandExecution/requestApproval", "item/fileChange/requestApproval"):
                        self.write(id=rid, result={"decision": "decline"})
                    else:
                        self.write(id=rid, error={"code": -32601, "message": "Unsupported client request"})
                elif rid in self.pending and not self.pending[rid].done():
                    self.pending[rid].set_result(event)
                elif method:
                    self.notify(method, event.get("params", {}))
        finally:
            for future in [*self.pending.values(), self.done]:
                if not future.done():
                    future.set_result({"disconnected": True})

    def notify(self, method, params):
        if not self.thread or params.get("threadId") != self.thread:
            return
        turn = params.get("turn", {})
        turn_id = turn.get("id", params.get("turnId"))
        if not self.turn:
            if method == "turn/started":
                self.started = turn_id
            self.buffer.append((method, params))
            return
        if turn_id != self.turn or self.done.done():
            return
        if method == "error" and not params.get("willRetry") and FILTER in params["error"]["message"]:
            print("app-server: FILTERED", flush=True)
        if method == "turn/completed":
            self.done.set_result(turn)
        if method == "item/commandExecution/outputDelta":
            print("exec output: " + json.dumps(params["delta"], ensure_ascii=False), flush=True)
        if method in ("item/started", "item/completed"):
            item = params["item"]
            if method == "item/completed" and item["type"] == "agentMessage":
                self.answers[item.get("phase")] = item["text"]
                print("codex\n" + "\n".join("  " + line for line in item["text"].splitlines()), flush=True)
            elif item["type"] == "commandExecution":
                print(f'exec: {json.dumps(item["command"], ensure_ascii=False)} [{item["status"]}]', flush=True)

    async def steer(self, target, reader, writer):
        issued = ok = False
        try:
            request = json.loads(await asyncio.wait_for(reader.readline(), RPC_TIMEOUT))
            if self.done.done() or request["target"] != target:
                raise Refused("対象の turn は終了済みです")
            text = request["text"]
            if not isinstance(text, str) or not text.strip():
                raise Refused("本文が空です")
            issued = True
            result = await self.rpc("turn/steer", threadId=self.thread, expectedTurnId=self.turn,
                                    input=user_input(text))
            if result.get("turnId") != self.turn:
                raise ValueError
            ok, message = True, "受付済み（既読は未確認）"
        except Refused as error:
            message = f"送信拒否: {error}"
        except (TimeoutError, OSError, ValueError, KeyError, TypeError):
            message = "受付不明（再送しません）" if issued else "送信拒否: 入力が不正または未着です"
        try:
            writer.write(packet({"ok": ok, "message": message}))
            await asyncio.wait_for(writer.drain(), RPC_TIMEOUT)
        finally:
            writer.close()

    async def work(self, cwd, resume, run, address, socket, prompt, model, version):
        await self.rpc("initialize", clientInfo={"name": "codex-watch", "version": "1"},
                       capabilities={"experimentalApi": True})
        self.write(method="initialized")
        profile = "codex-impl-dev" if run else ":read-only"
        params = dict(cwd=str(cwd), permissions=profile, approvalPolicy="never",
                      serviceTier="default", model=model)
        self.stage = "thread/resume" if resume else "thread/start"
        if resume:
            params.update(threadId=resume, excludeTurns=True)
        else:
            params.update(ephemeral=False, historyMode="paginated")
        result = await self.rpc(self.stage, **params)
        self.thread = result["thread"]["id"]
        if (Path(result["cwd"]).resolve() != cwd or result["approvalPolicy"] != "never"
                or (result.get("activePermissionProfile") or {}).get("id") != profile
                or (resume and self.thread != resume)):
            raise Refused("作業先・権限・スレッドの照合に失敗")
        print(f'OpenAI Codex v{version}\n--------\nmodel: {result["model"]}\n'
              f'reasoning effort: {result.get("reasoningEffort") or ""}\nsession id: {self.thread}\n--------',
              flush=True)
        target = [run, self.thread, None]
        self.stage = "socket"
        server = await asyncio.start_unix_server(
            lambda reader, writer: self.steer(target, reader, writer), socket, limit=LIMIT
        ) if run else None
        try:
            self.stage = "turn/start"
            started = await self.rpc(self.stage, threadId=self.thread, input=user_input(prompt),
                                     serviceTier="default")
            self.turn = target[2] = started["turn"]["id"]
            for method, event in self.buffer:
                self.notify(method, event)
            self.buffer.clear()
            if run and not self.done.done():
                fd, tmp = tempfile.mkstemp(dir=address.parent)
                try:
                    with os.fdopen(fd, "wb") as stream:
                        stream.write(packet({"socket": str(socket), "target": target}))
                    os.replace(tmp, address)
                finally:
                    Path(tmp).unlink(missing_ok=True)
            self.stage = "turn/completed"
            # Keep the turn state available to the interrupt handler after TERM.
            turn = await asyncio.shield(self.done)
            if turn.get("status") != "completed":
                raise Refused((turn.get("error") or {}).get("message", "turn が正常終了しませんでした"))
            answer = self.answers.get("final_answer", self.answers.get(None, ""))
            if not answer.strip():
                raise Refused("最終回答がありません")
            return answer
        finally:
            if server:
                server.close()
                address.unlink(missing_ok=True)
                await server.wait_closed()


async def run(executable, cwd, report, resume, state, run_id, version, model, config):
    prompt = sys.stdin.read()
    with tempfile.TemporaryDirectory(prefix="cw-", dir="/tmp") as private, tempfile.TemporaryFile() as errors:
        child = await asyncio.create_subprocess_exec(
            executable, "app-server", *config, cwd=cwd, stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE, stderr=errors, limit=LIMIT)
        connection = Connection(child)
        reader = asyncio.create_task(connection.receive())
        asyncio.get_running_loop().add_signal_handler(signal.SIGTERM, asyncio.current_task().cancel)
        try:
            answer = await connection.work(Path(cwd).resolve(), resume, run_id, Path(state) / (run_id + ".steer"),
                                           Path(private) / "s", prompt, model, version)
        except (Exception, asyncio.CancelledError) as error:
            if isinstance(error, Refused) and FILTER in str(error):
                print("app-server: FILTERED", flush=True)
            detail = str(error) or type(error).__name__
            if connection.stage == "thread/resume" and "archived" in detail.lower():
                detail += "（会話が保管済みです。Codex の会話一覧で保管を解除してから再実行してください）"
            raise Refused(f"{connection.stage}: {detail}") from None
        finally:
            turn = connection.turn or connection.started
            if turn and (not connection.done.done() or connection.done.result().get("disconnected")):
                with suppress(Exception):
                    await asyncio.wait_for(connection.rpc("turn/interrupt", threadId=connection.thread,
                                                         turnId=turn), 2)
            child.stdin.close()
            with suppress(TimeoutError):
                await asyncio.wait_for(child.wait(), 2)
            if child.returncode is None:
                with suppress(ProcessLookupError):
                    child.kill()
                await child.wait()
            await asyncio.gather(reader, return_exceptions=True)
            errors.seek(0)
            shutil.copyfileobj(errors, sys.stderr.buffer)
        if report:
            Path(report).write_text(answer.rstrip("\n") + "\n", encoding="utf-8")


if __name__ == "__main__":
    operation, *args = sys.argv[1:]
    try:
        if operation == "send":
            directory, run_id, text = args
            sys.exit(asyncio.run(send(Path(directory), run_id, text)))
        executable, cwd, report, resume, state, run_id, version, model, *config = args
        asyncio.run(run(executable, cwd, report, resume, state, run_id, version, model, config))
    except (Refused, OSError, ValueError, KeyError) as error:
        prefix = "送信失敗" if operation == "send" else f"app-server ({version}, {executable})"
        sys.exit(f"{prefix}: {error}")
