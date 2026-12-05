# mobile-qa-agent

Write Android tests in plain English. An AI agent reads the screen, chooses the next tap or typed text, runs it over ADB, and repeats until the test passes or fails. Each run produces an HTML report with screenshots, the model's reasoning and a screen recording. Once a test passes, the next run replays the recorded steps with almost no AI calls.

```
YAML test ──► runner ──► device (local emulator or Genymotion cloud)
                 │
                 └─► loop: screenshot + UI tree ─► LLM ─► one JSON action ─► adb ─► wait for the screen to settle
                         └─ every step saved to runs/<time>_<test>/step_NN/ ─► report.html + results.json
```

## Setup

You need Python 3.11+, Git, Android SDK Platform-Tools (`adb`), and an Android emulator (Android Studio > Device Manager > Pixel, API 34+).

```bash
python -m venv .venv
# Windows: .venv\Scripts\activate     macOS/Linux: source .venv/bin/activate
pip install -e ".[cloud]"      # ".[cloud]" also installs gmsaas for Genymotion
cp .env.example .env           # then fill in your own values. Never commit .env.
```

`.env` keys:

| Key | Meaning |
|---|---|
| `LLM_PROVIDER` | `anthropic` (the only provider implemented so far; others plug into `mqa.llm.Provider`) |
| `LLM_API_KEY` | Your API key |
| `LLM_MODEL` | A vision model, e.g. `claude-opus-5-5`. `claude-haiku-5-5` costs much less per step. |
| `LLM_EFFORT` | Optional: `low`, `medium` or `high`. Leave empty to use the model's default. |
| `GENYMOTION_API_TOKEN` | Genymotion SaaS API token (needed for cloud runs only) |
| `GENYMOTION_RECIPE` | Recipe name or UUID, e.g. a Pixel on Android 14 (`gmsaas recipes list`) |
| `DEVICE_MODE` | `local` (emulator/USB) or `genymotion` |
| `DEVICE_SERIAL` | Optional: which local device to use when several are connected |

If `adb` is not on your PATH, mqa also looks in `ANDROID_HOME` and the default Android Studio SDK folder.

## Check each part

```bash
mqa device-check                 # lists devices, prints screen size, saves runs/check.png
mqa screen                       # prints the element list the LLM sees for the current screen
mqa llm-check                    # sends one live screenshot to the LLM and prints the Action
mqa llm-check --image runs/check.png --goal "Open Settings"
pytest -q                        # unit tests (no device or API key needed)
```

## Writing tests

```yaml
# examples/tests/login.yaml
name: login
app: { apk: ../apps/app.apk, package: com.example.app }   # both optional; apk is relative to this file
steps: "Log in with email test@example.com and password Test1234!, then check the Home screen shows 'Welcome'"
max_steps: 25
clear_data: true      # optional: wipe app data first so each run starts logged out
```

**Credentials:** write `${NAME}` in `steps` (for example `${WIRKY_TEST_PASSWORD}`) and set `NAME` in `.env` or the environment. The real value is used on the device and sent to the LLM, but reports, `results.json`, console output and replay files keep the `${NAME}` placeholder. A missing variable stops the run with a clear error. The built-in `${MQA_RUN_ID}` is unique for each `mqa run`, which is useful for sign-up tests (`qa.${MQA_RUN_ID}@example.com`).

**Test order:** files in a folder run in alphabetical order on the same device, so a suite whose tests depend on each other can use number prefixes (see [suites/wirky-connect](suites/wirky-connect), which starts with a `00_setup_clean_state` test).

Write the checks into `steps`. The agent returns `done` only when everything you asked for is visible, and `fail` when something is missing or the app shows an error. See [examples/login.example.yaml](examples/login.example.yaml) for a template.

## Running

```bash
mqa run examples/tests                 # a folder, or a single .yaml file
mqa -v run examples/tests              # also log tokens per LLM call
mqa run examples/tests --no-replay     # ignore replay scripts and use the AI for every step
mqa run examples/tests --device-mode genymotion --max-minutes 10
```

The command prints a summary table and exits with code 1 if any test fails. Each test gets a folder `runs/<timestamp>_<name>/` with:

