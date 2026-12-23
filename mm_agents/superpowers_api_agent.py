"""Public thin HTTP client for Super Powers AI Mac + Neon (OSWorld v1 & v2.1).

Contains ZERO prompts, weights, or proprietary orchestration logic — all
intelligence runs privately behind SUPERS_OSWORLD_API_URL.
"""
import base64
import os
import uuid
from typing import Any, Dict, List, Optional, Tuple
import requests


class SuperPowersAPIAgent:
    """Standard OSWorld mm_agents client forwarding observations to a private SuperPowers API."""

    def __init__(
        self,
        api_url: Optional[str] = None,
        api_key: Optional[str] = None,
        benchmark: str = "v1",
        max_steps: int = 65,
        action_space: str = "pyautogui",
        observation_type: str = "screenshot",
        timeout: int = 120,
    ):
        self.api_url = (api_url or os.environ.get("SUPERS_OSWORLD_API_URL", "http://127.0.0.1:8787")).rstrip("/")
        self.api_key = api_key or os.environ.get("SUPERS_OSWORLD_API_KEY", "")
        self.benchmark = benchmark
        self.max_steps = max_steps
        self.action_space = action_space
        self.observation_type = observation_type
        self.timeout = timeout
        self.session_id = str(uuid.uuid4())
        self.last_bash_result: Optional[Dict[str, Any]] = None

    def _headers(self) -> Dict[str, str]:
        h = {"Content-Type": "application/json"}
        if self.api_key:
            h["Authorization"] = f"Bearer {self.api_key}"
        return h

    def reset(self, _logger=None) -> None:
        try:
            requests.post(
                f"{self.api_url}/v1/osworld/reset",
                json={"session_id": self.session_id},
                headers=self._headers(),
                timeout=15,
            )
        except Exception:
            pass
        self.session_id = str(uuid.uuid4())
        self.last_bash_result = None

    def predict(
        self,
        instruction: str,
        obs: Dict[str, Any],
        guest_bash_fn=None,
        guest_date: str = "",
    ) -> Tuple[str, List[str]]:
        screenshot_bytes = obs.get("screenshot")
        screenshot_b64 = base64.b64encode(screenshot_bytes).decode() if screenshot_bytes else ""

        payload = {
            "session_id": self.session_id,
            "benchmark": self.benchmark,
            "instruction": instruction,
            "screenshot_b64": screenshot_b64,
            "last_bash_result": self.last_bash_result,
            "max_steps": self.max_steps,
            "guest_date": guest_date,
        }
        resp = requests.post(
            f"{self.api_url}/v1/osworld/step",
            json=payload,
            headers=self._headers(),
            timeout=self.timeout,
        )
        resp.raise_for_status()
        data = resp.json()

        atype = str(data.get("action_type", "gui")).strip().lower()
        action = str(data.get("action", "")).strip()
        thought = str(data.get("thought", ""))
        self.last_bash_result = None

        if atype == "done" or action.upper() == "DONE":
            return thought, ["DONE"]
        if atype == "fail" or action.upper() == "FAIL":
            return thought, ["FAIL"]
        if atype == "wait" or action.upper() == "WAIT":
            return thought, ["WAIT"]
        if atype == "bash" and guest_bash_fn is not None:
            res = guest_bash_fn(action)
            self.last_bash_result = {
                "returncode": res.get("returncode", 0),
                "stdout": (res.get("output") or res.get("stdout") or "")[:8000],
                "stderr": (res.get("error") or res.get("stderr") or "")[:4000],
            }
            return thought, ["WAIT"]
        return thought, [action]
