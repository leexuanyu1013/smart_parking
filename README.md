# Smart IoT Parking Occupancy and Management System

A four-bay smart parking project built around a Python/Flask web application, SQLite session storage, Random Forest occupancy forecasting, and an ESP32-based hardware interface. The repository also includes scripts for generating and comparing AI models.

> **Project status:** This README documents the original application baseline at commit `ac975814cc6630d05f7e8795e8173735f8e6e621`, together with the documentation, dependency, and automated testing additions made during Phases 2 and 3A–3D.2, 3D.4 and 3E. Hardware firmware is maintained separately by a teammate and is not currently included in this repository. Verify the local configuration before connecting physical hardware or exposing the application to a network.

## Features represented in the repository

- Four parking-bay occupancy state in the application.
- Driver-facing and administrator-facing web interfaces (the tracked HTML template currently includes `templates/admin_dashboard.html`; other pages may be rendered from Python strings).
- Flask routes and application logic in `parking_system.py`.
- Waitress entry point in `serve_waitress.py`.
- SQLite storage for parking sessions and AI prediction records. The database file is created locally at runtime and is intentionally not tracked.
- Vehicle identifiers such as `CAR001`–`CAR004` represented by QR codes in the demonstration workflow. The QR code identifies the vehicle; it is not a session-specific payment token.
- Optional serial communication with an ESP32.
- Blynk integration through an environment-provided token.
- A 30-minute occupancy forecast using a Random Forest regressor and classifier.

Some functions depend on local configuration, a running ESP32, Blynk setup, or external tunnel software. The presence of source code does not mean those integrations have been verified on every machine.

## Repository structure

```text
smart_parking/
├── parking_system.py
├── serve_waitress.py
├── train_ai.py
├── generate_synthetic_train_ai.py
├── compare_parking_ai_models.py
├── parking_model.pkl
├── parking_model_synthetic.pkl
├── dataset.csv
├── synthetic_parking_4bay.csv
├── parking_history.csv
├── generate_cert.py
├── templates/
│   └── admin_dashboard.html
├── requirements.txt
├── tests/
│   ├── test_baseline.py
│   ├── test_occupancy_history.py
│   ├── test_forecast_evaluation.py
│   ├── test_billing_modes.py
│   ├── test_ai_demo.py
│   ├── test_visualisation.py
│   ├── test_parking_workflow.py
│   ├── test_concurrency.py
│   ├── test_recovery.py
│   ├── test_api_security.py
│   ├── test_admin_authentication.py
│   ├── test_driver_pin.py
│   └── test_session_validation.py
└── README.md
```
The `tests/` directory contains the automated baseline and parking transaction workflow tests added during Phase 2. The `firmware/` directory is a planned location for the teammate-maintained ESP32 `.ino` file and is not currently included. The synthetic four-bay dataset is tracked in the original repository and can be regenerated locally by `generate_synthetic_train_ai.py`. Phase 3A–3C adds concurrency, recovery and API/administrative feedback tests. Phase 3D.1 adds admin authentication tests.

Local databases, certificates/private keys, virtual environments, startup scripts, and backup copies are excluded by `.gitignore`.

## Software requirements

- Windows 10/11 (commands below use PowerShell)
- Python 3.12 recommended for the currently tested environment
- Git
- The Python packages listed in `requirements.txt`
- Optional for hardware operation: ESP32 firmware, USB serial connection, and the matching hardware/sensor setup
- Optional for remote demonstration: Cloudflare Tunnel or another correctly configured reverse proxy

The current tested environment used Python `3.12.10` and the pinned package versions in `requirements.txt`. Both saved model bundles were successfully loaded and produced predictions with scikit-learn `1.10.0` in that environment. This is a compatibility check, not a real-world model-accuracy validation.

## Installation (Windows PowerShell)

Clone the repository and enter its directory:

```powershell
git clone https://github.com/leexuanyu1013/smart_parking.git
cd smart_parking
```

