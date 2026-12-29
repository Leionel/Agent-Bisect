"""Shared reproducible evidence and opt-in, one-shot model transport for Day 5."""

from __future__ import annotations

import hashlib
import http.client
import json
import math
import os
from pathlib import Path
import re
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from agentbisect.sanitize import sanitize_text, scan_for_secrets  # noqa: E402

# Separate request slots; an existing reservation is never sent a second time.
LIMITS = {"t1": (3, 13), "t2": (12, 3), "t4": (10, 1)}


def digest(data):
    return hashlib.sha256(
        json.dumps(data, ensure_ascii=False, sort_keys=True).encode()
    ).hexdigest()


def rate(hits, n):
    if not 0 <= hits <= n:
        raise ValueError("invalid denominator")
    if not n:
        return {"hits": hits, "n": n, "rate": None, "wilson95": None}
    p = hits / n
    z = 1.95996398454
    base = 1 + z * z / n
    mid = (p + z * z / (2 * n)) / base
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / base
    return {
        "hits": hits,
        "n": n,
        "rate": round(p, 5),
        "wilson95": [round(max(0, mid - half), 5), round(min(1, mid + half), 5)],
    }


_SECRET_FIELD = re.compile(r"(?i)(?:[a-z0-9_]+_)?(?:api_?key|password|access_token|secret)")


def _unique_fields(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("duplicate field in serialized history")
    return result


def clean(payload):
    def scrub(obj):
        if isinstance(obj, dict):
            return {
                scrub(str(k)): "<REDACTED>" if isinstance(v, str) and _SECRET_FIELD.fullmatch(str(k))
                else scrub(v)
                for k, v in obj.items()
            }
        if isinstance(obj, (list, tuple)):
            return [scrub(x) for x in obj]
        if not isinstance(obj, str):
            return obj
        # Tool arguments and results may be JSON strings inside the chat payload.
        # Decode before path matching so an escaped newline after a one-letter
        # Python variable cannot be mistaken for a Windows drive prefix.
        if obj.lstrip().startswith(("{", "[")):
            try:
                nested = json.loads(obj, object_pairs_hook=_unique_fields)
            except json.JSONDecodeError:
                pass  # Plain text or incomplete JSON still needs redaction.
            else:
                cleaned = scrub(nested)
                return obj if cleaned == nested else json.dumps(cleaned, ensure_ascii=False)
        obj, _ = sanitize_text(obj, workspace_root=ROOT.parent)
        obj = re.sub(
            r'(?i)(?<![a-z])[a-z]:[\\/][^\s"<>]*|/(?:tmp|private/tmp|mnt|opt|home|Users)/[^\s"<>]*',
            "<LOCAL_PATH>",
            obj,
        )
        return re.sub(
            r'(?i)(["\x27]?(?:[a-z0-9_]+_)?(?:api_?key|password|access_token|secret)["\x27]?\s*[:=]\s*)["\x27][^"\x27\n]+["\x27]',
            r'\1"<REDACTED>"',
            obj,
        )

    payload = scrub(payload)
    if scan_for_secrets(json.dumps(payload, ensure_ascii=False)):
        raise ValueError("secret scan failed")
    return payload


def save(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    txt = json.dumps(clean(data), ensure_ascii=False, indent=2, allow_nan=False) + "\n"
    tmp = path.with_suffix(".partial")
    tmp.write_text(txt, encoding="utf-8", newline="\n")
    tmp.replace(path)


def freeze(path, spec):
    path = Path(path)
    if path.exists():
        if json.loads(path.read_text(encoding="utf-8")) != clean(spec):
            raise ValueError("frozen input differs")
    else:
        save(path, spec)


class PaidRunStopped(RuntimeError):
    pass


class Budget:
    """Single POST per numbered slot. Failed/ambiguous responses spend the slot."""

    def __init__(self, ledger, table, unit):
        count, self.limit = LIMITS[table]
        if not ledger or type(unit) is not int or not 0 <= unit < count:
            raise ValueError("explicit ledger directory and valid unit required")
        self.path = Path(ledger)
        self.path.mkdir(parents=True, exist_ok=True)
        self.prefix = f"{table}-{unit:02d}"
        self.calls = 0
        self.stopped = False

    def chat(self, messages, *, tools=None, tokens=900, json_mode=True):
        from dotenv import dotenv_values

        config = dotenv_values(ROOT / ".env", interpolate=False)
        key = config.get("OPENAI_API_KEY")
        model = config.get("OPENAI_MODEL")
        if (
            not key
            or not model
            or config.get("OPENAI_BASE_URL", "").rstrip("/")
            != "https://api.deepseek.com/v1"
        ):
            raise ValueError("expected a configured DeepSeek endpoint")
        if self.stopped or self.calls >= self.limit or (self.path / "STOP").exists():
            raise PaidRunStopped("run stopped or budget exhausted")
        payload = {
            "model": model,
            "messages": messages,
            "temperature": 0,
            "max_tokens": tokens,
            "stream": False,
            "thinking": {"type": "disabled"},
        }
        if tools:
            payload["tools"] = tools
        if json_mode:
            payload["response_format"] = {"type": "json_object"}
        payload = clean(payload)
        data = json.dumps(payload, ensure_ascii=False).encode()
        if key.encode() in data or len(data) > 450_000:
            raise ValueError("request preflight blocked")
        slot = self.path / f"{self.prefix}-{self.calls:02d}.json"
        receipt = {
            "slot": slot.stem,
            "model": model,
            "sha256": hashlib.sha256(data).hexdigest(),
            "time_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "status": "transport_unknown",
        }
        try:
            with slot.open("x", encoding="utf-8") as fp:
                json.dump(receipt, fp)
                fp.flush()
                os.fsync(fp.fileno())
        except FileExistsError:
            self.stopped = True
            raise PaidRunStopped("already reserved; refusing duplicate") from None
        self.calls += 1
        t = time.perf_counter()
        conn = http.client.HTTPSConnection("api.deepseek.com", timeout=90)
        try:
            conn.request(
                "POST",
                "/v1/chat/completions",
                body=data,
                headers={
                    "Content-Type": "application/json",
                    "Authorization": "Bearer " + key,
                },
            )
            response = conn.getresponse()
            receipt["http_status"] = response.status
            raw = response.read()
            if response.status != 200:
                receipt["status"] = "http_error"
                raise PaidRunStopped(f"HTTP {response.status}")
            doc = json.loads(raw)
            choice = doc["choices"][0]
            receipt.update(
                status="received",
                usage=doc.get("usage", {}),
                finish=choice["finish_reason"],
                provider_model=doc.get("model"),
            )
            return choice["message"]
        except Exception as exc:
            self.stopped = True
            if receipt.get("http_status") in (400, 401, 402, 403, 429):
                (self.path / "STOP").touch()
            receipt["failure_type"] = type(exc).__name__
            raise PaidRunStopped(
                f"{slot.stem}: {receipt['status']} {receipt.get('http_status', '')}"
            ) from None
        finally:
            conn.close()
            receipt["elapsed_s"] = round(time.perf_counter() - t, 3)
            save(slot, receipt)


def parse_answer(message):
    try:
        obj = json.loads(message.get("content", ""))
        if isinstance(obj, dict):
            return obj
    except (TypeError, ValueError):
        pass
    return {}