- `report.html`: verdict, every step's screenshot, action and reason, replay vs AI, duration, tokens and estimated cost, plus the video
- `results.json`: the same data, for scripts
- `recording.mp4`: the screen recording (Android limits one recording to 3 minutes)
- `step_NN/screenshot.png`, `elements.txt`, `action.json`

### Dashboard (test management)

```bash
pip install -e ".[dashboard]"
mqa dashboard                 # opens http://localhost:8000/ ; data is kept in mqa_data/
```

A local web app for managing and running tests without editing YAML:

- **Projects:** one per app, with its package name, description and documentation (Markdown notes: test accounts, environments, known issues).
- **APKs:** upload each build. The package, version and minimum SDK are read from the APK, every version is kept, and you choose which one a run installs.
- **Test cases:** title, preconditions, numbered steps, expected result, priority, tags, max steps, "start fresh" (wipe app data), and notes. You can reorder, duplicate and import them; import accepts an existing YAML folder such as `suites/wirky-connect`, as test cases plus a suite in the same order. The edit page shows exactly what the AI receives.
- **Suites:** an ordered set of test cases that runs on one device.
- **Runs:** pick a suite, all tests, or one test, then an APK, a device (local or Genymotion, with a time limit) and replay on or off. The run page is the live view with a Cancel button. The project's Runs tab keeps the history: status, pass count, time, AI cost, and per-test reports.

Runs go through a queue, one at a time. They use the same engine and `.env` as `mqa run`, so `${MQA_TEST_EMAIL}`-style placeholders and replay files work the same way. The dashboard has no login and listens only on `127.0.0.1`.

### Live page

```bash
mqa run suites/wirky-connect --live                                 # opens http://localhost:8765/
mqa run suites/wirky-connect --live --device-mode genymotion --live-interval 2
```

`--live` opens a web page that follows the run as it happens:

- the device screen, refreshed about once a second over ADB (the same for a local emulator and a Genymotion phone)
- the test list with each test's status, steps, time, cost, and a link to its report when it ends
- every step of the selected test, with the AI's reasoning
- totals, and for Genymotion the cloud time left before `--max-minutes` stops the phone

The page stays open after the run until you press Ctrl+C. It only listens on `127.0.0.1`. `--live-host 0.0.0.0` shares it on your network, with no login, so use that only on networks you trust. On a cloud device each frame is a full screenshot sent over the internet; raise `--live-interval` if the connection is slow.

### How the agent decides

On each step the agent sends one screenshot, downscaled to 1024 px on the long side, together with a numbered list of up to 150 visible elements. The model replies with one JSON action: `tap`, `type`, `swipe`, `back`, `wait`, `done` or `fail`. It should tap by element index. When it gives x,y coordinates instead, they are scaled back to real screen pixels. Invalid JSON is retried once with the error message.

The agent stops when one of these happens:

- the model returns `done` or `fail`
- the run reaches `max_steps`
- the screen stays the same after 3 actions in a row, which counts as `fail`

The model may dismiss permission dialogs and other popups that block the goal.

### Record and replay

After a test passes, mqa writes `<test>.replay.yaml` next to the test file. For each action it records a stable element signature (resource-id, text, content-desc, class) and the screen it expected. On the next run those steps execute without calling the LLM: each element is found by its signature in the current UI dump and tapped at its current center. After the recorded steps, one AI call confirms the goal, so a replayed run costs about one LLM call.

The AI takes over from that step on when an element can't be found or the screen looks different. This is the self-healing path, and the replay file is updated the next time the test passes. The report tags each step as `REPLAY` or `AI`. Changing a test's `steps` text invalidates its replay file. You can also delete the file to force a full AI run.

## Genymotion cloud devices

With `DEVICE_MODE=genymotion` (or `--device-mode genymotion`), `mqa run` does the following:

1. It authenticates gmsaas through the `GENYMOTION_API_TOKEN` environment variable, so the token never appears on a command line.
2. It starts an instance from `GENYMOTION_RECIPE` and connects it to local ADB with `gmsaas instances adbconnect`.
3. It runs the tests.
4. It always stops the instance in a `finally` block, which also runs on errors and Ctrl+C.

There are two safety limits. `--max-minutes` (default 15) is a local timer that stops the instance. gmsaas `--max-run-duration` is set to the same value plus 1 minute and stops the instance on the server even if your machine dies. At the end of the run, mqa prints the device minutes used.

