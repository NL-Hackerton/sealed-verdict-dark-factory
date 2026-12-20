"""HTTP entrypoint for the Exposure service."""
from __future__ import annotations

import json
import os
import sys
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qsl, unquote, urlsplit

from exposure.errors import ApiError, validation_failed
from exposure.service import ExposureService
from exposure.store import json_dump
from exposure.validation import ValidationError

MAX_BODY = 256 * 1024 * 1024


def split_path(raw_path: str) -> list[str]:
    return [unquote(part) for part in raw_path.split("/")]


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "Exposure/1"
    service: ExposureService

    def log_message(self, format, *args):  # noqa: A002
        return

    def _read_body(self) -> bytes:
        length = self.headers.get("Content-Length")
        if length is None:
            if (self.headers.get("Transfer-Encoding") or "").lower() == "chunked":
                return self._read_chunked()
            return b""
        try:
            size = int(length)
        except ValueError:
            raise validation_failed("invalid Content-Length") from None
        if size < 0 or size > MAX_BODY:
            raise validation_failed("request body is too large")
        return self.rfile.read(size)

    def _read_chunked(self) -> bytes:
        chunks = []
        total = 0
        while True:
            line = self.rfile.readline(65536)
            if not line:
                raise validation_failed("incomplete chunked body")
            try:
                size = int(line.split(b";", 1)[0].strip(), 16)
            except ValueError:
                raise validation_failed("malformed chunked body") from None
            if size == 0:
                while True:
                    trailer = self.rfile.readline(65536)
                    if trailer in (b"\r\n", b"\n", b""):
                        break
                break
            total += size
            if total > MAX_BODY:
                raise validation_failed("request body is too large")
            data = self.rfile.read(size)
            if len(data) != size:
                raise validation_failed("incomplete chunked body")
            chunks.append(data)
            self.rfile.read(2)
        return b"".join(chunks)

    def _send(self, status: int, body: bytes) -> None:
        self.send_response(status)
        if status != 204:
            self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if body:
            self.wfile.write(body)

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

    def do_GET(self) -> None:  # noqa: N802
        try:
            parsed = urlsplit(self.path)
            parts = split_path(parsed.path)
            if parsed.path == "/health":
                self._send_obj(200, {"status": "ok"})
                return
            if parsed.path == "/_test/export":
                self._send_obj(200, self.service.export())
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
            self._send_error(error)
        except ValidationError as error:
            self._send_error(validation_failed(str(error)))
        except (BrokenPipeError, ConnectionResetError):
            return
        except Exception:  # pylint: disable=broad-exception-caught
            traceback.print_exc(file=sys.stderr)
            self._send_error(ApiError(500, "internal_error", "internal error"))

    def do_POST(self) -> None:  # noqa: N802
        try:
            parsed = urlsplit(self.path)
            parts = split_path(parsed.path)
            raw = self._read_body()
            if parsed.path == "/_test/reset":
                self.service.reset(raw)
                self._send(204, b"")
                return
            if parsed.path == "/_test/import":
                self.service.import_state(raw)
                self._send(204, b"")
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
            else:
                raise ApiError(404, "not_found", "unknown path")
            self._send(status, text.encode("utf-8"))
        except ApiError as error:
            self._send_error(error)
        except ValidationError as error:
            self._send_error(validation_failed(str(error)))
        except (BrokenPipeError, ConnectionResetError):
            return
        except Exception:  # pylint: disable=broad-exception-caught
            traceback.print_exc(file=sys.stderr)
            self._send_error(ApiError(500, "internal_error", "internal error"))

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
    try:
        server.serve_forever(poll_interval=0.2)
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
        service.store.close()


if __name__ == "__main__":
    main()
