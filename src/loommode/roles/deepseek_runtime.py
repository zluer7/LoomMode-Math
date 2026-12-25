"""DeepSeek chat with LoomMode-owned contexts, bounded tools and checkpoints."""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import time
from uuid import uuid4

from loommode.codex.adapter import AdapterConfig, AdapterTurnResult, ContextHandle, ThinCodexAdapter, _serialized
from loommode.codex.errors import ErrorCategory, ErrorRecord, LoomModeError
from loommode.roles.api_review import _usage, deepseek_request
from loommode.roles.contracts import REQUIRED_ARTIFACT, empty_result
from loommode.workflow.transitions import Node
from loommode.roles.runtime import CodexHandoffRuntime, RuntimeReply
from loommode.tools.filesystem import WorkspaceGuard
from loommode.tools.runtime import BoundedToolRuntime
from loommode.tools.task_proof import HostTaskProof
from loommode.workflow.errors import WorkflowError
from loommode.workflow.state import unique_json_object

MODELS = frozenset({"deepseek-flash", "deepseek-v4-pro"})


class DeepSeekTransport:
    """Direct HTTPS transport. Remote turns own no local process or session."""

    binary_info = process = _transport_failure = None
    _active_turn = _callback_resource_unknown = False
    _callback_threads = ()

    def __init__(self, workspace, ledger, lease):
        self.cwd = workspace
        self.ledger = ledger
        self.lease = lease
        self.stop_guard = lambda: False
        self.check_authority = None
        self.close_receipt = None
        self._credential = None

    def assert_usable(self):
        if self.close_receipt:
            raise WorkflowError("DeepSeek transport is closed")

    def assert_dispatch(self):
        self.assert_usable()
        if self.stop_guard() or not self.lease.held or self.lease.owner is None:
            raise WorkflowError("API dispatch requires an active Writer and an unfenced Host")
        if self.check_authority is not None:
            self.check_authority()

    def transport_metadata(self):
        return {"interface": "DeepSeek Chat Completions HTTPS", "child_process": False}

    def cancel_active(self, generation=None):
        # The Host stop fence prevents the next request or tool. A sent HTTPS
        # request must reach a terminal outcome before the Worker can join.
        return False

    def release_thread(self, context, *, timeout):
        return {"released": True, "new_unload": False, "proof": "LOCAL_CONTEXT_RETIRED"}

    def close(self):
        self._credential = None
        self.close_receipt = {"released": True, "pid": None, "proof": "NO_OWNED_PROVIDER_PROCESS"}

    def record(self, row):
        with self.ledger.open("a", encoding="utf-8") as stream:
            stream.write(json.dumps(row, ensure_ascii=False) + "\n")
            stream.flush()
            os.fsync(stream.fileno())

    def completion(self, payload, identity, timeout):
        self.assert_dispatch()
        key = self._credential
        if key is None:
            raise WorkflowError("DeepSeek credential unavailable")
        raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.record({"event": "DISPATCH", **identity, "request_sha256": hashlib.sha256(raw).hexdigest()})
        started = time.monotonic()
        try:
            status, body = deepseek_request(raw, key, timeout, 2 * 1024 * 1024)
            if status != 200:
                self.record({"event": "HTTP_ERROR", **identity, "status": status})
                raise LoomModeError(ErrorCategory.MODEL_ERROR, f"DeepSeek HTTP {status}")
            obj = json.loads(body, object_pairs_hook=unique_json_object)
            if obj["model"] != payload["model"]:
                raise ValueError("provider returned a different model")
            usage = _usage(obj["usage"])
            provider_id = obj["id"]
            choice, = obj["choices"]
            if not isinstance(provider_id, str) or not provider_id or len(provider_id) > 128:
                raise ValueError("missing provider response identity")
            reason, message = choice["finish_reason"], choice["message"]
            if reason not in {"stop", "tool_calls", "length", "content_filter", "insufficient_system_resource"}:
                raise ValueError("unknown terminal state")
        except LoomModeError:
            raise
        except Exception:
            self.record({"event": "UNVERIFIED", **identity})
            raise LoomModeError(ErrorCategory.TRANSPORT_ERROR, "DeepSeek response or transport unverified") from None
        receipt = {"response_id": provider_id, "model": obj["model"], "usage": usage,
                   "finish_reason": reason, "elapsed_ms": int((time.monotonic() - started) * 1000)}
        self.record({"event": "RESPONSE", **identity, **receipt})
        return message, receipt


