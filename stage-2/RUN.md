# Running the Exposure service — Stage 2

Build and start the service in one command:

```sh
docker build -t exposure-stage-2 .
docker run --rm -p 8080:8080 -e PORT=8080 exposure-stage-2
```

The image listens on `PORT` (default `8080`) for the full HTTP surface of
`stage-2.md`: the release/advisory/scan/change/plan API, yanks and freezes,
the `_test` reset, export and import endpoints, `GET /health` and the
`GET /dashboard` page. `GET /health` returns
`200 {"status": "ok"}` once the service is ready.

State lives in `DATA_DIR` (default `/data` inside the container) and is
persisted to a JSON snapshot before every response that could change it, so
every response the service has sent stays true across a restart. `POST
/_test/reset` replaces all state with its body and answers `204`.

Anything the harness needs to do with the running container is done from the
host through its HTTP API; no other setup is required.
