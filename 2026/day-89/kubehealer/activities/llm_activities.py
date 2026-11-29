import json
import re
import os

from google import genai
from google.genai import types
from google.genai.errors import APIError
from temporalio import activity
from temporalio.exceptions import ApplicationError

from models import Diagnosis

SYSTEM_PROMPT = """You are a Kubernetes SRE expert. You receive pod diagnostic info and must identify the root cause and suggest a fix.

Respond ONLY with valid JSON, no markdown, no explanation outside the JSON:
{
  "pod_name": "the pod name from the input",
  "root_cause": "brief root cause",
  "severity": "low or medium or high",
  "action": "one of: restart_pod, fix_image, patch_resources, skip",
  "explanation": "one sentence a human would understand",
  "fix_details": {}
}

Rules for fix_details:
- If action is "fix_image": include {"image": "corrected-image:tag"}
- If action is "patch_resources": include {"memory": "128Mi"} or appropriate limit
- If action is "restart_pod" or "skip": empty {}

Common patterns:
- "latestt" is a typo for "latest"
- OOMKilled means memory limit is too low, suggest 128Mi or 256Mi
- Missing ConfigMap cannot be auto-fixed, use action "skip"
"""

VALID_ACTIONS = {"restart_pod", "fix_image", "patch_resources", "skip"}


def _parse_json_response(text: str) -> dict:
    """Parse JSON from Gemini's response, stripping markdown fences if present."""
    # Strip opening fences (```json, ```JSON, ```) and closing fences (```)
    cleaned = re.sub(r"```(?:json|JSON)?\s*", "", text)
    cleaned = re.sub(r"```\s*$", "", cleaned, flags=re.MULTILINE)
    return json.loads(cleaned.strip())


@activity.defn
async def diagnose_pod(pod_details: str) -> Diagnosis:
    activity.logger.info("Asking Gemini to diagnose pod")

    api_key = os.environ.get("GEMINI_API_KEY")
    if not api_key:
        raise ApplicationError(
            "GEMINI_API_KEY environment variable is not set",
            non_retryable=True,
        )

    client = genai.Client(api_key=api_key)


    try:
        async with client.aio as aclient:
            response = await aclient.models.generate_content(
                model="gemini-3.5-flash-lite",
                contents=pod_details,
                config=types.GenerateContentConfig(
                    system_instruction=SYSTEM_PROMPT,
                    max_output_tokens=1024,
                    response_mime_type="application/json",
                ),
            )
    except APIError as e:
        if e.code in (401, 403):
            raise ApplicationError(
                f"Gemini auth failed: {e.message}",
                non_retryable=True,
            )
        if e.code == 429:
            raise ApplicationError(f"Gemini rate limit: {e.message}")
        if e.code and e.code >= 500:
            raise ApplicationError(f"Gemini server error: {e.message}")
        raise ApplicationError(
            f"Gemini API error ({e.code}): {e.message}",
            non_retryable=True,
        )

    if not response.text:
        raise ApplicationError("Gemini returned empty response for diagnosis")

    try:
        data = _parse_json_response(response.text)
    except (json.JSONDecodeError, ValueError) as e:
        raise ApplicationError(f"Failed to parse Gemini diagnosis JSON: {e}")

    action = data.get("action", "skip")
    if action not in VALID_ACTIONS:
        activity.logger.warning(
            f"LLM returned unknown action '{action}', defaulting to 'skip'"
        )
        action = "skip"

    try:
        diagnosis = Diagnosis(
            pod_name=data["pod_name"],
            root_cause=data["root_cause"],
            severity=data["severity"],
            action=action,
            explanation=data["explanation"],
            fix_details=data.get("fix_details", {}),
        )
    except KeyError as e:
        raise ApplicationError(f"Gemini JSON missing required field: {e}")

    activity.logger.info(
        f"Diagnosis: [{diagnosis.severity.upper()}] {diagnosis.root_cause}"
    )
    activity.logger.info(f"Action: {diagnosis.action} — {diagnosis.explanation}")
    return diagnosis
