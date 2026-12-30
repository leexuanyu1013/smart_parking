# Smart IoT Parking Occupancy and Management System

A four-bay parking demonstrator that tracks vehicles from entry to exit and forecasts occupancy 30 minutes ahead. A Windows laptop runs the parking server. A phone camera reads vehicle QR codes to simulate automatic number plate recognition (ANPR). Drivers can check a private parking pass and confirm a simulated payment.

**Software milestone · Phase 6D.4** covers the application at `ddc3ad6`. Phase 7A adds a Wi-Fi bridge alongside Phase 7C USB mode. Physical ESP32 integration and forecasting accuracy at the target parking site still need validation.

[Windows setup](#windows-setup) · [Run a demonstration](#run-a-demonstration) · [Billing](#billing) · [Forecasting](#forecasting) · [Troubleshooting](#troubleshooting) · [Tests](#tests)

## System architecture

The black-and-gold desktop panel manages the server and phone connection. The dashboard and driver portal share one Flask application and one SQLite database. A phone tunnel can fail while the laptop dashboard continues to work.

```mermaid
flowchart TB
    Panel["launch.cmd and desktop control panel"] -->|Starts and stops| Server["Waitress"]
    Panel -->|Manages one provider| Tunnel["ngrok Free or Cloudflare Quick Tunnel"]
    Laptop["Laptop browser"] -->|Private loopback port| Server
    Phone["Phone browser"] -->|HTTPS| Tunnel
    Tunnel -->|Loopback HTTP| Server
    Server --> App["Flask parking application"]
    App <--> DB[("SQLite parking.db")]
    App -->|Occupancy samples| AI["30-minute forecast worker"]
    Model["Random Forest model bundle"] --> AI
    AI -->|Forecasts and evaluations| DB
    AI -->|Advisory results| App
    App <-.->|USB serial or signed HTTP| Board["ESP32 bridge"]
```

| Component | Responsibility |
| --- | --- |
| [launch.cmd](launch.cmd) and [control_panel.py](control_panel.py) | Start the Windows panel, display service status and generate the phone QR locally. |
| [launch_parking.py](launch_parking.py) | Supervise child processes, verify both access paths and switch tunnels. |
| [serve_waitress.py](serve_waitress.py) | Run Waitress, check per-launch invitations and separate laptop and phone cookies. |
| [parking_system.py](parking_system.py) | Serve Flask pages and APIs, enforce parking transitions, persist data, run forecasts and communicate with optional integrations. |
| [tests](tests/) | Exercise parking, billing, authentication, forecasting, launch and shutdown behavior. |

## Windows setup

### Existing installation

If the Phase 6C.3 panel already works, keep your local `venv`, `start.ps1`, credentials and `parking.db`. This documentation update requires no reinstall, retraining or database migration. For daily use, double-click **launch.cmd**.

### Fresh installation

Use Windows 10 or 11, Git and 64-bit Python 3.12. The project was tested with Python 3.12.10. Use a trusted checkout because loading a serialized model can execute code.

```powershell
git clone --branch docs/phase-6d4-software-guide https://github.com/leexuanyu1013/smart_parking.git
Set-Location .\smart_parking
py -3.12 -m venv venv
.\venv\Scripts\python.exe -m pip install -r .\requirements.txt -r .\requirements-panel.txt
.\venv\Scripts\python.exe -m pip check
```

The explicit branch selects the documented version while the default branch may still contain an earlier milestone. The second requirements file installs PySide6 Essentials and the QR generator.

### Local configuration

Keep `USE_SERIAL = False`. The launcher uses a local `start.ps1` if present and calls it with `-Tunnel`. This private script is excluded from Git. If you supply one, it must start the project’s `serve_waitress.py` in the foreground and preserve the launcher’s environment. Without it, the launcher starts Waitress directly.

| Setting | Use |
| --- | --- |
| `ADMIN_PASSWORD` | Required for administrator login and launcher startup. Use a strong, private password. |
| `FLASK_SECRET_KEY` | Required for launcher startup. Keep a long random value stable across restarts. Changing it invalidates signed sessions and can require replacing driver PINs. |
| `PORT` | Tunnel origin port, normally `5000`. The launcher picks a separate local browser port. |
| `NGROK_EXE` and `CLOUDFLARED_EXE` | Optional absolute executable paths if Windows cannot find the programs. |

For a first run without `start.ps1`, use these masked prompts in PowerShell. Store the secret key privately and reuse it on the next launch. The variables below apply only to this terminal and its children.

```powershell
$env:ADMIN_PASSWORD = [System.Net.NetworkCredential]::new('', (Read-Host 'Admin password' -AsSecureString)).Password
$env:FLASK_SECRET_KEY = [System.Net.NetworkCredential]::new('', (Read-Host 'Stable Flask secret key' -AsSecureString)).Password
```

To launch by double-clicking from Explorer, make the same settings available to that process through your private startup configuration. Never commit secrets, driver PINs, invitations, database copies or local setup scripts.

### Phone access

1. Install the [Windows ngrok agent](https://ngrok.com/download/windows). Authenticate once using the command from your ngrok account in a private terminal. Keep the token in the local agent configuration. Run `ngrok version` and `ngrok config check`. Leave the agent API on loopback port `4040`.
2. For backup access, install [cloudflared](https://developers.cloudflare.com/tunnel/get-started/quick-tunnels/) and check `cloudflared.exe --version`. A Quick Tunnel uses a temporary address. Neither route requires buying a domain.
3. Stop any previous parking launcher and standalone tunnel for this project. Run `.\launch.cmd` in the configured PowerShell window. Choose **Simulation**, click **Start server** and wait for **Waitress · Online**. The launcher opens the laptop website automatically.
4. Look at the **service name** on the left. The top button names the provider you can switch to. When **ngrok Free · Ready** appears, scan the website QR with the phone camera. Tap **Visit Site** if prompted. Use the same browser for the parking pages.
5. Keep the laptop awake. **Hide QR** conceals the invitation on screen. Anyone who already copied it can still use it for that launch. **Stop server** or closing the panel ends the session. Relaunch to rotate invitations.

The launcher verifies the ngrok endpoint against this Waitress instance. It tries Cloudflare if ngrok is missing, exits or goes 45 seconds without successful verification. **Use Cloudflare** and **Use ngrok** switch the phone route while Waitress stays running. Scan the replacement QR after switching. Switching providers keeps the same invitation secret until restart.

For a laptop-only check, use `.\venv\Scripts\python.exe .\serve_waitress.py` with local settings and open `http://127.0.0.1:5000`. This direct launch lacks the panel's temporary invitation guard. Keep it on loopback and do not tunnel it manually. The separate `.\launch.cmd console` fallback uses Cloudflare and the invitation guard. Press **Q** in that console to stop it.

## Run a demonstration

### Which QR code should I scan?

| Item | Who uses it | What it does |
| --- | --- | --- |
| Website QR on the laptop panel | Trusted demo participants | Opens this launch's private HTTPS invitation. Treat it like a credential. |
| Vehicle QR on a toy car | Operator using `/scan` | Represents a plate. Encode the plain text `CAR001`, `CAR002`, `CAR003` or `CAR004`. Scan the same code at entry and exit. |
| Six-digit driver PIN | Driver using `/my-parking` | Unlocks a particular open session together with the vehicle ID. Preserve leading zeroes. |

The overview at `/` shows available bays and the forecast. The administrator uses `/admin` for the live parking deck, vehicle animations, gate and sensor status, bay assignment, transaction history and AI tools. Use separate browser sessions for the administrator, scanner and driver. Open the invitation once in each phone browser used for the demo.

### Parking workflow

```mermaid
flowchart TD
    Scan["Scan vehicle at entry"] --> Pending["ACTIVE · awaiting bay"]
    Pending -->|Assign Bay| Parked["ACTIVE · bay occupied"]
    Pending -->|Cancel pending entry| Cancel["CANCELLED"]
    Sim["Simulate Entry with a free bay"] --> Parked
    Parked --> Exit["Exit scan freezes the fee"]
    Exit --> Due{"Fee due?"}
    Due -->|Yes| Pay["PAYMENT_PENDING"]
    Pay -->|Simulated payment confirmed| Auth["EXIT_AUTHORIZED · bay still occupied"]
    Due -->|No| Auth
    Auth -->|Vehicle cleared exit| Complete["COMPLETED · bay released"]
```

### Phase 7B.1 · Quick demo

Use this shortcut for a supervised demonstration. Finish open visits and clear the physical gates before switching modes. The checkbox starts off each time. Leave it off for regular accounts and guests.

1. Open `launch.cmd`, choose **Simulation** or **Hardware · Wi-Fi (ESP32)**, tick **Quick demo · one-tap drivers**, then start the server. USB remains laptop-only. A custom local `start.ps1` must preserve the launcher's `PARKING_QUICK_DEMO` environment variable.
2. Check the **QUICK DEMO** label on the dashboard. Use a separate browser for the administrator and gate scanner. Give only the trusted driver phone access to the private invitation. Anyone with this invitation can choose any demo car, view its demo history and confirm a simulated payment. In hardware mode a successful checkout can move the physical exit gate.
3. Open the website QR on the driver phone. Tap **CAR001** on the homepage. The four buttons correspond to driver1 through driver4 and CAR001 through CAR004 respectively. No account registration, password or pairing step is needed. Choosing a car signs that browser out of admin access. A new login for the same car replaces its previous login.
4. For a paid example select **Demo** billing before entry. Quick demo and billing speed are independent. Perform the usual entry and parking steps for the selected car. The portal refreshes automatically. Scan the same car at exit and tap **Pay now (demo)** if a fee is due. Verify gate clearance and the completed visit. A free exit skips payment.
5. Tap **Switch car** to repeat with another car. Sign out when finished. Switching drivers does not create a visit, clear a bay or cancel a transaction.

The launcher selects `parking_demo.db` for simulation and `parking_demo_hardware.db` for hardware. Both persist across restarts. Return to the same mode to finish an interrupted visit. The regular databases remain separate. No new firmware or packages are needed for this change.

### Phase 7B · Driver accounts and guests

Stop the launcher and back up each SQLite database before upgrading. First startup adds drivers, vehicle_links and driver_visits plus an entry trigger. Existing visits remain guest visits. Simulation and hardware have independent account lists. Use a private demo network and test credentials. This prototype has no password recovery or real payment processing.

1. Before entry, open **My Parking → Sign in or register a driver account** on the driver's phone. Register a username and a unique password of 4–20 characters. Longer existing passwords still work for sign-in. Reserve short passwords for demonstrations. A login lasts up to eight hours and replaces the previous login. Five wrong passwords block login for five minutes.
2. Choose CAR001–CAR004 and select **Get pairing code**. Show the username, code and proof of vehicle ownership privately to the administrator. The code expires after ten minutes. Keep the driver signed in.
3. On a separate admin browser, open **Vehicle links**. Check the driver and vehicle in person, enter the details and approve. Refresh the driver page. An open visit blocks linking and unlinking. Unlink the previous driver before handing a vehicle to another driver.
4. Enter normally. The server attaches the new visit automatically. After exit scanning, check the amount and choose **Pay now (demo)** if payment is due. A free exit skips payment. Completed visits stay with their original account even after unlinking. The page lists up to 54 recent visits including open visits. Sign out on shared devices.
5. For a guest demonstration choose an unlinked car and follow the steps below. The vehicle QR identifies the car only. Never display a PIN or pairing code on a public LCD.

### Guest demonstration

1. **Choose the billing mode before entry.** Use Demo to show payment quickly. Use Real-Time for a short free stay.
2. **Enter in simulation.** Scan `CAR001` at entry. In the admin dashboard, select a free bay and choose **Assign Bay**. Alternatively, use **Simulate Entry** with a vehicle and bay to create an assigned session in one step. Avoid doing both for the same car.
3. **Guest visits only.** Find the open row in the parking sessions table. Choose **Driver PIN → Reveal once** and give the PIN privately to the driver. In **My Parking**, enter the ID and PIN.
4. **Check out.** Scan the same vehicle at exit or choose **Simulate Exit Scan**. A vehicle awaiting bay assignment cannot check out. A positive balance requires **Pay Now** or an authorized backup confirmation. A zero balance skips payment.
5. **Clear the exit.** Confirm that the bay remains occupied while the session is `EXIT_AUTHORIZED`. In simulation, select **Vehicle Cleared Exit (Complete Session)**. Check for `COMPLETED`, a free bay and a locked driver pass.

Two vehicles cannot hold the same bay concurrently. A vehicle cannot have two open sessions. Entry time, billing cutoff, payment time and exit time record different events. A cancellation has its own timestamp.

## Billing

In **Live Bays & Hardware Deck**, choose **Billing for new entries** and click **Save billing mode**. SQLite remembers the default. Each session keeps the mode selected at entry, even while awaiting assignment.

| Mode | Rule | Example |
| --- | --- | --- |
| Demo | 10 real seconds represent one billed hour. RM2 per started hour, minimum RM2. | 10 real minutes cost RM120. |
| Real-Time | Free below two hours. Charge RM2 at exactly two hours and another RM2 at each full hour thereafter. | 01:59:59 is free, 02:00:00 costs RM2, 03:00:00 costs RM4. |

The duration format is hours, minutes and seconds. The exit scan freezes billing. A free checkout displays **FREE** and stores a zero fee, `PAID` settlement flag and no payment timestamp. Exclude zero fees when counting paid transactions. All payments in this project are simulated.

## Forecasting

The live application loads `parking_model.pkl`. Its Random Forest regressor predicts the change in occupancy rate. The application adds that change to the current rate, limits the result to 0–100% and displays it in bays. A fractional value such as 2.55 represents an estimate. The separate classifier estimates the probability of at least 80% occupancy at the target time. In a four-bay lot, only 4/4 reaches that threshold.

**The forecast is advisory.** A high-risk label does not close a gate, reserve a bay or authorize payment.

### How a forecast earns a score

```mermaid
flowchart TD
    Sample["Record occupancy and source"] --> Features["Build five model inputs"]
    Features --> Model["Predict occupancy and probability of full occupancy"]
    Model --> Log["PENDING · target in 30 real minutes"]
    Log --> Match{"Same source observed within 30 seconds of target?"}
    Match -->|Yes| Score["MATCHED · compare forecast and observation"]
    Match -->|No| Skip["MISSING · exclude from scores"]
    Score --> Metrics["Update prediction log and baseline comparison"]
```

The five inputs are current occupancy rate, change over 30 minutes, hour of day, weekday and weekend flag. The model limits the change and hour inputs to its training bounds. An hour warning means the model used a boundary value. An overnight forecast based on daytime training has limited support.

The forecast worker samples about every 15 seconds. SQLite keeps roughly seven days of observations per active source. Simulation and serial history stay separate. The **History** label describes the input data.

| Label | Meaning |
| --- | --- |
| WARMING UP | No suitable sample yet. The change input defaults to zero. |
| ESTIMATED | An observation from 20 minutes to under 29 minutes 30 seconds ago is scaled to a 30-minute interval. |
| READY | An observation falls within 30 seconds of 30 minutes ago. |
| UNAVAILABLE | Storage or sensor data is unavailable. Check database access or serial synchronization. |

**Clock for AI Test** overrides the hour feature. The billing selector controls fees. Neither advances the observation clock.

The evaluator runs about every 30 seconds and waits until 30 seconds past the target before selecting the nearest eligible observation. Earlier samples win ties. Leave the server awake for about **31 real minutes** for the first matched results. Older forecasts without a verified source remain `LEGACY`. Downtime can leave gaps.

- **AI Forecast Trend** shows up to 12 recent snapshots or matched pairs. In the matched view, green is observed occupancy at the target and gold is the forecast.
- **Admin → AI Prediction Log** summarizes up to 100 recently resolved forecasts for the current source. The newest rows may still be pending. Only matched pairs contribute scores.
- **MAE** measures average absolute error in bays. **Baseline MAE** assumes occupancy stays unchanged. **RMSE** gives larger misses more weight. **Brier score** measures squared error in the probability of full occupancy. Lower is better. A dash means no score is available.

### Thirty-second classroom replay

Choose **Admin → AI Forecast Demo** and press **Start AI Demo**. The model uses a scripted half-hour of history and makes one forecast at simulated 13:00. The green line then follows simulated occupancy while the dashed gold line holds the forecast for 13:30.

| Scenario | 12:30 history | 13:00 start | 13:30 outcome |
| --- | ---: | ---: | ---: |
| Filling up | 1 | 2 | 4 |
| Clearing out | 4 | 3 | 0 |
| Steady demand | 2 | 2 | 2 |

Each second advances one simulated minute. The final absolute error compares the prediction with the scripted outcome. **Stop AI Demo** freezes an unfinished run without scoring it. **Reset AI Demo** clears the replay. The replay is shared by administrators in the running process and stays separate from normal evaluation, billing, gates.

### What the benchmarks show

The [Phase 5F report](PHASE5F.md) records two different results. On the historical holdout, the primary model reduced MAE from 3.6505 to 1.3717 percentage points. On the original synthetic four-bay holdout, unchanged occupancy scored **0.2892 bays**, the synthetic model **0.3738 bays** and the primary model **0.3835 bays**. The datasets and units differ. Neither experiment establishes accuracy at the physical site.

See the [Phase 5A benchmark](PHASE5A.md) for comparison details. Repeated predictions can overlap. Collect independent observations from the target site before claiming a performance improvement.

| Tool | Data and effect |
| --- | --- |
| [validate_phase5f.py](validate_phase5f.py) | Runs model comparisons or reads a local evaluation window. |
| [benchmark_phase5a.py](benchmark_phase5a.py) | Compares the supplied bundles and baseline. |
| [train_candidate_5a.py](train_candidate_5a.py) | Writes a separate synthetic experiment under the user's home directory. No deployment. |
| [train_ai.py](train_ai.py) | Trains from `dataset.csv` and overwrites `parking_model.pkl`. |
| [generate_synthetic_train_ai.py](generate_synthetic_train_ai.py) | Regenerates `synthetic_parking_4bay.csv` and `parking_model_synthetic.pkl`. |
| [compare_parking_ai_models.py](compare_parking_ai_models.py) | Evaluates both bundles on the same synthetic test rows. |

Normal startup needs no training. Back up the supplied files before running any script that overwrites them.

## Access and data protection

- **Invitation.** A phone invitation grants access to the scanner. Any invited browser can initiate a vehicle scan. Restrict invitations to trusted participants. The prototype has no independent scanner login. Keep the admin browser private.
- **Administrator.** Five failed password attempts from one resolved client IP within five minutes trigger a five-minute cooldown. Clients sharing an IP can share this limit. The in-memory limiter resets on restart. Admin authorization expires 30 minutes after login, even if polling continues. Log out when done.
- **Driver.** A PIN belongs to one session. Five consecutive failed PIN attempts block verification for that ticket for five minutes. Unlocking grants up to 30 minutes of access. **Lock pass** clears the current browser grant. **Replace PIN** revokes previous grants for that ticket. Completion and cancellation end access.
- **Server.** State-changing POST requests require CSRF validation. Signed sessions depend on the private Flask key. Keep the backend bound to loopback. Trust forwarded headers only behind a configured proxy. The launcher uses distinct phone and local access cookies.
- **Scope.** Payment confirmations simulate settlement. Keep real payment credentials and physical barrier controls outside this demonstration.

### Database and recovery

The application creates `parking.db` locally. It stores sessions, driver tickets, billing settings, observations and AI predictions. On restart, check the dashboard for unfinished transactions. Reconcile a restored unassigned entry before processing another vehicle.

Back up the database before upgrades. Startup can add tables and columns. Older sessions without a stored billing mode inherit the original `DEMO_TIME_SCALE` setting on migration. An incompatible legacy `occupancy_history` table is preserved and the application uses `ai_occupancy_history_v1` for new observations.

Stop the panel first. From the project directory, create an integrity-checked snapshot outside the repository.

```powershell
@'
import sqlite3
from contextlib import closing
from datetime import datetime
from pathlib import Path

folder = Path.home() / "SmartParking_Backups"
folder.mkdir(exist_ok=True)
target = folder / datetime.now().strftime("parking_%Y%m%d_%H%M%S_%f.db")
with closing(sqlite3.connect("file:parking.db?mode=ro", uri=True)) as src:
    with closing(sqlite3.connect(target)) as dst:
        src.backup(dst)
        if dst.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
            raise RuntimeError("Backup failed integrity check")
print("Verified backup", target)
'@ | .\venv\Scripts\python.exe -
```

Keep backups private and store secrets separately. To test recovery, restore a copy into an isolated project folder with the same software version. Avoid overwriting a live database or mixing it with another snapshot's WAL or SHM files.

## Phase 7A · ESP32 Wi-Fi bench setup

Choose **Hardware · Wi-Fi (ESP32)** in launch.cmd. Simulation is still the default. The laptop displays the selected private IPv4 and the device URL. Verify that address against the Wi-Fi adapter in `ipconfig`. Use a trusted hotspot that allows clients to reach each other. If required, permit inbound TCP 5051 for that ESP32 address on the private network only. Keep the gate actuators isolated during bench checks.

1. Keep a copy of the original ESP32 sketch. Use [the signed bridge](firmware/esp32_parking/esp32_parking.ino) with the ESP32 Arduino core. The old X-Key sketch cannot authenticate. Keep the existing Nios UART connection at 115200, RX 16, TX 17. Verify the board supports those pins.
2. Generate a private device key once. In PowerShell run `.\venv\Scripts\python.exe -c "import secrets; print(secrets.token_hex(32))"`. Never share the output. Save it privately. The panel expects those same 64 lowercase hexadecimal characters, with no quotes.
3. Beside the sketch create a local file named `parking_secrets.h` with the following contents. Replace all sample values. The file is ignored by Git. Keep credentials out of screenshots and commits.

```cpp
#pragma once
const char *WIFI_SSID = "your hotspot name";
const char *WIFI_PASS = "your hotspot password";
const char *SERVER_URL = "http://172.20.10.2:5051/esp";
const char *ESP_KEY = "replace with your private device key";
```

4. Select the matching board in Arduino IDE, verify the sketch and upload it. If the laptop IP changes, update SERVER_URL and upload again. Start the panel with the matching address and key. The private start.ps1 must preserve the launcher environment. Do not set PARKING_LINK or change USE_SERIAL.
5. First observe **Waiting**, then **Synced**. Verify each bay, gate and IR input on the dashboard. Start with both beams clear, then trigger a fresh detection. The STM32 already encodes detection as 1. If no readings arrive, inspect the ESP32 serial log, Wi-Fi isolation, selected address and firewall. Stale readings block commands after five seconds. After 15 seconds the status becomes Disconnected. Fresh readings restore monitoring. Reconcile interrupted sessions manually.
6. Scan the private phone QR, sign in at /admin on the operator phone, then choose **Gate Camera**. Use the appropriate vehicle QR while the correct IR beam is active. Drivers use their own browser and PIN to pay. The authenticated admin can also confirm a simulated payment. Test free and paid checkout with disconnected motors. Verify gate feedback followed by IR2 clearance and vacancy before relying on automatic completion.
7. If entry approval expires, verify the vehicle and cancel an uncompleted pending entry before retrying. For lost presence during unpaid checkout, clear and retrigger IR2 and scan the same vehicle again. For an already authorized exit, verify the vehicle and gate before a manual resend. Stop server before switching modes.

### Interface and limits

Only the dedicated LAN listener accepts GET and POST /esp. The phone tunnel targets the separate web server. A single-use two-second challenge, client nonce and HMAC-SHA256 authenticate the exact request and reply. HTTP does not encrypt telemetry. One controller is supported. Never expose port 5051 publicly. The strict P: payload and C:IN_OK / PAY:OK UART commands follow the supplied firmware. A command can be sent at most three times within four seconds per approval. Disconnects and cleared beams invalidate outstanding approvals. Restored sessions never arm themselves. The gate bits report controller state, not measured servo positions. The FPGA does not confirm a transaction ID. Verify obstruction protection, timing and reset behavior on the bench before connecting motors.

Wi-Fi and USB use the same local parking_hardware.db and hardware forecast source (serial). Do not switch transports during a session. This is a supervised prototype. Physical tests and a board-specific build remain necessary. No cloud payment service is used.

## Phase 7C operating modes

Double-click **launch.cmd**. Choose **Simulation** for the existing phone QR, tunnels and simulated parking controls. Stop and relaunch to change modes. The console fallback stays in simulation. Keep the source defaults unchanged.

For a supervised bench test, isolate gate actuators, verify wiring and close Serial Monitor. Choose **Hardware · USB serial (laptop only)**, refresh ports and verify the ESP32 COM number in Device Manager. Enumeration lists serial devices without identifying the controller. Confirm baud (default 115200) and IR polarity (default HIGH), then click **Start server**. Opening a port can reset a board. Do not operate physical gates before checking firmware and interlocks.

USB mode uses a private loopback listener, admin-only gate scans and a separate local `parking_hardware.db`. It disables phone tunnels and simulated vehicle controls. The server can transmit real commands after synchronization. The firmware must send newline-terminated ASCII `S:IR1,IR2,B1,B2,B3,B4` or `P:IR1,IR2,B1,B2,B3,B4,FREE,GATE_IN,GATE_OUT` periodically. Start with both IR sensors clear, then activate them individually.

- **Waiting** means the port opened without a valid sample yet. Check baud and format.
- **Synced** means a recent valid packet arrived. Check the four bays and IR polarity manually. This does not verify board identity or motor response.
- **Stale** means readings expired after five seconds or a write failed. Commands are blocked until fresh data arrives. Bay graphics can retain old readings.
- **Disconnected** means the reader stopped. Stop the server, reconnect and relaunch. Check pending sessions manually after any interruption. A database change can precede a failed command.

## ESP32 and checkout

Confirm simulated payments in the Driver Portal or use the authenticated admin backup. No cloud dashboard token is needed. If a private start.ps1 requires a legacy payment token, remove that check locally. This branch retains USB serial and simulation modes. Wi-Fi uses the dedicated listener described above.

The supplied Wi-Fi sketch adapts the original teammate firmware. The desktop launcher defaults to simulation. The Python serial defaults are `COM4`, `115200` baud and `IR_ACTIVE_LEVEL = 1`. Confirm the actual port, wiring, sensor polarity, packet format, gate commands and acknowledgements with the firmware author. Validate sensors and fail-safe behavior with the mechanism secured before any physical gate test. Review scanner authorization before enabling hardware access.

## Tests

Run from the project root with both requirements files installed. The Windows Phase 6C.3 validation run passed **204 tests**. This is a recorded result for that revision. Windows-specific checks may be skipped on other platforms.

```powershell
.\venv\Scripts\python.exe -m pip check
.\venv\Scripts\python.exe -m unittest discover -s tests -q
```

To review existing simulation scores, run the first command. For the full offline model benchmark, run the second.

```powershell
.\venv\Scripts\python.exe .\validate_phase5f.py --db .\parking.db --source simulation
.\venv\Scripts\python.exe .\validate_phase5f.py
```

Before a demonstration, check a paid Demo stay and a free Real-Time stay. Confirm the scanner opens on the phone, the bay remains occupied until clearance and the driver pass locks afterward. Press **Stop server** and refresh both browsers to verify shutdown.

## Troubleshooting

| Symptom | Check |
| --- | --- |
| Missing panel packages | Install both requirements files in the same `venv` used by `launch.cmd`. |
| Laptop works but phone fails | Read the active provider and footer. Scan the current QR again after every restart or provider switch. The laptop loopback address works only on the laptop. |
| ngrok falls back to Cloudflare | Check `ngrok version`, `ngrok config check`, port 4040, account limits and the safe error code in the footer. Close a standalone agent for this project and choose **Use ngrok**. |
| Cloudflare shows Unverified | The panel displays a QR after registration while DNS and HTTPS checks continue. Try mobile data. Ready reflects the laptop's check and cannot guarantee phone connectivity. |
| Scanner camera unavailable | Open the HTTPS invitation in the phone browser, allow camera access and check that the QR decoder can load. The scanner uses native detection or jsQR from a CDN. |
| No charge or unexpectedly large fee | Check the mode on the specific session. Changing the default affects future entries only. |
| Prediction rows stay pending | Keep the server awake through the target time. Check matched counts rather than expecting the newest rows to have results. |
| Panel remains on Stopping | Let shutdown finish before relaunching. Check the specific parking processes in Task Manager. Avoid ending unrelated Python or tunnel processes. |

When sharing diagnostics, hide the QR and remove invitation URLs, PINs, credentials and identifying parking records.

## Phase 7A.8 · Automatic bay tracking over ESP32 Wi-Fi

Scan one vehicle at IR1. After the controller reports the entry gate open, park in any free bay. The deck displays sensor readings immediately. The session records the bay after three matching reports with exactly one newly occupied bay. Check the session row for the vehicle ID. A red bay alone indicates occupancy only.

For a move, start with both gates closed, beams clear and no entry or checkout underway. Move one car from Bay 2 to empty Bay 1. Within 20 seconds the old bay should clear and the new layout should arrive three times. Check that the same session now lists Bay 1. The server checks the original layout against all unfinished sessions and changes only the bay number. Sensor readings cannot prove identity or detect two cars swapping places.

If the pending entry is ambiguous, interrupted, restored or reaches 60 seconds, physically verify the car before using recovery. Choose its occupied, unclaimed bay. After a conflicting move, compare the session list with the deck and restore the original positions before retrying. Existing assigned sessions are never remapped just because the server starts. Simulation and USB retain their existing workflows.

## Phase 7A.10 · Admin vehicle recovery

After signing in, open **SQLite Database → Actions → Manage**. All unfinished sessions are listed alongside the most recent 20 records. **Manage entry** opens the same window for a waiting vehicle. The details include timestamps, payment status and recovery history. Use **View** on a closed row.

| Session | Available recovery |
|---|---|
| ACTIVE, waiting | Confirm the occupied bay when recovery is available, or cancel the mistaken entry |
| ACTIVE, assigned | Correct the bay or cancel an erroneous unpaid session |
| PAYMENT_PENDING | Reset the unpaid quote to resume billing from the original entry, or cancel an erroneous session |
| EXIT_AUTHORIZED, including free exits | Verify the vehicle before retrying an exit approval. Complete manually only after physical departure |
| CANCELLED or COMPLETED | Read only |

For cancellation, choose a reason, check the vehicle and session ID, then confirm. Cancellation stops billing, ends driver access and preserves the original record and any previous quote. It is not a refund or an exit authorization. Use Driver PIN to replace a lost PIN privately for an open session. Reopen Manage to see updated history.

In hardware mode, check the actual vehicle before changing its bay. Only fresh, occupied, unclaimed destinations qualify. A cancellation can clear a mistaken record during a disconnect. It cannot recall a gate command already delivered. Keep the gate area clear, check the hardware independently and verify any occupied bay warning. No cancellation changes a physical sensor or operates a gate. In simulation a cancellation frees the simulated bay. Hardware checkout reset needs clear IR2 and a closed exit. Manual completion additionally requires a clear assigned bay. A resend request is logged separately from physical acknowledgement.

On startup each database gets an admin_recovery_log table and session index. It records successful corrections, assignments, cancellations, resets, PIN issuance/replacement, manual completions and exit resend requests. No PIN digits are recorded. The shared admin login does not distinguish individual operators. Back up each database before upgrading. No firmware or model changes are required.

Test using a disposable simulation session. Correct to an empty bay, scan an exit with a fee, reset checkout, then cancel with a reason. Verify the cancelled row remains and the other sessions stay unchanged. On hardware, separately verify that cancelling an erroneous test record does not change the occupied sensor or move either gate.

## Phase 7A.9 · Wi-Fi entry feedback (built on Phase 7A.10)

Scan once after a fresh IR1 detection. A successful scan consumes the request. The panel keeps the real IR1 reading visible and warns if the beam stays blocked. The next car needs a clear beam followed by a fresh detection.

After an entry approval is sent, the server counts consecutive bay reports independently of gate feedback. A single newly occupied bay with three matching reports is a candidate. The dashboard hides the waiting entrance car while showing that unverified bay. A controller-open report can confirm the same entry within 10 seconds of authorization, even if IR1 has cleared or the original four-second command window ended. The command still has at most three sends within four seconds. Once the bay layout changes or IR1 clears, the server stops retries. The controller bit is not an independent physical position sensor.

For a bench check, keep the gate path clear. With IR1 still detected, scan CAR002, verify the controller reports open and occupy Bay 2. Expect one ACTIVE row with Bay 2, PARKED on the HUD while IR1 remains detected, and no new scan until the beam clears and triggers again. Gate closure is not a prerequisite. Verify the actual gate separately.

Without timely opening feedback, after a new IR1 cycle during a pending entry, or after a telemetry interruption, verify the vehicle and use Phase 7A.10 Manage entry. A sensor cannot identify a vehicle by itself. The 60-second entry timeout and recovery protections remain. Updating does not automatically resolve previously stuck records.

## Phase 7D · Two gate LCDs

The Wi-Fi server sends a separate signed display status with each sensor response. Use the matching ESP32 sketch and the STM32/Nios source update supplied with this phase. See [Phase 7D wiring, protocol and bench checks](PHASE7D.md). The physical displays never show a driver PIN or QR prompt. The LCD code does not change payment rules or grant gate authorization.

### Phase 7B.2 · Driver account view

In Quick Demo or a signed-in driver account, Current visits shows the bay, entry time and billing mode. After the exit scan, check the billing cutoff and amount before confirming simulated payment. Exit authorized means permission has been granted. Wait until the barrier is fully open. Once the vehicle clears the exit, Recent history shows a receipt with the physical exit time and billed duration. Demo billing accelerates the billed duration.

If Live changes to Retrying, check connectivity and the dashboard before retrying payment. The portal checks for updates every three seconds. The guest PIN workflow and hardware protocol are unchanged.

### Phase 7B.3 · AI demonstration readiness

Open the admin dashboard above **AI Forecast Demo**. Check both **Model** and **Occupancy history**. A ready model can make a forecast while history warms up. Ready history alone does not guarantee a loaded model or an accurate forecast.

- The source label distinguishes Simulation, USB and Wi-Fi and identifies Quick Demo. The dashboard reads the active database only. USB and Wi-Fi share hardware history. Existing observations survive restarts under the existing seven-day retention rule.
- **Recent samples** counts observations over the last 30 minutes 30 seconds. **Time to full history** counts down in real time to the first usable 30-minute comparison, normally 29 minutes 30 seconds from the first sample. The forecast accepts a sample within 30 seconds of the target. Gaps may cause the display to move back to an earlier stage.
- **Warming up** uses neutral change. **Estimated** uses at least 20 minutes of observations. **Ready** means the target window contains a sample. The next forecast uses the history available when it runs.
- **Waiting for sensors** means hardware data is missing or stale. **Sampling paused** means the latest in-window sample is over 45 seconds old. Check server output and ESP32 sync. No observations are inserted by the readiness panel.
- **Pending forecasts** counts unresolved 30-minute predictions for this source. Check the AI Prediction Log below for matched and missing results. The separate 30-second replay and accelerated billing do not advance live history.

## Phase 8A and 8B · Opt-in Web Push

Stop the launcher, back up your local SQLite files and install the dependencies in the existing virtual environment. Run these commands from the project folder.

```powershell
.\venv\Scripts\python.exe -m pip install -r .\requirements.txt -r .\requirements-panel.txt
.\venv\Scripts\python.exe -m pip check
.\venv\Scripts\python.exe -m unittest discover -s tests -v
.\launch.cmd
```

### Phone setup

1. Use Simulation and Quick Demo first. Wait for the private HTTPS phone link. The local HTTP laptop link cannot enable alerts. Use a separate browser for admin or scanning.
2. **iPhone or iPad with iOS/iPadOS 16.4 or later** — open the private link in Safari. Use Share → Add to Home Screen, enable Open as Web App if offered, and launch the icon. If asked, paste the current private phone link from the control panel on that same trusted domain. The app manifest contains no invitation. See [WebKit's setup notes](https://webkit.org/blog/13878/web-push-for-web-apps-on-ios-and-ipados/).
3. **Android** — open the private link in Chrome outside incognito mode. Check that Android permits notifications for the browser.
4. Select CAR001, sign into a registered driver account, or unlock a valid guest pass. In Parking alerts choose **Enable alerts** and allow notifications. Wait for the test alert. Permission alone does not subscribe a driver. If blocked, restore permission in system or site settings.
5. Lock the phone. On the laptop simulate CAR001 entering with a bay, then scan the exit with a nonzero fee. Check for a payment reminder. Open the portal to confirm simulated payment. Complete the exit and check for a final alert. For a guest, start the visit before unlocking and enabling alerts.
6. Use **Turn off alerts** to stop them. Re-enable after a fresh launch, sign-in or car switch. Only the latest subscription for that account or guest pass receives alerts. If the tunnel domain changes, open the new link and reinstall the Home Screen app from that domain.

### Event and privacy rules

- Events cover entry, parking or a bay change, fee due, paid or free exit authorization, completed visits, cancellations and checkout resets. An entry with an assigned bay sends one parking alert. Alerts begin after opt-in. The server skips outdated events, so a rapid demo may combine steps from the driver's perspective.
- Lock-screen messages omit plates, PINs, fees, pairing codes and invitation links. A notification click only opens a portal. Verify the current visit and physical barrier before moving. Alerts never pay or control the hardware. The driver portal remains usable without notifications.
- Queue records are created in the SQLite parking transaction. Delivery uses a separate worker and encrypted Web Push via the browser's service. Internet access is required. Delivery is best effort. The server retries temporary failures twice, drops stale events and removes expired endpoints. A push service accepting a message does not prove the device displayed it. Check Focus, notification settings and network access.
- Sign-out, replacing a PIN, locking a pass, switching Quick Demo cars and launching a new server retire the corresponding subscriptions. Alerts already accepted by an external push service may still arrive. A guest pass covers a single visit. Use trusted phones only.
- The first alerts setup creates a private local `parking_vapid.pem` automatically. Keep it and local databases private. Do not share or commit them. The optional `PARKING_PUSH_CONTACT` setting accepts an operator contact such as a valid mailto URI. The default uses the HTTPS site origin. No Blynk, paid domain or separate app-store account is needed.
