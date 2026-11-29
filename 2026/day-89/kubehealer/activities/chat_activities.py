import os
import uuid

from google import genai
from google.genai import types
from google.genai.errors import APIError
from kubernetes import client, config
from temporalio import activity
from temporalio.exceptions import ApplicationError

from models import ClaudeRequest, ClaudeResponse


def _init_k8s():
    """Initialize Kubernetes client. Tries in-cluster first, falls back to kubeconfig."""
    try:
        config.load_incluster_config()
    except config.ConfigException:
        try:
            config.load_kube_config()
        except config.ConfigException:
            raise RuntimeError(
                "No Kubernetes cluster found. "
                "Run ./setup.sh first, or set KUBECONFIG."
            )
    return client.CoreV1Api()


v1 = _init_k8s()


# ── Gemini translation helpers (Anthropic <-> Gemini schema) ──


def _convert_tools_to_gemini(anthropic_tools: list[dict]) -> list[types.Tool]:
    """Convert Anthropic tool definitions (input_schema) to Gemini FunctionDeclarations."""
    if not anthropic_tools:
        return []

    declarations = []
    for tool in anthropic_tools:
        declarations.append(
            types.FunctionDeclaration(
                name=tool["name"],
                description=tool.get("description", ""),
                parameters_json_schema=tool.get("input_schema", {"type": "object", "properties": {}}),
            )
        )
    return [types.Tool(function_declarations=declarations)]


def _convert_messages_to_gemini(messages: list[dict]) -> list[types.Content]:
    """Convert Anthropic-formatted conversation history to Gemini Content objects."""
    # Map tool_use_id -> tool_name because Gemini requires function name on function_response
    tool_id_to_name: dict[str, str] = {}
    gemini_contents: list[types.Content] = []

    for msg in messages:
        role = "model" if msg["role"] == "assistant" else "user"
        content = msg["content"]
        parts: list[types.Part] = []

        if isinstance(content, str):
            parts.append(types.Part.from_text(text=content))
        elif isinstance(content, list):
            for block in content:
                block_type = block.get("type")
                if block_type == "text":
                    parts.append(types.Part.from_text(text=block["text"]))
                elif block_type == "tool_use":
                    tool_id_to_name[block["id"]] = block["name"]
                    parts.append(
                        types.Part.from_function_call(
                            name=block["name"],
                            args=block.get("input", {}),
                        )
                    )
                elif block_type == "tool_result":
                    tool_name = tool_id_to_name.get(block["tool_use_id"], "unknown_tool")
                    raw_result = block.get("content", "")
                    if isinstance(raw_result, list):
                        raw_result = "\n".join(
                            item.get("text", str(item)) if isinstance(item, dict) else str(item)
                            for item in raw_result
                        )
                    parts.append(
                        types.Part.from_function_response(
                            name=tool_name,
                            response={"result": raw_result},
                        )
                    )

        if parts:
            gemini_contents.append(types.Content(role=role, parts=parts))

    return gemini_contents


# ── Gemini API activity (drop-in replacement for call_claude) ─


@activity.defn
async def call_claude(request: ClaudeRequest) -> ClaudeResponse:
    """Call Gemini API using the existing ClaudeRequest/ClaudeResponse contract."""
    activity.logger.info(
        f"Calling Gemini ({len(request.messages)} messages, {len(request.tools)} tools)"
    )

    api_key = os.environ.get("GEMINI_API_KEY")
    if not api_key:
        raise ApplicationError(
            "GEMINI_API_KEY environment variable is not set",
            non_retryable=True,
        )

    ai = genai.Client(api_key=api_key)
    gemini_tools = _convert_tools_to_gemini(request.tools)
    gemini_contents = _convert_messages_to_gemini(request.messages)

    config_kwargs: dict = {
        "system_instruction": request.system_prompt,
        "max_output_tokens": 4096,
    }
    if gemini_tools:
        config_kwargs["tools"] = gemini_tools
        # Disable SDK auto-execution so Temporal workflow executes the K8s activities itself
        config_kwargs["automatic_function_calling"] = types.AutomaticFunctionCallingConfig(
            disable=True
        )

    try:
        async with ai.aio as aclient:
            response = await aclient.models.generate_content(
                model="gemini-3.5-flash-lite",
                contents=gemini_contents,
                config=types.GenerateContentConfig(**config_kwargs),
            )
    except APIError as e:
        if e.code in (401, 403):
            raise ApplicationError(f"Gemini auth failed: {e.message}", non_retryable=True)
        if e.code == 429:
            raise ApplicationError(f"Gemini rate limit: {e.message}")
        if e.code and e.code >= 500:
            raise ApplicationError(f"Gemini server error: {e.message}")
        raise ApplicationError(
            f"Gemini API error ({e.code}): {e.message}",
            non_retryable=True,
        )

    # Convert Gemini response parts back into Anthropic-compatible content blocks
    content_dicts: list[dict] = []
    has_tool_use = False

    if response.candidates and response.candidates[0].content:
        for part in response.candidates[0].content.parts or []:
            if part.text:
                content_dicts.append({"type": "text", "text": part.text})
            elif part.function_call:
                has_tool_use = True
                content_dicts.append(
                    {
                        "type": "tool_use",
                        "id": f"toolu_{uuid.uuid4().hex[:12]}",
                        "name": part.function_call.name,
                        "input": dict(part.function_call.args) if part.function_call.args else {},
                    }
                )

    stop_reason = "tool_use" if has_tool_use else "end_turn"

    activity.logger.info(
        f"Response: stop_reason={stop_reason}, {len(content_dicts)} blocks"
    )
    return ClaudeResponse(stop_reason=stop_reason, content=content_dicts)


