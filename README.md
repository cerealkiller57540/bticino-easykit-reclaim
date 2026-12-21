# Reclaiming a BTicino / Legrand EasyKit door station on the local network

> **Status: the hard parts are proven in production.** The reverse-engineering chain below works
> end to end: the TLS client identity is recovered from the vendor app, the mutual-TLS handshake to
> the door station succeeds, and a SIP `REGISTER` is accepted (`200 OK`) — all on the LAN, with no
> cloud. On top of that, a background client **catches the incoming call and grabs a photo of the
> visitor on ring** ([§9](#9-catching-the-ring-and-grabbing-a-photo)), the gate/lock is
> **opened locally** over the same SIP channel ([§8](#8-opening-the-door-locally)), the client can
> **answer and record a message** from the visitor instead of only photographing them, and a **live
> view of the entrance can be pulled on demand** by placing an outgoing call to the door station
> itself ([§10](#10-seeing-the-entrance-on-demand--a-live-view)) — all four running and proven end
> to end, all cloud-free. What is left after that is polish on all of these; see
> [§11](#11-work-in-progress--where-this-is-going).
>
> **What this does.** This project *reads* the door station — it knows when someone rings and grabs
> a photo of the visitor on ring — and it *drives* it: the gate/lock-release command travels over
> the **same local SIP channel**, as a small SIP `MESSAGE`, with **no cloud** (see
> [§8](#8-opening-the-door-locally)). Earlier write-ups (this one included, in an earlier revision)
> claimed opening had to go through the vendor cloud over HTTPS. Reading the decompiled app
> ([§2](#2-decompiling-the-app--the-backbone)) showed that is false: it is local, and it is proven.
>
> **What this repo is — read this before you judge reproducibility.** This is a **method with
> proofs**, not a drop-in product. [`scripts/`](scripts/) reproduces the hard, transferable parts:
> the toolchain build, the decompile, the Frida identity capture, the TLS handshake and the SIP
> `REGISTER`. The always-on client that ties it together — catch the ring, write the AVI, pull the
> frame, publish over MQTT, emit the open `MESSAGE`, answer and record, pull the live view
> ([§8](#8-opening-the-door-locally)–[§11](#11-work-in-progress--where-this-is-going)) — is
> published in [`service/`](service/), byte for byte the files running in the author's house, with
> every device-specific identifier moved out to a config file that never leaves the owner's machine
> ([§7](#7-handling-the-identity-safely)). It needs the small pjsua patch in
> [`pjsua-patch/`](pjsua-patch/). It is a reference implementation for one house, not a package:
> expect to adapt it.
>
> **One load-bearing caveat, up front:** the whole approach rides on **mbedTLS 3.6.x**, whose LTS
> support ends around **March 2027**, because the door only speaks static-ECDH cipher suites that
> mbedTLS 4.x and modern OpenSSL have removed. After that you are on an out-of-support TLS library
> or your own fork. This is structural, not a detail — see [§4](#4-the-tls-wall-static-ecdh-and-why-openssl-wont-do).

## Why bother — planned obsolescence

The hardware is a competent little SIP/TLS intercom. It speaks a standard protocol (SIP over
TLS), it has a camera, it can register internal handsets. But the vendor gates almost everything
behind their app and their cloud, ships firmware that stops gaining features, and gives the owner
no local, documented way in. The device is capable of far more than the editor lets you do with
it, and the editor has no intention of changing that.

This is a small push back against that: the box is *yours*, it sits on *your* network, and the
protocol it speaks is open. The only thing in the way is that the vendor encrypted the keys to
their own device and handed you an app instead of a manual. This write-up is how you get the keys
back and talk to your own hardware directly.

**Nothing here is a vendor secret in the cryptographic sense.** The method recovers *your own
device's* identity, which already lives on *your own* phone — the app just keeps it encrypted at
rest. Everything is done on hardware you own, on your own LAN.

## ⚠️ Read this before anything else — scope, legality, redaction

- **Do this only on a device you own, on your own network.** Pulling a TLS client identity out of
  an app and using it to authenticate is fine when the identity is *yours* and the device is
  *yours*. It is not fine on someone else's building.
- **No real identifiers are published here.** Everything device-specific is a placeholder:
  `<doorstation-ip>`, `<sip-user>`, `<sip-domain>`, `<client-cn>`, `sip:<ext>`. The actual TLS
  private key, client certificate and SIP password are **not** in this repo and never will be —
  they live in a password manager and are read on demand. See [§7](#7-handling-the-identity-safely).
- **The whole chain is device-specific.** Your cipher-suite list, your SIP domain, your account
  format will differ. The *method* transfers; the values do not.
- **"Against the app's terms" is not the same as "against the law".** Extracting your own identity
  from the vendor app very likely breaches the app's terms of service. That is a contract question,
  not a criminal one, and in many places interoperability and the right to repair *your own* hardware
  are explicitly protected — but terms-of-service and the law are different things, your jurisdiction
  is yours to check, and nothing here is legal advice. This is written for the owner acting on their
  own device; don't read it as a licence to ignore local law.

---

## 0. Prerequisites — before you start

This is a serious afternoon (or two). It is "hard but doable", and the thing that makes it feel
scarier than it is, is that it touches four worlds at once: Android reverse-engineering, a C build
toolchain, TLS internals, and SIP. You do **not** need to be an expert in all four — but you need
each tool present and working before you begin, or you will blame step 5 for a step-0 problem.

### The reference environment: WSL2 (Ubuntu)

The write-up assumes a **Windows 11 host with WSL2 running Ubuntu 22.04/24.04**. That is the path
this project actually used, and it is the most reproducible one for a Windows developer:

- The **Linux side (WSL)** builds and runs everything C/Java: jadx, mbedTLS, PJSIP, `pjsua`, the
  background service. Building mbedTLS/PJSIP on Windows natively (MSYS2/mingw) is possible but a
  minefield — don't, for a first run.
- The **Windows side** runs the Android emulator and talks to it: the Android SDK, `adb` and Frida
  all run fine on Windows, and the emulator is far happier on the Windows host than inside WSL. So:
  **emulator + `adb` + Frida on Windows, build/run everything else on WSL.** The one file you carry
  across (`\\wsl$\…` or a shared folder) is the recovered identity.

> If you already run a native Linux box or VM, use it — build there and run the emulator there too;
> skip the WSL notes. The only reason to split across Windows and WSL is that the emulator and USB
> stack behave better on the Windows host.

### What you need installed

|Tool|Version (tested)|Where|Install|
|---|---|---|---|
|**jadx**|**1.5.6**|WSL|download the release zip, unzip, needs a JDK|
|**JDK**|**17** (for jadx)|WSL|`sudo apt install openjdk-17-jdk`|
|**build toolchain**|gcc/make/cmake/git/python3|WSL|`sudo apt install build-essential cmake git python3 pkg-config`|
|**mbedTLS**|**3.6.x** (tested 3.6.7) — **not 4.x**|WSL, from source|see §4/§5; the script does it|
|**PJSIP (pjproject)**|**2.17**, against mbedTLS 3.6.x|WSL, from source|see §6; the script does it|
|**ffmpeg + ffprobe**|any recent|WSL|`sudo apt install ffmpeg`|
|**Android SDK + emulator**|cmdline-tools + a Google-APIs AVD|**Windows** (or host)|Android Studio, or `sdkmanager`/`avdmanager`|
|**Android Platform-Tools**|any recent (`adb`)|**Windows**|bundled with the SDK, or Google's standalone zip|
|**Frida**|16.x (`frida-tools`)|**Windows**|`pip install frida-tools`|
|**An MQTT broker**|e.g. Mosquitto|where your home-automation lives|for §8/§9 wiring|

### The Android side — use an emulator, not a rooted phone

The identity extraction (§3) needs an Android where Frida can spawn and instrument the app. A
**rooted physical phone works but is rare and risky nowadays** — so the recommended path is a
throwaway **Android Studio / SDK emulator (AVD)**, which gives you a clean, disposable, root-capable
Android for free:

- Create an AVD with a **"Google APIs" system image (not "Google Play")** — the Google-APIs images
  let you run `adb root` and drop a `frida-server`, which the locked Play images don't.
- Install the companion app's **APK** into the AVD (`adb install app.apk`). Pull the APK from a
  phone that has it (`adb shell pm path <pkg>` → `adb pull`), or get it from the vendor's store
  listing.
- **Networking caveat**: the pairing/provisioning flow may want to reach the real door station on
  your LAN. The emulator sits behind a NAT, so make sure it can route to `<doorstation-ip>` (on
  Windows the default emulator network usually can; if not, bridge it or run the AVD on the host
  network). This is the one place the emulator path needs a glance, not the rooted-phone drama.

Everything **after** the extraction is pure Linux — no phone or emulator involved.

Also needed: **network reach** to the door station on the LAN (its IP and the SIP-TLS port).

### The skills it assumes

Honest about the level: you should be comfortable *running* commands in a Linux shell, building a
C project from source (and reading a build error), and poking at an Android app with `adb`. You do
**not** need to read obfuscated Java fluently, write TLS code, or know SIP — the hard findings are
already distilled into this document; you are reproducing them, not rediscovering them.

### Scripts to take the pain out

The toolchain build (mbedTLS + PJSIP) is the part that looks scariest and is actually the most
mechanical — so it is scripted end to end. The repo's [`scripts/`](scripts/) directory has, run in
order:

|Script|What it does|Automatable?|
|---|---|---|
|`00-setup-toolchain.sh`|apt deps, build **mbedTLS 3.6.7**, build **PJSIP 2.17** against it|**Fully** — this is the wall, and it's a one-shot|
|`10-decompile.sh <apk>`|run jadx with the right flags into `out/`|Fully (you supply the APK)|
|`20-dump-identity.js` + `20-extract.sh <pkg>`|Frida hook to capture the identity|**Interactive** — you clear the app and walk the pairing flow by hand (§3)|
|`30-prove-handshake.sh`|`ssl_client2` against the door, reads identity from your vault|Fully (once you hold the identity)|
|`40-register.sh`|`pjsua` REGISTER, confirms the `200 OK`|Fully|

There is deliberately **no single "do everything" button**: the identity extraction (§3) is
inherently interactive (a running emulator, a pairing flow you click through), so anyone promising a
one-click AIO for *that* step is hand-waving. Everything on either side of it is scripted.

Past the `REGISTER`, the always-on client lives in [`service/`](service/) and needs the video build
of pjsua with the patch in [`pjsua-patch/`](pjsua-patch/). That build uses the
pjproject `2.18` tag, not the `2.17` one `00-setup-toolchain.sh` checks out. The base revision and
the extra build settings are in [`pjsua-patch/README.md`](pjsua-patch/README.md).

---

## The short version

A BTicino/Legrand EasyKit door station is, under the vendor skin, a SIP endpoint protected by
**mutual TLS**. To talk to it locally you need to present a client certificate it trusts — and that
certificate, its private key, and the SIP account parameters are all sitting inside the companion
Android app, encrypted at rest.

The chain is:

1. **Decompile the app and read how it actually talks to the door** — this is the backbone of
   the whole effort. A static read of the APK tells you the SIP address format, the media
   directions, the encryption it expects, and — later — how ringing and door-opening really work.
   Everything else is guided by what you find here — [§2](#2-decompiling-the-app--the-backbone).
2. **Pull the TLS identity out of the app.** The key + cert are encrypted at rest; a small
   runtime hook on the decrypt primitive captures the plaintext the app itself produces — one
   targeted brick, not the whole job — [§3](#3-pulling-the-tls-identity-out-of-the-app).
3. **Discover the door's TLS constraints** — it only accepts a handful of *static-ECDH* cipher
   suites, which modern OpenSSL has removed — so you must build the client on **mbedTLS 3.6.x**
   — [§4](#4-the-tls-wall-static-ecdh-and-why-openssl-wont-do).
4. **Prove the handshake** with a raw TLS client — [§5](#5-proving-the-handshake).
5. **Register over SIP-TLS** with PJSIP, working around a certificate-name mismatch — [§6](#6-registering-over-sip-tls).

After that you have a registered local endpoint. From there, the static read in §2 is what turns
registration into real features: catching the ring and grabbing a photo on ring
([§9](#9-catching-the-ring-and-grabbing-a-photo)), and even driving the door locally
([§8](#8-opening-the-door-locally)) — both proven, both cloud-free.

---

## 1. What you're up against

The door station (`<doorstation-ip>` on your LAN) listens for SIP over TLS. Two things make a
naive connection fail:

- **Mutual TLS.** The server doesn't just present a cert, it *demands* a client cert signed by a
  CA it trusts. No client cert → the handshake dies. The only place that client identity exists,
  outside the device, is the vendor app.
- **A deliberately narrow TLS profile.** The server negotiates only a few old cipher suites built
  on *static* ECDH (fixed-key, `prime256v1`). That matters enormously for tooling — see §4.

So before any SIP packet is sent, you have to (a) extract the identity and (b) have a TLS stack
that can even complete the handshake.

---

## 2. Decompiling the app — the backbone

Almost nothing in this project was guessed. Every decision — which SIP address to dial, whether to
offer video, which encryption the door demands, how the doorbell actually reaches you, how the app
opens the gate — came out of **reading the decompiled app**. If you do one thing before touching
the network, do this.

The companion app is an Android APK wrapping the **Linphone** SIP stack. Decompile it to readable
Java with **jadx**:

```bash
# jadx 1.5.x, with a JDK 17 on PATH
jadx --no-res --show-bad-code -j2 -d out/     com.<vendor>.<app>.apk   # Java call path
jadx --no-src                     -d out-res/ com.<vendor>.<app>.apk   # resources (res/raw/*.rc)
```

> `--no-res` keeps the first pass fast and small, but it also skips the one resource you need —
> `res/raw/linphonerc` (below). The second pass (`--no-src`) pulls the resources on their own, into
> `out-res/resources/res/raw/`. [`scripts/10-decompile.sh`](scripts/10-decompile.sh) runs both.

You get a few thousand `.java` files. The class names are obfuscated (`a.java`, `b.java`,
`C0616f.java`…), but the Linphone SDK calls are not — and those calls are the map. What reading it
tells you, and why each point matters downstream:

- **The real SIP address is assembled at runtime.** The only literal in the DEX is the user part
  (here, `diy`); the domain is appended from the *default proxy config* — i.e. the door's own
  cloud FQDN — **not** the LAN IP. Every early attempt that dialled the device by IP was dialling
  the wrong address. You only learn the right form by reading the call-building code.
- **The call that shows the hallway asks for video `RecvOnly`, audio inactive**, and carries the
  target's device address as a *custom SDP attribute* — not a SIP header. That single fact decides
  whether a command-line client can reproduce the outgoing "see the hall" call at all (it can't —
  it can't inject an arbitrary SDP attribute), and it is also what tells you the **incoming** ring
  carries video you *can* grab without any such attribute (see [§9](#9-catching-the-ring-and-grabbing-a-photo)).
- **Door-opening is a local SIP `MESSAGE`, not a cloud call.** The "slide to open" action builds a
  small JSON-RPC body and sends it over the *same* local SIP channel. This is the single most
  important correction to the folklore around these devices — see [§8](#8-opening-the-door-locally).
- **The factory config ships in `res/raw`.** The embedded `linphonerc` reveals the SIP transport,
  whether the server certificate's name is verified, and the media-encryption policy. Read it
  before you fight the handshake — it saves you from blaming the wrong layer.

Keep the decompiled tree around. Throughout the rest of this write-up, the answer to "but how do
you *know* that?" is almost always "it's in the decompiled call path."

---

## 3. Pulling the TLS identity out of the app

With the call path understood, you still need the client identity the door's mutual-TLS demands:
an **EC P-256 private key**, the matching **X.509 client certificate**, the **CA chain**, and the
**SIP account parameters** (username, domain/realm, password, registrar). The cert and key are
stored **encrypted at rest** — the app wraps them with a key held in the Android Keystore — while
the public cert and CA chain sit in the clear.

You do not need to reverse the key-derivation or the storage format. The app decrypts its own
identity in memory when it connects, so the clean capture is a small runtime hook on the decrypt
primitive — one targeted brick on top of the static read, not a second reverse-engineering effort.

On Android this funnels through `javax.crypto.Cipher`. Hook `doFinal` **and only act when the
cipher is in DECRYPT mode** — otherwise you also dump everything the app *encrypts*, which is noise:

```js
// frida -U -f com.<vendor>.<app> -l dump_identity.js   (spawn, not attach — see below)
Java.perform(function () {
  const Cipher = Java.use('javax.crypto.Cipher');
  const DECRYPT_MODE = 2;

  // Remember the mode each Cipher instance was initialised with.
  Cipher.init.overload('int', 'java.security.Key').implementation = function (mode, key) {
    this._mode = mode;
    return this.init(mode, key);
  };
  // (hook the other init overloads the same way — several exist)

  function dump(tag, out) {
    if (this._mode !== DECRYPT_MODE || out === null) return;
    const b = Java.array('byte', out);
    console.log('\n--- doFinal DECRYPT (' + tag + ', ' + b.length + ' bytes) ---');
    // Print as hex AND as text; identity blobs are often PEM/ASN.1 or JSON.
    console.log(hexdump(b, { length: Math.min(b.length, 4096), ansi: false }));
  }

  Cipher.doFinal.overload('[B').implementation = function (input) {
    const out = this.doFinal(input);
    dump.call(this, 'doFinal([B)', out);
    return out;
  };
  Cipher.doFinal.overload().implementation = function () {
    const out = this.doFinal();
    dump.call(this, 'doFinal()', out);
    return out;
  };
});
```

> **Why hook the decrypt and not read the file?** The blob on disk is ciphertext; the key to
> decrypt it lives in the Keystore and is applied at runtime. Hooking the decrypt output skips all
> of that — you get the finished plaintext the app was about to use, regardless of how it was
> stored or keyed.

**The catch — force a fresh decrypt.** The app only decrypts the identity when it has a reason to:
typically during **provisioning/pairing**, or the first connection after a fresh install. An app
that already has everything cached and idle may never fire `doFinal` with the material you want —
and an identity written under an *old* Keystore key can even throw `BadPaddingException`. The
reliable way is to make the app **provision again**: clear its data (or reinstall), spawn it
*under* the hook (`frida -f …`, spawn-gating — hooked **before** the first crypto call, not
attached after), then walk the pairing/login flow. The identity is decrypted as part of coming
online, written fresh under the current Keystore key, right in front of your hook.

> **This step is the single point of failure for the whole chain.** Everything downstream — the
> handshake, the REGISTER, the ring, the open — depends on one assumption: that the app decrypts
> its identity through `javax.crypto.Cipher.doFinal` in a Java process a Frida hook can reach. That
> holds today. It stops holding the moment the app moves the crypto out of reach: a native (NDK)
> TLS/keystore implementation, hardware-backed `StrongBox` keys that never leave the secure
> element, Play Integrity / attestation that refuses to run on a rooted or emulated device, or
> plain obfuscation/anti-Frida. Any app update can introduce any of these, and then this capture
> breaks and the rest is moot. The TLS and SIP work below is stable — it's standards. **The
> identity extraction is the fragile hinge**, and it's worth knowing that before you build on it.

---

## 4. The TLS wall: static-ECDH, and why OpenSSL won't do

With the identity in hand, the next wall is the handshake itself. The door station accepts only a
small set of cipher suites, and they are all built on **static ECDH** over `prime256v1` — the
fixed-key elliptic-curve key exchange, e.g. the `ECDH-ECDSA-*` / `ECDH-RSA-*` families (note:
`ECDH-*`, *not* the ephemeral `ECDHE-*`).

That single fact decides your whole toolchain:

- **OpenSSL 3.x cannot do it.** Static-ECDH suites were removed from OpenSSL years ago. Any client
  built on a current OpenSSL — which is almost everything, including stock `openssl s_client`,
  current cURL, most language TLS bindings — will offer only ephemeral suites, the server will
  find no common suite, and the handshake fails at "no shared cipher". This is the single biggest
  time-sink; it looks like an auth problem but it's a *cipher* problem.
- **You need mbedTLS, and specifically the 3.6.x LTS line.** mbedTLS still implements static-ECDH
  suites. **Use 3.6.x, not 4.x** — the 4.x line dropped them too. Build mbedTLS 3.6.x yourself.

So the client side of this project is built on **mbedTLS 3.6.x**. Everything downstream (the SIP
stack) has to be built against *that* mbedTLS, not the system OpenSSL.

> **Longevity — plan for this dependency being legacy.** This isn't a passing version quirk, it's a
> dead end that the whole ecosystem is walking away from. Static ECDH is deprecated by
> [RFC 9325](https://www.rfc-editor.org/rfc/rfc9325), OpenSSL dropped it in 2016, and **mbedTLS
> 4.0.0 (released 2025-10-15) removed the static-ECDH / `ECDH-ECDSA` / `ECDH-RSA` key exchanges for
> TLS 1.2** — keeping only ephemeral ECDHE. The 3.6 **LTS** line keeps them, but its support window
> runs only to **about March 2027**. After that, staying on the door means staying on an
> out-of-support mbedTLS, or maintaining your own fork that re-enables the suites. And the next LTS
> is no escape hatch: **mbedTLS 4.1 LTS (released March 2026, supported to March 2029)** carries the
> 4.x removal forward — it still does *not* offer static ECDH. So "just wait for the next LTS" does
> not get you a supported library that talks to this door; the gap only widens. The real fix isn't
> on our side — it's the door's firmware offering a modern key exchange, which the vendor has no
> incentive to ship. Know this going in: the cryptography that lets you reclaim the device is itself
> on borrowed time.

---

## 5. Proving the handshake

Before dragging a whole SIP stack into it, prove the TLS layer alone with mbedTLS's own sample
client, `ssl_client2`, built from the 3.6.x tree.

```bash
# Build mbedTLS 3.6.x with the sample programs, then:
./programs/ssl/ssl_client2 \
    server_addr=<doorstation-ip> server_port=<sip-tls-port> \
    key_file=client.key crt_file=client.crt \
    debug_level=2
```

Reading the debug output:

- You want to reach **"Protocol is TLSvX.X / Ciphersuite is TLS-ECDH-…"** — that line is the proof
  that the static-ECDH negotiation succeeded and your client cert was accepted.
- If instead it stops at a handshake failure early on, you're almost certainly still on an
  OpenSSL-based build (see §4) or the cert/key pair isn't the one the server expects.

Once `ssl_client2` completes the handshake, the hard cryptographic part is done: you have proven a
mutually-authenticated TLS session to the door station, locally.

---

## 6. Registering over SIP-TLS

Now put SIP on top. PJSIP (pjproject) is the natural choice, **built against the mbedTLS 3.6.x
from §4** (configure pjproject to use mbedTLS, not OpenSSL — otherwise you're back behind the
cipher wall).

A minimal `pjsua` account, with placeholders:

```ini
--id             sip:<sip-user>@<sip-domain>
--registrar      sip:<doorstation-ip>:<sip-tls-port>;transport=tls
--realm          *
--username       <sip-user>
--password       <sip-password-from-identity>     # read from your vault, never hard-code
--tls-cert-file  client.crt
--tls-privkey-file client.key
```

### The certificate-name mismatch, and the workaround

The server's certificate doesn't present a name that matches `<doorstation-ip>` — the CN is a
device-specific identifier (`<client-cn>`), not the IP you're connecting to. A strict TLS client
*verifies* the server name and aborts on the mismatch.

The pragmatic workaround on a trusted LAN is **not to pass a CA file for server verification**
(`--tls-ca-file` omitted). Without a CA to verify against, PJSIP completes the handshake instead of
rejecting the name mismatch. On your own network, against your own device, that's an acceptable
trade; it is *not* something to carry over to anything facing the internet.

**Be honest about what this costs you.** With no CA and no server verification, you authenticate
*to* the door but you don't authenticate the door *to you* — a device on the same LAN that can
intercept the connection could impersonate it. "It's only the LAN" does not erase that; it narrows
who could do it. If you want the real thing, the fix is **not** to trust the vendor's public CA by
name (the CN won't match any name you can route to), it's to **pin the door's own server
certificate**: capture the leaf cert the door presents (e.g. save it from the `ssl_client2` run in
§5), trust *exactly that file*, and reject anything else. That gives you mutual authentication
without needing a CN/SAN that matches your LAN address — pinning compares the whole certificate, so
"does the name match?" stops being the question. Note the practical catch: PJSIP's built-in
`--tls-verify-server` still does *name* checking, so pinning isn't a flag you flip — you verify the
presented cert against your saved copy yourself (a TLS verification callback, or an out-of-band
fingerprint check at connect time). Pinning is the honest endpoint here; the CA-less handshake is
the quick start.

With that in place, the registrar accepts the account:

```text
registration success, status=200 (OK)
```

That `200 OK` is the milestone: a **local, cloud-free, mutually-authenticated SIP registration** to
a door station the vendor intended to be reachable only through their app.

---

## 7. Handling the identity safely

The recovered material — EC private key, client certificate, SIP password — is the keys to your
door station's local interface. Treat it like any other private key:

- **It is not in this repo** and the `.gitignore` here actively blocks `*.key`, `*.pem`, `*.cfg`,
  captures and dumps from being committed.
- Keep it in a password manager / secrets store, and have the client read it at run time rather
  than writing it into a config file in the clear.
- Never paste the private key or the SIP password into an issue, a log, or a chat. If you need to
  share *how*, share this method — not your values.

---

## 8. Opening the door locally

The folklore around these devices — and an earlier revision of this very document — says the
gate/lock command has to go through the vendor cloud. Reading the decompiled "slide to open" code
path (§2) shows that is wrong. **The open command is a SIP `MESSAGE` on the same local channel you
already registered on.** No HTTPS, no cloud relay.

### How it actually works

The app's unlock action builds a tiny **JSON-RPC** body and sends it in a SIP `MESSAGE` (the
SIP "instant message" / chat method) toward the door's own SIP address — the same
`sip:<sip-user>@<sip-domain>` you register against, *not* the LAN IP. The body names a method and
the target actuator:

```jsonc
// SIP MESSAGE body — method + which actuator, nothing more
{ "jsonrpc": "2.0", "id": <n>,
  "method": "<lock-set-status>",            // from the decompiled call path
  "params": { "receiver": "<actuator-addr>", // which relay: gate, lock, light…
              "status": "<on|open>" } }
```

- **Only the actuator address distinguishes targets.** The gate, the pedestrian lock and the
  courtesy light are the *same* command with a different `receiver` address. Those addresses come
  out of the device topology (read-only), not out of guessing.
- **It is an impulse / toggle**, not a stateful "locked/unlocked" — you are pulsing a relay, the
  same way the physical button does.

### The one real trap: a single registration per account (single-AOR)

The door accepts **only one active registration per SIP account**. If a background service is
already registered to catch rings (§9), a second client that registers to send the open command
will **evict the first** — and now nothing is listening for the doorbell. A second `REGISTER`
from a new contact is simply dropped.

The way through is to **not** open a second registration at all: send the `MESSAGE` *through the
client that is already registered*. In this project the ring-catcher (§9) exposes a tiny local
command channel (an MQTT topic), and the open request is handed to it; it emits the SIP `MESSAGE`
from its already-registered endpoint (out of dialog — a `REGISTER` creates no dialog, and the open
request isn't tied to a call). One registration, two jobs.

> No real actuator address, CN or SIP identity is published here — those are device-specific and
> live only in the owner's vault (§7). The method names and the body layout are the vendor's, the
> same on every kit, and they are in the published client ([`service/`](service/)). What transfers
> is the shape: *decompile the unlock path → it's a local SIP `MESSAGE` with a JSON-RPC body → send
> it from your one registered client.*

---

## 9. Catching the ring and grabbing a photo

A registration is only useful if something *listens*. Keep a `pjsua`-based client registered as a
background service (one systemd unit, auto-restart) so it is always ready for the next call. When
someone presses the button, the door sends an incoming SIP `INVITE` to the registered account —
that INVITE *is* the "someone rang" event. Surface it however your home-automation system likes (a
binary sensor flipping to *ringing*, an MQTT message, a notification).

The interesting part is grabbing the visitor's face **without ever answering**, and the two
gotchas that cost the most time — both learned by *measuring*, not guessing.

### Gotcha 1 — the media is early-media (183), never a confirmed call

The door offers video the moment it rings: it sends `183 Session Progress` with media, and starts
streaming **before** (and whether or not) you answer. So you do **not** send `200 OK` — you let the
early-media flow and record it. Point pjsua's AVI recorder at the incoming stream and you get a
short clip per ring, no call ever confirmed, the physical handset still free to ring.

Record **one AVI per call** (rotate a fresh file on each INVITE), so a ring never overwrites the
previous visitor's clip while you are still turning it into a photo.

### Gotcha 2 — the AVI's declared frame rate is a lie; seek by frame index, not seconds

This is the one that will waste your afternoon. The AVI pjsua writes **declares 15 fps in its
header but actually encodes ~9 fps** (measured: ~268 frames over ~29.7 s). So any
`ffmpeg -ss <seconds>` seek lands on the wrong frame — ask for "2.5 s in" and you get a frame from
*much* later, i.e. the visitor already walking out of shot.

**Extract by frame *index*, not by time:**

```bash
# WRONG: -ss trusts the lying 15 fps header and overshoots
# ffmpeg -ss 2.5 -i ring.avi -frames:v 1 out.jpg

# RIGHT: pick an absolute frame number; n starts at 0
ffmpeg -i ring.avi -vf "select='eq(n,10)'" -frames:v 1 -q:v 2 out.jpg
```

**`10` here is an example, not a magic number** — it's the frame *I* measured as clean (~4 s after
the `183`, once the stream has stabilised and the visitor is centred), in daylight, and confirmed to
hold at night too on this unit (the IR illuminator changes the picture, not the timing, for this
camera). The right index still depends on your own ring timing and lighting, so measure yours rather
than copying `10`. The method — index, not seconds — is what transfers. Verify the real rate
yourself before trusting any timing:

```bash
ffprobe -v error -select_streams v:0 \
  -show_entries stream=nb_frames,avg_frame_rate,r_frame_rate,duration \
  -of default=nw=1 ring.avi
```

If `avg_frame_rate` and the header `r_frame_rate` disagree, believe `nb_frames` and index from
there. A short fallback — `-sseof -0.5` for the last frame — covers rings so brief the stream is
cut before frame 10 exists.

### Don't wait for the end of the call

The obvious design extracts the photo once pjsua closes the AVI, which means the end of the ring: up
to 30 s after the button press, with the visitor possibly gone by the time the notification lands.
The file doesn't have to be finished, though. The client reads the start of the **growing** AVI and
pipes it into `ffmpeg`, which returns frame 10 as soon as it is on disk:

```bash
head -c 6000000 ring.avi | ffmpeg -f avi -i pipe:0 -vf "select='eq(n,10)'" -frames:v 1 -q:v 2 out.jpg
```

For this door station's 400×288 raw video, frame 10 sits within the first 2 MB or so. On the bench,
with a second pjsua playing the door, the photo came out 2–3 s after the ring. At the real door,
expect at least the ~4 s frame 10 takes to arrive; that hasn't been timed yet. If the early
extraction fails, the finished AVI still gives the photo at the end of the call.

The picture size matters too. pjsua's AVI recorder is hard-coded to 320×240 while this panel sends
400×288, so the photo was scaled down and distorted. The [patch](pjsua-patch/) records at the native
size.

### Wiring it into Home Assistant over MQTT

Decode the chosen frame to JPEG in a worker thread (a small bounded queue is enough — rings are
rare and short), then hand everything to Home Assistant **over MQTT** — no custom integration, no
polling, no cloud. The glue is **MQTT Discovery**: the background client publishes one *retained*
config message per entity, and HA auto-creates the devices. You publish three things, all under one
MQTT device so they group neatly in HA:

1. **A binary sensor** — "someone is ringing" — flipped from the incoming `INVITE`.
2. **A camera** — the visitor photo, published as a raw JPEG on an image topic.
3. **The open buttons** (§8) — gate / lock / light — each a `button` whose command topic the client
   subscribes to, so a press in HA becomes the local SIP `MESSAGE`.

Discovery config for the camera and one button (placeholders only — pick your own topic prefix and
IDs):

```jsonc
// retain=true, topic: homeassistant/camera/<node>/photo/config
{ "name": "Doorbell snapshot",
  "unique_id": "<node>_photo",
  "topic": "<prefix>/<node>/photo",          // raw JPEG bytes published here on each ring
  "device": { "identifiers": ["<node>"], "name": "Door station",
              "manufacturer": "BTicino/Legrand", "model": "EasyKit" } }

// retain=true, topic: homeassistant/button/<node>/gate/config
{ "name": "Open gate",
  "unique_id": "<node>_gate",
  "command_topic": "<prefix>/<node>/open",   // client subscribes; a press -> SIP MESSAGE (§8)
  "payload_press": "gate",
  "device": { "identifiers": ["<node>"] } }
```

Then at runtime the client just:

- publishes JPEG bytes to `<prefix>/<node>/photo` (the camera updates instantly), and
- on a message arriving at `<prefix>/<node>/open`, emits the matching SIP `MESSAGE` from its one
  registered endpoint (§8) — so an HA button, an automation, or a dashboard tap opens the door
  locally.

> **Treat the open topic as what it is: a physical actuator.** Two non-negotiables. The command
> message must be **`retain=false`** — a retained "open" would be replayed to the client every time
> it reconnects, opening your gate on its own after a broker or client restart. (The *Discovery
> config* above is `retain=true` on purpose, so entities survive a restart; the *command* never is.)
> And the broker must enforce an **ACL** so only HA and this client can publish/subscribe to
> `<prefix>/<node>/open` — an unauthenticated open topic is an unlocked gate on your LAN.

The whole path — ring → early-media AVI → frame by index → JPEG → MQTT camera in HA, and HA button
→ MQTT → local SIP `MESSAGE` → relay — runs on your LAN, with the cloud never in the loop, and is
**proven in production**. The client that does it is in [`service/`](service/); its real topics
differ from the placeholders above and are listed in [`service/README.md`](service/README.md).

![The reclaimed door station in Home Assistant: an MQTT device exposing the gate / stairwell-light /
gate-impulse buttons, the live-view and answering-machine controls, the ring/photo/last-call sensors,
and an activity log of real commands — all local.](docs/ha-device.png)

*The door station as a native MQTT device in Home Assistant — opening buttons, the live-view switch,
the answering-machine toggle, ring/photo/last-call sensors, and a log of real commands. No cloud.*

> Why MQTT Discovery rather than a REST/template sensor: the client *pushes* on an event (a ring is
> rare and instantaneous), retained config survives an HA restart, and the camera takes raw JPEG on
> a topic with no extra plumbing. It is the lightest honest way to get a *pushed* image and a
> *command* path into HA.

---

## 10. Seeing the entrance on demand — a live view

Everything above is the door calling *you*. This section is the other direction: your own
registered endpoint places an **outgoing** call to the door station, to pull a live view of the
entrance on demand — e.g. from an HA switch, without waiting for a ring.

The SDP mechanics are the same offer/answer machinery as §9 — the door answers an INVITE's media
offer the same way whether it's calling you or being called — but getting the video to actually
*arrive and decode* turned up a subtlety worth documenting on its own, because the obvious
diagnosis is wrong.

### The naive theory, and why it's wrong

The first hypothesis was: "the door only sends video if you offer `sendrecv`; offer `recvonly` and
it stays quiet." That's **false**, and `tcpdump` on the call itself is what disproves it: with a
`recvonly` offer, the door answers and **does send video — hundreds of RTP packets**, captured on
the wire. So the door isn't the problem. The video that never showed up was being lost **after**
capture, entirely on the local side, for two independent reasons:

1. **A stateful firewall never opened a return path.** The local box runs a default-drop stateful
   firewall (nftables/iptables-style). Offering `recvonly` means the local endpoint never
   *transmits* from its video port — so no outbound packet ever creates a connection-tracking
   entry for that flow. The door's inbound RTP arrives at the right port but matches no tracked
   connection, and the stateful ruleset drops it **silently, with no ICMP, no log**. `tcpdump`
   still shows the packets, because it captures before netfilter — which is exactly what makes
   this easy to misdiagnose as "the device isn't sending anything" when the opposite is true.
2. **A software hold guard, independent of the firewall.** Even with the drop fixed, the
   SIP/media stack used here (pjsua) derives its *call media state* purely from the **negotiated
   direction**: a `recvonly` offer is treated as placing the far end on hold, so the call state
   never reaches `ACTIVE` — and a guard in the app layer refuses to connect the video recorder to
   any stream that isn't `ACTIVE`. Packets could be flowing perfectly and the recorder would still
   write an empty file, because the state machine, not the network, is gating it.

### The fix: offer `sendrecv`, not `recvonly`

Offering **`sendrecv`** instead resolves both problems in one move, for reasons that are really
about the local stack rather than the door: transmitting even a minimal video stream from the
local endpoint is enough to open a connection-tracking entry for the return traffic, and a
negotiated `sendrecv` reliably drove the call state to `ACTIVE`, unblocking the recorder guard.
Measured on the bench with the real device: with `recvonly`, the output file stayed at a few
hundred bytes; with `sendrecv`, the same call produced a multi-megabyte, correctly decoded clip
within seconds.

Two fixes were possible once the firewall drop was identified — add a permanent accept rule for
the video flow, or simply stop triggering the drop by offering `sendrecv`. The permanent firewall
rule was rejected: it would apply to *every* call, including the already-proven incoming-ring path
(§9), for a risk that isn't worth taking on a path that already works. Offering `sendrecv` only on
the outgoing "see the entrance" call keeps the fix scoped to the new feature and touches neither
the firewall policy nor the ring path.

### How it's wired up

An outgoing call is placed from the same registered endpoint used throughout this project (§6),
targeting the door station's own SIP URI, with a `sendrecv` video offer in the INVITE. Home
Assistant exposes this as a simple switch over MQTT (same Discovery pattern as §9): turning it on
places the call and starts recording; turning it off tears the call down. The `sendrecv` offer and
the device-address attribute are added by the pjsua patch in [`pjsua-patch/`](pjsua-patch/), and
the companion service below is [`service/bticino_live.py`](service/bticino_live.py). No real SIP
URI or device address is published here — see §7 for why.

### Getting the call into Home Assistant as a camera

The recorder writes one AVI per call, and that file **grows while the call is up**. A small
companion service tails it, pipes it into `ffmpeg`, and republishes it as RTSP to a local relay
(go2rtc, with an empty stream that only exists while something publishes). HA sees a plain
`generic` camera pointed at that relay. Nothing else is needed on the HA side.

- **Sound.** The recorder can write the call's audio track (16 kHz mono PCM) into the same AVI;
  `ffmpeg` encodes it to AAC next to the video. You hear the entrance, not just see it.
- **The door hangs up after about a minute.** An outgoing call to the door station is cut by the
  device itself after ~63 s (measured, repeatable). That's the device's limit, not a bug to fix;
  the HA switch simply follows the real end of the call. The client also has its own cap (180 s) in
  case the end of the call is ever missed.
- **Ride out short network gaps.** The companion waits 10 s without new data before it stops, or
  about one second if a newer call has started recording. It also kills an `ffmpeg` that stops accepting
  data for 8 s. Otherwise the companion would block forever on a write and miss every later call.
- **A dashboard card that only exists during the call.** Outside a call the stream does not
  exist, so any card that keeps polling it fills the HA log with 404 / timeout / EOF errors. A
  card with a `visibility` condition on the live switch is *removed from the page* while hidden,
  so it makes no requests at all. That's cleaner than filtering the log, which would also hide a
  real failure. (It isn't the whole story, though: see the orphan stream below.)

### Gotcha — protect the relay with the firewall, not an RTSP password

The first version put a username and password on go2rtc's RTSP server, and the `generic` camera
carried them. That looks safer but isn't: HA's `ffmpeg` sends them as **Basic auth, in clear**, on
every connection. An IDS watching the LAN flagged it within minutes
(`ET INFO Outgoing Basic Auth Base64 HTTP Password detected unencrypted`), so anyone able to sniff
the LAN could read the password.

What actually protects the stream is the host firewall: the RTSP port accepts connections from the
Home Assistant host only, and the publisher runs on the relay host itself.

```text
# nftables, input chain of the relay host (policy drop)
iif "lo" accept
ip saddr <home-assistant-ip> tcp dport 8554 accept
```

go2rtc lets `127.0.0.1` through without credentials anyway, so the companion service never needed
them. With the password gone from both go2rtc and the HA camera, there is nothing secret on the
wire and the IDS stays quiet.

### Testing the camera without calling the door

HA's options dialog for a `generic` camera **tests the stream before saving**. Outside a call the
stream doesn't exist, so any change to the camera (removing the password, for instance) is refused.
Calling the door station just to edit a setting is overkill. Publish a test pattern to the same
relay path instead, from the relay host:

```text
timeout 180 ffmpeg -nostdin -re -f lavfi -i testsrc=size=640x360:rate=10 \
  -c:v libx264 -preset ultrafast -tune zerolatency -g 10 -pix_fmt yuv420p \
  -rtsp_transport tcp -f rtsp rtsp://127.0.0.1:8554/portier
```

Keep `-g 10`. With x264's default keyframe interval the first keyframe arrives after ~25 s, and HA's
HLS output waits for it, which looks like a hang. While the pattern runs, the camera can be saved,
and `/api/camera_proxy/<camera entity>` returns a frame of the pattern. That proves the whole HA
chain without a ring.

### Gotcha — an orphan stream that retries forever

Once *something* has opened the camera while the relay has no stream, HA's `stream` worker keeps
retrying. go2rtc answers each attempt with `streams: unknown error`, and the retry delay grows to
about 19 minutes but never stops. It was measured running for 18 hours, until a restart of Home
Assistant ended it.

The card is hidden outside a call, so it isn't the usual trigger. The trigger that time is not
identified: there was no live call and no ring, and no script touched the camera at that minute.
This is still open.
The loop is noise rather than a risk, now that there's no password left to leak, but it is worth
knowing about before reading a 404 in the log as a broken relay.

### Gotcha — mixed timestamps make HA drop the video

The input is a pipe fed in bursts, so the video is stamped with `-use_wallclock_as_timestamps 1`.
The first audio attempt used `aresample=async=1:first_pts=0`, which restarts the **audio** clock
at zero while the video sits at wall-clock time. That leaves the two tracks hours apart. Players
cope, but HA's `stream` worker remuxes to MP4, and the remux silently **drops the video**. The
symptom in the HA log is `Error muxing first keyframe (Invalid argument)`.

The fix is to keep both tracks on the same wall-clock base and let the resampler absorb the burst
jitter:

```text
-map 0:v:0 -map 0:a:0? -af aresample=async=1:min_hard_comp=0.5 -c:a aac -ar 16000 -ac 1
```

On the bench, this was the only variant that gave aligned tracks, no audio gaps, and an MP4 remux
that kept both tracks. `async=1` alone left ~0.1 s gaps. The trailing `?` means a silent AVI
doesn't fail the pipeline. What you lose is the backlog read in one go at startup, which is the
right trade-off for a live view.

### Status

**Proven end to end** on the real device: switch press → outgoing call → growing AVI → RTSP relay
→ camera in HA, with the entrance audible (wind and street noise, the same as on the indoor
monitor).

---

## 11. Work in progress — where this is going

The hard parts are done and proven: identity extraction, the static-ECDH TLS wall, local
registration, **photo on ring (§9)**, **local door opening (§8)**, and **on-demand live view
(§10)**. What's below is actually in flight — proven in the parts that matter most, still rough
around the edges — plus the smaller items that are just polish.

### Answering machine — proven, not yet hardened

Instead of only grabbing a photo on ring (§9), the same registered endpoint can **answer** the
call: accept the `INVITE` instead of just recording the early-media, play back a short announcement,
record whatever the visitor says, then hang up and ship the recording out (e.g. as a voice message).
The call-control side of this — answer, play an announcement, record a separate file per call,
hang up — is the same `pjsua` client used throughout this project, just driven a step further than
the record-only path in §9. It picks up after 10 s (`REP_ANSWER_S`). Anyone slower than that on the
indoor unit loses the race, so tune it.

This is **proven**: a real test at the door, visitor speaking, audio both ways confirmed clean
(no packet loss on either leg), announcement played correctly, the recorded message captured and
delivered — all on one call, end to end. What's still rough:

- **No transcription** — the message ships as audio, by design, not because speech-to-text would
  be hard to bolt on. Doing that well is future work.
- **Finding the call's audio port.** pjsua's `cl` command lists the conference ports, and the first
  version took "the slot that wasn't there when idle" as the call. pjsua also opens a port for the
  AVI writer (`aviw`) and reuses freed slot numbers, so sometimes the greeting went into the video
  file: the visitor heard nothing and the message was empty. The call's port is the one whose name
  is the SIP URI. Match on that.
- **Audio levels and filtering** are still being tuned call to call; the announcement and the
  recording both needed hand-tuned gain/EQ to sound right, and that tuning isn't finished.
- **Gating on presence** (only answer when nobody is home) is currently automation glue outside
  this client, not something the client itself decides. One trap: phone geolocation produces
  short `not_home` blips of a few seconds while you're at home. If the automation reacts to every
  return to `home`, it keeps switching the answering machine off behind your back. Only act when
  the previous `not_home` state lasted long enough to be real (a few minutes).

### Hardening the client

The client is one long-running process juggling the SIP stack, MQTT, the live view and the
answering machine, so a review focused on what could wedge it:

- **One lock order everywhere.** Two code paths took the same two locks in opposite order, a
  rare deadlock that would leave the service frozen with no restart. Every path now takes them
  in the same order.
- **A systemd watchdog.** `WatchdogSec=` is set and the client pings it only after acquiring its
  state lock, so a frozen client really is restarted.
- **MQTT broker absent at boot isn't fatal.** The client connects asynchronously and retries,
  instead of crashing when the broker comes up after it.
- **No ghost calls.** Call records are timestamped, and stale ones are purged before a new live
  view starts.
- **Everything is tied to a call id.** Rings, their photo and their outcome follow pjsua's call id
  rather than "the last call", and each live view has its own number, so a late timer can't hang up
  the next call.
- **Every ring gets an outcome.** A ring can end without a `CANCEL` (a `BYE`, a lost connection).
  The outcome is published anyway, once.

### Smaller remaining items

- **Richer event history** — log every INVITE and its outcome for a who-rang-when record.

These land as separate, documented commits.

---

## 12. Related work

[`deddroid/bticino-easykit`](https://github.com/deddroid/bticino-easykit) is the other serious
open-source EasyKit client, and it is worth knowing about — it takes the **opposite** route. It
reaches the kit **through the Netatmo/BTicino cloud**: you sign in with a Netatmo "Home + Security"
account, it reuses the official app's OAuth/Firebase client IDs, and the call's video offer arrives
as a **Firebase push**. The media is **WebRTC** (H.264 + Opus), not SIP. It verifies live view, panel
audio, ring notifications with a snapshot, and door/gate release — all via that cloud path.

This project is the **local alternative**: no Netatmo account, no Firebase, no cloud in the loop. It
registers directly to the door over **SIP-TLS** on the LAN using a client identity recovered from the
app, and opens the door with a local out-of-dialog SIP `MESSAGE` from that registered endpoint. Where
`deddroid/bticino-easykit` depends
on the internet staying up and the cloud service staying online, this one keeps working if the WAN is
cut.

One caveat worth flagging: "EasyKit" covers more than one generation of hardware. The cloud/Firebase
path above looks like the Wi-Fi, Netatmo-rebadged kit; the work here targets the SIP-TLS model with
its own SIP domain. If your kit behaves differently from what either README describes, you may simply
have the other generation.

## License

The text of this write-up, the scripts and the client in [`service/`](service/) are released under
the [MIT License](LICENSE). The patch in [`pjsua-patch/`](pjsua-patch/) is a derivative of
pjproject and is released under pjproject's license, GPL-2.0-or-later.
