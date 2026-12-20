"""Private stdio client of Hermes's shared gateway; never a second database writer.

The official bootstrap discovers the owner and mints its short-lived socket ticket.
Older Hermes builds without that bootstrap retain their original stdio backend.
"""

from __future__ import annotations

import asyncio
import ipaddress
import json
import os
import re
import subprocess
import sys
import threading
import time
import uuid
from contextvars import ContextVar
from dataclasses import dataclass
from urllib.parse import urlsplit

from .rpc import RpcError

BOOTSTRAP = "ui-tui.scripts.gateway_bootstrap"
CALL_TIMEOUT = 30
SLOW_CALL_TIMEOUTS = {"session.list": 90, "model.options": 90}
READ_ONLY_METHODS = frozenset(
    {
        "session.list",
        "session.most_recent",
        "model.options",
        "complete.slash",
        "complete.path",
        "session.context_breakdown",
        "rollback.list",
        "rollback.diff",
        "subagent.tail",
        "client.capabilities",
    }
)


class ReplayGap(RuntimeError):
    pass


@dataclass
class RequestProgress:
    sent: bool = False


request_progress: ContextVar[RequestProgress | None] = ContextVar("request_progress", default=None)


def required(data: dict, key: str):
    value = data.get(key)
    if value is None:
        raise ValueError(f"Missing {key}")
    return value


def notice(message: str, sid=None) -> dict:
    return {
        "method": "event",
        "params": {"session_id": sid, "type": "notice", "payload": {"message": message}},
    }


def cancel_control(rid, sid) -> dict:
    return {
        "method": "event",
        "params": {"session_id": sid, "type": "request.cancel", "payload": {"id": rid}},
    }


def bootstrap(original: str) -> dict | None:
    deadline = time.monotonic() + 40
    for start in (False, True):
        result = subprocess.run(
            [original, "--run-module", BOOTSTRAP, *(["--start"] if start else [])],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=max(0.1, deadline - time.monotonic()),
        )
        if result.returncode == 0:
            grant = json.loads(result.stdout)
            parsed = urlsplit(grant["url"])
            if (
                parsed.scheme not in ("ws", "wss")
                or not parsed.hostname
                or not ipaddress.ip_address(parsed.hostname).is_loopback
                or parsed.username
                or parsed.password
                or not isinstance(grant.get("protocols"), list)
                or "hermes-gateway-v1" not in grant["protocols"]
            ):
                raise ValueError("Invalid gateway grant")
            return grant
        missing = re.search(r"No module named ['\"]([^'\"]+)['\"]", result.stderr)
        if missing and missing[1] in ("ui-tui", "ui-tui.scripts", BOOTSTRAP):
            return None
    raise RuntimeError("Hermes gateway unavailable. Run the original Hermes doctor, then reconnect.")


def emit(frame: dict) -> None:
    print(json.dumps(frame, ensure_ascii=False), flush=True)


def row_text(content):
    if not isinstance(content, list):
        return content if isinstance(content, str) else ""
    return "\n".join(
        part
        if isinstance(part, str)
        else str(part.get("text") or ("[image]" if "image" in str(part.get("type")) else ""))
        for part in content
        if isinstance(part, (str, dict))
    )


def typed_turns(snapshot: dict) -> list[dict]:
    """The messages you sent, oldest first, that Hermes still has: not a note sent into a running turn,
    not a row compaction archived, and not its summary, which only the model's rows carry."""
    shown = {
        row.get("row_id")
        for row in snapshot.get("display_messages") or ()
        if isinstance(row, dict) and row.get("role") == "user"
    }
    return [
        row
        for row in snapshot.get("messages") or ()
        if isinstance(row, dict)
        and row.get("role") == "user"
        and type(row.get("row_id")) is int
        and row["row_id"] in shown
        and not row.get("display_kind")
        and not row.get("archived")
    ]


