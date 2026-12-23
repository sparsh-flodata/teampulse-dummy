# Talent model service

Runs the ML team's scoring package next to TeamPulse, in its own container, so its libraries and memory use can't affect
the app. Without it TeamPulse uses a simple placeholder formula and says so on the page.

The package must offer two functions that take and return dictionaries, as described in `docs/TALENT_MODEL_CONTRACT.md`:

```python
def rate_employees(request: dict) -> dict: ...
def match_project(request: dict) -> dict: ...
```

## Add the package

1. Put it in `talent_model/package/`: either the `.whl` file(s), or the source folder plus a `requirements.txt` if it needs
   libraries. Git ignores this folder.
2. In `.env`, set the name you would `import`:

   ```
   TALENT_MODEL_PACKAGE=their_package
   TALENT_MODEL_TOKEN=a-long-random-string
   ```
3. Start both:

   ```
   docker compose -f compose.yaml -f compose.talent.yaml up -d --build
   ```
4. Open the talent page. The model version shown there should no longer be `placeholder-1`.

The service has no published port and no internet access while it runs; only the TeamPulse app can reach it.

## New model version

Replace the files in `package/`, run step 3 again, and make sure the package returns a new `model_version`. TeamPulse
notices within five minutes and scores people again when someone next opens them.

## Settings of the app

| Variable | Meaning |
|---|---|
| `TALENT_MODEL_URL` | Address of the service. `compose.talent.yaml` sets it. Empty means the placeholder |
| `TALENT_MODEL_TOKEN` | Shared secret between the app and the service. Optional |
| `TALENT_MODEL_TIMEOUT` | Seconds to wait for an answer, 120 by default |

If something is wrong, `docker compose -f compose.yaml -f compose.talent.yaml logs talent-model` shows why it did not
start, and the app's log names the fields of an answer that broke the contract.
