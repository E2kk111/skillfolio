"""Send a recruiter intake brief to a configured Superlinked SIE endpoint."""

import http.client
import json
import math
from urllib.parse import urlsplit

DEFAULT_MODEL = "Qwen/Qwen3.5-4B"
MAX_RESPONSE_BYTES = 1024 * 1024


class SIEError(ValueError):
    """The configured endpoint did not return a complete draft."""


class SIEClient:
    def __init__(self, base_url, timeout, api_key=None, *, completion_options=None):
        endpoint = urlsplit(base_url)
        if (
            endpoint.scheme not in ("http", "https")
            or not endpoint.hostname
            or endpoint.username is not None
            or endpoint.password is not None
            or endpoint.query
            or endpoint.fragment
        ):
            raise ValueError("Use an HTTP or HTTPS SIE base URL without credentials or query parameters")
        if not math.isfinite(timeout) or timeout <= 0:
            raise ValueError("SIE timeout must be a finite positive number")
        if api_key and endpoint.scheme == "http" and endpoint.hostname not in (
            "localhost", "127.0.0.1", "::1",
        ):
            raise ValueError("Use HTTPS for an authenticated remote SIE endpoint")

        if api_key and any(not 33 <= ord(character) <= 126 for character in api_key):
            raise ValueError("SIE_API_KEY must contain a single token")

        self.host = endpoint.hostname
        self.port = endpoint.port
        self.timeout = timeout
        self.connection_type = (
            http.client.HTTPSConnection if endpoint.scheme == "https" else http.client.HTTPConnection
        )
        prefix = endpoint.path.rstrip("/")
        self.path = prefix + ("/chat/completions" if prefix.endswith("/v1") else "/v1/chat/completions")
        self.completion_options = ({"max_completion_tokens": 1024, "temperature": 0, "presence_penalty": 0}
                                   if completion_options is None else completion_options)
        self.headers = {"Accept": "application/json", "Content-Type": "application/json"}
        if api_key:
            self.headers["Authorization"] = f"Bearer {api_key}"

    def draft(self, model, instructions, notes):
        body = json.dumps({
            **self.completion_options,
            "model": model,
            "messages": [
                {"role": "system", "content": instructions},
                {"role": "user", "content": notes},
            ],
        }).encode("utf-8")
        connection = self.connection_type(self.host, self.port, timeout=self.timeout)
        try:
            connection.request("POST", self.path, body=body, headers=self.headers)
            response = connection.getresponse()
            if response.status != 200:
                raise SIEError(f"SIE returned HTTP {response.status}")
            response_body = response.read(MAX_RESPONSE_BYTES + 1)
        except (OSError, http.client.HTTPException) as error:
            raise SIEError("SIE transport failed or timed out") from error
        finally:
            connection.close()
        if len(response_body) > MAX_RESPONSE_BYTES:
            raise SIEError("SIE response exceeds the supported size")

        try:
            payload = json.loads(response_body)
            choice = payload["choices"][0]
            output = choice["message"]["content"]
        except (UnicodeError, ValueError, KeyError, IndexError, TypeError) as error:
            raise SIEError("SIE response is missing a chat completion") from error
        if choice.get("finish_reason") not in (None, "stop") or choice["message"].get("refusal"):
            raise SIEError("SIE did not finish the requested draft")
        if not isinstance(output, str) or not output.strip():
            raise SIEError("SIE returned an empty draft")

        served_model = payload.get("model", model)
        if not isinstance(served_model, str) or not served_model.strip():
            raise SIEError("SIE returned an invalid model identifier")
        return served_model, output.strip()
