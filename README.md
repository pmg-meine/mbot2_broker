# mBot2 Broker

One process connects browsers on a computer or terminal server to iPad bridges
on the LAN. Each tab can create its own session, even when every student has
the same loopback address. Each iPad manages one robot and its Bluetooth link.
Run it headless or use the desktop controls and read-only teacher dashboard.
There is no robot driver, interpreter, database, external account or telemetry.
A private LAN is sufficient.

[German classroom setup](docs/src/klassenraum.md) ·
[Protocol 0.2.0](https://github.com/pmg-meine/mbot2_protocol/tree/8738cdb45cce14477510eadcfdbdf77a1c240720) ·
[Classroom v1](https://github.com/pmg-meine/mbot2_protocol/blob/4374cd8a209b8e4e86100a1ec0aee7bc3f727e30/spec/classroom.md)

## Install and try locally

Use Python 3.11 or newer. From a checked-out revision with pipx installed, run

~~~sh
pipx install .
mbot2-broker --version
mbot2-broker config generate > local.json
mbot2-broker config validate --config local.json
mbot2-broker run --config local.json
~~~

Alternatively, use `python -m pip install .` in a virtual environment and
`python -m mbot2_broker run`. In Windows PowerShell 5, use
`mbot2-broker config generate | Set-Content -Encoding ascii local.json` for
the ASCII template. Use Ctrl+C to stop interactively or SIGTERM on Linux.
Configuration errors and bind failures produce nonzero exit codes.

**Development only.** The generated [development file](mbot2_broker/resources/development.json)
uses `ws://127.0.0.1:8765` for a page served at `http://localhost:8000` and
`ws://127.0.0.1:8766` for a simulated native peer without an Origin header.
Both listeners stay on loopback. The advertised WSS address is a placeholder.
Use one of the LAN modes below before scanning real codes. For a first check,
send this single WebSocket text message from the permitted page.

~~~json
{"jsonrpc":"2.0","id":"start","method":"session.create","params":{"versions":["0.2.0"]}}
~~~

Keep the response private. The [pairing trace](tests/fixtures/pairing.json)
shows the subsequent requests with illustrative values.

## Desktop and teacher dashboard

Choose **one** command per server. Use `local.json` for a first look or your
room configuration for a lesson.

| Command | What starts |
| --- | --- |
| `mbot2-broker gui --config room.json` | Desktop controls, student listeners and teacher dashboard |
| `mbot2-broker run --config room.json` | Headless student listeners only, suitable for services |
| `mbot2-broker run --open-dashboard --config room.json` | Student listeners and dashboard, opened in your default browser without Tk |

The package installs aiohttp and psutil. Only `gui` needs a graphical desktop
and Python with Tkinter. Check with `python -m tkinter` using the interpreter
behind pipx. On Windows include Tcl/Tk in the Python installation. On Linux
install the matching Tk package (Debian/Ubuntu `python3-tk`, Arch `tk`) and
launch from the teacher's desktop terminal. On Windows Terminal Server run
one instance in the teacher's protected interactive session. Keep that session
signed in throughout the lesson. Stop any WinSW or systemd instance first.
The GUI starts its own broker and cannot attach to a running service.

![Teacher desktop with a selected room and mixed roster](docs/screenshots/school-desktop.png)

**Open dashboard** opens an authenticated page in the default browser.
**Copy dashboard link** puts the complete link on the clipboard. All page
assets ship locally. A modern browser with JavaScript and tab storage works
offline. The default `http://127.0.0.1:8767` works only on the broker host.
The bare address contains no credential and grants no access by itself.

The broker generates a fresh 256-bit secret in memory at startup. The page
removes the `#token=…` fragment from browser history, authenticates the live
stream with an Authorization header and keeps the token in `sessionStorage`
for reloads. Up to 64 viewers can use the same link. Anyone with the link
can view **all sessions**. Share privately, protect the teacher's desktop and
browser profile, and avoid shared clipboard history, synchronization and
remote clipboard redirection. Keep links out of logs, tickets and screenshots.

Use **Regenerate secret** on the desktop to revoke all links and disconnect
viewers. Connected pages clear their data and request a new link. Student
connections, pairing and robot traffic continue. The web page has no controls
for the broker. **Stop broker** and closing the window ask for confirmation
when sessions are active. **Start broker** starts fresh with a new secret.

![Live roster with an unpaired iPad selected](docs/screenshots/classroom.png)

Select a row to inspect connection state, age, last activity and traffic.
Display numbers stay with a session through reconnection. Ended sessions
disappear and their numbers remain unused until restart. Neither interface
shows real session IDs, pairing or resume credentials, programs or console
output. Both sample about once a second. CPU and resident memory cover the
broker process. Inbound rates count accepted application payloads for routing,
outbound rates count successful sends (1 KB = 1,000 UTF-8 bytes). Totals
count forwarded bytes and messages once, excluding session control, protocol
framing and dashboard traffic.

### Sharing the dashboard on the LAN

The optional top-level `dashboard` object defaults to
`{"host":"127.0.0.1","port":8767}`. Its security settings are independent of
the student WebSocket settings. To share with another computer or tablet,
add or replace this section in the room file, then validate and restart.

~~~json
{
  "dashboard": {
    "host": "192.168.1.23",
    "port": 8767,
    "advertised_endpoint": "https://teacher.school.example:8767",
    "certificate": "/etc/mbot2/teacher-chain.pem",
    "private_key": "/etc/mbot2/teacher-key.pem"
  }
}
~~~

Bind a numeric address, preferably the teacher network interface. Links use
the advertised origin, which must be reachable from the teacher's desktop and
each viewer, match the listener's scheme and port, and have no path, query or
fragment. Wildcard binds require a specific advertisement. Use PEM files as
described under Certificates, an exact advertised DNS or IP SAN, and a CA
trusted on every viewer. Allow inbound TCP 8767 only from authorized teacher
devices on the private network. Keep the port closed for local use.

**Unencrypted LAN access exposes the bearer secret and monitoring data to
interception and tampering.** Only on a trusted isolated network, omit both
PEM fields and explicitly use e.g.
`"dashboard": {"host":"192.168.1.23","port":8767,"allow_insecure_lan":true}`.
The resulting link uses HTTP on that private IP. There is no automatic fallback.

## One school configuration for two rooms

The optional [school example](mbot2_broker/resources/school.json) uses the
shared fictional Demo School profile. Generate that example only for an
explicitly trusted LAN. **WS is unencrypted** and exposes registration,
credentials and robot traffic to interception and modification. Use direct
WSS on shared networks.

~~~sh
mbot2-broker config generate --school --tls-mode disabled > school.json
mbot2-broker config validate --config school.json
mbot2-broker gui --config school.json
~~~

1. Replace the example school and room IDs, names, exact SSIDs and addresses
   locally. Keep IDs stable. Set the exact browser origin, e.g.
   `https://pmg-meine.github.io` only if you trust **every** project on that
   host. Save UTF-8 JSON with unique keys. On Windows use Python UTF-8 mode
   (`PYTHONUTF8=1`) for non-ASCII names. Keep the file out of Git.
2. Deploy the same file on both terminal servers. Keep browser access on
   `127.0.0.1:8765`. Permit the room port (TCP 8766 in the example) from the
   iPad network only. No extra presence port, device discovery or dashboard
   access is needed. For a service use `mbot2-broker run --config school.json`.
3. Check the selected room at validation and launch. The broker enumerates
   local interfaces with psutil, ignores wildcard and loopback addresses,
   normalizes IPv4-mapped IPv6 and matches by exact IP. Repeated interface
   addresses count once. DNS names require exclusively private IPv4 or
   unique local IPv6 answers. Prefer a single reserved address per room.

| Assigned addresses in the example | Result |
| --- | --- |
| `10.10.1.20` | Computerraum A, `ws://10.10.1.20:8766` |
| `10.10.1.21` | Computerraum B, `ws://10.10.1.21:8766` |
| Neither | Visible standalone status, loopback fallback and no registration or school QR |
| Both | Choose in Tk or pass e.g. `--room school-demo/room-b` to `config validate`, `run` or `gui`. Only matched rooms are eligible |

With `schools` present, `endpoints.bridge` is the explicit **loopback-only**
standalone fallback. Its example advertisement `ws://10.10.1.254:8766` is
synthetic. Do not scan pairing codes in this state. Check the room assignment
before a lesson. A match replaces the bridge bind IP, port and advertisement
with the selected local address, room port and **exact** profile URL. The
browser, dashboard, origin checks and TLS policy remain independent. Omit
`schools` entirely for existing home or standalone installations.

School mode accepts `tls.mode` of `disabled` with WS or `direct` with WSS
throughout the configuration. Development and proxy modes remain available
without profiles. For direct TLS, use the four certificate and key settings
from [windows.json](examples/windows.json), change all bridge URLs to WSS
and provision the same paths locally with the appropriate server certificates.
The advertised name or IP must match a certificate SAN, including for the
fallback if used. Private keys stay on their respective servers. An invalid
profile or transport conflict blocks startup. There is no downgrade.

### Onboard iPads and read the roster

Choose **Show school QR code** on the teacher desktop. The broker generates
[one school QR](docs/screenshots/school-qr.png) locally with qrcode and Pillow.
It contains only the selected school's complete `mbot2-school` v1 profile,
including all its rooms. Compact UTF-8 JSON is limited to 2,048 bytes at
error correction M. SSIDs are distinct, case-sensitive and at most 32 UTF-8
bytes each. No passwords, keys, dashboard links or pairing data belong in
this profile. Share it only with intended users.

Review the school, SSIDs and room URLs on the iPad before accepting. After
an address change update both servers, restart and rescan with the same
school ID to offer replacement. The iPad checks the SSID locally and asks
for a room. The school QR grants no hardware access. Use the separate
pairing QR below for a robot.

- A fresh browser socket sends `classroom.register` with
  `{"version":1,"kind":"browser"}` and inherits the selected room. An iPad
  sends `kind: "ipad"` with matching `schoolId` and `roomId` on the native
  listener. See the [complete exchanges](tests/fixtures/classroom/).
- Each registration is one **Classroom** row. It uses no hardware slot,
  permits only Ping/Pong and close, and has no application traffic. The
  roster is available only on the teacher desktop and authenticated dashboard.
  Display numbers are local to the running broker. There are no device IDs,
  student names or persistent records. Registered counts are a subset of the
  online browser/iPad totals. Viewers are counted separately.
- For hardware, close the presence socket first and pair on a fresh socket.
  **Waiting** is an explicit hardware session. A **Paired** row counts two
  online clients. Legacy participants follow the same counting rules.
  **Reconnecting** keeps the row and counts only online roles. Wait for
  recovery to finish before registering again. A delayed close can briefly
  overlap a reconnect. The broker never merges clients by IP.
- Closing a socket removes its registration. WebSocket Pings run every
  20 seconds with a Pong timeout of at most 10 seconds. On late startup or
  restart, eligible clients retry with backoff and jitter. A room mismatch
  needs correction. Only presence can recover automatically after a broker
  restart. No authorization or command is replayed.

## Browser and iPad without certificates

Use this option only on an **explicitly trusted LAN**. Both connections are
**unencrypted**. Anyone who can intercept traffic can read or change pairing
and resume tokens, student programs, console output and robot commands. On
shared or untrusted networks use verified WSS on both links.

1. Install the broker as above and stop any development instance. Generate
   the [trusted LAN template](mbot2_broker/resources/trusted-lan.json).

   ~~~sh
   mbot2-broker config generate --tls-mode disabled > room.json
   ~~~

2. Replace both occurrences of `192.168.1.23` with this room server's
   reserved LAN address. Each room uses its own file. The template sets
   `tls.mode` to `disabled`, binds the bridge to `192.168.1.23:8766` and
   advertises `ws://192.168.1.23:8766`. No proxy or certificate is needed.
   For all interfaces explicitly set only `endpoints.bridge.host` to
   `0.0.0.0` or `::`. Always advertise a specific reachable address.
3. Restrict inbound TCP 8766 to the trusted iPad subnet. Keep TCP 8765 on
   loopback. The template allows the Toolbox using
   `"allowed_origins": ["https://pmg-meine.github.io"]`. This grants access to
   **all projects sharing that Pages origin**, including scripts they load.
   Use a dedicated origin if any of them are outside your control.
4. Validate and start the broker. Check the unencrypted warning and the
   browser, bridge and advertised addresses in the startup log.

   ~~~sh
   mbot2-broker config validate --config room.json
   mbot2-broker run --config room.json
   ~~~

5. Connect the Toolbox to `ws://127.0.0.1:8765`, create a session and scan
   its QR code with a protocol 0.2.0 bridge. Check the room address and
   the unencrypted indicator. Verify browser local-network permissions
   and HTTPS-to-loopback WS policy on each target platform. If the browser
   blocks that connection, configure verified WSS.

The default `config generate` and `run` without a configuration still use
loopback development settings. They never enable a LAN listener automatically.

## Architecture

~~~mermaid
flowchart LR
    subgraph Computer
      A[Browser A] -->|loopback WS or WSS| B
      C[Browser B] -->|loopback WS or WSS| B
      B[Browser listener] --> S[In-memory sessions]
      S --> D[Bridge listener]
      S --> M[Monitoring snapshots]
      B --> P[Classroom presence]
      D --> P
      P --> M
      M --> T[Tk desktop]
      M --> W[Dashboard server]
    end
    W -->|Authenticated stream| V[Teacher browsers]
    D <-->|LAN WS or WSS| E[iPad A]
    D <-->|LAN WS or WSS| F[iPad B]
    E <-->|BLE| G[Robot A]
    F <-->|BLE| H[Robot B]
~~~

`application.py` uses simple-python-app for CLI dispatch, JSON file loading,
logging, errors and process lifecycle. `config.py` checks the settings and
loads certificates. `broker.py` runs two asyncio WebSocket listeners and
periodic maintenance. `transport.py` owns each connection's bounded FIFO and
writer. `protocol.py` validates JSON and selects offline schema validators.
`sessions.py` performs synchronous state transitions on the event loop so
two simultaneous joins cannot consume one token. `routing.py` tracks only
the current pair's pending calls, negotiated limits and capabilities.
`runtime.py` starts optional monitoring alongside the broker. `monitoring.py`
samples process resources off the event loop and copies only summary fields.
`desktop.py` exchanges snapshots and commands with the asyncio worker via
thread-safe queues. `dashboard.py` streams snapshots to independent viewers
with bounded write times. Student routing never waits for a viewer.

## Pairing and recovery

~~~mermaid
sequenceDiagram
    participant C as Browser
    participant B as Broker
    participant I as iPad
    C->>B: session.create (versions)
    B-->>C: Private binding and pairing object
    C-->>I: Scan pairing object or enter manually
    I->>B: session.join (sessionId, pairingToken, versions)
    B-->>I: Private binding
    B-->>C: session.participantChanged (joined)
    C->>B: bridge.hello
    B->>I: bridge.hello
    I-->>B: Version, limits, capabilities
    B-->>C: Original response
    C->>B: robot.getStatus
    B->>I: robot.getStatus
    I-->>B: Status
    B-->>C: Status
    I--xB: Wi-Fi loss
    B-->>C: session.participantChanged (offline)
    I->>B: session.resume (role, sessionId, resumeToken, versions)
    B-->>I: Rotated private binding
    B-->>C: session.participantChanged (resumed)
    C->>B: New bridge.hello
~~~

1. The browser renders **only** `result.pairing` as UTF-8 JSON. For manual v1
   entry show its exact endpoint, session ID, single-use token and remaining
   validity. The iPad reconstructs the same object with `type` set to
   `mbot2-pairing` and `version` set to 1. The broker measures expiry from
   issuance. Never put pairing or resume secrets in a URL or display a resume token.
2. `session.pairing.renew` replaces outstanding credentials while the bridge
   slot is empty. Clear old displays on renewal, join and expiry. The bridge
   submits the token once. The broker advertises version, message size,
   lifetime and grace in the binding. `session.getStatus` exposes slot
   presence to participants without disclosing credentials.
3. After pairing, replacement or resume the client sends `bridge.hello`
   offering only `0.2.0`. The broker forwards validated requests, matching
   replies and bridge events unchanged in order. The bridge enforces robot
   ownership, operation state and user confirmation. Choose a fresh string
   RPC ID across all methods, including after reconnect.
4. Transport loss clears pending routes, queued application traffic, hello
   and any unused pairing token. Each offline role owns its slot until
   grace expires. Resume on the same listener using that role's private
   token and the same scheme, host and port. A changed endpoint requires
   fresh pairing. Save the rotated token. An unpaired returning browser must
   renew pairing. Query status and subscribe again after hello. Reconcile
   interrupted uploads by ID. The broker never replays requests.
5. Bridge `session.leave` frees its slot and requires explicit renewal.
   Client leave, client `session.close`, the first elapsed grace period,
   idle or absolute expiry terminate the session. Connected peers receive
   `session.closed`. Shutdown ends all sessions. A restart requires pairing
   again.

## Configuration

The framework reads JSON. `--config` overrides the search for
`mbot2-broker_config.json` in the current directory and then the user's home.
The packaged development file is the fallback. Use an absolute configuration
path and a protected working directory for a service. Relative PEM paths
resolve against the working directory. Unknown fields fail validation.
See the [configuration schema](mbot2_broker/resources/application_config_schema.json).

| Setting | Default or requirement |
| --- | --- |
| `endpoints.browser` | Required `127.0.0.1`, `::1` or `localhost`, port and exact `allowed_origins` list |
| `endpoints.bridge` | Required bind host, port and independent `advertised_endpoint` |
| `tls.mode` | Required `direct`, `proxy`, trusted LAN `disabled` or loopback `development` |
| `dashboard` | Optional [teacher listener](#sharing-the-dashboard-on-the-lan), loopback port 8767 by default |
| `pairing.token_lifetime_seconds` | 120, maximum 120 |
| `pairing.failed_attempts_per_minute` | 120 failed joins and resumes across the broker, five per socket |
| `sessions.max_sessions` | 40, creation capped at twice capacity per minute |
| `sessions.reconnect_timeout_seconds` | 60 per role, range 1–600 |
| `sessions.idle_timeout_seconds` | 3600 since last accepted request. Send `bridge.ping` during long passive monitoring |
| `sessions.lifetime_seconds` | 28800 absolute, maximum 86400 |
| `limits.connections_per_listener` | 64, at least the session capacity |
| `limits.registrations_per_listener` | 64 classroom registrations per role, also subject to the shared socket limit |
| `schools` | Optional nonempty list of [school profiles](#one-school-configuration-for-two-rooms) |
| `limits.max_message_bytes` | 262144 UTF-8 bytes, range 4096–1048576 |
| `limits.queue_size` | 16 outbound messages per connection, range 1–16 |
| `limits.timeout_seconds` | 10 for opening, binding, RPC responses, sends and pong timeout |
| `logging.level` | INFO, also DEBUG, WARNING or ERROR |

Session and hello messages are limited to 4096 bytes. Application traffic
uses the smallest negotiated ceiling. Compression is disabled. Each socket
allows 500 messages and 4 MiB in a one-second window. Up to 32 requests
may be pending. Each logical participant can issue 65536 unique request
IDs before needing a new session. A stalled writer, exhausted queue or
excessive ingress disconnects that socket. Connection limits apply to
established sockets. Use network controls for handshake floods.

## Deployment

| Environment | Start from | Operation |
| --- | --- | --- |
| Trusted home or classroom LAN | [trusted-lan.json](mbot2_broker/resources/trusted-lan.json) | Unencrypted WS on both links, explicit opt-in |
| Windows terminal server | [windows.json](examples/windows.json) | One process per room server across all desktop sessions |
| Arch Linux or another Linux host | [linux.json](examples/linux.json) | Run alongside the browsers, optionally under systemd |
| Home PC or Mac | [home.json](examples/home.json) | Replace both example IPs with the PC's reserved LAN IP and run interactively |
| Reverse proxy | [proxy.json](examples/proxy.json) and [nginx.conf](examples/nginx.conf) | Local TLS browser listener and a same-host proxy for iPads |

**Network and trust.** Replace example names, ports, paths and origins.
Allow inbound TCP 8766 only from the iPad subnet on the private network
profile, or TCP 443 to the proxy instead. Keep TCP 8765 on loopback. No
router port forwarding or public DNS is required. Check VLAN routing, Wi-Fi
client isolation and local DNS from the actual iPad.

**Advertisement.** Use `ws://host:port` in `disabled` mode and
`wss://host:port` in `direct` and `proxy` modes. The isolated development
template retains a WSS placeholder for simulated pairing. A TLS failure
never triggers a downgrade. Use an explicit port, no path, and a dotted
DNS name, canonical IPv4 address or bracketed IPv6 address. Wildcard,
loopback, link-local and multicast destinations are forbidden. WS is
restricted to `10.0.0.0/8`, `172.16.0.0/12`, `192.168.0.0/16` and `fc00::/7`.

The broker checks every DNS answer at validation, startup, creation and
renewal. Empty, mixed valid/invalid and failed results prevent issuance.
If an older development file references an unresolved `broker.local`,
regenerate the development template for offline testing. The browser
renders the exact URL unchanged. The iPad must approve the destination
and verify DNS answers and the connected peer on every connection.

**Certificates.** Use a trusted internal CA or a trusted home CA. Install
its public root on the computer and iPads through the appropriate device
management or trust settings. Keep the CA key offline. In direct mode,
`browser_certificate` and `browser_private_key` serve the browser. Include
the configured loopback IP as an IP SAN or `localhost` as a DNS SAN. `certificate` and `private_key`
serve the bridge. Include the exact advertised DNS or IP SAN. Supply PEM
chains leaf first and matching unencrypted PEM keys readable only by the
service identity and administrators. The broker checks keys, leaf validity
and exact SANs. Clients verify chain trust. Restart after rotation. In proxy
mode the proxy holds the bridge certificate and forwards WebSocket upgrades
to a loopback-only plaintext backend. Preserve Origin and disable payload
tracing. Only use this mode where the host and local processes are trusted.

**Browser security.** Connect to the exact configured Host and port.
`localhost` binds to IPv4 loopback and accepts the `localhost` authority.
Use `[::1]` in URLs for the `::1` binding. Prefer dedicated HTTPS origins, with non-default
ports when used and no path or trailing slash. Local HTTP development is
limited to localhost and loopback. Every script hosted at a trusted origin
can act as a browser client. A shared origin such as a multi-project Pages
host trusts every project on that host. Host and Origin checks protect
against web pages. Native processes can set headers themselves. Protect
the terminal server, restrict local accounts, and treat both participants
and displayed output as untrusted. QR codes grant bearer access until
consumption, renewal or expiry.

**Windows service.** With a dedicated low-privilege identity, prepare
`C:\ProgramData\mBot2` and install the reviewed checkout from its root.

~~~powershell
py -3.12 -m venv C:\ProgramData\mBot2\venv
C:\ProgramData\mBot2\venv\Scripts\python.exe -m pip install .
C:\ProgramData\mBot2\venv\Scripts\mbot2-broker.exe config validate --config C:\ProgramData\mBot2\config.json
~~~

Place [the WinSW example](examples/mbot2-broker.xml) beside a reviewed
WinSW executable named `mbot2-broker.exe` in that directory. Run the wrapper's
`install` command as administrator, set the service logon identity and file
ACLs, then use `start`. Test stop and restart outside lessons. Check wrapper
logs and Event Viewer. Avoid starting another instance at each student login.

**systemd.** Provision a locked `mbot2` service account, a root-managed
virtual environment at `/opt/mbot2/venv` and `/etc/mbot2/config.json`.
Install the checkout with `/opt/mbot2/venv/bin/python -m pip install .`.
Validate as the service user. Install [the unit](examples/mbot2-broker.service)
under `/etc/systemd/system/`, then run `systemctl daemon-reload` and
`systemctl enable --now mbot2-broker` as administrator. Inspect
`journalctl -u mbot2-broker`. On macOS or Windows desktop the interactive
pipx installation is sufficient.

**Updates.** Between lessons, stop the broker, retain the previous wheel
and configuration, and install the reviewed replacement wheel with
`pipx install --force ./path/to/wheel.whl` or the service environment's
`python -m pip install --upgrade ./path/to/wheel.whl`. Validate, restart,
check versions and pair a test client. Roll back by reinstalling the previous
wheel and restoring its configuration.

## Diagnostics

Structured stderr events include startup settings, connection and session
transitions, numeric RPC errors and resource failures. Every minute INFO
reports active sockets, waiting, paired and disconnected sessions, transferred
messages and bytes, and failed credentials. Limit access to the console,
journal and service logs. Plain `run` exposes no monitoring endpoint. Source,
console output, credentials and message bodies are never written by the
broker. Keep transport tracing disabled in proxies and custom logging setups.

| Symptom | Check |
| --- | --- |
| Startup failure | Run `config validate` as the service identity. Check PEM permissions, SANs, time and occupied ports |
| Dashboard unavailable | Check its bind address and port. Student listeners continue on dashboard bind failure. Restart between lessons |
| Dashboard disconnected or revoked | Reload after network loss. After revocation or restart obtain a fresh link from the teacher desktop |
| Browser rejected | Match Origin exactly and connect to the configured IP and port. Check certificate trust and browser local network permissions |
| iPad cannot connect | Verify LAN address, trust, subnet firewall and proxy upgrade. A development server has no LAN listener |
| -32012 or -32014 | Renew expired pairing or use the correct role's latest resume token |
| -32017 | Check capacity, pending calls, queue pressure, message limits and recent failed attempts |
| -32018 or -32020 | Query session status, restore the missing peer, repeat hello and reconcile state |

## Development and compatibility

Based on [template_project_python](https://github.com/twyleg/template_project_python/tree/a7f506d169ea8fb9fd21afcc045de8cc5c59af56)
and [simple_python_app](https://github.com/twyleg/simple_python_app/tree/0759d9fca0038b0ae7266a5ac7a4a09856c1e5f9)
0.4.2. Setuptools metadata and console entry points live in `pyproject.toml`.
There is no release automation.

~~~sh
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -e . -r requirements.txt tox
pytest -q
tox -e type,lint,docs,cli
python -m build
~~~

On Windows activate with `.venv\Scripts\Activate.ps1`. Tox also provides
`py311` through `py314`. Tests need no hardware or network beyond loopback.
They replay broker and application traces, exercise TLS, disconnect and
resume both roles, and use 40 simultaneous same-IP sessions with colliding
IDs and a deliberately stalled writer. Dashboard tests exercise authenticated
HTTP streams, HTTPS, revocation during student traffic and clean shutdown
without requiring a display. Verify actual iPad trust, Wi-Fi,
browser permissions, service startup and BLE behavior on target systems.

For the optional desktop test use a graphical session or a virtual display
with Tk. In the development environment run `python -m pip install playwright`,
`python -m playwright install chromium`, then `MBOT2_TEST_DESKTOP=1 pytest -q`
(in PowerShell set `$env:MBOT2_TEST_DESKTOP = "1"` first). This drives Tk and
two Chromium viewers on loopback. It substitutes the OS browser launcher,
clipboard and confirmation dialogs so it can run unattended.

The shared [schemas](mbot2_broker/schemas) and [conformance fixtures](tests/fixtures)
are vendored from `pmg-meine/mbot2_protocol` commit
`8738cdb45cce14477510eadcfdbdf77a1c240720`, protocol `0.2.0` and pairing
format v1. This broker negotiates only `0.2.0`. Update browser and iPad
clients together. The broker package version is independent of the wire
version. For upgrades review the pinned specification, refresh the bundle
and fixtures together, update the version and rerun conformance tests.

Classroom v1 is pinned separately to protocol PR #4 commit
`4374cd8a209b8e4e86100a1ec0aee7bc3f727e30`. The [classroom schemas](mbot2_broker/schemas/classroom)
and [shared fixtures](tests/fixtures/classroom) are used offline.
`tests/test_classroom.py` uses zxing-cpp to decode the QR, exercises the
registration errors and lifecycle checkpoints, and runs 25 browser tabs and
25 iPads through delayed startup, pairing, disconnect and restart on loopback.
Screenshots use simulated interfaces and isolated test ports.