class DeepSeekAdapter(ThinCodexAdapter):
    """Use the existing local authority, with provider calls owned by the Runtime."""

    uses_child_process = False
    runtime_backend = "deepseek_chat"

    def __init__(self, workspace, registry, ledger, lease, models):
        transport = DeepSeekTransport(workspace, ledger, lease)
        super().__init__(client=transport, workspace_guard=WorkspaceGuard((workspace,)), registry=registry,
                         config=AdapterConfig(executor_workspace_development=True, bounded_host_file_edits=True))
        self._models = {model: {"none"} for model in models}

    @_serialized
    def connect(self):
        self.client.assert_dispatch()
        location = os.environ.pop("LOOMMODE_DEEPSEEK_CREDENTIAL_FILE", "")
        try:
            with Path(location).open("rb") as stream:
                key = stream.read(1025).decode("utf-8-sig").strip()
            if not location or len(key) > 1024 or not key.startswith("sk-") or any(ch.isspace() for ch in key):
                raise ValueError("invalid key")
        except (OSError, ValueError):
            raise WorkflowError("DeepSeek credential file unavailable or invalid") from None
        self.client._credential = key
        self._connected = True

    def runtime_metadata(self):
        return {"interface": "DeepSeek Chat Completions HTTPS", "provider": "deepseek",
                "runtime": self.runtime_backend, "builtin_shell_enabled": False, "codex_version": None}

    @_serialized
    def start_context(self, *, workspace, model, reasoning_effort, purpose, tool_policy,
                      activity_metadata=None, ephemeral=False, task_policy=None, task_binding=None):
        self.preflight_context(workspace=workspace, model=model, reasoning_effort=reasoning_effort,
                               purpose=purpose, tool_policy=tool_policy, task_binding=task_binding)
        runtime = BoundedToolRuntime(tool_policy)
        if task_policy is not None:
            task_policy.preflight(bound=tool_policy)
            runtime.configure_task(task_policy, task_binding=task_binding)
        thread = "ds-" + uuid4().hex
        with self._metadata_lock:
            self.registry.create(thread_id=thread, purpose=purpose, workspace=workspace.resolve(),
                                 model=model, reasoning_effort=reasoning_effort, tool_profile=tool_policy.profile.value,
                                 codex_version="N/A (DeepSeek HTTPS)", activity_metadata=activity_metadata, owner_id=self.owner_id)
            self._runtimes[thread] = runtime
            self._owned.add(thread)
        return ContextHandle(thread, model, reasoning_effort, purpose.value, tool_policy.profile.value, self.runtime_metadata())

    @_serialized
    def resume_context(self, *, thread_id, workspace, tool_profile):
        runtime = self._runtime(thread_id)
        record = self.registry.get(thread_id)
        if str(workspace.resolve()) != record.workspace or tool_profile != runtime.profile:
            raise WorkflowError("DeepSeek context workspace or profile changed")
        runtime.policy.preflight()
        return ContextHandle(thread_id, record.model, record.reasoning_effort, record.purpose.value,
                             record.tool_profile, self.runtime_metadata())

    def task_proof(self, thread_id):
        return HostTaskProof(self._runtime(thread_id), context_ref=thread_id, backend=self.runtime_backend)

    @_serialized
    def execute(self, request, validator):
        args = request.arguments
        thread = args["thread_id"]
        runtime = self._runtime(thread)
        record = self.registry.get(thread)
        if (record.model != args["model"] or record.reasoning_effort != args["reasoning_effort"]
                or record.tool_profile != args["tool_profile"].value):
            raise WorkflowError("DeepSeek turn differs from its owned context profile")
        if self._active_context:
            raise WorkflowError("DeepSeek already owns an active turn")
        turn = "ds-turn-" + uuid4().hex
        start, audit_index = time.monotonic(), runtime.audit_index()
        self._active_context = thread
        try:
            final, responses = self._conversation(request, runtime, turn)
            runtime.assert_effects_confirmed()
            observation = {"terminal_status": "completed", "thread_correlated": True,
                           "turn_correlated": True, "final_present": bool(final),
                           "final_length": len(final), "final_sha256": hashlib.sha256(final.encode()).hexdigest()}
            try:
                result = validator(final)
                error = None
            except WorkflowError:
                result = None
                error = ErrorRecord(ErrorCategory.STRUCTURED_OUTPUT_ERROR, "DeepSeek result rejected by activity schema")
            observation["schema_verdict"] = "PASS" if error is None else "FAIL"
            receipt = AdapterTurnResult(error is None, thread, turn, "completed", result, runtime.audit_since(audit_index),
                                        (), int((time.monotonic() - start) * 1000), error, ("deepseek/chat/completions",))
            return RuntimeReply(receipt, observation, {"provider": "deepseek", "runtime": self.runtime_backend,
                                                        "responses": responses})
        finally:
            self._active_context = None

    def _conversation(self, request, runtime, turn):
        args = request.arguments
        instruction = ("Use only the supplied LoomMode tools and run required fixed tests. "
                       "Return one JSON object that conforms to the activity schema. Only STAGE_CLOSE_SYNC can populate sync. "
                       "Cite exact keys in the explicit materials. State paths and temporary Host labels are not citations.")
        if isinstance(request.node, Node):
            skeleton = empty_result("<select actual allowed action>", "<give the actual reason>")
            required = REQUIRED_ARTIFACT.get(request.node)
            if required:
                skeleton["artifacts"] = [{"kind": required, "content": "<write the required substantive artifact>"}]
                instruction += (f" Successful normal {request.node.value} must include exactly one {required} "
                                "inside artifacts even if the explanation also describes the decision.")
            if request.node in {Node.STAGE_PLANNING, Node.TASK_SELECTION}:
                instruction += (" Use owner-stage as the authority_refs anchor when supplied. Cite other sources "
                                "only when they are necessary and their exact original text is supplied as a material.")
            if request.node == Node.EXECUTOR_IMPLEMENT:
                instruction += (" Group closely related fixes in one exact replacement when the anchor is clear. "
                                "Read only the sections needed for the current decision and the final evidence. "
                                "Use actual tool receipts for claims about edits and tests. Keep unneeded claims out.")
            if request.node == Node.TASK_SELECTION:
                instruction += (" intent.scope is an array of literal relative file paths. Each item must be "
                                "one permitted filename. Put prose, prohibitions, tool usage and goals in their own fields.")
                caller = request.materials.get("HOST_CALLER_ROOT_TASK")
                if caller:
                    root = json.loads(caller)
                    instruction += (f" If you select {root['task_id']}, the exact JSON value for intent.scope is "
                                    f"{json.dumps(root['scope'])}. Do not append any other element.")
                    if root["stage_task_scope"] is not None:
                        instruction += (" For a later normal Task choose actual paths from "
                                        f"{json.dumps(root['stage_task_scope'])}.")
            instruction += (" Complete the action-specific fields, preserve the exact top-level keys and use "
                            "the other empty defaults from this JSON template: " + json.dumps(skeleton))
        messages = [{"role": "system", "content": instruction},
                    {"role": "user", "content": args["prompt"]}]
        tools = []
        for definition in runtime.dynamic_tools():
            name = definition["name"]
            if self._executor_host_tool(name) and not (name == "loommode_replace_file" and
                                                       runtime.profile.value == "READ_ONLY_REVIEW"):
                tools.append({"type": "function", "function": {"name": name, "description": definition["description"],
                                                              "parameters": definition["inputSchema"]}})
        names = {item["function"]["name"] for item in tools}
        response_chain, seen_calls = [], set()
        report_only = (self.registry.get(args["thread_id"]).activity_metadata or {}).get("purpose") == "REPORT_CORRECTION"
        if report_only or not isinstance(request.node, Node):
            names.clear()
            tools.clear()
        while True:
            packet = {"model": args["model"], "thinking": {"type": "disabled"}, "messages": messages,
                      "response_format": {"type": "json_object"}, "max_tokens": 8192}
            if tools:
                packet["tools"] = tools
            identity = {"request_id": uuid4().hex, "turn": turn, "context": args["thread_id"],
                        "stage": request.stage_id, "task": request.task_id, "role": request.role,
                        "activity": str(request.node), "model": args["model"]}
            message, receipt = self.client.completion(packet, identity, self.config.rpc_timeout_seconds)
            response_chain.append(receipt)
            calls = message.get("tool_calls")
            reason = receipt["finish_reason"]
            if not calls:
                final = message.get("content")
                if reason not in {"stop", "length"} or not isinstance(final, str):
                    raise WorkflowError("DeepSeek turn has no completed final result")
                return final if reason == "stop" else "", response_chain
            if reason != "tool_calls" or not isinstance(calls, list):
                raise WorkflowError("DeepSeek returned inconsistent tool call framing")
            messages.append({"role": "assistant", "content": message.get("content"), "tool_calls": calls})
            for call in calls:
                call_id = call["id"]
                if call["type"] != "function" or not isinstance(call_id, str) or not call_id or call_id in seen_calls:
                    raise WorkflowError("invalid or duplicate DeepSeek tool call identity")
                seen_calls.add(call_id)
                function = call["function"]
                try:
                    arguments = json.loads(function["arguments"], object_pairs_hook=unique_json_object)
                except (TypeError, ValueError):
                    arguments = None
                self.client.assert_dispatch()
                result = (runtime.handle_call({"tool": function["name"], "arguments": arguments, "callId": call_id})
                          if function["name"] in names else {"success": False, "effects": "NOT_APPLIED",
                                                           "error": "Tool is not advertised for this activity"})
                if function["name"] == "loommode_run_test":
                    output = result.get("output", {})
                    termination = output.get("termination") or runtime.timeout_termination
                    if termination and termination.get("unknown_side_effect", True):
                        self.client._callback_resource_unknown = True
                self.client.record({"event": "TOOL", **identity, "tool": function["name"],
                                    "success": result["success"],
                                    "effects": result.get("effects") or result.get("output", {}).get("effects")})
                messages.append({"role": "tool", "tool_call_id": call_id,
                                 "content": json.dumps(result, ensure_ascii=False)})


class DeepSeekHandoffRuntime(CodexHandoffRuntime):
    runtime_name = "deepseek_chat"

    def execute(self, request, validator):
        return self.adapter.execute(request, validator)

    def cancel_active(self):
        return self.adapter.cancel_active()