Create and activate a virtual environment:

```powershell
py -3.12 -m venv venv
.\venv\Scripts\Activate.ps1
```

Install the pinned dependencies:

```powershell
python -m pip install --upgrade pip
python -m pip install -r .\requirements.txt
python -m pip check
```

If PowerShell blocks activation, you can call the virtual-environment interpreter directly without activating it:

```powershell
.\venv\Scripts\python.exe -m pip install -r .\requirements.txt
```

## Configuration and secrets

Set configuration values in the process environment. Do not commit passwords, API tokens, Flask secret keys, private keys, or local `.env` files.

Example for the current PowerShell session (replace the placeholders locally; do not paste real values into source code or issue reports):

```powershell
$env:ADMIN_PASSWORD = "<set-a-strong-admin-password>"
$env:FLASK_SECRET_KEY = "<set-a-long-random-secret>"
$env:BLYNK_TOKEN = "<set-your-blynk-device-token>"
```

`FLASK_SECRET_KEY` should be a long, unpredictable value and must remain stable across restarts when persistent browser sessions are required. Rotate any token or credential that may have been exposed. The repository's `.gitignore` excludes local `start.ps1`, `.env` files, certificate files, private keys, and SQLite database files; still check that secrets have never been committed before publishing changes.

### Session and API validation (Phases 3D.4 and 3E)

The scanner remains a supervised ANPR demonstration with no extra login or PIN. Keep it on a trusted, isolated demo network. Anyone who can reach the scanner can initiate entry or checkout. Keep the unguarded scanner off public tunnels. Phase 6A gates the whole simulation with a temporary invitation. Every invited browser can use the scanner. Do not connect physical gates to this demo.

- Dashboard polling no longer refreshes permanent cookies. Reloading My Parking checks the live ticket before resuming a pass. Existing admin and driver time limits apply.
- Simulated vehicles use CAR001 through CAR004. Session IDs must be positive SQLite integers. Small form and JSON submissions are capped at 64 KiB. The camera decodes QR codes locally.
- Responses prevent caching, framing and MIME sniffing and limit referrers to the same origin. Open pages directly, outside an iframe.
- Run the validation commands below. The suite includes a three-browser simulated transaction and checks that clearance revokes driver access. For a manual check use separate administrator, scanner and driver browsers. Scan entry, assign the bay, reveal and enter the driver PIN, scan exit, pay and clear the exit. Confirm the bay is free and the pass no longer opens. No database or dependency change from Phase 3D.2.

### Driver tickets (Phase 3D.2)

1. Stop the server and back up parking.db (including any WAL and SHM files) before upgrading. Startup adds driver_passes and a cleanup trigger. Existing parking records are retained. Use a stable, private FLASK_SECRET_KEY across restarts. Changing it requires replacing previously issued PINs.
2. Scan the same vehicle QR at entry and exit as before. An entry creates a random ticket seed. In Admin Dashboard, scroll to the parking_sessions table, locate the open session and choose **Driver PIN** beside the vehicle. Choose **Reveal once** and privately give the six digits to that driver. The dialog closes after 30 seconds or when hidden. Existing open sessions can also be issued a ticket. **Replace PIN** revokes the previous PIN and all grants for this session. Confirm the driver's identity before replacing.
3. In a separate driver browser or private window open /my-parking. Enter the plate ID and PIN (including leading zeroes). Keep the admin browser private. One driver pass is active per browser session. Use **Lock pass** before handing over the device. Authorization lasts up to 30 minutes. Unlock again with the current PIN if the session remains open. Admin login/logout clears grants in the same browser.
4. Scan at exit to prepare checkout. Pay Now is simulated and requires a matching authorized session. After physical or simulated clearance, or cancellation, access ends. The public deck still shows occupancy without vehicle IDs.