class Adapter:
    def __init__(self, call):
        self.wire = call
        self.sessions: dict[str, dict] = {}
        self.images: dict[str, list[dict]] = {}
        self.admissions: dict[str, dict] = {}
        # What undo may take back: the prompt this pane sent last, else the last one it was shown.
        self.submissions: dict[str, str] = {}
        self.shown: dict[str, int | None] = {}
        self.controls: dict[str, tuple[str, str, dict]] = {}
        self.confirmations: dict[tuple[str, str], str] = {}
        # Notes `answer` leaves for the bridge to show, since it returns only whether a card was ours.
        self.notices: list[dict] = []

    async def scoped(self, method: str, params: dict) -> dict:
        profile = self.sessions.get(params.get("session_id"), {}).get("_profile")
        if profile:
            params = {**params, "profile": profile}
        return await self.wire(method, params)

    def event(self, frame: dict) -> list[dict]:
        if not isinstance(frame.get("params"), dict):
            raise ValueError("Invalid event parameters")
        params = frame.get("params") or {}
        sid, kind = params.get("session_id"), params.get("type")
        if kind == "session.replay_gap":
            # Recovery must take a fresh snapshot; silently missing turn outcomes could replay work.
            raise ReplayGap(
                "Gateway event history changed. Reconnect to review the session; nothing will be resent."
            )
        payload = params.get("payload", {})
        if payload is None:
            payload = {}
        if not isinstance(payload, dict):
            raise ValueError("Invalid event payload")
        admission = params.get("admission_id") or payload.get("admission_id")
        own = self.admissions.get(sid)
        if kind == "message.complete":
            if own and admission and admission != own["admission_id"]:
                return []  # Another viewer's earlier turn cannot drain our local follow-up queue.
            if own and admission == own["admission_id"]:
                self.admissions.pop(sid, None)
            if payload.get("outcome") == "cancelled":
                frame = {**frame, "params": {**params, "payload": {**payload, "status": "interrupted"}}}
        if sid in self.sessions:
            for key in ("execution_generation", "revision"):
                if key in params or key in payload:
                    self.sessions[sid][key] = params.get(key, payload.get(key))
        if kind in ("approval.request", "clarify.request"):
            method = kind.split(".")[0]
            rid = f"tern-control:{sid}:{required(payload, 'prompt_id')}"
            required(payload, "execution_generation")
            self.controls[rid] = (method, sid, payload)
            values = {**payload, "session_id": sid, "request_id": required(payload, "prompt_id")}
            if method == "clarify":
                values["questions"] = [{**payload, "qid": required(payload, "prompt_id")}]
            return [{"jsonrpc": "2.0", "method": method, "id": rid, "params": values}]
        if kind in ("approval.settled", "clarify.settled"):
            rid = f"tern-control:{sid}:{required(payload, 'prompt_id')}"
            self.controls.pop(rid, None)
            return [
                {
                    "method": "event",
                    "params": {"session_id": sid, "type": "request.cancel", "payload": {"id": rid}},
                }
            ]
        return [frame]

    async def answer(self, frame: dict) -> bool:
        control = self.controls.get(frame.get("id"))
        if control is None:
            return False
        method, sid, prompt = control
        if "error" in frame:
            # A different session/view cannot answer this card. Leave it for its other viewers.
            self.controls.pop(frame["id"], None)
            return True
        result = frame.get("result") or {}
        params = {
            "session_id": sid,
            "execution_generation": required(prompt, "execution_generation"),
            "prompt_id": required(prompt, "prompt_id"),
        }
        if method == "approval":
            params["choice"] = result.get("choice", "deny")
        else:
            params["answer"] = str((result.get("answers") or {}).get(required(prompt, "prompt_id"), ""))
        reply = await self.scoped(method + ".respond", params)
        self.controls.pop(frame["id"], None)
        if isinstance(reply, dict) and reply.get("status") == "already_resolved":
            # Another viewer settled it first. Hermes reports that as success, so without this the
            # card would vanish as if this answer had been applied.
            noun = "approval" if method == "approval" else "question"
            self.notices.append(
                notice(
                    f"That {noun} was already answered in another window, so your answer wasn't applied.",
                    sid,
                )
            )
        return True

    async def undo(self, sid) -> dict:
        """Rewind to before your last message, if it is still the one this pane shows."""
        snapshot = await self.scoped("session.resume", {"session_id": sid, "display_projection": True})
        self.sessions[sid] = {**self.sessions.get(sid, {}), **snapshot}
        if snapshot.get("running"):
            raise RpcError({"code": -32000, "message": "session_busy"})
        turns = typed_turns(snapshot)
        mine = self.submissions.get(sid)
        if not turns and mine is None and self.shown.get(sid) is None:
            return {"removed": 0}
        target = turns[-1] if turns else {}
        metadata = target.get("display_metadata")
        sent = metadata.get("submission_id") if isinstance(metadata, dict) else None
        if not turns or (sent != mine if mine else target["row_id"] != self.shown.get(sid)):
            raise RpcError({"code": -32000, "message": "session_changed"})
        result = await self.scoped(
            "session.mutate",
            {
                "session_id": sid,
                "request_id": uuid.uuid4().hex,
                "operation": "rewind",
                "payload": {"target_message_id": target["row_id"]},
                "expected_revision": required(snapshot, "revision"),
                "expected_generation": required(snapshot, "execution_generation"),
            },
        )
        self.sessions[sid].update(
            {key: result[key] for key in ("revision", "execution_generation") if key in result}
        )
        self.submissions.pop(sid, None)
        self.shown[sid] = turns[-2]["row_id"] if len(turns) > 1 else None
        undone = {"removed": result.get("rewound_count") or 0}
        stamp = (result.get("target_message") or {}).get("timestamp")
        if not isinstance(stamp, (int, float)) or isinstance(stamp, bool):
            return undone
        undone["undone_at"] = stamp
        try:
            # Which files still carry the undone work. The undo stands whether or not this is known.
            listed = await self.scoped(
                "rollback.list",
                {"session_id": sid, "undo_since": stamp, "undo_message_id": target["row_id"]},
            )
            undone["checkpoints"] = bool(listed.get("enabled"))
            if isinstance(listed.get("undo_hint"), dict):
                undone["undo_hint"] = listed["undo_hint"]
        except (RpcError, TimeoutError, ValueError):
            pass
        return undone

    async def request(self, method: str, original: dict) -> dict:
        params = dict(original)
        sid = params.get("session_id")
        if method == "client.capabilities":
            result = await self.wire(method, params)
            return {**result, "gateway_protocol": "hermes-gateway-v1"}
        if method in ("session.create", "session.resume"):
            params.pop("cols", None)
            if method == "session.create":
                params.setdefault("request_id", uuid.uuid4().hex)
                # Canonical create treats a title as identity, unlike the old display-only title.
                if params.get("title") == "Hermes for Tern":
                    params.pop("title")
            else:
                params["display_projection"] = True
            try:
                result = await self.wire(method, params)
            except RpcError as exc:
                if method != "session.resume" or str(exc) != "not_found":
                    raise
                params["title"] = params.pop("session_id")
                result = await self.wire(method, params)
            actual = result["session_id"]
            self.sessions[actual] = {**result, "_profile": params.get("profile")}
            last = typed_turns(result)[-1:]
            self.shown[actual] = last[0]["row_id"] if last else None
            self.submissions.pop(actual, None)
            result = dict(result)
            result["messages"] = result.get(
                "display_messages",
                [
                    {
                        **row,
                        "text": row.get("text") or row_text(row.get("content")),
                        "name": row.get("tool_name", row.get("name")),
                    }
                    for row in result.get("messages", [])
                    if isinstance(row, dict)
                ],
            )
            return result
        if method == "session.undo":
            return await self.undo(sid)
        if method == "session.list":
            params["scope"] = "stored"
        elif method == "session.close":
            session = self.sessions.get(sid, {})
            self.images.pop(sid, None)
            self.admissions.pop(sid, None)
            if not session.get("subscription_id"):
                return {}
            result = await self.scoped(
                "session.detach", {"session_id": sid, "subscription_id": session["subscription_id"]}
            )
            self.sessions.pop(sid, None)
            return result
        elif method == "image.attach_bytes":
            result = await self.scoped(method, params)
            if result.get("attached") is not True or not result.get("path") or not result.get("mime"):
                raise ValueError("Invalid image acknowledgement")
            images = self.images.setdefault(sid, [])
            images.append({"path": result["path"], "mime": result["mime"]})
            return {**result, "count": len(images)}
        elif method == "image.detach":
            images = self.images.setdefault(sid, [])
            kept = [image for image in images if image["path"] != params.get("path")]
            self.images[sid] = kept
            return {"detached": len(kept) < len(images), "count": len(kept)}
        elif method == "prompt.submit":
            params["submission_id"] = uuid.uuid4().hex
            if self.images.get(sid):
                params["attachments"] = list(self.images[sid])
            result = await self.scoped(method, params)
            if result.get("status") not in ("queued", "started", "terminal") or not result.get(
                "admission_id"
            ):
                raise ValueError("Gateway did not confirm admission")
            self.images.pop(sid, None)
            self.admissions[sid] = dict(result)
            self.submissions[sid] = params["submission_id"]
            # Admission is durable and images are bound to that input, including while queued.
            return {**result, "status": "streaming"}
        elif method == "session.steer":
            own = self.admissions.get(sid)
            generation = self.sessions.get(sid, {}).get("execution_generation")
            receipt = {"status": "started", "execution_generation": generation}
            if own:
                receipt = await self.scoped(
                    "prompt.receipt", {"session_id": sid, "admission_id": own["admission_id"]}
                )
            if receipt.get("status") == "terminal":
                return {"status": "rejected", "text": params.get("text", ""), "delivered": False}
            # Whatever runs now is not our turn, or not one we can name: say nothing to it.
            if receipt.get("status") != "started" or type(receipt.get("execution_generation")) is not int:
                raise RpcError({"code": -32000, "message": "your turn has not started yet"})
            params["execution_generation"] = receipt["execution_generation"]
        elif method == "session.interrupt":
            own = self.admissions.get(sid)
            if own:
                receipt = await self.scoped(
                    "prompt.receipt", {"session_id": sid, "admission_id": own["admission_id"]}
                )
                if receipt.get("status") == "queued":
                    return await self.scoped(
                        "prompt.cancel", {"session_id": sid, "admission_id": own["admission_id"]}
                    )
                if receipt.get("status") == "terminal":
                    return {}
                if receipt.get("status") != "started" or type(receipt.get("execution_generation")) is not int:
                    raise ValueError("Uncertain turn execution; reconnect before stopping")
                params["execution_generation"] = receipt["execution_generation"]
                return await self.scoped(method, params)
            params["execution_generation"] = required(self.sessions.get(sid, {}), "execution_generation")
        elif method == "session.title" or (method == "config.set" and params.get("key") == "model"):
            rename = method == "session.title"
            operation = "rename" if rename else "model"
            payload = {"title": params["title"]} if rename else {"model": params["value"]}
            token = self.confirmations.get((sid, params.get("value")))
            if params.get("confirm_expensive_model") and token:
                payload["confirm"] = token
            session = self.sessions.get(sid, {})
            fence = {"expected_revision": required(session, "revision")}
            if not rename:
                # Hermes fences policy operations such as a model switch on the execution generation.
                fence["expected_generation"] = required(session, "execution_generation")
            result = await self.scoped(
                "session.mutate",
                {
                    "session_id": sid,
                    "request_id": uuid.uuid4().hex,
                    **fence,
                    "operation": operation,
                    "payload": payload,
                },
            )
            if result.get("confirm_required"):
                self.confirmations[(sid, params.get("value"))] = result["confirm"]
            self.sessions[sid].update(
                {key: result[key] for key in ("revision", "execution_generation") if key in result}
            )
            return {
                **result,
                **({"title": params["title"]} if rename else {}),
                "deferred": result.get("status") == "deferred",
            }
        return await self.scoped(method, params)


