"""HTTP entrypoint for the Exposure service (stage 2)."""
from __future__ import annotations

import json
import logging
import os
import sys
import time
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import unquote, urlsplit

from exposure.dashboard import DASHBOARD_HTML
from exposure.errors import ApiError, validation_failed
from exposure.service import ExposureService
from exposure.store import json_dump
from exposure.validation import ValidationError

MAX_BODY = 256 * 1024 * 1024
MAX_LINE = 65536

LOGGER = logging.getLogger("exposure")
LOGGER.setLevel(os.environ.get("EXPOSURE_LOG_LEVEL", "INFO").upper())
LOGGER.propagate = False
if not LOGGER.handlers:
    _handler = logging.StreamHandler(sys.stderr)
    _handler.setFormatter(logging.Formatter("%(message)s"))
    LOGGER.addHandler(_handler)


def log_event(event: str, **fields) -> None:
    record = {"ts": round(time.time(), 3), "event": event}
    record.update(fields)
    try:
        LOGGER.info(json.dumps(record, separators=(",", ":")))
    except Exception:  # pylint: disable=broad-exception-caught
        LOGGER.info('{"event":"%s"}', event)


def split_path(raw_path: str) -> list[str]:
    return [unquote(part) for part in raw_path.split("/")]


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "Exposure/1"
    service: ExposureService

    def log_message(self, format, *args):  # noqa: A002
        return

    def _bad_chunk(self, message: str) -> ApiError:
        self.close_connection = True
        return validation_failed(message)

    def _read_body(self) -> bytes:
        length = self.headers.get("Content-Length")
        if length is None:
            if (self.headers.get("Transfer-Encoding") or "").lower() == "chunked":
                return self._read_chunked()
            return b""
        if not length or len(length) > 12 or \
                any(char not in "0123456789" for char in length):
            raise validation_failed("invalid Content-Length")
        size = int(length)
        if size > MAX_BODY:
            raise validation_failed("request body is too large")
        data = self.rfile.read(size)
        if len(data) != size:
            raise validation_failed("incomplete request body")
        return data

    def _read_chunked(self) -> bytes:
        chunks = []
        total = 0
        while True:
            line = self.rfile.readline(MAX_LINE + 1)
            if not line:
                raise self._bad_chunk("incomplete chunked body")
            if len(line) > MAX_LINE or not line.endswith(b"\r\n"):
                raise self._bad_chunk("malformed chunked body")
            size_text = line[:-2].split(b";", 1)[0].strip()
            if not size_text or len(size_text) > 16 or \
                    any(byte not in b"0123456789abcdefABCDEF" for byte in size_text):
                raise self._bad_chunk("malformed chunked body")
            size = int(size_text, 16)
            if size == 0:
                trailer_total = 0
                while True:
                    trailer = self.rfile.readline(MAX_LINE + 1)
                    if not trailer:
                        raise self._bad_chunk("incomplete chunked body")
                    if len(trailer) > MAX_LINE or not trailer.endswith(b"\r\n"):
                        raise self._bad_chunk("malformed chunked trailer")
                    trailer_total += len(trailer)
                    if trailer_total > MAX_LINE:
                        raise self._bad_chunk("chunked trailers are too large")
                    if trailer == b"\r\n":
                        break
                    content = trailer[:-2]
                    if b":" not in content:
                        raise self._bad_chunk("malformed chunked trailer")
                    name, value = content.split(b":", 1)
                    if not name or any(byte <= 32 or byte >= 127 for byte in name) or \
                            any(byte < 32 and byte != 9 or byte >= 127 for byte in value):
                        raise self._bad_chunk("malformed chunked trailer")
                break
            total += size
            if total > MAX_BODY:
                raise self._bad_chunk("request body is too large")
            data = self.rfile.read(size)
            if len(data) != size:
                raise self._bad_chunk("incomplete chunked body")
            if self.rfile.read(2) != b"\r\n":
                raise self._bad_chunk("malformed chunked body")
            chunks.append(data)
        return b"".join(chunks)

    def _send_bytes(self, status: int, body: bytes, content_type: str | None) -> None:
        self.send_response(status)
        if status != 204 and content_type is not None:
            self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if body:
            self.wfile.write(body)

    def _send(self, status: int, body: bytes) -> None:
        self._send_bytes(status, body, "application/json")

    def _send_obj(self, status: int, obj) -> None:
        self._send(status, json_dump(obj).encode("utf-8"))

    def _send_error(self, error: ApiError) -> None:
        self._send_obj(error.status, error.body())

    def _caller(self) -> dict:
        header = self.headers.get("Authorization")
        token = None
        if header is not None and header.startswith("Bearer "):
            token = header[7:]
        caller = self.service.authenticate(token)
        if caller is None:
            raise ApiError(401, "unauthenticated", "missing or unknown token")
        return caller

    def _log_request(self, method: str, path: str, status: int, started: float) -> None:
        log_event("request", method=method, path=path, status=status,
                  duration_ms=round((time.monotonic() - started) * 1000, 2))

    def do_GET(self) -> None:  # noqa: N802
        started = time.monotonic()
        path = "/"
        status = 500
        try:
            parsed = urlsplit(self.path)
            path = parsed.path
            parts = split_path(parsed.path)
            if parsed.path == "/health":
                self._send_obj(200, {"status": "ok"})
                status = 200
                return
            if parsed.path == "/dashboard":
                if self.headers.get("X-Dashboard-Fleet") == "1":
                    header = self.headers.get("Authorization")
                    token = (header[7:] if header is not None and header.startswith("Bearer ")
                             else None)
                    self._send_obj(200, self.service.dashboard_fleet(token, parsed.query))
                else:
                    body = DASHBOARD_HTML.encode("utf-8")
                    self._send_bytes(200, body, "text/html; charset=utf-8")
                status = 200
                return
            if parsed.path == "/_test/export":
                self._send_obj(200, self.service.export())
                status = 200
                return
            caller = self._caller()
            if len(parts) == 2 and parts[1] == "exposures":
                status, obj = self.service.list_exposures(caller, parsed.query)
            elif len(parts) == 2 and parts[1] == "summary":
                status, obj = self.service.summary(caller)
            elif len(parts) == 3 and parts[1] == "advisories" and parts[2]:
                status, obj = self.service.get_advisory(caller, parts[2])
            elif len(parts) == 3 and parts[1] == "deployments" and parts[2]:
                status, obj = self.service.get_deployment(caller, parts[2])
            else:
                raise ApiError(404, "not_found", "unknown path")
            self._send_obj(status, obj)
        except ApiError as error:
            status = error.status
            self._send_error(error)
        except ValidationError as error:
            status = 422
            self._send_error(validation_failed(str(error)))
        except (BrokenPipeError, ConnectionResetError):
            return
        except Exception:  # pylint: disable=broad-exception-caught
            status = 500
            LOGGER.error(json.dumps({"event": "internal_error", "method": "GET",
                                     "path": path, "trace": traceback.format_exc()[-2000:]}))
            self._send_error(ApiError(500, "internal_error", "internal error"))
        finally:
            self._log_request("GET", path, status, started)

    def do_POST(self) -> None:  # noqa: N802
        started = time.monotonic()
        path = "/"
        status = 500
        try:
            parsed = urlsplit(self.path)
            path = parsed.path
            parts = split_path(parsed.path)
            raw = self._read_body()
            if parsed.path == "/_test/reset":
                self.service.reset(raw)
                self._send_bytes(204, b"", None)
                status = 204
                return
            if parsed.path == "/_test/import":
                self.service.import_state(raw)
                self._send_bytes(204, b"", None)
                status = 204
                return
            caller = self._caller()
            idem = self.headers.get("Idempotency-Key")
            if len(parts) == 2 and parts[1] == "tokens":
                status, text = self.service.post_tokens(caller, raw, idem, parsed.path)
            elif len(parts) == 2 and parts[1] == "releases":
                status, text = self.service.post_releases(caller, raw, idem, parsed.path)
            elif len(parts) == 2 and parts[1] == "advisories":
                status, text = self.service.post_advisories(caller, raw, idem, parsed.path)
            elif len(parts) == 4 and parts[1] == "advisories" and parts[2] and \
                    parts[3] == "exploited":
                status, text = self.service.post_advisory_exploited(
                    caller, parts[2], raw, idem, parsed.path)
            elif len(parts) == 4 and parts[1] == "deployments" and parts[2] and \
                    parts[3] == "scans":
                status, text = self.service.post_scan(caller, parts[2], raw, idem, parsed.path)
            elif len(parts) == 4 and parts[1] == "deployments" and parts[2] and \
                    parts[3] == "changes":
                status, text = self.service.post_change(caller, parts[2], raw, idem, parsed.path)
            elif len(parts) == 2 and parts[1] == "plans":
                status, text = self.service.post_plans(caller, raw, idem, parsed.path)
            elif len(parts) == 2 and parts[1] == "yanks":
                status, text = self.service.post_yanks(caller, raw, idem, parsed.path)
            elif len(parts) == 2 and parts[1] == "freezes":
                status, text = self.service.post_freezes(caller, raw, idem, parsed.path)
            else:
                raise ApiError(404, "not_found", "unknown path")
            self._send(status, text.encode("utf-8"))
        except ApiError as error:
            status = error.status
            self._send_error(error)
        except ValidationError as error:
            status = 422
            self._send_error(validation_failed(str(error)))
        except (BrokenPipeError, ConnectionResetError):
            return
        except Exception:  # pylint: disable=broad-exception-caught
            status = 500
            LOGGER.error(json.dumps({"event": "internal_error", "method": "POST",
                                     "path": path, "trace": traceback.format_exc()[-2000:]}))
            self._send_error(ApiError(500, "internal_error", "internal error"))
        finally:
            self._log_request("POST", path, status, started)

    def do_PUT(self) -> None:  # noqa: N802
        self._method_not_found()

    def do_DELETE(self) -> None:  # noqa: N802
        self._method_not_found()

    def do_PATCH(self) -> None:  # noqa: N802
        self._method_not_found()

    def _method_not_found(self) -> None:
        try:
            self._read_body()
            self._caller()
            raise ApiError(404, "not_found", "unknown path")
        except ApiError as error:
            self._send_error(error)
        except ValidationError as error:
            self._send_error(validation_failed(str(error)))
        except Exception:  # pylint: disable=broad-exception-caught
            self._send_error(ApiError(404, "not_found", "unknown path"))


class Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True
    request_queue_size = 128


def main() -> None:
    port = int(os.environ.get("PORT", "8080"))
    db_path = os.environ.get("EXPOSURE_DB", "/data/exposure.db")
    service = ExposureService(db_path)
    Handler.service = service
    server = Server(("0.0.0.0", port), Handler)
    log_event("service_started", port=port)
    try:
        server.serve_forever(poll_interval=0.2)
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
        service.store.close()


if __name__ == "__main__":
    main()
