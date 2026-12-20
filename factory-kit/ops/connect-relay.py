#!/usr/bin/env python3
"""Minimal HTTP CONNECT relay for seats whose host cannot reach a model API directly.

Run it on a host that can reach the API, bound to loopback only, and reach it through
an SSH local forward:

    remote$ python3 connect-relay.py --port 18888
    local$  ssh -N -L 18888:127.0.0.1:18888 <remote>
    seat:   HTTPS_PROXY=http://127.0.0.1:18888

The relay only splices bytes after CONNECT; TLS is end-to-end between the seat and the
API, so the relay never sees request bodies or credentials. Plain-HTTP proxying is not
supported. --allow restricts the CONNECT targets (host:port, repeatable); default is any.
"""
import argparse
import asyncio
import sys


async def pipe(reader, writer):
    try:
        while True:
            data = await reader.read(65536)
            if not data:
                break
            writer.write(data)
            await writer.drain()
    except (ConnectionError, asyncio.CancelledError):
        pass
    finally:
        try:
            writer.close()
        except Exception:
            pass


async def handle(reader, writer, allow):
    try:
        head = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), timeout=30)
    except Exception:
        writer.close()
        return
    line = head.split(b"\r\n", 1)[0].decode("latin-1")
    parts = line.split()
    if len(parts) != 3 or parts[0] != "CONNECT":
        writer.write(b"HTTP/1.1 405 Method Not Allowed\r\nContent-Length: 0\r\n\r\n")
        await writer.drain()
        writer.close()
        return
    target = parts[1]
    host, _, port = target.rpartition(":")
    if allow and target not in allow:
        writer.write(b"HTTP/1.1 403 Forbidden\r\nContent-Length: 0\r\n\r\n")
        await writer.drain()
        writer.close()
        return
    try:
        up_r, up_w = await asyncio.wait_for(asyncio.open_connection(host, int(port)), timeout=20)
    except Exception:
        writer.write(b"HTTP/1.1 502 Bad Gateway\r\nContent-Length: 0\r\n\r\n")
        await writer.drain()
        writer.close()
        return
    writer.write(b"HTTP/1.1 200 Connection Established\r\n\r\n")
    await writer.drain()
    await asyncio.gather(pipe(reader, up_w), pipe(up_r, writer))


async def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=18888)
    ap.add_argument("--allow", action="append", default=[])
    a = ap.parse_args()
    allow = set(a.allow)
    srv = await asyncio.start_server(lambda r, w: handle(r, w, allow), a.host, a.port)
    print(f"connect-relay listening on {a.host}:{a.port} allow={sorted(allow) or 'any'}", flush=True)
    async with srv:
        await srv.serve_forever()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        sys.exit(0)
