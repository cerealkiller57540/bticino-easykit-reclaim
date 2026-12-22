# The always-on client (`service/`)

This is the client that runs in production in the author's house, copied byte for byte:
`bticino_doorbell.py` and `bticino_live.py` are the deployed files. Only the per-install values
were moved out of the code into a JSON file, so you can run them with your own values.

It is a **reference implementation, not a package**. It fits one house and one door station. Read
it, adapt it, and expect to change paths and names. You can only use it once you have done
§3–§6 of the [main README](../README.md): extracted your TLS identity, built mbedTLS 3.6.x and
pjproject, and seen your own `REGISTER` get a `200 OK`.

## What it does

| Feature | README section | MQTT |
| --- | --- | --- |
| Ring detection | §9 | `bticino/sonnette/state` → `ring` |
| Visitor photo on ring | §9 | `bticino/portier/photo` (base64 JPEG, retained), `bticino/portier/photo/event` (JSON `{"fichier", "debut"}`, not retained) |
| Outcome of each call | §9 | `bticino/portier/appel` (JSON, retained) |
| Local door/gate/light opening | §8 | `bticino/portier/cmd`, payload = a key of `open_targets` (**never retained**) |
| Answering machine | §11 | `bticino/repondeur/set` (`ON`/`OFF`), `.../state` (retained), `.../message` (JSON `{"ogg_b64", "duree_s", "debut"}`) |
| Live view of the entrance | §10 | `bticino/live/set` (`ON`/`OFF`), `.../state` |
| Live view ready to play (`ON` once go2rtc has the stream: make a dashboard card wait for this one) | §10 | `bticino/live/pret` |
| Availability | — | `bticino/sonnette/availability` (`online` only once `REGISTER` has succeeded) |

All entities are created by MQTT Discovery under `homeassistant/...`. The open buttons come from
the keys of `open_targets`, one button per key.

Topic names, the `open_targets` keys (`gache` = door lock, `portail` = gate, `lumiere` = light)
and the JSON field names are in French. The code, comments and log messages are in English.
A few short words inside log lines are French too (the reason a live stopped, for example).
These names were left as they are on purpose: the author's Home Assistant entities and
automations depend on them, and the published files stay identical to the deployed ones. Rename
them if you like.

## Files

```text
service/
  bticino_doorbell.py      the SIP endpoint: pjsua wrapper + MQTT (Python 3, paho-mqtt)
  bticino_live.py          tails the growing call AVI and pushes it to go2rtc over RTSP
  site.example.json        the per-install values (copy to /etc/bticino/site.json)
  systemd/
    bticino-doorbell.service
    bticino-doorbell.service.d/{site,live,watchdog}.conf
    bticino-live.service
```

`<user>` in the unit files is the account the service runs as.

## Requirements

- **The patched pjsua** from [`../pjsua-patch/`](../pjsua-patch/), built against mbedTLS 3.6.x
  with video and ffmpeg enabled. It adds one AVI per call at the panel's native 400×288 and, on the
  outgoing live call, the door station address plus a `sendrecv` video offer.