# ── Kubernetes read activities ─────────────────────────────────


@activity.defn
async def list_pods_activity(namespace: str) -> str:
    """List all pods in a namespace with status, readiness, and restart count."""
    activity.logger.info(f"Listing pods in namespace '{namespace}'")
    pods = v1.list_namespaced_pod(namespace=namespace)

    lines = [f"{'NAME':<50} {'STATUS':<25} {'READY':<8} {'RESTARTS'}"]
    lines.append("-" * 95)

    for pod in pods.items:
        name = pod.metadata.name
        phase = pod.status.phase or "Unknown"
        ready = "0/0"
        restarts = 0

        if pod.status.container_statuses:
            total = len(pod.status.container_statuses)
            ready_count = sum(1 for cs in pod.status.container_statuses if cs.ready)
            ready = f"{ready_count}/{total}"
            restarts = sum(cs.restart_count for cs in pod.status.container_statuses)

            for cs in pod.status.container_statuses:
                if cs.state and cs.state.waiting and cs.state.waiting.reason:
                    phase = cs.state.waiting.reason
                    break
                if cs.state and cs.state.terminated and cs.state.terminated.reason:
                    phase = cs.state.terminated.reason
                    break

        lines.append(f"{name:<50} {phase:<25} {ready:<8} {restarts}")

    return "\n".join(lines)


@activity.defn
async def get_pod_details_activity(pod_name: str, namespace: str) -> str:
    """Get detailed info about a specific pod."""
    activity.logger.info(f"Getting details for pod '{pod_name}'")
    pod = v1.read_namespaced_pod(name=pod_name, namespace=namespace)

    lines = [f"Pod: {pod_name}", f"Namespace: {namespace}", f"Phase: {pod.status.phase}"]

    if pod.status.container_statuses:
        for cs in pod.status.container_statuses:
            lines.append(f"\nContainer: {cs.name}")
            lines.append(f"  Image: {cs.image}")
            lines.append(f"  Ready: {cs.ready}")
            lines.append(f"  Restart Count: {cs.restart_count}")
            if cs.state:
                if cs.state.waiting:
                    lines.append(f"  State: Waiting — {cs.state.waiting.reason}: {cs.state.waiting.message}")
                elif cs.state.terminated:
                    lines.append(f"  State: Terminated — {cs.state.terminated.reason}")
                elif cs.state.running:
                    lines.append("  State: Running")

    if pod.status.conditions:
        lines.append("\nConditions:")
        for cond in pod.status.conditions:
            lines.append(f"  {cond.type}: {cond.status} — {cond.message or ''}")

    for container in pod.spec.containers:
        if container.resources and container.resources.limits:
            lines.append(f"\nResource Limits ({container.name}):")
            for k, val in container.resources.limits.items():
                lines.append(f"  {k}: {val}")

    return "\n".join(lines)


@activity.defn
async def get_pod_logs_activity(pod_name: str, namespace: str, tail_lines: int) -> str:
    """Get recent log output from a pod."""
    activity.logger.info(f"Getting logs for pod '{pod_name}' (tail={tail_lines})")
    try:
        logs = v1.read_namespaced_pod_log(name=pod_name, namespace=namespace, tail_lines=tail_lines)
        return logs if logs else "(no log output)"
    except Exception as e:
        return f"Could not get logs: {e}"


@activity.defn
async def get_pod_events_activity(pod_name: str, namespace: str) -> str:
    """Get Kubernetes events for a pod."""
    activity.logger.info(f"Getting events for pod '{pod_name}'")
    events = v1.list_namespaced_event(
        namespace=namespace,
        field_selector=f"involvedObject.name={pod_name},involvedObject.kind=Pod",
    )
    if not events.items:
        return f"No events found for pod '{pod_name}'."

    lines = []
    for event in events.items[-15:]:
        lines.append(f"[{event.type:<8}] {event.reason:<25} {event.message}")
    return "\n".join(lines)