```bash
mqa cloud-list        # list instances on your account
mqa cloud-stop-all    # emergency stop: stops EVERY running instance on the account
```

Genymotion bills while a device runs. After each session, check the web console for anything left running.

## CI (GitHub Actions)

[.github/workflows/mobile-qa.yml](.github/workflows/mobile-qa.yml) has two jobs:

- `unit-tests` runs `pytest` on every push and pull request. It is free.
- `device-tests` runs only when started by hand (**Actions > mobile-qa > Run workflow**), because it uses paid Genymotion minutes and LLM calls. It downloads the APK from a GitHub Release, starts a Genymotion device, runs the chosen suite (default `suites/wirky-connect`) and uploads `runs/` as the `mqa-runs-<n>` artifact, kept for 14 days. Inputs: `suite`, `apk_release` (release tag, default `wirky-connect-apk`; leave empty for suites that need no APK) and `max_minutes` (default 40; the job itself times out after 60 minutes).

**The APK:** it is too large for git, so publish it once as a release asset. Go to **GitHub > Releases > Draft a new release**, create the tag `wirky-connect-apk`, attach the `.apk` (exactly one), and publish. To update it, delete the old asset and upload the new one. Release assets are visible to anyone who can see the repo.

Add these in **GitHub > repo Settings > Secrets and variables > Actions > New repository secret**:

| Secret | Example |
|---|---|
| `LLM_PROVIDER` | `anthropic` |
| `LLM_API_KEY` | a separate key for CI, with its own spending limit |
| `LLM_MODEL` | `claude-haiku-5-5` |
| `GENYMOTION_API_TOKEN` | your token |
| `GENYMOTION_RECIPE` | recipe name or UUID (`gmsaas recipes list`) |
| `MQA_TEST_EMAIL` | the dedicated test account (never admin) |
| `MQA_TEST_PASSWORD` | its password |

Reports contain screenshots, and screenshots can show the test account's email. Anyone who can see the repo's Actions can download them. Replay files that CI writes are not committed back, so commit the `*.replay.yaml` files from your local passing runs if you want CI to replay too.

## Cost control

- Develop on the free local emulator, and use Genymotion only to test cloud runs.
- Replay is the biggest saving: a passing test re-runs with about one LLM call.
- A cheaper model (for example `claude-haiku-5-5`) and `LLM_EFFORT=low` cut the cost of each step.
- Keep `max_steps` and `--max-minutes` low, and set spending limits in each provider's console.

## Troubleshooting

| Problem | Fix |
|---|---|
| `adb not found` | Add the platform-tools folder to PATH (or set `ANDROID_HOME`), then restart the terminal |
| Device `offline` / `unauthorized` | Wait for boot, or run `adb kill-server` then `adb start-server` |
| `uiautomator dump failed` | The screen is animating or secure. mqa retries, then falls back to screenshot-only mode |
| Model taps the wrong place | Check the coordinates with `mqa screen`; element centers are shown in LLM-image pixels |
| Typed text is wrong | `adb input text` handles ASCII only; special characters are escaped in `device.escape_input_text` |
| Genymotion device left running | `mqa cloud-stop-all`, then check the web console |
| App shows connection errors, but the PC is online | The emulator lost DNS, which often happens after the PC changes network. In `adb shell ping -c1 google.com`, "unknown host" confirms it. Restart the emulator with the current network's DNS server: `emulator -avd <name> -dns-server <dns ip>`. Public DNS such as 8.8.8.8 may be blocked on corporate or hotspot networks. |
| AI calls time out | mqa retries network errors for about 75 s before failing that test. On an unstable connection, use a wired or different network. |

## Layout

```
src/mqa/
  config.py   settings from .env (clear errors for missing keys)
  device.py   ADB wrapper: tap/type/swipe/screenshot/ui_dump/recording
  screen.py   UI XML -> compact element list; screenshot downscaling + coordinate mapping
  llm.py      Action model, system prompt, provider interface, Anthropic provider, cost estimate
  agent.py    the observe -> decide -> act -> settle loop
  replay.py   record/replay scripts with element signatures
  runner.py   device acquisition (local / cloud), app setup, replay bookkeeping
  report.py   report.html + results.json
  cloud.py    Genymotion via gmsaas
  cli.py      `mqa` commands
```