Five consecutive failed six-digit attempts block new PIN verification for that ticket for five minutes, across browsers. Successful verification resets the count. The PIN stays out of dashboard polling, URLs and SQLite plaintext. The verifier uses a server-keyed HMAC. Keep the server key separate from database backups. Browser grants are signed cookies. Locking clears the current browser grant, but to invalidate a copied cookie use Replace PIN. Only use on a trusted demo setup. Scanner authorization is still pending.

### Administrator login protection (Phase 3D.1)

- Five failed password attempts from the same client IP within a five-minute window trigger a five-minute cooldown. The fifth failure and subsequent attempts during the cooldown return HTTP 429 with a `Retry-After` header; even a correct password must wait. Four earlier failures return HTTP 401. A successful login before the limit clears the failure counter. Requests rejected by CSRF do not count as password attempts.
- The login throttle is thread-safe and bounded to 1,024 tracked client addresses; if full, further new addresses are temporarily rejected. Entries expire automatically on the next login attempt. It is local to one application process and resets on restart; clients sharing an IP share the limit. Distributed attacks or production deployments require additional shared/account-level or upstream protection.
- Login uses the existing `ADMIN_PASSWORD` environment variable; if unset, login is unavailable (HTTP 503). The existing Flask secret and cookie settings remain in use. Login rotates the CSRF token.
- Admin authorization expires 30 minutes after successful login regardless of dashboard polling. Old sessions without the new authentication timestamp require login again. Unauthenticated browser pages redirect to login; admin JSON/AJAX requests with valid CSRF (where applicable) return HTTP 401. Admin responses and login pages are marked no-store; logout remains a CSRF-protected POST and clears the browser session. Signed client-side cookies are not centrally revocable; a stolen cookie can remain valid until its original expiry, so use HTTPS for remote access and protect the Flask secret.
- For local testing keep `TRUST_PROXY=0`. Enable it only behind an explicitly trusted, correctly configured proxy that overwrites/sanitizes forwarded headers and prevents direct external access to the backend. The limiter uses Flask's resolved client address, not raw headers. All clients may share a limit if a proxy does not expose trusted client addresses.
- Scanner authorization remains a separate planned phase. Do not expose the prototype publicly or connect live payment/hardware solely on the basis of this admin protection.

For a local manual check, open the admin login, submit an incorrect password five times, observe the retry message, then wait five minutes and confirm your correct password works. The automated tests use controlled clocks so the test suite does not wait five or thirty minutes. No additional packages or database migrations are required.

### Important application settings

The baseline source defines these defaults in `parking_system.py`:

- `USE_SERIAL = False`: software/simulation mode by default.
- `SERIAL_PORT = "COM4"`: change to the actual ESP32 COM port when enabling serial mode.
- `BAUD_RATE = 115200`.
- `FLASK_HOST = "127.0.0.1"`: local-machine binding by default.
- `DEMO_TIME_SCALE = True`: initial billing default for a new database or its first billing upgrade.
- `RATE_PER_HOUR = 2.00`.

These are source-level settings, not all environment variables. Review the current application code before changing them. Do not expose the development server to a LAN or the public internet without reviewing authentication, CSRF protection, proxy configuration, and all public API/gate routes.

## Billing for new entries

On the Admin Dashboard, open **Live Bays & Hardware Deck**, choose **Billing for new entries** above the AI clock, then click **Save billing mode**. The choice persists in SQLite across restarts. Demo charges RM2 per started hour with a one-hour minimum. Real-Time is free for stays under two hours. The fee starts at RM2 at exactly two hours and rises by RM2 at each subsequent full hour.

| Mode | One billed hour | Fee for 10 real minutes |
| --- | --- | --- |
| Demo | 10 seconds | RM120 |
| Real-Time | 60 minutes | RM0 |

Duration is shown as hours, minutes and seconds. Real-Time checkout at 01:59:59 costs RM0, 02:00:00 through 02:59:59 costs RM2, 03:00:00 through 03:59:59 costs RM4, and 04:00:00 costs RM6. The exit scan freezes the fee. Existing pending and completed fees are preserved.

