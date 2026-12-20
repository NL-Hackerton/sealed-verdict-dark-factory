# Exposure — Stage 2

A Python standard-library HTTP service with SQLite persistence. It has no third-party runtime
dependencies and needs no network at run time.

## Build and run

From this folder:

```sh
docker build -t exposure-stage-1 .
docker run --rm -p 8080:8080 -e PORT=8080 exposure-stage-1
```

The service listens on `0.0.0.0:$PORT` (default `8080`). `GET /health` returns `200` once it is
ready. `GET /dashboard` serves the operations dashboard page (no token needed to load the page;
the operations token is entered in the page).

State is stored in SQLite at `/data/exposure.db` inside the container. The database directory
can be changed with the `EXPOSURE_DB` environment variable. Keep the container (or mount a
volume at `/data`) across restarts to retain state.