async def serve(grant: dict) -> None:
    from websockets.asyncio.client import connect

    async with connect(
        grant["url"], subprotocols=grant["protocols"], proxy=None, max_size=32 << 20, open_timeout=10
    ) as ws:
        if ws.subprotocol != "hermes-gateway-v1":
            raise ValueError("Incompatible gateway protocol")
        pending = {}

        async def call(method, params):
            rid = "tern-" + uuid.uuid4().hex
            future = pending[rid] = asyncio.get_running_loop().create_future()
            try:
                raw = json.dumps({"jsonrpc": "2.0", "id": rid, "method": method, "params": params})
                # A send that raises may have written bytes already. Only failures before this
                # point are certainly local; never retry a possibly delivered mutation.
                progress = request_progress.get()
                if progress is not None:
                    progress.sent = True
                await ws.send(raw)
                timeout = CALL_TIMEOUT
                if method == "session.list" or (method == "model.options" and params.get("refresh") is True):
                    timeout = SLOW_CALL_TIMEOUTS[method]
                return await asyncio.wait_for(future, timeout)
            finally:
                pending.pop(rid, None)

        adapter = Adapter(call)
        tasks = set()
        failure_reported = False

        def report_disconnect(message):
            nonlocal failure_reported
            if not failure_reported:
                failure_reported = True
                emit({"local_error": message})

        def deliver_event(frame):
            try:
                for event in adapter.event(frame):
                    emit(event)
            except ReplayGap:
                raise
            except (KeyError, ValueError, TypeError, AttributeError):
                params = frame.get("params")
                params = params if isinstance(params, dict) else {}
                kind = params.get("type")
                if kind in ("approval.request", "clarify.request"):
                    message = (
                        f"Hermes sent an unreadable {kind}; answer it in Hermes's own interface "
                        "(hermes --plain) so the turn can continue."
                    )
                else:
                    message = "Hermes sent an update this pane could not read; it was skipped."
                emit(notice(message, params.get("session_id")))

        async def handle(frame):
            rid = frame.get("id")
            progress = RequestProgress()
            token = request_progress.set(progress)
            try:
                if "method" not in frame:
                    if not await adapter.answer(frame):
                        progress.sent = True
                        await ws.send(json.dumps(frame))
                    while adapter.notices:
                        emit(adapter.notices.pop(0))
                    return
                result = await adapter.request(frame["method"], frame.get("params") or {})
                emit({"jsonrpc": "2.0", "id": rid, "result": result})
                if frame["method"] in ("session.create", "session.resume"):
                    sid = result["session_id"]
                    if result.get("running"):
                        emit(
                            {
                                "method": "event",
                                "params": {"session_id": sid, "type": "message.start", "payload": {}},
                            }
                        )
                    for prompt in result.get("prompts", []):
                        deliver_event(
                            {
                                "method": "event",
                                "params": {
                                    "session_id": sid,
                                    "type": prompt.get("kind", "unknown") + ".request",
                                    "payload": prompt,
                                },
                            }
                        )
            except Exception as exc:
                definite = (
                    isinstance(exc, RpcError) or not progress.sent or frame.get("method") in READ_ONLY_METHODS
                )
                if isinstance(exc, ReplayGap) or not definite:
                    report_disconnect(
                        str(exc)
                        if isinstance(exc, ReplayGap)
                        else "Gateway operation was not confirmed. Reconnect and review; nothing was resent."
                    )
                    await ws.close()
                elif "method" not in frame:
                    control = adapter.controls.pop(rid, None)
                    if control:
                        kind, sid, _ = control
                        emit(cancel_control(rid, sid))
                        emit(
                            notice(
                                f"That {kind} answer was refused or could not be sent. "
                                "It may already have been answered elsewhere; check Hermes's own interface (hermes --plain).",
                                sid,
                            )
                        )
                else:
                    method = frame["method"]
                    code = -32000
                    if isinstance(exc, TimeoutError):
                        code, message = -32001, f"Hermes did not answer {method} in time"
                    elif isinstance(exc, RpcError):
                        code, message = exc.code, str(exc)
                    else:
                        reason = (
                            str(exc)
                            if isinstance(exc, (ValueError, KeyError))
                            else "invalid or unavailable gateway response"
                        )
                        message = f"{method} failed: {reason}"
                    emit(
                        {
                            "jsonrpc": "2.0",
                            "id": rid,
                            "error": {
                                "code": code,
                                "message": message,
                            },
                        }
                    )
            finally:
                request_progress.reset(token)

        async def receive():
            try:
                async for raw in ws:
                    try:
                        frame = json.loads(raw)
                        if not isinstance(frame, dict):
                            raise ValueError("Expected a frame object")
                        hash(frame.get("id"))
                    except (ValueError, TypeError):
                        emit(notice("Hermes sent an update this pane could not read; it was skipped."))
                        continue
                    future = pending.get(frame.get("id"))
                    if future is not None:
                        if not future.done():
                            error = frame.get("error")
                            if (
                                isinstance(error, dict)
                                and type(error.get("code")) is int
                                and isinstance(error.get("message"), str)
                                and "result" not in frame
                            ):
                                future.set_exception(RpcError(error))
                            elif isinstance(frame.get("result"), dict) and "error" not in frame:
                                future.set_result(frame["result"])
                            else:
                                future.set_exception(ValueError("Malformed gateway acknowledgement"))
                    elif "method" in frame:
                        deliver_event(frame)
            except ReplayGap as exc:
                report_disconnect(str(exc))
            finally:
                for future in list(pending.values()):
                    if not future.done():
                        future.set_exception(ConnectionError("Gateway disconnected"))

        reader = asyncio.create_task(receive())
        lines = asyncio.Queue()
        loop = asyncio.get_running_loop()

        def read_stdin():
            while True:
                line = sys.stdin.readline()
                try:
                    loop.call_soon_threadsafe(lines.put_nowait, line)
                except RuntimeError:
                    return
                if not line:
                    return

        threading.Thread(target=read_stdin, daemon=True).start()
        try:
            while not reader.done():
                line_task = asyncio.create_task(lines.get())
                done, _ = await asyncio.wait((line_task, reader), return_when=asyncio.FIRST_COMPLETED)
                if reader in done:
                    line_task.cancel()
                    report_disconnect(
                        "Hermes gateway disconnected. Reconnect to review; work was not resent."
                    )
                    return
                line = line_task.result()
                if not line:
                    return
                task = asyncio.create_task(handle(json.loads(line)))
                tasks.add(task)
                task.add_done_callback(tasks.discard)
        finally:
            reader.cancel()
            for task in tasks:
                task.cancel()
            await asyncio.gather(reader, *tasks, return_exceptions=True)


def main() -> int:
    original = sys.argv[1]
    try:
        grant = bootstrap(original)
        if grant is None:
            os.execv(original, [original, "--run-module", "tui_gateway.entry"])
        asyncio.run(serve(grant))
        return 0
    except Exception:
        emit(
            {
                "local_error": "Hermes gateway could not connect. Run Hermes doctor with the original launcher, then reconnect."
            }
        )
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