Free checkouts skip payment and authorize exit. The bay stays occupied until exit clearance. The database uses PAID as the existing settlement flag for a zero balance, with a zero fee and no payment timestamp. The dashboard shows FREE. Exclude zero fees when counting paid transactions.

Each entry records its own mode, including scans waiting for a bay. Check the session duration column or the driver ticket to see which mode applies. Switching modes leaves existing fees, the AI forecast clock and simulated payment behavior unchanged.

Back up parking.db before the first startup. The automatic upgrade adds billing_settings and parking_sessions.billing_mode. Older records lack a stored mode, so the upgrade assumes the previous DEMO_TIME_SCALE setting for them. It preserves stored fees. Avoid running an older version against active mixed-mode sessions because it ignores the saved mode.

## Phase 6C • ngrok Free and Cloudflare backup

The simulation panel starts Waitress locally, then tries ngrok. Keep your existing
Phase 6B setup and cloudflared installation. No paid domain is required.

1. Install the current [Windows ngrok agent](https://ngrok.com/download/windows)
   and open a new PowerShell window. Run `ngrok version`.
2. Follow the **Your Authtoken** instructions in your ngrok dashboard once on
   this laptop. Use `ngrok config add-authtoken YOUR_TOKEN` with your own token
   in a private terminal. The agent saves it in your user configuration.
   Keep the token out of Git, chat, screenshots and the project folder.
3. Run `ngrok config check`. Leave the agent API on its default loopback port
   4040. Close any standalone ngrok agent before starting the panel. The panel
   finds ngrok.exe on PATH or through the NGROK_EXE environment variable.
4. Double-click **launch.cmd**. Check the provider name before scanning the
   private QR. On ngrok Free, tap **Visit Site** if prompted. The assigned
   HTTPS hostname stays the same between launches. Scan the new invitation
   each launch. Your admin password and driver PIN still apply.
5. **Use Cloudflare** or **Use ngrok** changes the phone tunnel while keeping
   Waitress running. Scan the replacement QR after switching. A switch keeps
   the current launch's invitation secret. Stop and relaunch to rotate it.
   **Stop server** closes the active tunnel and local server.

The panel checks the agent endpoint name and local destination, then verifies
the guarded website without sending the invitation. It falls back to Cloudflare
if ngrok is missing, exits, or goes 45 seconds without verification. If both
are unavailable the laptop website remains usable. Check the free plan's
request and traffic limits if problems persist. Startup speed depends on the
network. Console mode still uses Cloudflare only.

## Phase 6B Smart Parking Control Panel

Use the same Windows setup as Phase 6A below. Stop the previous launcher first.
Install the desktop packages once from the project folder in PowerShell.

```powershell
.\venv\Scripts\python.exe -m pip install -r .\requirements-panel.txt
```

Double-click **launch.cmd** to start the simulation. Waitress opens the laptop
website automatically. Use **Open laptop website** to reopen it at any time.
Leave the panel open and the computer awake.

For Cloudflare, Phase 6B.1 displays the QR as soon as Cloudflare provides its address and
registers the tunnel. You can scan it while the laptop checks connectivity.
**Ready** means the laptop verified the website. An unexpected HTTP response
hides the QR until the expected website responds.
The laptop generates it locally from this launch's private HTTPS invitation.
You can also use **Copy phone link**. The website QR grants scanner access.
Keep it private and use **Hide QR** before sharing your screen. Hiding it
does not revoke access. Select **Stop server** or close the panel to end both
services. Restart for a fresh invitation if one is exposed.

If you see **Unverified**, the laptop is still checking DNS or HTTPS. Try the
QR with phone Wi-Fi off and mobile data enabled. The panel keeps checking.
If the tunnel stops, use the laptop website or restart for a new tunnel.
The vehicle QR codes, driver PIN and admin password still work as before.

## Phase 6A console fallback

Run `.\launch.cmd console` from the project folder for a supervised simulation.
One console manages Waitress and a temporary Cloudflare Quick Tunnel.
Keep the laptop awake and the console open. Press **Q** in that window to stop
both processes. The launcher does not install a background service.

### First run

1. Stop any existing parking server and tunnel. Keep the existing local
   `start.ps1` and `venv` in the project folder. Check that the script points to
   this project and runs `serve_waitress.py` when called with `-Tunnel`.
   On a fresh clone without that script, set `ADMIN_PASSWORD` and
   `FLASK_SECRET_KEY` in the launching environment. Blynk is optional.
2. Run `cloudflared.exe --version` in PowerShell. If needed, use the
   [Cloudflare Quick Tunnel instructions](https://developers.cloudflare.com/tunnel/get-started/quick-tunnels/).
   Make the executable available on PATH or set the Windows user environment
   variable `CLOUDFLARED_EXE` to its full path, without surrounding quotes.
   Reopen Explorer or sign back in after changing the environment.
   No new Python packages are needed.
3. Keep `USE_SERIAL = False`. Run `.\launch.cmd console`. The launcher checks the
   tunnel origin (default port 5000) and opens the **LAPTOP READY** link on a
   separate 127.0.0.1 port. Both listeners use one parking runtime and database.
   The browser removes the invitation after setting a cookie. Use the laptop
   link on this laptop only. Keep the whole console private.
4. The launcher checks the temporary Cloudflare hostname over HTTPS without
   sending the invitation. After **PHONE READY**, open the complete private
   HTTPS link once in each phone browser. Use that same browser for `/scan`,
   `/my-parking` and `/admin`. Existing passwords and PINs still apply.
   The phone and laptop invitations are separate and change on every launch.
5. Press **Q** when finished. The laptop keeps working if the tunnel stops.
   Closing the server ends both services.

The full link grants scanner access. Share it only with trusted demo operators.
Keep it out of screenshots, reports and public messages. The link works for the
duration of this launch. Stop the launcher immediately if it leaks.
This is temporary demo access, not production authentication. The launcher
refuses serial hardware mode. For local-only use, run `.\start.ps1` as before.

### Troubleshooting

- Port unavailable means another process may be listening. Stop the old server
  first. The launcher never terminates an unrelated server.
- A PowerShell policy error means the local script could not run. Follow the
  machine's script policy. The launcher does not override it.
- For DNS_PROBE_FINISHED_NXDOMAIN, close old tabs and use this run's laptop link.
  The launcher retries DNS and HTTPS checks automatically. If **PHONE UNVERIFIED**
  appears after repeated DNS failures, try the current HTTPS invitation on
  mobile data with phone Wi-Fi off. If both networks fail, press Q and relaunch.
  Avoid sharing private links in screenshots or diagnostic output.
- If registration times out, check Internet access and whether an existing
  cloudflared config conflicts with Quick Tunnels. Leave managed tunnel
  settings intact.
- A 403 on the bare address is expected before opening the invitation.
  Reopen the full invitation in that same browser.
- Run `.\venv\Scripts\python.exe -m unittest discover -s tests -p test_launcher.py -v`
  for isolated checks. The Windows-only smoke test uses a temporary script.

## Run the application

From the project root, with the virtual environment installed and required environment variables set:

```powershell
.\venv\Scripts\python.exe .\serve_waitress.py
```

The baseline `serve_waitress.py` reads:

- `HOST` (defaults to `parking_system.FLASK_HOST`, which is `127.0.0.1`)
- `PORT` (defaults to `5000`)
- `WAITRESS_THREADS` (defaults to `8`)

Open the local address printed by Waitress, normally:

```text
http://127.0.0.1:5000
```

Stop the server with `Ctrl+C`.

The local `start.ps1` used during development is intentionally ignored by Git because it may contain local settings. It is not part of a fresh clone; use the direct command above or create a secure local startup script that reads secrets from environment variables.

## AI models and training

The application loads the primary model from `parking_model.pkl`. The Stage-2 bundle contains a regressor and classifier, uses five input features, and forecasts 30 minutes ahead:

1. `occ_rate_now`
2. `occ_change_30m`
3. `hour_of_day`
4. `day_of_week`
5. `is_weekend`

The classifier estimates the probability that occupancy reaches the configured 80% full threshold. The regressor predicts an occupancy change, which is combined with current occupancy and bounded to the valid range.

### Primary model

`train_ai.py` reads `dataset.csv` and writes `parking_model.pkl`:

```powershell
.\venv\Scripts\python.exe .\train_ai.py
```

Training requires the dataset columns `SystemCodeNumber`, `Capacity`, `Occupancy`, and `LastUpdated`. The script uses a chronological train/test split and requires both classes in the training and test partitions. Training overwrites the primary model file, so back it up before intentionally retraining.

### Synthetic four-bay model

`generate_synthetic_train_ai.py` creates `synthetic_parking_4bay.csv` and writes the separate `parking_model_synthetic.pkl` file:

```powershell
.\venv\Scripts\python.exe .\generate_synthetic_train_ai.py
```

**Synthetic data is simulated, not measured from a real parking site.** Metrics from this model describe its synthetic test data only and must not be presented as real-world performance. This script writes a separate model file and does not overwrite `parking_model.pkl`.

### Compare models

```powershell
.\venv\Scripts\python.exe .\compare_parking_ai_models.py
```

The comparison evaluates both models on the same chronological test rows from `synthetic_parking_4bay.csv`. The test set is synthetic, so the results are not real-world validation.

Do not retrain or replace the supplied model files unless you intend to regenerate and validate them. Keep a backup of the existing models before training.

## ESP32 and hardware integration

The ESP32 firmware is developed separately by a teammate and is expected to be supplied as an `.ino` file. It is **not currently included** in this repository. Once the team agrees that the firmware is ready to share, add it under the planned `firmware/` directory and document its board target, pin assignments, serial message format, and build/upload instructions.

The Python application currently has serial mode disabled by default. Before setting `USE_SERIAL = True`:

1. Obtain the matching firmware source and confirm the exact pin assignments and protocol with its author.
2. Confirm the correct COM port in Windows Device Manager.
3. Confirm the baud rate and message format match the Python parser.
4. Test sensors and gate outputs safely with the physical mechanism secured.
5. Keep software simulation available for testing without hardware.

Do not assume that firmware pin mappings or electrical behavior are defined by this Python repository alone.

## Blynk integration

The application reads its Blynk device token from the `BLYNK_TOKEN` environment variable. Configure the Blynk template, datastreams, device, and firmware consistently with the application. Keep the token private. If the ESP32 firmware also connects to Blynk, coordinate token ownership and connection responsibilities so two clients do not unintentionally use the same device token at the same time.

## Database and local files

The application creates/uses `parking.db` in the project directory. SQLite database files and journal/WAL files are intentionally ignored by Git because they contain local runtime state. Back up the database before testing migrations or making schema changes. `parking_backup.db` is also a local backup name and is not tracked.

Do not commit a live database containing vehicle/session information. Use synthetic or sanitized data when sharing examples.

## Phase 5B occupancy history

Back up your local database before first startup. Initialization adds the SQLite
`occupancy_history` table. Every forecast cycle (about 15 seconds), the app stores
a source, timestamp and occupied bay count. It prunes observations older than seven
days for the active source. Simulation and serial observations stay separate.
Recent samples survive restarts. Accelerated billing and the simulated hour do
not advance this clock.

The public and admin status responses expose `ai_history_status`. The dashboard
shows how the model's occupancy-change input was obtained.

- **WARMING UP** uses zero change while there is no suitable observation.
- **ESTIMATED** uses an observation aged 20 minutes to under 29 minutes 30 seconds.
- **READY** uses an observation within 30 seconds of 30 minutes ago.
- **UNAVAILABLE** indicates a database error or missing or stale sensor data.
  Simulation falls back to zero change on storage errors. Serial forecasts wait
  for accessible history storage and a synchronized sensor update within five seconds.

The closest eligible sample to 30 minutes ago wins. The app divides the change in
occupied bays by four, scales it to 30 minutes using elapsed seconds, and applies
the loaded model's input bounds. Readiness describes data availability, not
forecast accuracy. Both original model files remain unchanged.

## Phase 5C forecast evaluation

Stop the server and back up parking.db before the first launch. Startup adds
evaluation columns and indexes to ai_predictions. Previous rows keep their
original values and receive LEGACY status because their observation source
cannot be verified. The public trend starts with fresh records for the active
source. Phase 5B occupancy samples remain available, including those in
ai_occupancy_history_v1 on installations with an older occupancy_history table.

Open **Admin Dashboard → AI Prediction Log**. The newest eight forecasts will
usually be PENDING. The summary above them shows the latest matched pair and
up to 100 recently resolved 30-minute forecasts for the active source. The
authenticated /api/admin/status response includes ai_metrics and ai_summary.

- Each new forecast stores the source, input history status and target time.
  The target uses elapsed real time, independent of accelerated billing.
- The evaluator runs about every 30 seconds. It waits until 30 seconds after
  the target, then finds the closest same-source sample within 30 seconds
  either side. Earlier samples win ties. Allow about 31 minutes for first results.
- MATCHED rows store the observation time and occupancy. MISSING means no
  suitable sample survived, for example after downtime. These rows are excluded
  from error calculations. The evaluator handles up to 500 due rows per cycle.
- MAE is average absolute error in bays. Compare it with the unchanged baseline
  using the original bay count as the forecast. RMSE weights large errors more.
  Brier score averages squared probability errors for reaching at least 80%
  occupancy (four of four bays). Smaller values are better for all three scores.
- Metrics include warm-up and simulated-hour forecasts. Repeated snapshots can
  overlap. Simulation results describe the demo only. They do not establish
  real-world accuracy or retrain a model.

## Phase 5D accelerated AI demonstration

Sign in and scroll to **Admin Dashboard → AI Forecast Demo**, above the AI
Prediction Log. Choose a scenario and click **Start AI Demo**. Each second
represents one simulated minute. No warm-up or manual vehicle scans are needed.

| Scenario | 12:30 history | 13:00 initial | 13:30 simulated outcome |
|---|---:|---:|---:|
| Filling up | 1 | 2 | 4 |
| Clearing out | 4 | 3 | 0 |
| Steady demand | 2 | 2 | 2 |

The loaded model gets the initial occupancy, change since 12:30, 13:00 and
the server's current weekday/weekend features. Normal model bounds still apply.
The server freezes one forecast before replaying the scripted counts in
five-minute steps. At 13:30 the absolute error is the difference in bays
between that forecast and the simulated final count, ignoring the sign.
This illustrates the method. It cannot establish real-world model accuracy.

**Stop AI Demo** freezes an unfinished run without scoring it. **Start AI Demo**
starts a fresh run. **Reset AI Demo** clears the replay only. One in-memory
run is shared by admins on the same Waitress process. Refreshing retrieves
the current run. Restarting the server clears it. The controls use the existing
admin session and CSRF protection. The normal forecast worker continues in
parallel. Demo observations and scores never enter the public chart, Phase 5C
metrics, billing, hardware controls or Blynk. No model files are written.

## Phase 5E forecast visualisation

In **Admin Dashboard → AI Forecast Demo**, the gold dashed line marks the
fixed prediction for 13:30. The green line shows the simulated count so far.
The four animated bays illustrate the count only. They do not identify real
vehicles or bays. Reset clears this replay. The final absolute error is green
through 0.5 bays, amber above 0.5 through 1 bay, and red above 1 bay. These
colours are presentation guides, separate from full-occupancy risk.

**AI Prediction Log** shows four scores and compares AI MAE against holding
occupancy unchanged. A dash means no score is available yet. Only normal
matched forecasts enter these scores. The demo remains independent.

On the public **AI Forecast Trend**, select **Recent forecasts** for the
latest 12 snapshots, or **Matched results** for the latest 12 matched pairs
from the active source. In the second view, green is the observation at the
forecast target and gold is the prediction. Hover or tap for the absolute
error. The time axis uses forecast issue times, with equal spacing per record.
Both views use a fixed 0–4 bay scale. Chart MAE covers the displayed pairs,
while the admin cards use the Phase 5C window of up to 100 resolved rows.
Startup adds a SQLite index for matched rows without altering saved results.

## Phase 5F validation

See [the validation report](PHASE5F.md) for model comparisons, overnight
limitations, a reproducible simulation and read-only dashboard checks.
Run the full benchmark with the trusted project bundles or select the second
command to check only the local simulation scores.

```powershell
.\venv\Scripts\python.exe .\validate_phase5f.py
.\venv\Scripts\python.exe .\validate_phase5f.py --db .\parking.db --source simulation
```

## Validation commands

Compile the main Python scripts without starting the server or connecting to hardware:

```powershell
.\venv\Scripts\python.exe -m py_compile .\parking_system.py .\serve_waitress.py .\train_ai.py .\generate_synthetic_train_ai.py .\compare_parking_ai_models.py
```

Check installed dependency consistency:

```powershell
.\venv\Scripts\python.exe -m pip check
```
Run the automated baseline, parking transaction, concurrency, restart recovery, API and administrator authentication tests:

```powershell
.\venv\Scripts\python.exe -m unittest discover -s tests -v
```

These tests use temporary SQLite databases and mock external service and hardware calls where needed.

Load-test the two existing model bundles and perform a sample prediction using the project's five model features:

```powershell
@'
import joblib
import numpy as np

features = np.array([[0.50, 0.05, 12.0, 2, 0]])
for filename in ("parking_model.pkl", "parking_model_synthetic.pkl"):
    bundle = joblib.load(filename)
    print(filename)
    print("regression:", bundle["regressor"].predict(features))
    print("class probabilities:", bundle["classifier"].predict_proba(features))
'@ | .\venv\Scripts\python.exe -
```

These checks do not replace end-to-end testing of the browser interface, database workflows, Blynk, serial communication, or physical gates. The original baseline did not include automated tests; Phase 2 and Phase 3A–3D.2, 3D.4 and 3E add them.

## Current limitations and planned work

- Expand test coverage for AI feature preparation, hardware command acknowledgements and additional parking-session edge cases. Phase 3A–3C covers competing payments, restart recovery, existing API access controls and administrative action feedback.
- Driver payments and the gate scanner remain demonstration workflows: the driver needs an issued PIN, but the scanner still lacks independent authorization. Do not expose these workflows publicly or connect real payment services without reviewing authorization and deployment security.
- Add the teammate-maintained ESP32 `.ino` firmware and a versioned hardware protocol document.
- Document and validate the full Blynk datastream/pin mapping against the final firmware.
- Validate AI forecasting on real observations from the target four-bay parking site before making real-world accuracy claims.
- Review authentication, session/payment endpoints, gate-command authorization, secret management, and reverse-proxy deployment before any public deployment.
- Improve setup documentation and add a sanitized example environment file if the required configuration variables are finalized.

## Contributing and safe changes

- Work on a feature branch rather than directly on the baseline branch.
- Do not commit credentials, private keys, live databases, local backups, or personal parking records.
- Back up model and database files before training or schema changes.
- Keep the primary and synthetic model files separate.
- Clearly label simulated datasets and metrics.
- Test software simulation before connecting physical hardware.