- `python3`, `python3-paho-mqtt` (1.x or 2.x), `ffmpeg`, `stdbuf` (coreutils).
- An MQTT broker with an **ACL** on `bticino/portier/cmd` (see §9: that topic drives a relay).
- For the live view only: [go2rtc](https://github.com/AlexxIT/go2rtc) on the same host, with an empty
  stream named `portier` that accepts RTSP publishing on `127.0.0.1:8554`. In Home Assistant, a
  `generic` camera points at that stream. Leave the RTSP server **without a password** and restrict
  port 8554 to the Home Assistant host with the firewall instead. A password would travel in clear
  (Basic auth) on every connection. See §10 of the main README.
- systemd ≥ 250 with `systemd-creds` and a TPM2 if you want the sealed credentials below. The
  bench mode reads the secrets through [`rbw`](https://github.com/doy/rbw) instead.

## Setup

### 1. Lay out the files

The code expects this layout under the service user's home (change the constants if you want
another one):

```text
~/bticino-proof/
  bticino_doorbell.py
  bticino_live.py
  pjsua-btck-2.18-r2                 the patched binary (a stable copy, outside the build tree)
  pjproject/pjsip-apps/bin/pjsua-x86_64-pc-linux-gnu   fallback: stock pjsua, ring only
  repondeur/annonce_prod.wav         the answering-machine greeting
  avi_debug/                         only used with BTCK_DEBUG_KEEP=1
```

### 2. Pin the binary checksum — required

At startup the client hashes the patched binary and compares it with `PJSUA_SHA16`. If they differ,
the client **quietly falls back** to the stock pjsua. Rings are still detected, but there is no
photo, no answering machine and no live view, and the only sign is one log line. The value in the
file is the hash of the author's build. Yours will be different, so set it:

```bash
cp <pjproject>/pjsip-apps/bin/pjsua-x86_64-pc-linux-gnu ~/bticino-proof/pjsua-btck-2.18-r2
sha256sum ~/bticino-proof/pjsua-btck-2.18-r2 | cut -c1-16
# put that value in PJSUA_SHA16 in bticino_doorbell.py
```

The check is there so that a rebuild or a relink can't quietly swap in a different binary. Keep it.

### 3. The site config

Copy `site.example.json` to `/etc/bticino/site.json` (`root:root`, mode `600`) and fill it in:

- `sip_user`: your certificate CN, which is also the SIP user (§6);
- `sip_domain`: the SIP domain you register against;
- `sip_proxy`: `<doorstation-ip>:<port>` of the door station's SIP-TLS listener;
- `open_targets`: the relay deviceAddrs (§8), one per button;
- `mqtt_host` and `mqtt_port`: your broker;
- `vault_sip` and `vault_mqtt`: `rbw` item names, used only in bench mode (see below).

systemd hands it to the service as the `site` credential (`site.conf`). On the bench, point
`BTCK_SITE` at the file.

The door station's own deviceAddr (needed only for the live view) goes in a separate file,
`/etc/bticino/devaddr_platine` (one UUID, mode `600`), handed over by `live.conf`. Without it,
everything except the live view still works.

### 4. Seal the secrets

Five secrets are needed: the client key, the client certificate (all PEM blocks), the SIP
password, the MQTT username and the MQTT password. Seal each one to the TPM, one file per secret:

```bash
sudo install -d -m 700 /etc/bticino/creds
# example for the SIP password; do the same for sip.key, sip.crt, mqtt.user, mqtt.pw
sudo systemd-creds encrypt --with-key=tpm2 --name=sip.pw /path/to/sip.pw /etc/bticino/creds/sip.pw.cred
sudo shred -u /path/to/sip.pw
```

The `--name` must match the credential name in the unit. systemd decrypts the secrets into a tmpfs
before the service starts, so no password manager is needed at boot.

**Bench mode** (started by hand, no `CREDENTIALS_DIRECTORY`): the client reads the same secrets
from `rbw`:

- the `vault_sip` item holds the SIP password, and its notes hold the EC private key and the
  certificate PEM blocks;
- the `vault_mqtt` item holds the MQTT username and password.

### 5. Install the units

```bash
sudo cp systemd/bticino-doorbell.service systemd/bticino-live.service /etc/systemd/system/
sudo cp -r systemd/bticino-doorbell.service.d /etc/systemd/system/
# replace <user> in the copies, then:
sudo systemctl daemon-reload
sudo systemctl enable --now bticino-doorbell.service bticino-live.service
journalctl -u bticino-doorbell -f    # expect "patched pjsua OK", then "REGISTER 200"
```

### 6. The greeting

`repondeur/annonce_prod.wav` must be **16 kHz, mono, 16-bit PCM**. Any other format is refused, and
the answering machine stays unavailable. Put a little silence at the start and at the end. The
player is rewound by keeping it connected for exactly the file's length, and the silence absorbs
the few milliseconds of drift per call.

## What stays on the Home Assistant side

These are not published here, because they are specific to the author's house. You write them yourself:

- an automation on `bticino/portier/photo/event` (for example, send the photo as a notification).
  `debut` is the same text as in `bticino/portier/appel`, so you can match a photo with the outcome
  of its call, which normally arrives later;
- a consumer for `bticino/repondeur/message`, which decodes `ogg_b64` and sends the Ogg/Opus clip
  wherever you want it;
- whatever switches the answering machine on when nobody is home (see the presence trap in §11);
- the go2rtc stream and the `generic` camera for the live view, plus a card that is visible only
  while the live switch is on (§10).

## Environment variables

| Variable | Used by | Purpose |
| --- | --- | --- |
| `CREDENTIALS_DIRECTORY` | doorbell | set by systemd; selects service mode |
| `RUNTIME_DIRECTORY` | doorbell | set by systemd (`/run/bticino`); `/dev/shm/bticino` on the bench |
| `BTCK_SITE` | doorbell | path to `site.json` in bench mode |
| `BTCK_DEBUG_KEEP=1` | doorbell | keep each ring's AVI in `BTCK_DEBUG_DIR` (timing measurements; off by default) |
| `BTCK_DEBUG_DIR` | doorbell | where those AVIs go |
| `BTCK_LIVE_DIR` | live | where the call AVIs appear (default `/run/bticino`) |
| `BTCK_LIVE_URL` | live | RTSP publish URL (default `rtsp://127.0.0.1:8554/portier`) |

`BTCK_DEVADDR` is set by the client itself from the `devaddr` credential and read by the patched
pjsua. Never put it on a command line.

## Things to know

- **Upgrading from an earlier version of this repo:** `bticino/portier/photo/event` used to carry a
  bare file name and is now JSON, so update the automation that reads it. The binary name and
  `PJSUA_SHA16` changed as well: rebuild with the current patch.
- **The answering machine picks up after 10 s** (`REP_ANSWER_S`), then records up to 30 s
  (`REP_MSG_S`). Anyone slower than that on the indoor unit loses the race, so tune it.
- **A live call blocks the photo of a ring.** Only one call owns the recorder. If someone rings
  while the live view is on, the ring and its outcome are still published, but without a photo.
- **A live call is capped.** The client hangs up after 180 s (`LIVE_MAX_S`) if nothing else ended
  the call, and gives up after 10 s (`LIVE_BIND_S`) if pjsua never placed it.
- **`REP_DIAG` is a diagnostic, off by default.** Set to `True`, it copies the pjsua output to the
  log during an answering-machine call, without the SIP and SDP lines, which carry the SRTP keys.
- **Logs are scrubbed.** `log()` masks every `inline:` SRTP key and every UUID before it writes to
  journald. Keep that if you add log lines: the live call's INVITE carries the door station's
  deviceAddr.
- **One registration per account** (§8). Don't run the bench client while the service is running:
  the second `REGISTER` evicts the first, and nothing is listening for the doorbell anymore.
- **Timings are measured on one device.** Examples: 29.7 s for an unanswered ring, about 18 s for
  the CANCEL when someone answers on the indoor unit, about 63 s before the door hangs up an
  outgoing call, and frame 10 for the photo. Measure yours before you trust them.
- **What has been tested.** The current version ran a bench of ten call scenarios between two local
  pjsua instances (cancelled, answered, cut during the greeting, live, ring during a live, and so
  on), and two real live calls at the door. The early photo and the 10 s pick-up have not yet been
  through a real ring.

## License

MIT, like the rest of the repo (see [`../LICENSE`](../LICENSE)). Note that the pjsua patch in
`../pjsua-patch/` is under PJSIP's license instead.
